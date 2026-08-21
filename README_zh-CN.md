# CDE2 Web Runtime

CDE2 由浏览器 Dashboard、本地轨道/星历运行时、任务分析与碰撞运行时组成。
当前唯一支持的是以下 Windows/WSL 混合边界：

- Windows Codex 在 `D:\Code\cde2_web` 打开并编辑唯一可写源码/Git 根；所有
  Git 操作都在 Windows 中从该目录执行。
- Debian WSL 通过 `/mnt/d/Code/cde2_web` 读取同一份源码，并且只由 WSL 执行
  Linux 构建、测试、包管理、Shell 脚本、Vue/Vite、Operator、Dashboard、
  streamer、REBOUND/REBOUNDx、SPICE、rails 与 Linux `JoltConsumer`。
- `scripts/dev.py` 把 Linux 工作同步到
  `$CDE2_WSL_STATE_ROOT/workspace` 的 ext4 shadow；该变量默认是
  `/home/codexdev/.local/state/cde2_web`。Linux 的 `node_modules`、Conda 状态、
  build tree、cache、log 与 native binary 绝不能和 Windows 版本混用。
- Windows 还承载浏览器与独立 NASA GMAT worker。WSL 通过
  `127.0.0.1:8791` 上经过 token 认证的 HTTP/JSON API 调用它。

本文档覆盖迁移前的旧说明。凡是要求使用仓库内 Windows `.conda`、
`temp/operator/config-v1.json`、Windows `JoltConsumer.exe` 或活动 OneDrive
checkout 的内容，都只能视为 legacy 回滚/历史记录，不能作为当前安装步骤。

```mermaid
flowchart LR
    Browser["Windows 浏览器"] -->|"HTTP / WebSocket"| Operator["WSL Operator :8787"]
    Operator --> Dashboard["WSL Dashboard :8788"]
    Operator --> Runtime["WSL REBOUND / SPICE / rails"]
    Runtime -->|"二进制 TCP"| Jolt["Linux JoltConsumer"]
    Runtime -->|"认证 HTTP/JSON"| GMAT["Windows GMAT worker :8791"]
```

所有服务都必须保持 loopback-only。不要为了绕过 WSL 网络问题把地址改成
`0.0.0.0`；应修复 WSL mirrored networking。

## 当前 Codex 项目

混合源码/运行路由已于 2026-08-14 完成实现和测试。请先在 Codex Desktop
选择新工作区；之后 Windows 项目与唯一可写 Git checkout 都必须指向：

```text
D:\Code\cde2_web
```

新任务应在 Windows PowerShell 中确认当前目录和
`git rev-parse --show-toplevel` 都解析到上述路径。Debian WSL 只能把以下映射
作为 Linux 命令的启动点：

```text
/mnt/d/Code/cde2_web
```

Linux executor 会把源码复制到
`/home/codexdev/.local/state/cde2_web/workspace` 的 ext4 shadow；shadow 是生成
状态，不是可编辑 checkout 或 Git 根。`cde2_wsl` 只是这套混合工作流的 Codex
项目别名，不是仓库名；不要创建 `D:\Code\cde2_wsl`。

运行时继承此前 WSL 验收的三次冷启动、完整 Windows Restart 与显式
`wsl --shutdown` 恢复证据；2026-08-14 的混合路由另行通过 WSL doctor、
`check`、完整测试流、浏览器 smoke 与原生 Jolt 验证。
旧 `/home/codexdev/projects/CDE2/cde2_web` 与 OneDrive checkout 在
[`docs/current_progress.md`](docs/current_progress.md) 记录的观察期内只作为冻结
回滚环境；之后若要删除或移动，仍须另行明确批准。它们都不是第二个开发目录。

## 目录与环境

只保留一个可写源码 checkout：

```text
Windows 源码与 Git： D:\Code\cde2_web
同一源码的 WSL 映射：/mnt/d/Code/cde2_web
Linux 原生状态根：   /home/codexdev/.local/state/cde2_web
Linux shadow executor：/home/codexdev/.local/state/cde2_web/workspace
```

