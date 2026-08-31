# Windows + WSL2 安装指南

本文是 CDE2 协作者安装机器环境与项目依赖的唯一权威说明。完成后，
日常开发只使用仓库根目录的 `cde2.ps1`。项目有意不提供顶层
`setup`/`install` 命令：机器级组件、两个 Conda 环境和第三方运行时必须
按照本页显式安装，便于审计和排错。

参考平台为 Windows x64、WSL2 与 Debian 13。其他带 Bash、coreutils 和
glibc 的 x86_64 WSL 发行版，仅在 `doctor` 全部通过后视为受支持。

## 1. 安装机器级前置条件

在 Windows 上安装并确认以下组件：

- 64 位 Windows 与 64 位 PowerShell；
- Git for Windows，`git.exe` 可由 PowerShell 找到；
- WSL2 和一个 x86_64 glibc 发行版；
- WSL 内的 Miniconda/Anaconda；
- Windows 当前用户可用的 Miniconda/Anaconda，专供 GMAT worker。

检查基础状态：

```powershell
git.exe --version
wsl.exe --status
wsl.exe --list --verbose
conda.exe --version
```

选定发行版必须显示为 WSL 2。发行版不要求名为 `Debian`，用户也不要求
使用固定名称。WSL Conda 必须能被非交互 Bash 发现，或者其 base 路径可
通过 `CDE2_WSL_CONDA_BASE` 明确指定，并且包含
`etc/profile.d/conda.sh`。

不要创建或复用仓库内 `.conda`。Windows 与 WSL 不能共享 Conda 环境、
`node_modules`、CMake tree 或 native executable。

## 2. 取得源码

### Git checkout

使用 Git for Windows 将仓库克隆到任意本地 Windows 磁盘。空格、中文和
其他 Unicode 路径均受支持；UNC/网络路径不受支持。当前工作站示例为：

```powershell
Set-Location D:\Code\cde2_web
git.exe rev-parse --show-toplevel
```

所有编辑与 Git 操作都在 Windows checkout 中完成。不要从 WSL 对
`/mnt/<drive>/...` 执行 Linux Git，也不要编辑后续生成的 WSL shadow。

### 解压的源码 release

也可以把官方生成的 `CDE2-Source-vX.Y.Z.zip` 解压到任意受支持的本地
Windows 路径。确认根目录包含 `CDE2_RELEASE.json`，然后从该目录验证内置
release identity 与当前内容状态：

```powershell
.\cde2.ps1 version
```

不要在解压目录中初始化 Git，也不要修改或替换 `CDE2_RELEASE.json`。无 Git
源码 release 与 checkout 使用相同的 exact-lock 环境安装步骤，并可执行
`doctor/build/test/start/stop/version`；它不能再次执行 `package`。

## 3. 用精确 lock 创建两个 Conda 环境

`config/environments/environment-wsl.yml` 与
`config/environments/environment-gmat-worker.yml` 是可维护的源规格；协作
安装的权威输入是同目录下的平台精确 lock：

```text
config/environments/conda-lock-linux-64.txt
config/environments/conda-lock-win-64.txt
```

不要使用 YAML 直接求解协作环境，也不要把两个平台的环境互相复用。

### WSL 环境

进入选定 WSL 发行版，在 Windows checkout 的 WSL 挂载路径中执行：

```bash
conda create --yes --name cde2-wsl \
  --file config/environments/conda-lock-linux-64.txt
conda run --name cde2-wsl python --version
conda run --name cde2-wsl node --version
conda run --name cde2-wsl cmake --version
```

如果需要显式 prefix 而不是环境名：

```bash
conda create --yes --prefix /absolute/native/wsl/path/cde2-wsl \
  --file config/environments/conda-lock-linux-64.txt
```

随后在 Windows PowerShell 设置
`CDE2_WSL_CONDA_PREFIX=/absolute/native/wsl/path/cde2-wsl`。该 prefix 必须位于
WSL 原生文件系统，不能位于 `/mnt/<drive>`。

### Windows GMAT worker 环境

在仓库根目录的 Windows PowerShell 中执行：

```powershell
$GmatEnv = Join-Path $env:LOCALAPPDATA "CDE2\envs\gmat-worker"
conda.exe create --yes --prefix $GmatEnv `
  --file .\config\environments\conda-lock-win-64.txt
