# CDE2 Windows + Debian WSL 快速上手

> 这是一份面向 CDE2 使用者和贡献者的本地运行手册，主要回答：
> **怎样启动、验证、停止和排查当前的 Windows + Debian WSL 版本？**
>
> 本文不要求使用特定编辑器。Codex、VS Code 或普通 Windows PowerShell 都可以；
> 但源码与 Git 必须在 Windows，Linux 命令必须由 Debian WSL 执行。

## 使用前先看：当前受支持配置

当前 runner 和环境检查会验证下面这套配置。它们是项目的受支持运行约定，
不是某位用户的私有目录：

| 项目 | 受支持配置 |
|---|---|
| Windows 源码与 Git 根目录 | `D:\Code\cde2_web` |
| WSL 发行版 | `Debian` |
| WSL 用户 | `codexdev` |
| WSL 中的源码映射 | `/mnt/d/Code/cde2_web` |
| Conda 环境 | `cde2-wsl` |
| Anaconda 安装位置 | `/home/codexdev/.local/share/anaconda3` |
| Linux 原生状态目录 | `/home/codexdev/.local/state/cde2_web` |

主机还需要启用 WSL2，并把 Git for Windows 安装在默认位置
`C:\Program Files\Git\cmd\git.exe`。Windows/WSL interop 必须可用，Windows 浏览器
需要能够访问 WSL 的 loopback 服务。不要混用 Windows 与 Linux 的 Python 环境、
`node_modules`、CMake build tree 或原生二进制。

可以先在 Windows PowerShell 检查 WSL 配置：

```powershell
wsl.exe --list --verbose
wsl.exe -d Debian -u codexdev -- id -un
```

第二条应输出 `codexdev`。当前包装器尚未参数化发行版名和 WSL 用户。

如果你的机器使用不同盘符、发行版、WSL 用户或 Conda 位置，当前脚本不会自动适配。
不要只在命令中替换一个路径后继续运行；先按
[`docs/wsl_development.md`](docs/wsl_development.md) 完成环境迁移，或让维护者一起修改并
验证 runner、doctor 和相关测试。

如果尚未克隆仓库，请在 Windows PowerShell 中执行：

```powershell
$RepoRoot = "D:\Code\cde2_web"
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $RepoRoot) | Out-Null
git clone https://github.com/DaiYiZhi/cde2_web.git $RepoRoot
Set-Location -LiteralPath $RepoRoot
```

已经有仓库时不要再次克隆，直接从下面的日常启动步骤开始。

## 最短版本：现在就启动

### 1. 打开正确的项目目录

在你使用的 Windows 编辑器中打开：

```text
D:\Code\cde2_web
```

不要从 UNC 路径、WSL 原生副本、OneDrive 或其他云同步目录启动。

### 2. 在 Windows PowerShell 中运行

先检查环境：

```powershell
$RepoRoot = "D:\Code\cde2_web"
Set-Location -LiteralPath $RepoRoot
.\tools\wsl-run.ps1 -DevArguments @("doctor", "--profile", "wsl")
```

只要最后显示 `0 failures`，就可以启动 Operator：

```powershell
.\tools\wsl-run.ps1 -DevArguments @("exec", "--", "python", "launcher.py")
```

这条命令会一直占用当前终端。终端保持运行是正常的，不要关闭它。

### 3. 打开网页

在 Windows 浏览器打开：

```text
http://127.0.0.1:8787
```

WSL 默认不会替你自动打开 Windows 浏览器，所以手工打开网址即可。

### 4. 在 Operator 页面里这样点

第一次体验可以保持默认配置：

1. 进入左侧的“运行”页。
2. 保持默认的 `REBOUND 动态积分`。
3. 保持默认输入 `temp/inputs/many_body_100.bin`。
4. 点击“启动实时可视化”。
5. 等顶部的 `DB` 和 `STREAM` 显示“就绪”或“运行”。
6. 点击“打开 Dashboard”。

Dashboard 通常会打开在：

```text
http://127.0.0.1:8788
```

只看基础轨道可视化时，不需要启动 Jolt，也不需要启动 GMAT。