固定的 Windows worker runtime mirror 必须位于当前用户目录下，不能放在
`C:\` 根目录，也不能放在 OneDrive 中，例如：

```text
%USERPROFILE%\Projects\CDE2\cde2_web-gmat-worker
%USERPROFILE%\Projects\CDE2\runtime-config
```

禁止用 Linux `git` 操作 Windows 源码映射，也不要在 WSL 中手工执行 Git 命令或
编辑 shadow workspace。driver 可以通过 WSL interop 调用 Windows `git.exe`，
但仅用于只读的根目录、revision 与 status 校验；用户发起的 Git 操作仍只在
Windows PowerShell 中执行。Linux `node_modules`、Conda 环境、CMake build
tree、测试输出与 native binary 不得进入 Windows 源码树，更不能复用 Windows
原生依赖；到 ext4 shadow 的源码同步由 driver 管理。

## WSL 快速开始

从 Windows PowerShell 日常操作时，使用受支持的 WSL 调度器：

```powershell
Set-Location D:\Code\cde2_web
.\tools\wsl-run.ps1 -DevArguments @("doctor", "--profile", "wsl")
.\tools\wsl-run.ps1 -DevArguments @("check", "--config", "Release")
.\tools\wsl-run.ps1 -DevArguments @("build-jolt", "--config", "Release")
.\tools\wsl-run.ps1 -DevArguments @("test", "--config", "Release", "--full")
.\tools\wsl-run.ps1 -DevArguments @("exec", "--", "python", "launcher.py")
```

调度器会固定 Debian/codexdev、激活 Linux Conda，并统一临时目录、缓存、代理
与参数传递。以下 Bash 形式用于已经进入配置好的 Debian 终端时。

在 WSL 用户目录安装官方 Anaconda Distribution，然后创建仓库声明的 named
environment。Anaconda base 不是项目解释器；`environment-wsl.yml` 会把项目
Python 固定为 3.11：

```bash
cd /mnt/d/Code/cde2_web
export CDE2_WSL_STATE_ROOT="${CDE2_WSL_STATE_ROOT:-/home/codexdev/.local/state/cde2_web}"
source "$HOME/.local/share/anaconda3/etc/profile.d/conda.sh"
conda env create --file environment-wsl.yml
conda activate cde2-wsl
python scripts/dev.py bootstrap-python
python scripts/dev.py bootstrap-frontend
python scripts/dev.py doctor --profile wsl
```

`bootstrap-frontend` 会把 Linux `node_modules` 安装到 workspace shadow，
并把 Playwright Chromium 安装到 native state root 下的
`$CDE2_WSL_STATE_ROOT/playwright`。

如果某个官方 Conda 版本在处理 YAML 的 `nodefaults` 前仍要求接受 defaults
channel 条款，不要替用户静默接受。只使用 conda-forge 的显式 fallback 命令
记录在 [`docs/wsl_development.md`](docs/wsl_development.md)。

统一构建/测试入口：

```bash
python scripts/dev.py check --config Release
python scripts/dev.py build-jolt --config Release
python scripts/dev.py test --config Release --full
python scripts/dev.py build-frontend
```

`check` 的隔离构建写入 shadow 的 `temp/test-output/`。`build-frontend` 是
Windows 文件编辑边界的唯一例外：它在 Linux 中构建，再把生成的 tracked
`static/` 受控回写到 Windows 源码树；其他源码文件仍只由 Windows 编辑。
Linux Jolt 标准产物是：

```text
temp/bin/linux/Release/JoltConsumer
```

启动 Web Operator：

```bash
conda activate cde2-wsl
python scripts/dev.py exec -- python launcher.py
```

打开 `http://127.0.0.1:8787`。配置权威文件是 Linux shadow 内的
`temp/operator/config-v2.wsl.json`；浏览器 localStorage 只保存 UI 偏好。
关闭浏览器不会结束子进程，必须使用显式 shutdown 或启动终端中的 Ctrl+C。

## Windows GMAT worker

固定且不具源码权威性的 Windows worker runtime mirror 内必须有复制或重新下载的
`third_party\gmat\R2026a`。从零创建最小 Python 3.11 Conda 环境，禁止复用旧
工程的 `.conda`：

```powershell
.\scripts\setup_gmat_worker.ps1
.\scripts\start_gmat_bridge.ps1
```

worker 会校验 `GMAT.exe`、`GmatConsole.exe`、Python 3.11 `gmatpy` binding
与核心 DLL，并根据新目录重新生成包含绝对路径的
`api_startup_file.txt`。Windows worker 不安装前端依赖、不构建 Jolt、也不刷新
`static/`。

