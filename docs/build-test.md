# CDE2 构建与测试合同

本文定义 `build`、`test`、产物安装和 manifest 的严格合同。机器依赖安装见
[windows-wsl-install.md](windows-wsl-install.md)，日常使用见
[QUICKSTART_zh-CN.md](../QUICKSTART_zh-CN.md)，源码发布见
[source-release.md](source-release.md)。

## 公共入口

在 Windows checkout 根目录执行：

```powershell
.\cde2.ps1 doctor
.\cde2.ps1 build
.\cde2.ps1 test
```

默认配置是 `Release`。可选配置为 `Debug`、`Release` 和 `Distribution`：

```powershell
.\cde2.ps1 build -Config Release
.\cde2.ps1 test -Config Release
```

`cde2.ps1` 是协作者唯一公共入口。`tools/build/dev.py` 和
`tools/wsl/run.ps1` 是安装、诊断和维护所需的内部执行层，不应包装成另一套
公共流程。

## Build 合同

一次 `build` 只进行一次 source identity 读取和一次 Windows source → WSL
native shadow 同步；随后在同一个已准备的 shadow 中完成：

1. 编译检查 `src/cde2/` 以及 `tools/build`、`tools/runtime`、
   `tools/release` 中的 first-party Python；
2. 在 `src/frontend/` 执行 strict Vue/TypeScript 检查；
3. 构建隔离的 production frontend；
4. 以选定配置构建 `src/native/jolt_consumer/` 与 vendored Jolt，独立配置/构建其
   `flight_core/` C++ 数值库，避免继承 Jolt 的浮点优化选项；
5. 独立使用 CMake/Ninja 编译 `src/native/sim_core/` 共享库与 CTest 可执行文件。对 frontend、Jolt、flight core、sim_core、toolchain 与 runtime inputs 计算 SHA-256；
6. 把 first-party runtime、frontend、Jolt、examples、resources 以及按顺序
   安装的 vendored REBOUND/REBOUNDx 及 flight core 组装为只读 WSL payload；
7. 安装 Windows launcher/selection records，并写 WSL 与 Windows manifests。

组装 Python 层时，两次本地 pip 构建均使用 Linux 锁文件中的 setuptools 和 wheel。
安装器把 sim_core 放在 `python/cde2/sim_core/libcde2_sim_core.so`，从暂存的 payload 加载并验证 C ABI v1。
REBOUNDx 从本次暂存的 REBOUND 读取头文件，两步都可以离线运行。

`build` 不执行测试、不 bootstrap 缺失依赖、不修改 tracked source，也不生成
或读取 tracked `static/`。仓库没有 `build -UpdateStatic`；production frontend
是 immutable runtime 的组成部分。

tracked ephemeris kernel manifest、上游 attribution 和第一方 body metadata
属于 source/runtime provenance；机器本地
`third_party/ephemeris/kernels/` raw 与任何 `temp/ephemeris/` cache 不进入
source sync、runtime digest 或 immutable payload。它们也不会因为一次普通
`build` 被下载、复制或改写。

缺少 Conda、vendored Python package、frontend dependency、Chromium
时，回到 [windows-wsl-install.md](windows-wsl-install.md) 修复安装，而不是在
build 中临时安装替代版本。

## 身份与摘要

CDE2 区分三个摘要：

| 名称 | 用途 |
|---|---|
| source content digest | 完整 source/release provenance；涵盖当前 checkout 的受控 source 内容 |
| runtime input digest | 只涵盖会改变 runnable payload 的源码、配置、vendored runtime 与构建工具 |
| runtime digest | runtime input digest + build configuration + toolchain fingerprint；作为 immutable payload/launcher 的内容地址 |

因此，仅修改不参与运行的说明文档会改变 source provenance，但不应迫使完全
相同的 runtime payload 获得新地址；任何 runtime input、lock、配置、构建工具
或 toolchain 变化都会生成新的 runtime digest。

运行输入身份使用 `cde2.runtime-input-identity.v2`，只记录运行文件内容摘要、
文件数，以及需要时返回的仓库相对文件清单。Git commit、tag、clean/dirty、
完整 source digest 与源码绝对路径保留在 source provenance 中，不参与运行
输入是否过期的判断。因此构建后提交相同内容，仍可直接 `test/start`。

本机 raw kernel 不以绝对路径或 mtime 进入上述摘要。需要消费 kernel 的
ephemeris 动作必须先按 tracked manifest 验证文件，并为派生 cache 记录实际
kernel SHA-256、`body_constants.json` SHA-256、转换参数、tool version 与输出
SHA-256；因此同名但不同内容的 kernel 不能静默复用旧 rail。