## 怎样正确停止

不要只关浏览器标签。关闭标签不会停止后台进程。

- 只停止 Dashboard、Streamer、Jolt 等受管进程：点击 Operator 顶部的“停止全部”。
- 停止所有受管进程并关闭 Operator：点击顶部的“关闭”。
- 如果页面无法操作：回到启动 Operator 的 PowerShell 终端，按 `Ctrl+C`。
- 如果单独启动过 Windows GMAT worker：还要在 GMAT worker 自己的 PowerShell
  窗口按 `Ctrl+C`；Operator 不负责关闭这个独立 Windows 进程。

## 平时到底在哪个终端做什么

| 事情 | 在哪里做 |
|---|---|
| 打开项目、编辑文件 | Windows 编辑器，源码根为 `D:\Code\cde2_web` |
| `git status`、提交、拉取、推送 | Windows PowerShell，源码根为 `D:\Code\cde2_web` |
| 启动、检查、构建、测试 | Windows PowerShell 调用 `tools\wsl-run.ps1` |
| Python、npm、CMake、Jolt 实际执行 | Debian WSL，由包装器自动处理 |
| 查看 Operator 和 Dashboard | Windows 浏览器 |
| 高精度 GMAT 功能 | 独立 Windows GMAT worker，可选 |

你不需要每天手工进入 WSL。`tools\wsl-run.ps1` 会按当前受支持配置自动完成：

```text
D:\Code\cde2_web
  -> /mnt/d/Code/cde2_web
  -> Debian WSL 的 ext4 shadow
  -> 在 Linux 环境中运行命令
```

默认 Linux shadow 位于：

```text
/home/codexdev/.local/state/cde2_web/workspace
```

它是自动生成的执行空间，不是第二个源码仓库，不要直接编辑。

## 常用命令

下面的命令都在 Windows PowerShell 中执行，并假定当前目录已经是
`D:\Code\cde2_web`。每次打开新终端时，可以先运行：

```powershell
$RepoRoot = "D:\Code\cde2_web"
Set-Location -LiteralPath $RepoRoot
```

### 环境体检

```powershell
.\tools\wsl-run.ps1 -DevArguments @("doctor", "--profile", "wsl")
```

如果 doctor 有 `FAIL`，先修复环境，不要继续启动。

### 启动 Operator

```powershell
.\tools\wsl-run.ps1 -DevArguments @("exec", "--", "python", "launcher.py")
```

### 检查 Python 和前端源码

```powershell
.\tools\wsl-run.ps1 -DevArguments @("check", "--config", "Release")
```

它会检查 Python、Vue/TypeScript 和构建配置，测试产物只写入 Linux shadow。

### 构建 Linux JoltConsumer

```powershell
.\tools\wsl-run.ps1 -DevArguments @("build-jolt", "--config", "Release")
```

只有要运行碰撞/接触事件，或者要做真正完整测试时才必须构建 Jolt。

### 完整测试

```powershell
.\tools\wsl-run.ps1 -DevArguments @("build-jolt", "--config", "Release")
.\tools\wsl-run.ps1 -DevArguments @("test", "--config", "Release", "--full")
```

顺序很重要。如果没有先构建 Jolt，`test --full` 可能跳过 native Jolt TCP e2e，
但命令本身仍返回成功。验收时应检查输出，确认该 e2e 实际执行而不是 `SKIP`。

### 安装或修复 Python 原生依赖

```powershell
.\tools\wsl-run.ps1 -DevArguments @("bootstrap-python")
```

这会在 Linux shadow 中安装 vendored REBOUND 和 REBOUNDx，不会在 Windows
源码目录中创建 Python 环境。

### 安装或修复前端依赖和测试浏览器

```powershell
.\tools\wsl-run.ps1 -DevArguments @("bootstrap-frontend")
```

这会在 Linux shadow 安装 `node_modules`，并在 Linux state root 下安装
Playwright Chromium。不要在 Windows 中运行 `npm install`。

### 更新正式前端静态文件

只有修改了 `frontend/`，并且确实要更新 Git 跟踪的 `static/` 时才运行：

