# AI 搭建手册：从零到运行 `fish`

给执行搭建任务的 AI：按下文执行命令、验证结果，再用最后的「交给用户」说明使用方式。让用户确认的步骤可以暂缓，其余步骤继续完成。已有安装只补缺项，保留用户配置、日志、模板和账号数据。

**操作边界：** AI 可以打开空闲浮窗。由用户录入快捷键和钓鱼键、确认目标、启动并观察游戏。不要代按游戏键，不运行 `run --enable-input` 或带 `--send` 的测试。打开浮窗会预热采音，Mac 需先识别到游戏或客户端。红灯待机时保持音频流，丢弃音频，不识别、不保存、不发键。完全退出才关闭音频流。

Mac 本机 WoW 已验证窗口未最小化时能后台钓鱼；Mac 远程客户端也可定向发键，但需实测能否在后台转发。Windows 启停可在后台操作，实际发键仍等原目标回到前台。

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

安装器优先复用原生 arm64 Python 3.12，没有时用官方 uv 安装用户级 Python，再创建或复用 `.venv`，安装 NumPy、PyObjC Cocoa、Quartz 和热键依赖，检查依赖，并注册 zsh 的 `fish` 启动函数。另一个程序已占用 `fish` 时，不覆盖它。首次构建 Core Audio Tap 组件需要苹果的 Xcode 命令行工具；缺失时在图形桌面确认安装，完成后重跑同一条命令。SSH 下安装器只提示缺失。无需安装音频驱动。安装后在新的 zsh 终端运行 `fish --help`。

### 已有安装与配置优先级

`fish` 启动的是 `gui`。默认优先使用仓库根目录的 `.env.fishing.toml`，没有时使用 `config.toml`。两者不合并；缺省字段使用程序内置值。相对模板路径以所选配置所在目录为基准。先确认当前命令指向本次安装，避免诊断另一份副本。

在仓库根目录执行诊断：Mac 用 `.venv/bin/python -B wow_fishing.py <子命令>`，Windows 用 `.\.venv\Scripts\python.exe -B wow_fishing.py <子命令>`。如果存在上述本机配置，在每条诊断命令末尾附 `--config .env.fishing.toml`。先运行 `config` 核对生效值，尤其是音源、模板路径、识别阈值和暂停条件。升级时如旧配置仍写着 `max_consecutive_timeouts = 3`，它仍然生效；说明差异，按用户要求只修改对应项。不要用新版整份覆盖。

**从旧版升级**：关闭旧浮窗，在原目录重跑对应平台的安装命令以补齐依赖。核对生效配置的 `[timing]`：新版默认 `loot_wait_seconds = 0.5`（正常收杆后自动重抛）和 `retry_wait_seconds = 0.0`（咬钩超时后直接重抛）。旧配置可能保留此前的等待时间，先告知用户差异，按其要求调整。重新运行 `fish` 后应先显示「快捷键」，再显示「钓鱼键」。

## 2. 准备模板、游戏和权限