摘要算法按 repo-relative POSIX path 的 UTF-8 字节顺序排列文件，并依次输入：

```text
path UTF-8 + NUL + lowercase file SHA-256 ASCII + NUL
```

mtime、clone 盘符和绝对路径不进入内容摘要。Git checkout 由 Windows
`git.exe` 发现受控文件；无 Git 的 source release 由 `CDE2_RELEASE.json`
提供只读 release identity，并额外计算当前内容状态。

## 产物与状态位置

### WSL per-checkout state

默认 state root：

```text
${XDG_STATE_HOME:-$HOME/.local/state}/cde2_web/<source-path-hash>/
  workspace/                         managed ext4 shadow
    temp/artifacts/
      <Config>/<runtime-prefix>/
        frontend/                    isolated production frontend
        jolt/JoltConsumer            verified native executable
        flight/libcde2_flight_core.so verified numerical shared library
        build-manifest.json          WSL artifact manifest
  source-manifest.json               sync identity and file metadata
  sync.lock                          synchronization lock
  playwright/                        Chromium cache
  installed-runtime/
    operator/config-v4.wsl.json      mutable Operator configuration
    runs/ and logs/                  owned runtime state
```

可用 `-StateRoot` 或 `CDE2_WSL_STATE_ROOT` 覆盖，但目标必须是绝对的 WSL
native 路径，并与 Windows source 互不包含。

### WSL immutable installation

默认 payload root：

```text
${XDG_DATA_HOME:-$HOME/.local/share}/cde2/installations/
  <Config>/<runtime-digest>/
    python/                           first-party + vendored Python layer
    frontend/                         production web assets
    bin/JoltConsumer
    examples/
    resources/
    tools/runtime.sh
    runtime-manifest.json
```

`CDE2_WSL_INSTALL_ROOT` 可供隔离验证覆盖此根。已存在的同 digest payload 只会
在完整 manifest/hash 验证后复用，绝不会就地覆盖。

### Windows installation

默认 Windows install root 相对于源码根目录为 `..\cde2_runtime`：

```text
..\cde2_runtime\
  cde2-runtime.ps1
  current.json
  installations\<Config>\<runtime-digest>\<host-binding-digest>\
  temp\ephemeris\
    downloads\ outputs\ rails\ tests\
  data\
    rails\
  packages\
```

可使用 `-InstallRoot`/`CDE2_INSTALL_ROOT`、`-DataRoot`/`CDE2_DATA_ROOT`、
`-TempRoot`/`CDE2_TEMP_ROOT` 与
`-EphemerisRoot`/`CDE2_EPHEMERIS_ROOT` 覆盖。install/data/temp root 与 source
checkout 不得互相包含；ephemeris root 默认是 source 内受控的
`third_party/ephemeris/`，也可选择包含同结构 manifest/kernels 的其他本地
Windows 目录。Windows install record 引用 verified WSL payload，不复制 Linux
native binary 回 source checkout。同一 runtime digest 在不同 distro、用户、
Conda prefix、state root、外部 roots 或 source provenance 下使用独立
host-binding digest，不会静默复用另一套主机绑定。