& "$GmatEnv\python.exe" --version
```

此环境固定为 Windows Python 3.11，并只用于 GMAT worker、下载验证和
Windows 侧 GMAT 测试。

## 4. 顺序安装 vendored REBOUND 与 REBOUNDx

两者必须从仓库中的 vendored source 安装，且必须分成两个 pip
transaction：先 REBOUND，再 REBOUNDx。REBOUNDx 构建需要前一步已安装的
REBOUND headers。不得安装 PyPI `rebound`，也不得把两者合并为一个 pip
命令。

从 Windows PowerShell 调用内部安装动作：

```powershell
.\tools\wsl\run.ps1 -WorkspaceRoot $PWD.Path `
  -DevArguments @("bootstrap-python")
```

该动作先把 source 受控同步到 clone 专属的 WSL ext4 shadow，再依次执行
非 editable、`--no-deps` 的 vendored 安装。缺少显式 prefix 时，runner
激活名为 `cde2-wsl` 的环境。

## 5. 安装 frontend 依赖与 Playwright Chromium

Node 依赖和浏览器都安装在 WSL state 中，不写入 Windows checkout：

```powershell
.\tools\wsl\run.ps1 -WorkspaceRoot $PWD.Path `
  -DevArguments @("bootstrap-frontend")
```

该动作在 `src/frontend/` 执行锁定的 `npm ci`，随后用同一
`package-lock.json` 中的 Playwright 版本安装 Chromium。`node_modules` 位于
shadow，浏览器缓存位于 clone 专属的 WSL state root。

## 6. 安装 GMAT R2026a

GMAT R2026a 是完整 `build`、`test` 与 `start` 的必需组件。它不进入 Git、
源码 ZIP 或通用 runtime installation。固定位置为：

```text
%LOCALAPPDATA%\CDE2\downloads
%LOCALAPPDATA%\CDE2\gmat\R2026a
%LOCALAPPDATA%\CDE2\envs\gmat-worker
%LOCALAPPDATA%\CDE2\workers\<runtime-digest>
%LOCALAPPDATA%\CDE2\config\gmat-bridge.token
```

需要区分两个概念：本地官方 ZIP/已解压目录只是可选的 **import source**；
校验和原子导入完成后，`build/test/start` 只使用上述
`%LOCALAPPDATA%\CDE2\gmat\R2026a` **managed runtime**，不会直接执行外部
可变目录，也不要求每次重新传入来源路径。

仓库中的 `third_party/gmat/R2026a.manifest.json` 固定官方 URL、期望字节数、
SHA-256 与必需文件。单用途下载器使用 `.part` 续传、三次有界重试和
fail-closed 校验。网络失败或内容校验失败后不会安装未验证文件。

使用官方远程分发安装：

```powershell
$GmatEnv = Join-Path $env:LOCALAPPDATA "CDE2\envs\gmat-worker"
$Downloads = Join-Path $env:LOCALAPPDATA "CDE2\downloads"
$GmatRuntime = Join-Path $env:LOCALAPPDATA "CDE2\gmat\R2026a"
& "$GmatEnv\python.exe" .\tools\gmat\download_gmat.py `
  --manifest .\third_party\gmat\R2026a.manifest.json `
  --downloads-dir $Downloads `
  --install-dir $GmatRuntime `
  --python "$GmatEnv\python.exe"
```

如果已有与 manifest 完全一致的官方 ZIP，可避免重新下载：

```powershell
& "$GmatEnv\python.exe" .\tools\gmat\download_gmat.py `
  --manifest .\third_party\gmat\R2026a.manifest.json `
  --downloads-dir $Downloads `
  --install-dir $GmatRuntime `
  --python "$GmatEnv\python.exe" `
  --gmat-source "D:\Installers\gmat-win-R2026a.zip"
```

已解压目录使用同一个 `--gmat-source` 参数。ZIP 必须先匹配 manifest 中的
字节数和 SHA-256，并检查路径穿越，再在同卷临时目录中解压；目录来源没有
可比对的 ZIP identity，但仍必须通过关键文件、Python 3.11 binding、核心
DLL 与 startup file 验证。两种来源都在临时目录完成验证后才原子提升。旧
GMAT runtime、worker 和下载缓存不会自动删除。

也可以把同一个本地 ZIP/目录交给第一次 root build；它会复用上述安装器，
随后继续生成 matching worker 和 manifests：

```powershell
.\cde2.ps1 build -GmatSource "D:\Installers\gmat-win-R2026a.zip"
```

