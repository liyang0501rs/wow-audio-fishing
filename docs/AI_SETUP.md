# AI 搭建手册：从零到运行 `fish`

给执行搭建任务的 AI：按下文执行命令、验证结果，再用最后的「交给用户」说明使用方式。让用户确认的步骤可以暂缓，其余步骤继续完成。已有安装只补缺项，保留用户配置、日志、模板和账号数据。

**启动后的第一件事：切回本机 WoW，或正在显示远程游戏的客户端窗口，再用左键点红色浮窗。** 不要在终端、系统设置或安装窗口在前台时点击。AI 可以打开空闲浮窗，但不代用户点击开始或向游戏发键。

## 1. 获取仓库并自动安装

在**运行 WoW 或显示远程游戏的电脑**执行。优先复用现有仓库；否则从 [GitHub](https://github.com/liyang0501rs/wow-audio-fishing) 或 [Gitee 镜像](https://gitee.com/liyang0501rs/wow-audio-fishing) 克隆。没装 Git 时，直接下载仓库 ZIP；无需先安装 Git 或 Homebrew。

### Windows x64：PowerShell

没有本地仓库、也没有 Git 时，可用 Windows 内置 PowerShell 下载：

```powershell
$destination = Join-Path $HOME 'wow-audio-fishing-main'
if (Test-Path -LiteralPath $destination) { throw '目标已存在，请检查并复用现有仓库' }
$zip = Join-Path ([IO.Path]::GetTempPath()) ('wow-fishing-' + [guid]::NewGuid() + '.zip')
try {
    Invoke-WebRequest -UseBasicParsing 'https://github.com/liyang0501rs/wow-audio-fishing/archive/refs/heads/main.zip' -OutFile $zip
    Expand-Archive -LiteralPath $zip -DestinationPath $HOME
} finally {
    Remove-Item -LiteralPath $zip -ErrorAction SilentlyContinue
}
Set-Location -LiteralPath $destination
```

在仓库根目录执行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1
```

安装命令只给本次 PowerShell 进程指定脚本执行策略；不修改系统或用户策略。安装器优先复用 x64 Python 3.12，没有时用官方 uv 安装用户级 Python，再创建或复用 `.venv`，安装 NumPy 与 WASAPI 采音库，检查依赖，并把 `fish` 注册到当前用户 PATH。安装后打开新的 PowerShell 或命令提示符验证；同一个旧窗口可先运行 `.\fish.cmd --help`。

### Mac Apple 芯片：原生 zsh

需要 macOS 14.2 或更新版本。没有本地仓库、也没有 Git 时，用系统工具下载：

```sh
(
    set -eu
    test ! -e "$HOME/wow-audio-fishing-main"
    tmp=$(mktemp -d)
    trap 'rm -rf -- "$tmp"' EXIT
    curl -fsSL https://github.com/liyang0501rs/wow-audio-fishing/archive/refs/heads/main.zip -o "$tmp/project.zip"
    unzip -q "$tmp/project.zip" -d "$HOME"
)
cd "$HOME/wow-audio-fishing-main"
```

在仓库根目录执行：

```sh
/bin/sh scripts/setup.sh
```

安装器优先复用原生 arm64 Python 3.12，没有时用官方 uv 安装用户级 Python，再创建或复用 `.venv`，安装 NumPy、PyObjC Cocoa 和可选全局热键依赖，检查依赖，并注册 zsh 的 `fish` 启动函数。另一个程序已占用 `fish` 时，不覆盖它。首次构建 Core Audio Tap 组件需要苹果的 Xcode 命令行工具；缺失时由 macOS 弹出安装确认，安装完成后重跑同一条命令。无需安装音频驱动。安装后在新的 zsh 终端运行 `fish --help`。

## 2. 准备模板、游戏和权限

- **咬钩音效**：仓库不分发游戏 WAV。已经有合适模板时直接复用；AI 也可用 `--templates-dir` 导入用户有权使用的模板。若用户确认有权本地使用[上游指定音效](https://github.com/rsamf/wow-fishing-forever/tree/a6c4da4fd8dfbdf9bc80c20e8ed656701f6d2ea7/src/wowfish/assets/clips)，用 `--upstream-templates` 让安装器自动下载、核对 [SHA-256](../third_party/rsamf/NOTICE.txt) 并启用。它只更新本机配置，之后直接 `fish` 即使用该配置。没有授权模板时，可先装完环境并打开空闲浮窗，不能报告已具备自动识别。
- **Better Fishing**：在实际运行 WoW 的电脑上，从 [CurseForge](https://www.curseforge.com/wow/addons/better-fishing/files) 或 [Wago](https://addons.wago.io/addons/better-fishing) 获取与实际游戏版本匹配的插件。已有匹配版本就复用；能确认版本和游戏目录时，AI 可把解包后的插件目录放入该版本的 `Interface/AddOns`，目录内应直接包含 `.toc`。进游戏确认已启用。
- **远程场景**：在控制端用 [网易 UU 远程](https://uuyc.163.com/download/) 或 Mac 的 [Windows App](https://aka.ms/macOSWindowsApp)，启用声音在本机播放；Windows App 可使用 Scancode 模式。Windows 上请正常启动战网、WoW 和远程客户端；不要通过网易 DD 启动战网。软件登录和游戏内设置由用户确认。
- **Mac 权限**：保持扬声器或耳机输出，WoW 选系统默认。首次采音时由用户允许 **UU Fishing Audio** 录制系统音频。发键授权单独确认：在系统支持按应用授权时，让实际启动 `fish` 的终端控制本机 **World of Warcraft.app** 或使用的远程客户端。

同一个安装入口接受以下参数；按已知条件附加，不需要改脚本：

- `--templates-dir <实际目录>`：导入自备 WAV，保留同名旧文件。模板从咬钩声起点开始，至少 0.6 秒，最长 30 秒。
- `--upstream-templates`：已确认使用权时启用。和 `--templates-dir` 二选一。
- `--launch`：安装完成后运行 `fish`、打开**空闲**浮窗。此命令会等浮窗退出，在图形桌面的终端中执行；AI 可后台启动。SSH 或无交互桌面时，先完成安装并验证 `fish --help`，让用户从桌面终端启动。

## 3. 游戏里的键位必须逐项核对

使用**主键盘**，不是数字小键盘：

1. Better Fishing 的 **施法和互动（Cast and Interact）** → 反引号 `` ` ``，同一键负责抛竿和收杆。
2. **`0` → 鱼饵**：把要使用的鱼饵放进绑定主键盘 `0` 的动作条格子。
3. **`9` → 鱼竿**：把鱼竿放进绑定主键盘 `9` 的动作条格子。开钓前角色仍须先装备并手持鱼竿。

没有补饵记录或距离上次补饵达到 10 分钟时，程序依次发送 **`0` → 等 1 秒 → `9` → 等 6 秒 → 反引号抛竿**。启动前让用户确认角色在可钓鱼的水边、未在抛竿状态，手按反引号能抛竿；试抛后先收杆。

## 4. 验收与交给用户

1. 验证脚本成功安装依赖、模板检查通过，以及**从仓库以外的目录**运行 `fish --help` 正常。使用脚本生成的本机配置时，独立运行诊断命令要附 `--config .env.fishing.toml`；`fish` 会自动使用它。
2. 在桌面会话中，先运行 `devices` 检查目标，再用 `doctor` 测电平或 `listen --seconds 30` 验证识别。Mac 从仓库执行 `.venv/bin/python wow_fishing.py <子命令>`，Windows 用 `.\.venv\Scripts\python.exe wow_fishing.py <子命令>`。这些命令不发送按键。手动钓一轮看到真实咬钩被识别，才算实机采音通过。
3. **务必向用户交代**：输入 `fish` 打开浮窗；第一件事切回游戏或远程客户端，**再点红色浮窗**。重申 **`0` 鱼饵、`9` 鱼竿、反引号抛竿和收杆**。切走时浮窗变黄，计时继续、暂停发键，切回原目标自动继续。绿灯黑字是匹配分，绿灯没分时和红灯一样用白字显示累计收杆数（零次留空）。左键点黄／绿灯只停止钓鱼；在浮窗上双击右键或终端 `Ctrl+C` 完全退出。
4. 只有看到实际完成首轮抛竿、收杆、重抛才算端到端通过。汇报已完成的安装、模板和 `fish`，以及依然等待用户的授权或游戏内操作。不要提交音效、录音、日志、本机配置或凭据。