```powershell
.\tools\wsl-run.ps1 -DevArguments @("build-frontend")
git diff -- static
```

`build-frontend` 是唯一会有意把 Linux 构建结果写回 Windows 源码树的命令。
普通启动、`check` 和 `test` 都不应该修改 `static/`。

## 首次创建或更新项目运行环境

> 本节假定 WSL2、名为 `Debian` 的发行版、`codexdev` 用户和指定位置的 Anaconda
> 已按前文准备完成；这里只创建或更新项目 Conda 环境与依赖。已有通过 doctor
> 检查的环境通常不需要执行这一节。

先确认机器符合前文的受支持配置：Debian 用户必须是 `codexdev`，Anaconda 必须
安装在：

```text
/home/codexdev/.local/share/anaconda3
```

在 Windows PowerShell 中进入 Debian：

```powershell
wsl.exe -d Debian -u codexdev
```

然后在 Debian 中执行：

```bash
cd /mnt/d/Code/cde2_web
export CDE2_WSL_STATE_ROOT="$HOME/.local/state/cde2_web"
source "$HOME/.local/share/anaconda3/etc/profile.d/conda.sh"
conda env create --file environment-wsl.yml
conda activate cde2-wsl
python scripts/dev.py bootstrap-python
python scripts/dev.py bootstrap-frontend
python scripts/dev.py doctor --profile wsl
```

由于包装器当前以 `codexdev` 运行，这里的 `$HOME` 实际是 `/home/codexdev`。

如果 `cde2-wsl` 已经存在，只是 `environment-wsl.yml` 更新了，使用：

```bash
conda env update --name cde2-wsl --file environment-wsl.yml --prune
conda activate cde2-wsl
python scripts/dev.py bootstrap-python
python scripts/dev.py bootstrap-frontend
python scripts/dev.py doctor --profile wsl
```

完成后输入 `exit` 回到 Windows PowerShell。Anaconda 下载、校验和 Conda channel
问题见 [`docs/wsl_development.md`](docs/wsl_development.md)。

## Jolt 是什么时候用的

JoltConsumer 负责碰撞和接触事件。只想看 Dashboard 和 REBOUND 轨道时可以不启动。

需要特别注意：在本文对应版本中，默认“运行”页的 REBOUND + Dashboard JSONL
数据链和 Jolt 是两条不同的运行路径。**单独启动 Jolt 不会自动让当前 Dashboard
出现碰撞事件。** 当前集成状态以
[`docs/current_progress.md`](docs/current_progress.md) 为准。

明确要测试 Jolt、rails 或 binary stream 数据链时：

1. 先运行一次 `build-jolt`。
2. 启动 Operator。
3. 打开 Operator 的“Jolt”页。
4. 检查 Jolt 页的模式和输入是否与要测试的数据源匹配；默认 rails 模式引用
   `temp/rails/solar_system_de440.trk`，stream 模式需要配套的 binary streamer。
   `temp/rails/` 是本地生成目录，全新 clone 默认不包含该文件；缺失时应先使用
   Operator 的 Ephemeris 工作流，或按
   [`data/ephemeris/README.md`](data/ephemeris/README.md) 准备 SPICE 数据并生成 rail cache。
5. 点击“启动 JoltConsumer”。
6. 停止时使用 Jolt 页的“停止”，或者顶部“停止全部”。

如果修改了 `JoltPhysics-master/` 或 `JoltConsumer.cpp`，应重新构建。
如果只是想确认 native JoltConsumer 和碰撞监听器是否正常，最简单、可重复的方式是
先 `build-jolt`，再运行前文的 `test --full`。

## GMAT 是什么时候用的

第一次运行 Dashboard 时可以完全跳过本节。

GMAT 只用于高精度 future prediction 和 finite burn。以下功能不依赖 GMAT：

- Operator 基础页面
- Dashboard
- REBOUND 实时轨道
- rails
- Jolt 碰撞

GMAT 使用独立 Windows worker，不在主源码仓库中运行。每个 Windows 用户都使用
自己用户目录下的 worker，推荐位置是：

```text
%USERPROFILE%\Projects\CDE2\cde2_web-gmat-worker
```

