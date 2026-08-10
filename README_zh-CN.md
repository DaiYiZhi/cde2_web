# CDE2 Web Runtime

CDE2 由浏览器 Dashboard、本地轨道/星历运行时、任务分析与碰撞运行时组成。
当前唯一支持的部署边界是：

- WSL2 是源码、日常开发、构建、测试和主运行环境，负责 Vue/Vite、
  Operator、Dashboard、streamer、REBOUND/REBOUNDx、SPICE、rails 和 Linux
  版 `JoltConsumer`。
- Windows 只承载浏览器与独立 NASA GMAT worker。WSL 通过
  `127.0.0.1:8791` 上经过 token 认证的 HTTP/JSON API 调用它。
- Windows 与 WSL 使用两个完整而独立的 Git checkout；源码只通过
  commit/push/fetch 同步，绝不共享 native dependency 或构建缓存。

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

## 目录与环境

WSL checkout 必须位于 Linux 文件系统，例如：

```text
/home/<user>/projects/CDE2/cde2_web
```

Windows worker 必须位于当前用户目录下，不能放在 `C:\` 根目录，也不能放在
OneDrive 中，例如：

```text
%USERPROFILE%\Projects\CDE2\cde2_web-gmat-worker
%USERPROFILE%\Projects\CDE2\runtime-config
```

禁止在两个 checkout 之间复制或共享 `.git`、`node_modules`、Conda 环境、
CMake build tree 或 native binary；也禁止从 `/mnt/c` 执行 Linux build。

## WSL 快速开始

在 WSL 用户目录安装官方 Anaconda Distribution，然后创建仓库声明的 named
environment。Anaconda base 不是项目解释器；`environment-wsl.yml` 会把项目
Python 固定为 3.11：

```bash
source "$HOME/.local/share/anaconda3/etc/profile.d/conda.sh"
conda env create --file environment-wsl.yml
conda activate cde2-wsl
python scripts/dev.py bootstrap-python
npm ci
npx playwright install chromium
python scripts/dev.py doctor --profile wsl
```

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

`check` 的隔离构建写入 `temp/test-output/`；只有 `build-frontend` 会刷新
tracked `static/`。Linux Jolt 标准产物是：

```text
temp/bin/linux/Release/JoltConsumer
```

启动 Web Operator：

```bash
conda activate cde2-wsl
python launcher.py
```

打开 `http://127.0.0.1:8787`。配置权威文件是
`temp/operator/config-v2.wsl.json`；浏览器 localStorage 只保存 UI 偏好。
关闭浏览器不会结束子进程，必须使用显式 shutdown 或启动终端中的 Ctrl+C。

## Windows GMAT worker

Windows worker checkout 内必须有复制或重新下载的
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
能力；确有需要时只能在 Windows worker checkout 手工执行。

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

## Git 与回滚

WSL checkout 是常规源码写入权威。Windows worker 固定在明确的 commit/tag，
并用 `/version.source_commit` 与 WSL commit 对比。禁止 rsync worktree、OneDrive
双向同步或跨系统 Git worktree。

迁移前的 Windows/OneDrive checkout 是回滚环境，不是活动源码镜像。观察期内
不得 pull、clean、reset、移动或删除。回滚时先停止 WSL 全部进程与 Windows
worker，确认共享端口释放，再直接启动未修改的旧 Operator。删除旧 checkout
必须再次取得明确批准。

更多信息见 [`docs/wsl_development.md`](docs/wsl_development.md)、
[`BUILD_GUIDE.md`](BUILD_GUIDE.md) 与
[`docs/current_progress.md`](docs/current_progress.md)。
