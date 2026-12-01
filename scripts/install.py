"""Prepare a checkout and register a per-user fish command."""
import argparse
import hashlib
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile
import tomllib
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
WINDOWS = sys.platform == "win32"
VENV = ROOT / (".venv/Scripts/python.exe" if WINDOWS else ".venv/bin/python")
LOCAL_CONFIG = ROOT / ".env.fishing.toml"
PROFILE_START = "# >>> wow-audio-fishing >>>"
PROFILE_END = "# <<< wow-audio-fishing <<<"
UPSTREAM = ("https://raw.githubusercontent.com/rsamf/wow-fishing-forever/"
            "a6c4da4fd8dfbdf9bc80c20e8ed656701f6d2ea7/src/wowfish/assets/clips/")


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def configure_windows():
    import ctypes
    import winreg

    if ";" in str(ROOT):
        raise ValueError("安装目录不能包含分号；Windows 用分号分隔 PATH。")
    found = shutil.which("fish")
    if found and Path(found).resolve() != (ROOT / "fish.cmd").resolve():
        raise ValueError("已有其他 fish 命令；请保留原命令并为本工具选择不同名称。")

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
        try:
            value, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            value, kind = "", winreg.REG_EXPAND_SZ
        if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
            raise ValueError("当前用户的 PATH 不是字符串，无法安全追加。")
        paths = [part for part in value.split(";") if part]
        if not any(Path(os.path.expandvars(p.strip('"'))).resolve() == ROOT for p in paths):
            winreg.SetValueEx(key, "Path", 0, kind, ";".join([*paths, str(ROOT)]))
    # Notify Explorer so terminals opened after installation see the updated user PATH.
    notify = ctypes.windll.user32.SendMessageTimeoutW
    notify.argtypes = (ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_wchar_p,
                       ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_size_t))
    notify(0xffff, 0x001a, 0, "Environment", 2, 1000, None)
    os.environ["PATH"] = os.pathsep.join([os.environ.get("PATH", ""), str(ROOT)])
    return ("cmd.exe", "/d", "/c", "fish")


def configure_zsh():
    probe = run("/bin/zsh", "-lic", 'printf "FISH_SETUP_ZDOTDIR=%s\\n" "${ZDOTDIR:-$HOME}";'
                ' whence -w fish; functions fish; true', capture_output=True, text=True)
    lines = probe.stdout.splitlines()
    locations = [line.split("=", 1)[1] for line in lines if line.startswith("FISH_SETUP_ZDOTDIR=")]
    if len(locations) != 1:
        raise ValueError("无法确认 zsh 配置目录。")
    profile = Path(locations[0]) / ".zshrc"
    old = profile.read_text(encoding="utf-8") if profile.exists() else ""
    block = f"""{PROFILE_START}
fish() (
    cd -- {shlex.quote(str(ROOT))} || exit 1
    if [ -f .env.fishing.toml ]; then
        exec .venv/bin/python -B wow_fishing.py --config .env.fishing.toml gui "$@"
    fi
    exec .venv/bin/python -B wow_fishing.py gui "$@"
)
{PROFILE_END}
"""
    if block in old:
        return ("/bin/zsh", "-lic", 'fish "$@"', "wow-fishing-launch")
    if PROFILE_START in old or PROFILE_END in old:
        raise ValueError("已有另一份安装注册了 fish，未覆盖原命令。")
    if any(x.startswith("fish: ") and x != "fish: none" for x in lines):
        # An older documented launcher may already point to this exact checkout.
        if "fish: function" not in lines or str(ROOT) not in probe.stdout or "wow_fishing.py" not in probe.stdout:
            raise ValueError("已有其他 fish 命令，未覆盖原命令。")
    run("/bin/zsh", "-n", input=old + "\n" + block, text=True)
    profile.parent.mkdir(parents=True, exist_ok=True)
    with profile.open("a", encoding="utf-8") as stream:
        stream.write("\n" + block)
    return ("/bin/zsh", "-lic", 'fish "$@"', "wow-fishing-launch")


