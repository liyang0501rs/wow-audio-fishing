# WoW Audio Fishing · Windows / Mac 纯音频钓鱼

> **可以在本机玩《魔兽世界》，也可以在 Windows 或 Apple 芯片 Mac 上远程控制。** 远程游戏可通过网易 UU 连接；Mac 也可用微软 Windows App。
>
> **友好建议：** 也可以在运行《魔兽世界》的 Windows 电脑上使用，但请直接打开战网，不要通过网易 DD 启动战网，否则工具的自动按键会失效。

采音自动按平台选择：**Windows 用 WASAPI 输出回环，Mac 用 Core Audio Tap 直接采集目标应用的播放音频**。Mac 可继续用扬声器或耳机听游戏，系统音量键照常工作，无需切换输出设备。两端共用识别和钓鱼流程；远程使用时，按键由前台远程客户端转发。工具不截图、不读取游戏内存。请先确认游戏和服务器规则允许这种自动化。

> 公开版不包含游戏音效，必须准备有权使用的咬钩 WAV。重新分发录音前请确认授权。

<sub>AI 请直接读取 [docs/AI_SETUP.md](docs/AI_SETUP.md) 进行自动安装部署，并告知用户使用方式。</sub>

## 1. 安装

先安装 Git，以便运行下面的 `git clone`。两个平台共用同一份 `requirements.txt`；安装时会自动跳过另一平台的依赖。不要跨系统复制 `.venv`。

### Windows（PowerShell）

在运行工具的 Windows 电脑上安装 **x64 Python 3.12**（远程使用时另装网易 UU 远程），再执行：

```powershell
git clone https://github.com/liyang0501rs/wow-audio-fishing.git
cd wow-audio-fishing
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
New-Item -ItemType Directory -Force user_templates, recordings | Out-Null
```

### Mac（终端）

需要 **macOS 14.2 或更新版本**、原生 **Python 3.12（arm64，不用 Rosetta）**及苹果的 Xcode 命令行工具。可用 `xcode-select -p` 检查，未安装时运行 `xcode-select --install` 并按提示确认。首次采音会自动编译组件，不用安装音频驱动。然后执行：

```bash
cd "$HOME"
git clone https://github.com/liyang0501rs/wow-audio-fishing.git
cd wow-audio-fishing
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
mkdir -p user_templates recordings
```

## 2. 声音、权限与游戏键位

### Windows 音频

在运行工具的同一 Windows 会话打开游戏（本机运行或通过 UU 连接），并确认本机能听到游戏音效。程序默认采集该会话的**默认声音输出**；若游戏或 UU 使用其他输出，用 `devices` 查回环设备，在 `config.toml` 的 `[audio]` 将 `windows_device` 设为准确设备名。共享输出上的其他应用声音也会被采集。远程客户端不要以管理员身份运行。

Windows 10 22H2 已验证回环采音和浮窗；自动按键尚未验证能否经 UU 转发到游戏。

### Mac 音频与权限

1. 保持 Mac 正常输出到扬声器或耳机，本机 WoW 音频选「系统默认」。远程玩时，在 UU 或 Windows App 中启用远端声音在 Mac 播放。
2. 首次采音时，按提示允许 **UU Fishing Audio** 录制系统音频。同一版本通常只需授权一次。按键权限单独设置：让实际启动工具的终端（如 Terminal 或 WezTerm）控制 **World of Warcraft.app** 或使用的远程客户端。新版 macOS 可在 **System & App Protection Override** 按目标授权；已能发键的权限无需重设。
3. 浮窗默认按前台选本机 WoW、网易 UU 远程或 Windows App。`listen`、`record`、`doctor` 优先选择正在运行的本机 WoW；需要指定目标时，在 `config.toml` 的 `[audio]` 设置 `macos_app = "wow"`、`"uu"` 或 `"windows_app"`，默认是 `"auto"`。`devices` 可列出候选应用。已实测本机 WoW；远程连接请先用 `listen` 验证客户端确实能采到声音。

### 游戏内准备（启动前必做）