- **咬钩音效**：仓库不分发游戏 WAV。已经有合适模板时直接复用；AI 也可用 `--templates-dir` 导入用户有权使用的模板。若用户确认有权本地使用[上游指定音效](https://github.com/rsamf/wow-fishing-forever/tree/a6c4da4fd8dfbdf9bc80c20e8ed656701f6d2ea7/src/wowfish/assets/clips)，用 `--upstream-templates` 让安装器自动下载、核对 [SHA-256](../third_party/rsamf/NOTICE.txt) 并启用。它只更新本机配置，之后直接 `fish` 即使用该配置。没有授权模板时，可先装完环境并打开空闲浮窗，不能报告已具备自动识别。
- **Better Fishing**：在实际运行 WoW 的电脑上，从 [CurseForge](https://www.curseforge.com/wow/addons/better-fishing/files) 或 [Wago](https://addons.wago.io/addons/better-fishing) 获取与实际游戏版本匹配的插件。已有匹配版本就复用；能确认版本和游戏目录时，AI 可把解包后的插件目录放入该版本的 `Interface/AddOns`，目录内应直接包含 `.toc`。进游戏确认已启用。
- **远程场景**：在控制端用 [网易 UU 远程](https://uuyc.163.com/download/) 或 Mac 的 [Windows App](https://aka.ms/macOSWindowsApp)，启用声音在本机播放；Windows App 可使用 Scancode 模式。Windows 上请正常启动战网、WoW 和远程客户端；不要通过网易 DD 启动战网。软件登录和游戏内设置由用户确认。
- **Mac 权限**：保持扬声器或耳机输出，WoW 选系统默认。首次采音时由用户允许 **UU Fishing Audio** 录制系统音频。发键授权单独确认：在系统支持按应用授权时，让实际启动 `fish` 的终端控制本机 **World of Warcraft.app** 或使用的远程客户端。若启停快捷键不可用，请用户检查终端的「输入监控」权限并重开终端；浮窗点击仍可用。若提示仅可监听，游戏也会收到该操作。

同一个安装入口接受以下参数；按已知条件附加，不需要改脚本：

- `--templates-dir <实际目录>`：递归导入自备 PCM WAV，保留相对目录。相同路径、相同内容可复用，内容不同则报错，不覆盖。开头必须有清晰咬钩声，长度至少为 `onset_seconds`（默认 0.6 秒），最长 30 秒。
- `--upstream-templates`：已确认使用权时启用。和 `--templates-dir` 二选一。
- `--launch`：安装完成后运行 `fish`、打开**空闲**浮窗。此命令会等浮窗退出，在图形桌面的终端中执行；AI 可后台启动。SSH 或无交互桌面时，先完成安装并验证 `fish --help`，让用户从桌面终端启动。

## 3. 验证安装、采音和游戏键位

1. **启动与模板**：确认依赖检查通过，在仓库外的新终端运行 `fish --help`，应显示 `gui` 帮助。单独运行 `templates`，确认实际加载了预期模板。安装器在缺模板时仍能注册命令；若启用内置模板，四个指定 WAV 必须齐全。
2. **音源**：在桌面运行 `devices`。Windows 使用 WASAPI 输出回环，默认采集系统默认输出，其他应用的声音也会混入；必要时把 `audio.windows_device` 设为列出的唯一名称或编号字符串。Mac 浮窗直采锁定的应用进程；`doctor`、实时 `listen` 和 `record` 在 `auto` 下优先选本机 WoW。若诊断选错或有多个候选，指定 `audio.macos_app` 为 `wow`、`uu` 或 `windows_app`，并确保该类型只有一个实例。
3. **键位**：Better Fishing 的 **施法和互动（Cast and Interact）** 绑定主键盘单键、鼠标中键、侧键或滚轮方向，不用组合键、数字小键盘或鼠标左右键。同一操作负责抛竿和收杆。让用户先装备并手持鱼竿，站在可钓鱼的水边。当前启动流程不自动补饵或换竿，无需另绑 `0` 或 `9`。
4. **实机识别**：运行 `doctor` 看权限与电平，再运行 `listen --seconds 60`，让用户手动钓一轮，核对输出的「咬钩」与真实声音是否对应。仅有电平、出现「未达标」或离线录音匹配均不能证明实机识别通过。试抛后先收杆。上述诊断不发键。

## 4. 交给用户：录键、锁定和启停

1. **每次新开 `fish` 都要录两个不同的键**。先在红灯白字「快捷键」时录入游戏里空闲的启停键，再在「钓鱼键」时录入游戏绑定的抛竿和收杆键。两步均可按下并松开键盘单键，或把指针放在红灯上按中键、侧键或向上／向下滚动一格。若未获得焦点，先点一下浮窗再录。录完保持红灯，录入只在当前浮窗有效，不写回配置。Windows 支持中键和两个标准侧键，使用鼠标钓鱼键时点红灯后要将指针移回前台游戏画面。Mac 可录入更多系统识别的鼠标键，目标应用只保留一个未最小化的游戏窗口。命令行 `run` 和单键测试仍用配置键（默认反引号）。
2. **锁定原目标**。浮窗启动时先尝试锁定符合筛选的前台游戏或客户端。若当时是终端，录键后切回游戏，再按快捷键或左键点红灯开始。快捷键只在原目标位于前台时生效，切到其他应用时用左键点击浮窗启停。Mac 锁定应用进程，Windows 锁定窗口和进程。Windows 默认识别 WoW、WoW Classic、UU 和常见远程桌面客户端；其他客户端先用 `windows` 核对，再设置 `target.app_contains` 或 `target.title_contains`。
3. **同一浮窗反复启停**沿用原键和目标。换键、换目标或原游戏／客户端退出重开，需退出浮窗再运行 `fish`。Windows 切走时停止发键，计时继续；切回时丢弃旧音频，已过期的抛竿重新开始。Mac 桌面浮窗支持定向后台发键，普通 `run` 仍检查前台。
4. **看灯和数字**。正常启动红灯直接变绿，音频尚未就绪时等首块有效音频后才发键。橙灯表示等待重抛、恢复目标或等待发键条件满足。绿灯黑字是短时间内的匹配峰值乘 100 后取整，收杆后的橙灯暂留触发分。录入后红灯及无分数的绿灯用白字显示当前浮窗累计完成的收杆动作数，零次留空；这不是获鱼数。
5. **停止与退出**。原目标在前台时按快捷键，或左键点橙灯或绿灯结束本轮，红灯可重新开始。拖动可移位。在浮窗上双击右键或在终端按 `Ctrl+C` 完全退出。浮窗没有固定的 F8/F9 功能。

## 5. 核对运行逻辑和异常停止

以下为公开配置的默认值，以第 1 节查到的实际配置为准。

- **每竿**：点击浮窗或按快捷键启动时，音频和目标就绪后直接抛竿。抛竿后屏蔽入水音 1.8 秒，清掉旧音频，再监听 31 秒。按模板开头的声谱匹配，基础阈值 0.66，内置 `fishbite` 的最低阈值为 0.75。分数不是概率。一次命中多个模板只收一次；默认检测到即收，只有正常收杆后的自动重抛才等 0.5 秒。
- **连续超时**：有音频但未识别到咬钩，超时后直接重抛；完成收杆后连续计数清零。连续达到 `max_consecutive_timeouts`（默认 **10 次**）时暂停，不再重抛。
- **静音和断流**：持续近静音 `silence_timeout_seconds`（默认 **60 秒**）会单独触发暂停，设为 0 只关闭这一项。Mac 真实发键时允许安静首抛，但首竿超时仍未采到声音就提前暂停。音频读取超时或断流按采音错误处理，不计作咬钩超时。
- **恢复**：浮窗遇到暂停会结束本轮并回到红灯。先看终端原因，必要时在 `logs/fishing.jsonl` 按 `session_id` 核对 `run_start` 的配置和目标、`timeout` 的连续次数及 `state`、`summary` 或 `run_error`。排查后由用户点红灯重开。只有 Mac 命令行显式启用 `run --hotkeys` 才用 F8 暂停／继续、F9 退出。
- **限制**：浮窗默认不限制运行时长和收杆次数；`fish --max-reels N` 按每轮完成的收杆动作数停止。`run` 默认模拟动作，不能用模拟收杆作为真实发键证据。

## 6. 请用户验证并反馈

先告诉用户每步验证什么、需要反馈什么。由用户亲自完成以下操作，未实测的项目标为「待确认」：

1. **录入与启停**：依次录入两个不同的键，确认录完仍是红灯。切回原游戏按快捷键开始，再按一次停止。切到其他应用，确认快捷键不会启停，左键点击浮窗仍有效。若快捷键无效，记录平台、所选键和终端提示。
2. **复用音频**：同一浮窗内停止再开始，确认正常情况下红灯直接变绿，游戏实际抛竿。首次授权、等待有效音频或重新连接时可能需要等待。Windows 要让目标保持前台，鼠标钓鱼键还需把指针移回游戏画面。
3. **收杆和重抛**：观察一次完整的抛竿、咬钩、收杆和自动重抛。若遇到咬钩超时，另记是否直接重抛。分别说明使用的平台、本机或远程、前台或后台。指示灯和日志只能说明工具状态，游戏是否响应以用户观察为准。

分别报告环境与启动、模板加载、实机识别、启停控制和完整钓鱼流程的结果。不要提交音效、录音、日志、本机配置或凭据。