def put_template(path, data):
    """Publish a complete file without replacing an existing template."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temporary = Path(out.name)
        out.write(data)
    try:
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.read_bytes() != data:
                raise ValueError(f"已有同名但内容不同的模板：{path}")
    finally:
        temporary.unlink()


def enable_builtins():
    base = LOCAL_CONFIG if LOCAL_CONFIG.exists() else ROOT / "config.toml"
    source = base.read_bytes()
    text = source.decode("utf-8")
    expected = tomllib.loads(text)
    detector = expected.setdefault("detector", {})
    if detector.get("use_builtin") is True:
        return
    detector["use_builtin"] = True
    text, changes = re.subn(r"(?m)^([ \t]*use_builtin[ \t]*=[ \t]*)false\b", r"\g<1>true", text)
    if not changes:
        text, changes = re.subn(r"(?m)^(\[detector\][^\n]*\n)", r"\g<1>use_builtin = true\n", text)
        if not changes:
            text += "\n[detector]\nuse_builtin = true\n"
    if tomllib.loads(text) != expected:
        raise ValueError("无法安全启用指定模板，原配置未修改。")
    if base != LOCAL_CONFIG:
        with LOCAL_CONFIG.open("x", encoding="utf-8") as stream:
            stream.write(text)
        return
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=ROOT, delete=False) as stream:
        path = Path(stream.name)
        stream.write(text)
    try:
        if LOCAL_CONFIG.read_bytes() != source:
            raise ValueError("本机配置刚被修改，请重试。")
        path.replace(LOCAL_CONFIG)
    finally:
        path.unlink(missing_ok=True)


def install_upstream_templates():
    from uu_fishing.templates import BUILTIN_DIR, BUILTIN_NAMES

    notice = (ROOT / "third_party/rsamf/NOTICE.txt").read_text(encoding="utf-8")
    checksums = dict((name, sha) for sha, name in
                     re.findall(r"(?m)^([0-9a-f]{64}) {2}([a-z0-9_]+\.wav)$", notice))
    if set(checksums) != {name + ".wav" for name in BUILTIN_NAMES}:
        raise ValueError("上游模板校验清单不完整。")
    for name, sha in checksums.items():
        path = BUILTIN_DIR / name
        if path.exists():
            data = path.read_bytes()
        else:
            with urlopen(UPSTREAM + name, timeout=30) as response:
                data = response.read(1_000_001)
        if hashlib.sha256(data).hexdigest() != sha:
            raise ValueError(f"模板校验失败：{name}")
        if not path.exists():
            put_template(path, data)
    enable_builtins()


def prepare_templates(options):
    from uu_fishing.config import load_config

    if options.upstream_templates:
        install_upstream_templates()
    config = LOCAL_CONFIG if LOCAL_CONFIG.is_file() else ROOT / "config.toml"
    path = load_config(config).templates_path
    if path is not None:
        path.mkdir(parents=True, exist_ok=True)
    if options.templates_dir:
        if path is None:
            raise ValueError("当前配置未指定自备模板目录。")
        directory = options.templates_dir.resolve(strict=True)
        if not directory.is_dir():
            raise ValueError("模板来源必须是目录。")
        files = [p for p in directory.rglob("*") if p.is_file() and p.suffix.lower() == ".wav"]
        if not files:
            raise ValueError("指定目录没有 WAV 模板。")
        for source in files:
            dest = path / source.relative_to(directory)
            put_template(dest, source.read_bytes())
    return subprocess.run([str(VENV), "-B", "wow_fishing.py", "templates", "--config", str(config)],
                          cwd=ROOT).returncode == 0


def prepare_mac_audio():
    tools = subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True)
    if tools.returncode:
        print("待确认：Mac 实时采音需要 Xcode 命令行工具。")
        if not os.environ.get("SSH_CONNECTION"):
            subprocess.run(["/usr/bin/xcode-select", "--install"], check=False)
        return
    from threading import Event
    from uu_fishing.macos_audio import _tap_application

    _tap_application(Event())
    print("Mac 采音组件已准备；首次录制时按系统提示授权。")


def launch_idle(launcher):
    if os.environ.get("SSH_CONNECTION"):
        raise ValueError("当前是 SSH 会话；fish 已安装，请在图形桌面终端启动浮窗。")
    if WINDOWS:
        import ctypes

        session = ctypes.c_ulong()
        if (not ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))
                or session.value == 0):
            raise ValueError("当前没有 Windows 交互桌面；fish 已安装，请在桌面终端启动浮窗。")
    run(*launcher, cwd=Path.home())


def main():
    parser = argparse.ArgumentParser(description="Install the tool and its fish launcher.")
    templates = parser.add_mutually_exclusive_group()
    templates.add_argument("--upstream-templates", action="store_true",
                           help="Download the pinned upstream WAVs only if authorized to use them.")
    templates.add_argument("--templates-dir", type=Path, help="Import WAVs you have permission to use.")
    parser.add_argument("--launch", action="store_true", help="Open the idle floating button.")
    options = parser.parse_args()
    if not WINDOWS and (sys.platform != "darwin"
                        or tuple(map(int, platform.mac_ver()[0].split(".")[:2])) < (14, 2)):
        raise ValueError("实时采音需要 macOS 14.2 或更新版本。")
    if not VENV.exists():
        if (ROOT / ".venv").exists():
            raise ValueError("现有 .venv 不完整，已保留原内容；请确认后再重建。")
        run(sys.executable, "-m", "venv", str(ROOT / ".venv"))
    arches = ("amd64", "x86_64") if WINDOWS else ("arm64",)
    run(str(VENV), "-B", "-c", "import platform,sys;"
        f"assert sys.version_info[:2] == (3, 12) and platform.machine().lower() in {arches!r}")
    if Path(sys.executable).absolute() != VENV.absolute():
        run(str(VENV), "-B", str(Path(__file__).resolve()), *sys.argv[1:])
        return

    if subprocess.run([str(VENV), "-m", "pip", "--version"], capture_output=True).returncode:
        run(str(VENV), "-m", "ensurepip", "--upgrade")
    run(str(VENV), "-m", "pip", "install", "--disable-pip-version-check", "-r", str(ROOT / "requirements.txt"))
    run(str(VENV), "-m", "pip", "check")
    sys.path.insert(0, str(ROOT))
    (ROOT / "user_templates").mkdir(exist_ok=True)
    (ROOT / "recordings").mkdir(exist_ok=True)
    ready = prepare_templates(options)
    launcher = configure_windows() if WINDOWS else configure_zsh()
    run(*launcher, "--help", cwd=Path.home())
    print("fish 已注册并通过启动参数检查。", flush=True)
    if not ready:
        print("待补齐：咬钩模板检查未通过；仍可启动浮窗。", flush=True)
    if not WINDOWS:
        prepare_mac_audio()
    if options.launch:
        launch_idle(launcher)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(f"安装失败：{error}")