1. **安装并启用 Better Fishing 插件**：插件装在实际运行《魔兽世界》的电脑上，进入游戏后确认已启用。
2. **设置插件快捷键**：在游戏内的按键绑定中找到 Better Fishing 的 **Cast and Interact**，绑定到主键盘反引号 `` ` ``。这个键用于抛竿和收杆。
3. **设置鱼饵和鱼竿快捷键**：把鱼饵拖到绑定主键盘 `0` 的动作条格子，把鱼竿拖到绑定主键盘 `9` 的动作条格子。不要用数字小键盘。
4. **让角色先装备并手持鱼竿**：把鱼竿放到动作条只是绑定快捷键，不等于已经装备。启动工具前确认角色手持鱼竿、站在可钓鱼的水边，且当前没有抛竿。

使用 Windows App 时，建议「Connections → Keyboard Mode → Scancode」。先确认远端能收到这些按键；若手动试抛，收杆后再启动工具。

## 3. 准备并验证音效模板

把至少一个有权使用的 PCM WAV 放入 `user_templates/`。片段从咬钩声起点开始，至少 `0.6` 秒，不要把抛竿入水声剪进去。`config.toml` 默认关闭内置模板。已有模板可直接运行下面的 `templates` 检查，跳过录制和裁切。

可在[上游音效目录](https://github.com/rsamf/wow-fishing-forever/tree/a6c4da4fd8dfbdf9bc80c20e8ed656701f6d2ea7/src/wowfish/assets/clips)查到 `fishbite.wav` 和 `fishingbobber_1.wav` 至 `fishingbobber_3.wav` 的来源。若你有权本地使用，可将四个文件按原名放入 `assets/bites/`，再设置 `use_builtin = true`；否则继续使用有权使用的自备模板。该链接仅用于溯源，上游代码的 MIT 许可证不授予游戏音效使用或再分发权。

如果有权录制音频，也可以用以下命令录一段、手动抛竿，再按波形实测时间裁切。`8.2` 只是示例起点：

```bash
.venv/bin/python wow_fishing.py record --out recordings/bite.wav --seconds 45
.venv/bin/python wow_fishing.py template-add recordings/bite.wav --name my-bite --start 8.2 --duration 1.2
.venv/bin/python wow_fishing.py templates
.venv/bin/python wow_fishing.py listen --file recordings/bite.wav
```

Windows 执行同样的子命令，把 `.venv/bin/python` 换成 `.\.venv\Scripts\python.exe`。`listen` 不发键，建议用不同的录音验证是否漏报或误报。

## 4. 启动与停止

在项目根目录运行对应命令（换终端后先 `cd` 到项目目录）：

```powershell
# Windows PowerShell
.\.venv\Scripts\python.exe wow_fishing.py gui
```

```bash
# Mac 终端
.venv/bin/python wow_fishing.py gui
```

**可选：把 `fish` 设为 Mac 的启动命令。** 把下面几行加到 `~/.zshrc`（按实际克隆目录修改路径）；重新打开终端后，任意目录执行 `fish` 都能打开浮窗。如果系统已用 `fish` 命令启动 Fish Shell，请给钓鱼函数另起一个名字。

```zsh
fish() (
    cd -- "$HOME/wow-audio-fishing" || exit 1
    .venv/bin/python wow_fishing.py gui "$@"
)
```

Windows 也可在 PowerShell 的 `$PROFILE.CurrentUserAllHosts` 中加同名函数。把路径改为项目的实际位置，重新打开 PowerShell：

```powershell
function fish {
    Push-Location -LiteralPath 'C:\projects\wow-audio-fishing' -ErrorAction Stop
    try { & '.\.venv\Scripts\python.exe' 'wow_fishing.py' 'gui' @args }
    finally { Pop-Location }
}
```

先切到游戏画面所在窗口（本机 WoW 或远程客户端），确认角色已手持鱼竿且尚未抛竿，再点红色按钮。橙色表示准备或等待重抛，绿色表示已抛竿并监听。**Windows 锁定点击时的具体前台窗口，Mac 默认锁定前台应用**；失焦会停止发键。Mac 在同一应用内换窗口或标签不一定触发暂停。左键点绿色或橙色按钮只停止钓鱼；**在浮窗上双击鼠标右键**或在终端按 `Ctrl+C` 完全退出。

每次抛竿前会查 `last_bait.txt` 对应的缓存记录。没有记录或已过 10 分钟时，依次按 `0`、等 1 秒、按 `9`、等 6 秒再抛。红色按钮显示本次工具启动以来的收杆动作数，绿色显示近期分数，收杆后的橙色保留触发分数。按键被系统接受不等于游戏已完成操作。

## 排查与维护

- 听不到或没有识别：用 `devices` 检查候选应用或回环设备，运行 `doctor` 测电平，或用 `listen --seconds 60` 只听、不发键。Mac 在游戏安静时可以正常首抛；如果整竿都没采到声音，会停止而不重抛。此时请检查游戏声音和 **UU Fishing Audio** 的系统音频录制权限。
- 手按有效、程序没反应：Windows 检查游戏／远程窗口焦点及运行权限；Mac 检查实际启动工具的终端是否获准控制游戏或远程客户端。`test-key` 默认只预览，加 `--send` 才发键。
- 日志：`logs/fishing.jsonl` 为滚动文件，上限 10 MB；`session_id` 区分运行。Windows 用 `Get-Content .\logs\fishing.jsonl -Wait -Tail 20`，Mac 用 `tail -F logs/fishing.jsonl`。日志、录音和鱼饵状态不应提交。
- 源码位于 `uu_fishing/`，设置见 `config.toml`，`scripts/` 包含模板测试与 macOS 打包入口。仓库不提供编译好的 App。

## 来源与许可

- 本项目代码使用 [MIT 许可证](LICENSE)。声谱指纹与部分 macOS 输入代码源自 Richard Franklin 的 [rsamf/wow-fishing-forever](https://github.com/rsamf/wow-fishing-forever/tree/a6c4da4fd8dfbdf9bc80c20e8ed656701f6d2ea7)；保留其[原始版权及 MIT 许可证](third_party/rsamf/LICENSE)和[改动与来源记录](third_party/rsamf/NOTICE.txt)。
- 第三方依赖适用各自的许可证。游戏音效不在本项目的 MIT 授权范围内。