Bridge v1 只暴露四个 API：

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/api/gmat/v1/health` | supervisor/engine readiness |
| `GET` | `/api/gmat/v1/version` | 协议、GMAT release 与 source commit |
| `POST` | `/api/gmat/v1/future-prediction` | future trajectory 纯计算 |
| `POST` | `/api/gmat/v1/finite-burn` | finite burn 纯计算 |

所有 endpoint 都必须提供 `X-CDE2-GMAT-Token`。Windows token 放在用户目录的
`runtime-config` 并限制为当前用户 ACL；WSL 副本放在
`~/.config/cde2/gmat-bridge.token`，权限必须是 `0600`。token 不进入浏览器、
命令行或日志。

GMAT GUI、任意 Console script、batch、download 和任意文件路径都不是 bridge
能力；确有需要时只能在 Windows worker runtime mirror 手工执行。

## 运行时职责

- REBOUND 负责动态轨道积分，也是 future prediction 的 native fallback。
- SPICE 与 `CDE2TRK1` rails 负责大型 kinematic ephemeris body。
- GMAT 只返回 future/finite-burn 计算结果，不持有、更不提交 WSL runtime state。
- Jolt 是 contact/collision event 的唯一权威；Dashboard 不得用距离阈值伪造生产
  collision。
- finite-burn 响应只有在 WSL 生成的 opaque state token 仍有效时才能提交；
  bridge 错误或 stale result 必须保证位置、速度、质量、燃料和 generation 不变。

绝对时间只作为低频 `time_basis` 元数据，并使用 GMAT `UTCGregorian`；高频
trajectory、rails、Jolt 和前端插值继续使用相对秒。

## 关键目录

| 路径 | 用途 |
|---|---|
| `launcher.py`、`cde2_operator/` | loopback Web Operator 与进程监管 |
| `dashboard.py`、`server.py`、`data_feed.py` | Dashboard HTTP/WebSocket 与 stream adapter |
| `rebound_to_jolt.py`、`rails_to_jolt.py` | WSL trajectory runtime |
| `cde2_gmat_bridge/` | bridge 协议、client、server 与 crash-isolated supervisor |
| `gmat_future.py`、`gmat_maneuver.py` | 只在 Windows engine child 中运行的 direct GMAT 逻辑 |
| `frontend/`、`static/` | typed Vue 源码与 tracked production asset |
| `JoltPhysics-master/JoltConsumer/` | Jolt 权威碰撞运行时 |
| `environment-wsl.yml` | WSL named Conda 环境 |
| `environment-gmat-worker.yml` | Windows worker 最小 Conda 环境 |
| `temp/inputs/` | tracked reusable input |
| `data/ephemeris/`、`temp/rails/` | 本地 SPICE kernel 与 rail cache |
| `$CDE2_WSL_STATE_ROOT/workspace` | Linux 命令使用的生成式 ext4 shadow |

## Git 与回滚

`D:\Code\cde2_web` 是唯一源码写入与 Git 权威。编辑与用户发起的 Git 命令只在
Windows 执行；Linux 命令从 `/mnt/d/Code/cde2_web` 通过 `scripts/dev.py`
启动，不得用 Linux `git` 操作该映射或 ext4 shadow。driver 可以经 WSL
interop 调 Windows `git.exe`，但只用于只读 root/revision/status 校验。Windows
worker runtime mirror 固定在明确的 commit/tag，并用
`/version.source_commit` 与 Windows 源码 commit 对比。禁止 rsync worktree、
OneDrive 双向同步或跨系统 Git worktree。

旧 `/home` checkout 与迁移前的 OneDrive checkout 都是回滚环境，不是活动源码
镜像。观察期内不得 pull、clean、reset、移动或删除。回滚时先停止 WSL 全部
进程与 Windows worker，确认共享端口释放，再启动经批准的未修改旧环境。删除
任一旧 checkout 必须再次取得明确批准。

WSL 安装与恢复见 [`docs/wsl_development.md`](docs/wsl_development.md)，构建、
测试与运行时验收见 [`BUILD_GUIDE.md`](BUILD_GUIDE.md)，Dashboard 使用方法见
[`GUIDE.md`](GUIDE.md)，带日期的验收与实现状态见
[`docs/current_progress.md`](docs/current_progress.md)。