`data\` 是用户持久数据根；`-DataRoot` 只覆盖这一位置。正式采用的 Rail 使用
逻辑 `data/rails/...`，物理映射到 `<DataRoot>\rails\...`。逻辑
`temp/ephemeris/...` 只保存下载、生成的 JSON/REBOUND、候选 Rail 和测试 cache，
在 installed runtime 中默认映射到
`<InstallRoot>\temp\ephemeris\...`；显式 `TempRoot` 时映射到
`<TempRoot>\ephemeris\...`，始终不随 `DataRoot` 改变。Windows source 维护工具
则把相同逻辑 cache 写到 ignored `<SourceRoot>\temp\ephemeris\...`。

Windows 构建记录位于
`%LOCALAPPDATA%\CDE2\builds\<runtime-digest>\<host-binding-digest>\build-manifest.json`。
主机绑定与安装 manifest 使用 `cde2.windows-host-binding.v2` 和
`cde2.windows-installation.v2`，跨平台构建记录使用
`cde2.orchestrator-build.v3`。旧记录保留，重新 build 产生新的兼容安装。

WSL/Windows manifests 记录 runtime/source identity、配置、工具版本、artifact
路径及 SHA-256、immutable installation 和 Windows launcher manifest。任何缺失、
额外或被修改的 payload 文件都会使验证失败。

WSL build manifest 使用 schemaVersion 3：artifact 路径相对于 shadow 根，
`runtime.installation` 为相对于所选 WSL install root 的 `<Config>/<digest>`，
`runtime.manifest` 为安装内的 `runtime-manifest.json`。校验拒绝绝对 artifact
路径和逃逸安装根的路径。Windows 根入口的相对路径参数统一以源码根解析。
跨 Windows/WSL 进程启动所需的主机记录和日志会显示解析后的绝对位置；这些
位置由参数、环境变量和系统目录发现，不是源码中的固定机器路径。

ephemeris raw/cache 不属于 immutable installation 文件集合。raw kernel 的
校验结果与 cache provenance 属于对应 ephemeris 操作记录，不能伪装成 build
artifact，也不能通过手工编辑 build manifest 绕过。

## Test 合同

### 扩展轨道验证档位

`test -OrbitalValidation Standard|Nightly` 在完整 gate 成功后继续运行版本化
轨道验证，不能和 `-Quick` 合用。`-ValidationBudgetMinutes` 只在指定扩展档位时
有效；默认分别为 30/360 分钟，接受有限正值至 480 分钟。扩展预算不缩减完整
Release gate，也不把完整 gate 放进夜间预算。每个场景有独立进程组、截止时间、
资源上限和持久部分证据；只清理此次创建的进程。

一次公共命令仍只有一次初始源码同步。扩展测试使用已验证 immutable 安装，
记录运行时加载路径、安装身份、profile/测试源码摘要和参考依赖版本；不修改
产品默认或采用任何 Rail。报告目录遵守 `-TempRoot`，输入发现遵守 `-DataRoot`
与 `-EphemerisRoot`。完整定义见[轨道验证程序](orbital-validation.md)。

完整 gate 新增验证程序的短回归；高精度参考依赖按安装文档的
`bootstrap-validation` 精确 wheel lock 安装。小时级测试仅由显式扩展档位启动。
扩展程序内部退出码：0 表示所选完整档位执行完成且无失败/不可信参考，1 表示
检查或执行失败，2 表示不完整。公共 PowerShell 层保证非零失败传播，但不承诺
保留内部数值退出码。完成执行不等于全部场景取得精度认证，更不等于性能采用。

### 完整 gate

```powershell
.\cde2.ps1 test -Config Release
```

`test` 不隐式重建。它先计算当前 runtime inputs，检查 `current.json`、Windows
orchestrator manifest、WSL build manifest、immutable installation、Windows launcher 和各 artifact hash。stale、mixed、不同配置或被篡改的产物都会失败，
统一修复命令是：

```powershell
.\cde2.ps1 build -Config Release
```

完整 gate 包括：

- Python unit/integration/contract/protocol tests；
- Vue/TypeScript strict check；
- Playwright Operator/Dashboard tests；
- 与当前构建版本匹配的 sim_core CTest、Python ABI、慢读/重连/并发控制，以及生产 Dashboard 的 10,000 航天器、512 行 Chromium 实时渲染验收；
- 真实 Release `JoltConsumer` TCP e2e；
- 原生机动 REBOUND/Rail 真实 TCP 预览、确认、执行和运行中修改；
- 地球轨道一小时预览/执行误差 < 0.1 m、< 1e-4 m/s，解析燃料核算；
- 预览进程崩溃隔离、过期确认拒绝、100 次重复预览/提交/执行；
- Operator 完整 demo、stop 与 partial-failure rollback 行为。

Jolt executable 缺失、native e2e 或机动验收被 skip、runtime identity
不匹配或 Playwright 缺失均是 gate 失败。

### Quick edit-loop check

```powershell
.\cde2.ps1 test -Quick
```

Quick 仍要求当前 matching build，但只执行 Python compile、协议、选定的
portable tests 和 frontend typecheck。它不替代
Jolt TCP e2e、完整 Playwright 或 release gate。

### Godot 客户端性能回放

从 Windows 源根运行受管诊断。默认在 WSLg 的 OpenGL Compatibility 窗口中分别回放 10 艘船和 1,024 艘船，后一组包含 64 艘近距船。每组依次测近距飞行、月球舰队图、暂停近距画面。

```powershell
$benchArgs = @('exec', '--', 'env', 'PYTHONPATH=src', 'python', 'tools/benchmarks/godot_client.py')
.\tools\wsl\run.ps1 -DevArguments $benchArgs
```

默认测同步后的客户端。比较两次 Release 时，在参数数组末尾追加 `--project` 和对应安装的 WSL 原生 `godot/` 路径。回放在临时副本中运行，使用本机 TCP。默认先发目录，运动期间每次发送一份 G3P1 二进制位姿和一行 HUD 状态，暂停后测静默连接。回放旧客户端可显式传 `--wire legacy-json`。预热 8 帧后采样 48 帧，输出接收和应用状态的 CPU 耗时、包含渲染的帧间隔、绘制调用和近距场景节点数。`--headless` 仅用于 CPU 诊断。实际轨道推进、Jolt 接触与点火由集成测试覆盖。

比较结果时核对两边的 `adapter` 和 `display`。同一台 WSLg 主机可能使用 `llvmpipe` 软件渲染或 D3D12 硬件渲染。回放与试玩均可使用相同的 [PowerShell 选卡设置](../QUICKSTART_zh-CN.md#试玩-godot-地月交会)。

近距视图在模型首次进入显示范围时创建 `MultiMesh` 批次，相同资源路径共用该批次。基准回放通过每局第一个快照提供船型绑定，与安装版的交会连接一致。[船型与资源配置](../QUICKSTART_zh-CN.md#配置船型模型和动力)

## Build manifest freshness

`test` 与 `start` 通过 Windows `current.json` 选择当前配置/runtime digest，
然后验证：

- runtime input digest 与当前 checkout 一致；
- configuration 与命令一致；
- Windows dispatcher、installation `SHA256SUMS`、record 和 worker manifest 未变化；
- WSL artifact/payload manifest 文件清单与哈希完全一致；
- active toolchain fingerprint 与 build 时一致。

`start` 在一次 WSL 验证中取得当前源码的 runtime input digest 和经过校验的
runtime digest，两者都必须与 Windows 选中的安装一致。源码快照并发读取并计算
每个文件的 SHA-256，按原有路径顺序生成摘要。同步会校验 shadow 内容，并在写入
清单前再次核对源码文件的类型、大小、修改时间和路径集合。

不要手工编辑 `current.json`、manifest、shadow 或 installation。不要从另一
clone 复制 artifact。源码或环境发生有效变化后重新 build 即可，新版本会以
新 digest 并存安装，旧版本保留供诊断/回滚。

## Runner、同步与并发安全

`tools/wsl/run.ps1` 负责选择发行版/用户、用该发行版自己的 `wslpath` 转换
任意 Windows source path、Base64 无损传参，以及启动统一 Bash 环境。
`tools/wsl/dev.sh` 负责 Conda 激活、PATH guard、proxy bypass、temp、pycache、
Playwright 和 Git guard。`tools/build/dev.py` 才负责 source identity、同步与
构建动作。

同步保留以下 fail-closed 保护：

- per-checkout lock；
- source revision/content digest 前后检查；
- 逐文件 source manifest；
- 临时文件 + atomic replacement；
- symlink parent/leaf 防护；
- shadow tamper detection；
- Operator v4 用户配置的独立持久状态；
- Windows source、WSL shadow/state 互不包含检查。

Linux Git 始终被拒绝；runner 只允许 read-only Windows `git.exe` interop。

## 公共覆盖参数

```powershell
.\cde2.ps1 build -Distro Debian -WslUser alice `
  -StateRoot /home/alice/.local/state/cde2-lab `
  -InstallRoot "..\CDE2 Runtime" `
  -DataRoot "D:\CDE2 Data" `
  -Config Release