启动前先确认 worker 与主仓库使用相同的 Git 提交，而且两个工作树都干净：

```powershell
$RepoRoot = "D:\Code\cde2_web"
$GmatWorkerRoot = Join-Path $env:USERPROFILE "Projects\CDE2\cde2_web-gmat-worker"
if (-not (Test-Path -LiteralPath (Join-Path $GmatWorkerRoot ".git"))) {
    throw "GMAT worker checkout 不存在，请先按维护流程准备独立 worker。"
}
$SourceStatus = @(git -C $RepoRoot status --porcelain)
$WorkerStatus = @(git -C $GmatWorkerRoot status --porcelain)
if ($SourceStatus.Count -or $WorkerStatus.Count) {
    $SourceStatus
    $WorkerStatus
    throw "主源码或 GMAT worker 工作树不干净。"
}
$SourceCommit = (git -C $RepoRoot rev-parse HEAD).Trim()
$WorkerCommit = (git -C $GmatWorkerRoot rev-parse HEAD).Trim()
if ($SourceCommit -ne $WorkerCommit) {
    throw "GMAT worker 与当前源码不是同一个提交。"
}
```

检查没有报错才继续。如果任一工作树不干净，或者两个提交不同，不要用
`reset --hard` 或复制源码强行对齐；按维护流程把 worker 更新到相同提交。

worker 已经配置好时，日常启动：

```powershell
$GmatWorkerRoot = Join-Path $env:USERPROFILE "Projects\CDE2\cde2_web-gmat-worker"
Set-Location -LiteralPath $GmatWorkerRoot
.\scripts\start_gmat_bridge.ps1
```

首次配置或重建 worker 运行环境：

```powershell
$GmatWorkerRoot = Join-Path $env:USERPROFILE "Projects\CDE2\cde2_web-gmat-worker"
Set-Location -LiteralPath $GmatWorkerRoot
.\scripts\setup_gmat_worker.ps1
.\scripts\start_gmat_bridge.ps1
```

`setup_gmat_worker.ps1` 不会替你下载 GMAT；worker 中必须已经存在仓库当前指定的
GMAT release。本文对应版本默认使用 `third_party\gmat\R2026a`，以后应以脚本参数和
专项文档为准。Token 文件和 WSL 权限的详细配置见
[`README_zh-CN.md`](README_zh-CN.md) 与
[`docs/gmat_parallel.md`](docs/gmat_parallel.md)。

本节假定独立 worker checkout 已由维护者准备好；上述脚本不会创建 checkout。

启动后回到 Operator 的“GMAT”页重新检测。GMAT bridge 离线时，基础可视化仍然
可以正常使用。

## 常见问题

| 症状 | 可能原因 | 怎么处理 |
|---|---|---|
| `WorkspaceRoot must be a local Windows drive` | 从 UNC 或 WSL 路径启动 | 关闭当前项目，重新打开受支持的 Windows 源码根 `D:\Code\cde2_web` |
| `Conda activation script does not exist` | WSL Anaconda 没装在约定路径 | 按 `docs/wsl_development.md` 安装或修复 |
| 找不到 `cde2-wsl` 或 Python 版本不对 | Conda 环境不存在或未更新 | 按上面的“第一次安装”创建或更新环境 |
| `import rebound` 失败 | REBOUND/REBOUNDx 尚未安装 | 运行 `bootstrap-python` |
| doctor 提示前端依赖缺失 | Linux `node_modules` 尚未安装 | 运行 `bootstrap-frontend` |
| Playwright 找不到 Chromium | 测试浏览器未安装 | 运行 `bootstrap-frontend` |
| `Git commands are disabled in WSL` | 尝试从 WSL 使用 Git | 回到 Windows PowerShell，在 Windows 源码根运行 Git |
| `8787` 已被占用 | 已有 Operator 正在运行 | 先打开现有 8787；或在旧终端正确停止后再试 |
| Operator 页面打不开 | 启动终端已经退出，或服务仍在启动 | 确认启动终端仍运行，稍等后手工打开 127.0.0.1:8787 |
| Dashboard 显示 disconnected | Dashboard 未就绪 | 回 Operator 查看 `DB` 状态和日志 |
| Dashboard 已连接但没有数据 | Streamer 未运行 | 回 Operator 查看 `STREAM` 状态和日志 |
| GMAT bridge 离线 | 独立 Windows worker 没启动 | 不需要 GMAT时可忽略；需要时启动 worker |
| `test --full` 跳过 native e2e | JoltConsumer 尚未构建 | 先运行 `build-jolt`，再运行完整测试 |