若希望首次安装或灾难恢复时自动采用同一来源，可配置 Windows 当前用户环境
变量。它不改变 managed runtime 的最终位置，也不进入 Git、worker manifest
或源码 release：

```powershell
$GmatImport = "D:\Installers\gmat-win-R2026a.zip" # 也可以是已解压目录
[Environment]::SetEnvironmentVariable("CDE2_GMAT_SOURCE", $GmatImport, "User")
$env:CDE2_GMAT_SOURCE = $GmatImport # 让当前 PowerShell 立即生效
.\cde2.ps1 build
```

用户级变量会自动出现在以后新开的 PowerShell 中。CDE2 只在 managed runtime
尚不存在且未显式传入 `-GmatSource` 时读取它；所以完成导入后，即使原 ZIP 被
移动或删除，现有受管安装仍可继续验证和复用。清除偏好时执行：

```powershell
[Environment]::SetEnvironmentVariable("CDE2_GMAT_SOURCE", $null, "User")
Remove-Item Env:CDE2_GMAT_SOURCE -ErrorAction SilentlyContinue
```

版本与分发关系见 [NASA GMAT R2026a release](https://github.com/nasa/GMAT/releases/tag/R2026a)
和 [官方 SourceForge R2026a 目录](https://sourceforge.net/projects/gmat/files/GMAT/GMAT-R2026a/)。

## 7. 可选：准备 SPICE 原始星历内核

普通 `build/test/start` 使用受版本控制的示例输入，不会隐式下载多 GB 的
SPICE 数据。只有需要重新生成太阳系 snapshot、REBOUND 输入或 `CDE2TRK1`
rail 时，才准备相应的原始内核。

星历文件按来源和生命周期严格分开：

| 类别 | 位置 | 规则 |
|---|---|---|
| 上游原始内核 | `third_party/ephemeris/kernels/` | 只保存与 tracked manifest 一致的完整 BSP/TLS；ignored、校验后只读，不进入 Git、build payload 或源码 ZIP |
| CDE2 第一方元数据 | `resources/ephemeris/body_constants.json` | 受版本控制；不要把下载数据或派生轨迹放入此目录 |
| 可重建候选缓存 | `temp/ephemeris/{downloads,outputs,rails,tests}` | `.part`、生成的 JSON snapshot、REBOUND 输出、候选 Rail 和测试 scratch；可删除重建，永不提交 |
| 正式采用的 Rail 本体 | `data/rails/` | streamer/Jolt 长期读取的持久输入；只能由显式采用动作在验证候选后原子提升，或由用户明确导入；不进入 Git、build payload 或源码 ZIP |

`ephemeris.convert` 只负责在 `temp/ephemeris/{outputs,rails}` 生成候选，不会
直接写入或覆盖 `data/rails/`。在 Operator 中显式执行“采用生成 Rail”后，系统
先验证候选，再在 DataRoot 内暂存并原子替换正式 Rail；只有成功后才更新
streamer/Jolt 配置。验证、复制或替换失败时，已有正式 Rail 和配置保持不变。

下载器必须从已创建的 WSL project environment 运行。以下 PowerShell 调用
复用内部 WSL runner，因此即使 checkout 路径包含空格或 Unicode，也不需要
手工拼接 `/mnt/<drive>` 路径：

```powershell
$SpiceTool = @(
  "exec", "--",
  "env", "PYTHONPATH=src",
  "python", "tools/ephemeris/download_spice_kernels.py"
)

# 先查看 manifest 中允许下载的 key、目标文件和固定状态。
.\tools\wsl\run.ps1 -WorkspaceRoot $PWD.Path `
  -DevArguments ($SpiceTool + @("--list"))

# 最小行星星历与 UTC/TDB 时间转换输入。
.\tools\wsl\run.ps1 -WorkspaceRoot $PWD.Path `
  -DevArguments ($SpiceTool + @(
    "--kernel", "de440",
    "--kernel", "naif0012"
  ))
```

需要默认完整太阳系转换集时，显式选择 manifest 中的 recommended 项；该集合
超过 2 GiB，应预留足够磁盘空间和下载时间：

```powershell
.\tools\wsl\run.ps1 -WorkspaceRoot $PWD.Path `
  -DevArguments ($SpiceTool + @(
    "--kernel", "de440",
    "--kernel", "naif0012",
    "--kernel", "mars_moons",
    "--kernel", "jupiter_moons",
    "--kernel", "saturn_moons",
    "--kernel", "pluto_moons",
    "--kernel", "asteroids_300"
  ))
```

该维护动作把断点续传 `.part` 写入 checkout 的 ignored
`temp/ephemeris/downloads/`，完成后校验结构、期望字节数和 SHA-256，再提升到
`third_party/ephemeris/kernels/`。失败或未完成的内容不会成为原始输入。已有
同名文件也必须通过同一命令验证；不要手工改名或用 `legacy/` 中的旧 kernel
替代 recommended 文件。

这里的 `temp/ephemeris/` 是源码维护缓存。installed runtime 使用相同逻辑路径
时，物理位置是 `<InstallRoot>\temp\ephemeris\...`；`DataRoot` 只保存用户明确
要求持久化的数据，其中正式采用的 Rail 位于逻辑 `data/rails/`（默认物理位置
`<InstallRoot>\data\rails\...`）。完整数据合同见
[third_party/ephemeris/README.md](../third_party/ephemeris/README.md)。

## 8. 验收安装

先运行环境诊断。`doctor` 不要求 WSL 项目环境已成功激活；它会继续检查
Windows、Git、WSL、Conda、GMAT、token、端口与当前构建，并给出修复命令：

```powershell
.\cde2.ps1 doctor
```

首次安装、尚未 build 时，当前 runtime/worker manifest 缺失属于待完成项。
完成第一轮构建和完整测试后再次诊断：

```powershell
.\cde2.ps1 build
.\cde2.ps1 test
.\cde2.ps1 doctor
```

`build` 会从当前 runtime digest 创建只读 GMAT worker、生成 Windows token，
并通过 stdin 将 token 同步到选定 WSL 用户的
`~/.config/cde2/gmat-bridge.token`，权限固定为 `0600`。Windows token ACL
只允许当前用户。token 不得出现在命令行、URL、日志、manifest 或 package
中。

## 可选覆盖与发现顺序

公共命令参数优先于环境变量，环境变量优先于自动发现：

```text
-Distro       > CDE2_WSL_DISTRO       > WSL 默认发行版
-WslUser      > CDE2_WSL_USER         > 发行版默认用户
-StateRoot    > CDE2_WSL_STATE_ROOT   > XDG per-checkout state
-InstallRoot  > CDE2_INSTALL_ROOT     > Windows clone 的 sibling cde2_runtime
-DataRoot     > CDE2_DATA_ROOT        > <InstallRoot>\data
-TempRoot     > CDE2_TEMP_ROOT        > <InstallRoot>\temp
-EphemerisRoot > CDE2_EPHEMERIS_ROOT  > <SourceRoot>\third_party\ephemeris
-GmatSource    > CDE2_GMAT_SOURCE     > manifest 校验下载（仅 managed runtime 缺失时）
                CDE2_WSL_CONDA_BASE   > 非交互 Conda 自动发现
                CDE2_WSL_CONDA_PREFIX > cde2-wsl named environment
```

示例：

```powershell
.\cde2.ps1 doctor -Distro Debian -WslUser alice `
  -StateRoot /home/alice/.local/state/cde2-lab `
  -InstallRoot "D:\Code\CDE2 Runtime" `
  -TempRoot "E:\CDE2 Cache"
```

`StateRoot` 与自定义 WSL Conda prefix 必须是绝对 native WSL 路径。
`InstallRoot`、`DataRoot` 与 `TempRoot` 必须位于 source checkout 外部；
`EphemerisRoot` 必须是包含 `kernels.manifest.json` 和 `kernels/` 的本地 Windows
目录，默认使用 checkout 内受控的 `third_party/ephemeris/`。自定义这些路径后，
同一套 `build/test/start/stop/version` 必须继续使用相同值。

## 安全边界

- Windows checkout 是唯一可编辑 source/Git authority；WSL shadow 只由 runner 管理。
- Operator、Dashboard、streamers、Jolt 与 GMAT 只绑定 `127.0.0.1`。
- Jolt 是 physical contact/collision event authority；当前事件只写入 Jolt/Operator 日志，尚未回流 Dashboard。
- GMAT 只在 Windows worker 中加载；WSL 通过 authenticated loopback bridge 调用它。
- Unreal 代码、插件与 bridge 始终属于 `cde2_unreal`。

日常操作见 [QUICKSTART_zh-CN.md](../QUICKSTART_zh-CN.md)，构建测试合同见
[build-test.md](build-test.md)。