```

命令行参数高于对应环境变量；未提供时自动发现。常用变量为：

```text
CDE2_WSL_DISTRO
CDE2_WSL_USER
CDE2_WSL_CONDA_BASE
CDE2_WSL_CONDA_PREFIX
CDE2_WSL_STATE_ROOT
CDE2_INSTALL_ROOT
CDE2_DATA_ROOT
CDE2_TEMP_ROOT
CDE2_EPHEMERIS_ROOT
CDE2_BUILD_CONFIG
```

## 故障定位

### `doctor` 报 Conda 环境不存在

按 [windows-wsl-install.md](windows-wsl-install.md) 从 exact linux lock 创建
环境。不要创建仓库内 `.conda`，也不要让 runner 回退到 Windows Python、
Node 或 CMake。

### `import rebound` / `import reboundx` 失败

重新执行安装文档中的 `bootstrap-python`。确认日志显示 REBOUND 与 REBOUNDx
是两个顺序步骤；不要用 PyPI package 替代。

### Shadow/manifest tamper 或 source race

停止本次运行并重新 build。同步器会从 Windows authority 原子恢复 managed
文件。不要手工修补 manifest，也不要删除宽泛的 `$HOME`/WSL 根目录。

### Native e2e 失败

确认 manifest 中的 Linux `JoltConsumer` 存在且 hash 匹配，检查
`127.0.0.1:7780` 是否被未知进程占用，并查看 per-checkout runtime logs。
不能用 Dashboard 距离推断替代 Jolt test。

### Frontend 缺失或旧页面

重新 build，确认 runtime digest 更新并由 `current.json` 选中。不要寻找或
创建 root `static/`，也不要从 shadow 手工复制 frontend files。