如果 WSL 刚执行过 `wsl --shutdown` 或 Windows 刚重启，Windows 到 WSL 的 loopback
转发可能需要短暂恢复。稍后再重试，不要把监听地址改成 `0.0.0.0`，也不要同时
启动第二套 Operator。

## 默认端口速查

| 端口 | 用途 |
|---:|---|
| `8787` | Operator 网页 |
| `8788` | Operator 默认启动的 Dashboard 网页 |
| `7777` | Dashboard 与 Streamer 的数据连接 |
| `7778` / `7779` | Runtime/Jolt 控制连接 |
| `8791` | 可选的 Windows GMAT bridge |

端口可能被 Operator 配置或命令参数调整；排查时以当前配置和命令预览为准。
所有 listener 都应保持在 `127.0.0.1` loopback，不要公开到局域网或互联网。

## 不要做这些事

- 不要在旧 checkout、同步盘副本、UNC checkout 或生成的 WSL shadow 中开发。
- 不要创建第二个仓库来模拟 Linux 执行空间；shadow 由 runner 自动维护。
- `.codex/` 和 `.vscode/` 是每位开发者自己的本地设置，默认被 Git 忽略；不要用
  `git add -f` 强行提交，也不要假定全新 clone 中已经存在这些目录。
- 不要编辑 `/home/codexdev/.local/state/cde2_web/workspace`。
- 不要在 WSL 中对本项目运行 Linux `git`。
- 不要在 Windows 中直接运行主 runtime 的 Python、npm 或 CMake 命令。
- 不要把 Windows 和 Linux 的 `.conda`、`node_modules`、虚拟环境、CMake
  build tree 或原生二进制互相复制。
- 不要手工编辑 `static/`；改 `frontend/` 后用 `build-frontend` 生成。
- 不要因为关闭了浏览器标签就认为后台进程已经停止。
- 历史 checkout 的保留或删除由该机器的维护者决定；确认数据已备份前不要清理。

## Git 的日常方式

所有 Git 命令都在 Windows PowerShell 的主仓库中执行。下面的 `origin` 和 `main`
是本仓库默认值；如果维护者另有协作约定，以仓库实际配置为准：

```powershell
$RepoRoot = "D:\Code\cde2_web"
Set-Location -LiteralPath $RepoRoot
git status --short
git switch main
git pull --ff-only origin main
$TopicBranch = "feature/my-task"
git switch -c $TopicBranch
```

分支名按团队约定选择；由 Codex 创建的分支使用 `codex/` 前缀，具体 agent 规则见
[`AGENTS.md`](AGENTS.md)。切分支或拉取前，先用 `git status --short` 确认工作树干净。

修改文件后，仍在 Windows 中查看：

```powershell
git status --short
git diff --check
```

不要用文件同步工具在主仓库、其他 checkout 和 WSL shadow 之间做双向源码同步。
GitHub 只负责已提交代码的版本协作；Linux 执行空间由 `wsl-run.ps1` 自动同步。

## 需要深入了解时

- [`README.md`](README.md)：agent 与开发者使用的当前架构说明
- [`README_zh-CN.md`](README_zh-CN.md)：中文技术入口
- [`BUILD_GUIDE.md`](BUILD_GUIDE.md)：构建、测试和发布细节
- [`docs/wsl_development.md`](docs/wsl_development.md)：WSL 安装、修复和恢复
- [`GUIDE.md`](GUIDE.md)：Dashboard 与运行参数说明
- [`docs/gmat_parallel.md`](docs/gmat_parallel.md)：GMAT worker 与并行策略
- [`docs/current_progress.md`](docs/current_progress.md)：当前实现和验收记录
