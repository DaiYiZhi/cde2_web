# CDE2 日常开发与运行指南

本文是 CDE2 协作者进行日常诊断、构建、测试、启动、停止和源码发布的唯一操作入口。所有公共命令都从 Windows 源码根目录执行，并统一通过：

```powershell
.\cde2.ps1 <command>
```

本文假定机器环境已经安装完成。首次配置 Windows、WSL2、WSL Conda 环境和前端依赖 时，只使用 [Windows + WSL2 手工安装](docs/windows-wsl-install.md)；项目不提供顶层 `setup` 或 `install` 命令。

## 1. 先确认执行边界

CDE2 将源码、上游原始数据、可重建缓存、构建状态、可运行安装和用户持久数据分开管理。不要在这些边界之间手工复制文件。

| 类别 | 默认位置 | 规则 |
|---|---|---|
| Windows 源码 | 当前 Git checkout | 唯一可编辑源码和 Git 权威；支持本地盘符、空格和 Unicode 路径 |
| Windows 可运行安装 | 相对源码根目录的 `..\cde2_runtime` | `build` 发布不可变、按摘要寻址的运行版本；可用 `-InstallRoot` 覆盖 |
| 上游星历原始数据 | `<SourceRoot>\third_party\ephemeris\kernels` | 只允许 manifest 校验通过的本机只读 BSP/TLS 等；ignored，不进入 Git、build payload 或源码包；高级场景可用 `-EphemerisRoot` 选择同结构的本地根 |
| 星历逻辑缓存 | `temp/ephemeris/{downloads,outputs,rails,tests}` | `.part`、生成的 JSON snapshot、REBOUND input、候选 Rail 和测试数据；可删除并重建；源码维护工具物理写入 `<SourceRoot>\temp\ephemeris`，installed runtime 默认写入 `<InstallRoot>\temp\ephemeris`；可用 `-TempRoot` 改变 installed cache 根 |
| 正式采用的 Rail 本体 | `data/rails/` | streamer/Jolt 的长期 Rail 输入；installed runtime 默认物理位置为 `<InstallRoot>\data\rails`，只能由显式“采用生成 Rail”动作或用户明确导入，不能由转换动作直接覆盖 |
| 用户持久数据 | `<InstallRoot>\data` | 用户主动保存的输入、项目数据、正式采用的 Rail 和研究结果；可用 `-DataRoot` 覆盖，不用于转换过程自动生成的候选缓存 |
| Windows 构建与启动记录 | `%LOCALAPPDATA%\CDE2` | 内容寻址构建记录、launcher 和运行日志 |
| WSL checkout state | `${XDG_STATE_HOME:-$HOME/.local/state}/cde2_web/<source-path-hash>` | Linux 原生文件系统中的同步 workspace、缓存、测试状态和 Operator 配置 |
| WSL 可运行 payload | `${XDG_DATA_HOME:-$HOME/.local/share}/cde2/installations/...` | `build` 生成的不可变 Linux runtime；不要直接编辑 |

必须遵守：

- 只在 Windows checkout 中编辑文件并使用 Git for Windows。
- 不要编辑 WSL 同步 workspace，也不要对它运行 Linux Git。
- `-StateRoot` 必须是 WSL 原生路径，例如 `/home/alice/.local/state/cde2`，不能是 `/mnt/c/...`。
- 上游 kernel 只能由 ephemeris 受控下载/校验流程写入 `third_party/ephemeris/kernels/`，并须与 tracked manifest 匹配；不得手工改名、覆盖或提交。
- `.part`、生成的 snapshot、REBOUND 派生输入、候选 Rail 和测试数据只能写入对应的 `temp/ephemeris/` cache；正式采用候选 Rail 时使用 Operator 的显式采用动作，由它校验后原子提升到 `data/rails/`，不要手工覆盖持久 Rail。
- 构建产物、日志、token 和 release 文件不得写回 tracked source；raw kernel 与 cache 虽位于约定目录，也始终 ignored。
- `static/` 不再属于源码或 release 合同；`build` 不读取、创建或更新 tracked `static/`。

星历“转换”和“采用”是两个独立动作：`ephemeris.convert` 只在
`temp/ephemeris/{outputs,rails}` 生成可重建候选；显式“采用生成 Rail”会先验证
完整候选，再在 DataRoot 内暂存并原子替换 `data/rails/` 中的正式 Rail，成功后
才让 streamer/Jolt 指向它。采用失败时，原有正式 Rail 和组件配置都保持不变。

## 2. 首次验收与最短启动路径

在 Windows PowerShell 中进入实际源码根目录：

```powershell
.\cde2.ps1 version
.\cde2.ps1 doctor
```

这些命令从实际源码根目录执行，不要求固定盘符或目录名。`version` 应显示当前 Git commit、tag/untagged、clean/dirty 状态以及当前已安装 runtime；解压后的无 Git 源码包则显示内置 release 身份和 pristine/modified 状态。

`doctor` 无需预先激活 Conda 环境。它检查 Windows、Git、WSL 发行版与用户、WSL Conda、项目依赖、当前构建、端口和关键路径；检查失败时先执行其给出的修复建议。机器依赖尚未安装时，回到[手工安装文档](docs/windows-wsl-install.md)，不要寻找或编写顶层安装脚本。

环境验收通过后，完整构建、测试并启动：

```powershell
.\cde2.ps1 build
.\cde2.ps1 test
.\cde2.ps1 start
```

成功启动后会看到类似输出：

```text
[start] Dashboard: http://127.0.0.1:8788
[start] Operator:  http://127.0.0.1:8787/#token=...
```

浏览器只会在完整演示全部就绪后打开 Dashboard。Operator 地址中的 fragment 是本地会话凭据，应使用启动器实际输出的完整地址，不要对外分享。

## 3. 日常开发流程

### 编辑循环

修改源码后先构建，再执行快速测试：

```powershell
.\cde2.ps1 build
.\cde2.ps1 test -Quick
```

`build` 只做构建，不隐式运行测试。它在一次 WSL 进入和一次源码同步中完成 Python 编译检查、Vue/TypeScript 检查与 production build、对应配置的 JoltConsumer 构建、不可变 runtime payload 发布、当前运行输入对应的 Windows launcher 安装，以及跨 Windows/WSL 的构建清单写入。正常完成后 Git 工作树不应因构建而变化。

`test -Quick` 用于短反馈循环，覆盖 Python、协议和类型等快速检查，但不替代完整门禁。

### 合并前门禁

准备合并、交付或打 tag 前执行：

```powershell
.\cde2.ps1 build -Config Release
.\cde2.ps1 test -Config Release
```

完整 `test` 必须实际运行 Python、前端/Playwright、真实 Jolt TCP e2e，以及 原生机动数值、燃料、运行中修改、预览进程隔离和重复执行验收。Jolt、机动测试或 Playwright 缺失、版本/摘要不匹配，或强制测试被跳过，均为失败。

`test` 不会隐式重建。运行输入、依赖锁、构建工具、toolchain 或配置发生变化后，旧 runnable manifest 会被拒绝；仅修改文档或测试会更新 source provenance，但不会无意义地使相同 runtime payload 失效。需要刷新可运行安装时，唯一常规修复方式是使用相同 `-Config` 和 `-InstallRoot` 重新运行 `build`。

构建后提交相同源码、增加 Git tag 或仅改变 clean/dirty 状态，不会使运行输入
过期。构建时的提交记录会保留用于追溯，启动资格由实际运行输入决定。

### 扩展轨道验证

完成[验证依赖安装](docs/windows-wsl-install.md#数值验证专用依赖)并构建后，可在
完整 gate 后追加标准或夜间验证；两者沿用一次初始同步和当前不可变安装：

```powershell
.\cde2.ps1 test -Config Release -OrbitalValidation Standard
.\cde2.ps1 test -Config Release -OrbitalValidation Nightly -ValidationBudgetMinutes 360
```

Standard 默认追加预算 30 分钟；Nightly 默认 6 小时，包含配置为 2 小时的连续
压力场景。预算从扩展验证开始计算，不包含前面的完整 gate。预算不足、缺参考或
缺真实 Rail/kernel 会保存未完成证据并返回非零；不表示完整 gate 自身失败。
HTML/JSON 与原始记录默认位于 `<TempRoot>/reports/orbital-validation-*`。
具体场景、精度状态和测量边界见[轨道验证程序](docs/orbital-validation.md)。

### 运行演示

```powershell
.\cde2.ps1 start
```

`start` 只运行与当前可运行输入摘要完全匹配的已安装版本，并依次建立完整本地演示：

1. 启动 WSL Operator；
2. 启动 JoltConsumer、Dashboard，等待它们开始监听；
3. 启动一个 REBOUND 实例，同时向 Dashboard 发送显示状态、向 Jolt 发送物理采样；
4. 确认控制端口就绪、Dashboard 收到本次天体目录、Jolt 已处理首帧后，打印 URL 并打开 Dashboard。

默认端口如下，全部只绑定 `127.0.0.1`：

| 端口 | 用途 |
|---|---|
| `7777` | Dashboard JSONL 数据 listener |
| `7778` | REBOUND 运行时控制 |
| `7780` | JoltConsumer binary listener |
| `8787` | Operator HTTP |
| `8788` | Dashboard HTTP/WebSocket |

不自动打开浏览器时使用：

```powershell
.\cde2.ps1 start -NoBrowser
```

`start` 保持在前台，以便在该终端按 `Ctrl+C` 逆序清理本次拥有的组件。若检测到已经 ready 的同一安装并以只读方式附着，命令仍保持前台，但 `Ctrl+C` 只解除本次附着，不会夺取或停止原 run。关闭浏览器标签页不会停止运行时。也可以在另一个 PowerShell 中执行：

```powershell
.\cde2.ps1 stop
```

`stop` 是幂等操作，只停止 ownership 记录能够证明属于当前安装的进程；它不会强杀占用相同端口的未知进程。启动过程中任一步失败时，本次新建的组件会自动逆序回滚。

> 在 Operator 的 Jolt 日志中查看权威接触事件。事件里的 `body_id` 对应 Dashboard 的天体 ID，时间为接触采样的仿真秒数。调整 Dashboard 的 FPS 或关闭浏览器都不会改变物理采样间隔。

### 试用原生机动

在 Operator 的组件配置中，将 REBOUND input 设为
`examples/inputs/maneuver_earth_orbit.json`，选择 IAS15、输入单位 auto，
保存并启动用户工作流。默认完整演示仍使用无量纲 many-body 输入。
Dashboard 机动面板中选择飞船，暂停并规划，导入
`examples/maneuvers/earth_transfer.json`，预览后确认执行。
运行中也可以预约未来时刻，并预览、确认剩余计划的修改。
保存的方案位于 `<DataRoot>/maneuvers/`，重启或装载只恢复草稿。
完整操作和 KSP 可视化节点扩展合同见[原生机动](docs/native-maneuvers.md)。

### 试玩 Godot 地月交会

在 Windows 运行 `.\cde2.ps1 start`，打开启动输出中的 Operator，在「运行」页点击「启动 Godot 游戏」。WSLg 会打开独立的 3D 窗口。在该页点击「关闭游戏」或关闭窗口即可结束本局。

游戏需要 WSLg 和标准版 Godot 4.6 Linux 可执行文件。本机验证版本为 4.6.1。将二进制放到所选 WSL 用户的 `~/.local/bin/godot` 并赋予执行权限，或在运行环境中用 `CDE2_GODOT` 指向它。界面使用系统中文字体，例如 Noto Sans CJK。可从 [Godot 官方归档](https://godotengine.org/download/archive/4.6.1-stable/)取得对应发行包。

Godot 启动日志的 `Using Device` 显示实际渲染设备。如果显示 `llvmpipe`，它使用 CPU 渲染。装有 Mesa D3D12 驱动的 WSLg 可以从启动 Operator 的 PowerShell 终端选择 GPU。下面以 NVIDIA 为例，其他适配器可将名称改为目标设备名的一部分。设置仅对当前终端及其子进程生效。[Mesa 适配器选择](https://docs.mesa3d.org/drivers/d3d12.html#envvar-MESA_D3D12_DEFAULT_ADAPTER_NAME)

```powershell
$env:GALLIUM_DRIVER = 'd3d12'
$env:MESA_D3D12_DEFAULT_ADAPTER_NAME = 'NVIDIA'
$env:WSLENV = (@($env:WSLENV, 'GALLIUM_DRIVER/u', 'MESA_D3D12_DEFAULT_ADAPTER_NAME/u') | Where-Object { $_ }) -join ':'
.\cde2.ps1 start
```

初始时钟暂停。驾驶「隼」与「雨燕」在月球附近交会。按空格沿初始航迹飞行，发生碰撞后可在舰队图观察其余 8 艘船。按 `R` 重开，提前按 `A` 或 `D` 选择法向，查看未来 40 秒的预计净空，按 `Enter` 确认点火。`Esc` 取消预览。`4` 切换 1× / 4×，`M` 轮换近距飞行、地月总览、月球舰队和地球舰队。近距视图支持拖动和滚轮。

近距视图显示距观察原点 850 米以内的飞船，舰队图保留视窗内的全部标记。超过 32 艘时，舰队图按屏幕网格选取普通船名，优先标出「隼」和「雨燕」。[客户端性能回放](docs/build-test.md#godot-客户端性能回放)

场景使用理想化的地月初始轨道、6 艘月轨船和 4 艘地轨船，数据在 [地月交会场景](examples/inputs/earth_moon_encounter.json)。REBOUND IAS15 推进整个场景，原生机动模块执行已确认的点火并扣减推进剂。每 0.125 仿真秒在相对坐标下向 Jolt 查询船与船的球形包络扫掠。接触事件携带仿真时间和两个稳定的飞船 ID。这个场景消费事件，在本步结束时移除碰撞双方，余船继续沿原轨道飞行。Godot 依据剩余名单更新画面和舰队计数。

#### 配置船型、模型和动力

在场景中给飞船的 `tags.ship_type` 填写[船型表](resources/ships/catalog.json)中的键。「隼」使用 `courier` 三棱柱，「雨燕」使用 `scout` 三棱锥。省略该字段的飞船使用 `default_type`，当前是 `utility` 长方体。把「隼」的 `ship_type` 改为 `scout`，它就会采用该船型的模型、地图颜色和点火参数。驾驶对象由 `encounter.player` 指定。

| 船型字段 | 含义 |
|---|---|
| `model` | Godot `res://` 网格资源路径。将新模型保存为带材质的独立 `Mesh`（如 `.tres` 或 `.res`），中心对准原点、外形放进半径为 1 的球。客户端按场景里每艘船的米制 `radius` 缩放。[现有模型](src/frontend/godot/art/ships/) |
| `map_color` | 舰队图标记和近距标注的 `#RRGGBB` 颜色。三维船身颜色由模型材质控制。 |
| `impulse_m_s` | 当前交会操作的一次法向点火 Δv，单位 m/s。预览和确认执行使用同一数值。 |
| `isp_s` | 发动机比冲，单位秒，用于燃料核算。仪表上的剩余 Δv 按此比冲、实际剩余燃料和干质量计算。 |

不同船型可以引用同一模型，各自设置动力参数。每艘船的半径、干质量和初始燃料保存在[场景文件](examples/inputs/earth_moon_encounter.json)。编辑配置或资源后运行 `.\cde2.ps1 build -Config Release`，从新的安装启动即可试玩。

## 4. 公共命令合同

| 命令 | 用途与成功条件 |
|---|---|
| `doctor` | 完成环境、路径、安装、manifest 和端口检查；失败时输出修复方向 |
| `build` | 构建并发布当前源码对应的不可变可运行版本；不测试、不修改源码 |
| `test -Quick` | 对当前 build 执行快速开发验证；不作为 release gate |
| `test` | 对当前 build 执行完整门禁；Jolt/原生机动/Playwright 不允许缺失或跳过 |
| `start` | 验证当前安装并以前台方式启动完整演示；全部 ready 后才打开浏览器 |
| `stop` | 幂等停止当前安装拥有的组件，不处理归属不明的进程 |
| `version` | 显示 Git 或源码 release 身份，以及当前 installed runtime |
| `package` | 从干净、单一 SemVer tag 生成并验证本地确定性源码包 |

默认构建配置为 `Release`。所有失败均返回非零退出码；命令失败时不要继续执行后续步骤。

## 5. 路径与环境覆盖

最常用的覆盖参数如下：

| 参数 | 说明 |
|---|---|
| `-Distro <name>` | 选择 WSL 发行版 |
| `-WslUser <name>` | 选择该发行版中的 Linux 用户 |
| `-StateRoot <linux-path>` | 指定该 clone 的 WSL 原生 state root |
| `-InstallRoot <windows-path>` | 指定仓库外的 Windows 安装根；默认是源码同级 `cde2_runtime`；不得与源码目录互相包含 |
| `-DataRoot <windows-path>` | 指定用户持久数据根及 `data/rails/` 正式 Rail 位置；默认 `<InstallRoot>\data`；不改变 `third_party/ephemeris` 或 `temp/ephemeris`，且不得与源码目录互相包含 |
| `-TempRoot <windows-path>` | 指定 installed runtime 的 disposable cache 根；默认 `<InstallRoot>\temp`，星历缓存位于其 `ephemeris/` 子目录；不得位于源码目录内 |
| `-EphemerisRoot <windows-path>` | 指定上游星历 authority 根；默认 `<SourceRoot>\third_party\ephemeris`，必须包含 tracked-compatible `kernels.manifest.json` 与 ignored `kernels/` |
| `-Config <name>` | `Debug`、`Release` 或 `Distribution`；默认 `Release` |
| `-Quick` | 仅 `test`；执行快速测试 |
| `-NoBrowser` | 仅 `start`；完整启动但不打开浏览器 |

Windows 路径参数支持相对路径，统一相对于源码根目录解析，与调用终端的
当前目录无关。默认安装位置为 `..\cde2_runtime`；例如：

```powershell
.\cde2.ps1 build -InstallRoot "..\cde2_runtime" -DataRoot "..\cde2_runtime\data"
.\cde2.ps1 test  -InstallRoot "..\cde2_runtime" -DataRoot "..\cde2_runtime\data"
.\cde2.ps1 start -InstallRoot "..\cde2_runtime" -DataRoot "..\cde2_runtime\data"
```

同一运行工作流中的 `build/test/start/stop` 应保持相同的 `-InstallRoot`、`-DataRoot`、`-TempRoot`、`-EphemerisRoot` 和 `-Config`；`version` 也要使用相同路径参数才能显示对应安装。`package` 固定使用 `Release`，并将结果发布到所选 `InstallRoot`。常用环境变量为：

```text
CDE2_WSL_DISTRO
CDE2_WSL_USER
CDE2_WSL_CONDA_BASE
CDE2_WSL_STATE_ROOT
CDE2_INSTALL_ROOT
CDE2_DATA_ROOT
CDE2_TEMP_ROOT
CDE2_EPHEMERIS_ROOT
CDE2_BUILD_CONFIG
```

参数遵循“命令行参数 > 环境变量 > 自动发现或默认值”。不要把本机路径、
Conda prefix 或 secret 写入 Git。

## 6. 故障处理

| 现象 | 处理 |
|---|---|
| `doctor` 报告 Conda、REBOUND/REBOUNDx、Node 或 Playwright 缺失 | 按[手工安装文档](docs/windows-wsl-install.md)修复对应项目，然后重新运行 `doctor`；不要用 PyPI `rebound` 替代 vendored 安装 |
| 报告 build manifest 缺失、stale、mixed 或配置不一致 | 使用相同 `-Config` 与 `-InstallRoot` 重新执行 `build`，再运行 `test/start` |
| `build` 后 Git 工作树出现生成文件 | 不要提交这些文件；确认命令从 Windows 源码根执行并运行 `git status` 定位非标准写入 |
| ephemeris kernel 缺失或 manifest 校验失败 | 重新执行受控 ephemeris 下载/校验；最终 raw 文件只能位于 `third_party/ephemeris/kernels/`，不要把 `.part` 或未校验文件当作输入 |
| 星历转换输出写到 `data/` 或源码其他目录 | 将 JSON、REBOUND 和候选 Rail 输出恢复为逻辑 `temp/ephemeris/...`；installed runtime 会映射到 `<InstallRoot>\temp\ephemeris`。需要长期使用 Rail 时执行显式“采用生成 Rail”，由它原子提升到 DataRoot 的 `data/rails/`，不要把转换输出直接改到 `data/` |
| `-StateRoot` 被拒绝，或 state 位于 `/mnt/<drive>` | 改用 WSL 原生绝对路径；不同 clone 应使用不同 state root |
| 机动预览不可用或确认过期 | 使用有物理单位的输入和 IAS15；检查目标是否为动态飞船，并在暂停或未来时刻重新预览，见[原生机动](docs/native-maneuvers.md) |
| `start` 报告 `7777`–`8788` 端口冲突 | 先运行 `stop`，再运行 `doctor` 查看具体 PID；无法证明归属时不要强制结束进程 |
| `start` 在 ready 前失败 | 新建组件会自动回滚；查看终端输出和 `%LOCALAPPDATA%\CDE2\logs\runtime`，修复后重新启动 |
| 浏览器没有自动打开，但 `start` 已 ready | 启动器使用 Windows 默认浏览器。打开失败时服务会继续运行，可把 `http://127.0.0.1:8788` 粘贴到浏览器地址栏。Windows 错误保存在 `%LOCALAPPDATA%\CDE2\logs\runtime\*.browser.log`。 |
| Dashboard 没有显示 Jolt collision event | 这是当前已知边界；在 Operator/Jolt 日志确认事件，不要用 Dashboard 距离阈值代替 Jolt 权威 |

如需查看更底层的运行参数、协议或测试合同，分别查阅 [运行时与协议](docs/runtime-protocol.md) 和 [构建与测试](docs/build-test.md)。历史进度文档不作为启动说明。

## 7. 协作开发与本地 release

协作开发采用以下最小规则：

1. 只修改 `src/`、`tests/`、`tools/`、`config/`、`examples/`、`resources/`、`docs/` 和明确受版本控制的第三方源码或 metadata。
2. `third_party/ephemeris/kernels/` 是 ignored 的本机上游 raw store，不是可编辑或可提交源码；`resources/ephemeris/` 只保存第一方 metadata。
3. 不提交 `temp/`、`..\cde2_runtime`、WSL state、`%LOCALAPPDATA%\CDE2`、raw kernel、下载缓存、Conda 环境、日志、token 或 native 构建树。
4. 编辑循环执行 `build` 与 `test -Quick`；合并前执行 Release `build` 与完整 `test`。
5. 交接时附上 `cde2.ps1 version`、测试结果和必要的故障日志，不把某台机器的绝对路径写入配置。

`package` 只供源码 release 使用。运行前必须同时满足：

- 标准 Git checkout，且 Git 可见的 tracked/untracked 工作树均为空；按规范 ignored 的 raw kernel 与 `temp/ephemeris/` cache 可以保留；
- HEAD 恰好位于一个 `vMAJOR.MINOR.PATCH` tag；
- 使用 `Release` 配置；
- 原生机动、Jolt、前端和完整测试门禁均可通过。

执行：

```powershell
.\cde2.ps1 version
.\cde2.ps1 package
```

输出写入：

```text
<InstallRoot>\packages\CDE2-Source-vX.Y.Z.zip
<InstallRoot>\packages\CDE2-Source-vX.Y.Z.manifest.json
<InstallRoot>\packages\CDE2-Source-vX.Y.Z.sha256
```

默认相对源码根目录为 `..\cde2_runtime\packages`。`package` 会复用同一套 Release build 与完整 test、生成确定性源码 ZIP，并在带空格的新临时路径和全新 state 中完成解包验证；它不会上传远端、创建 GitHub Release、生成 Docker/OCI 镜像或 Windows 安装器。无 Git 的解压源码可以执行 `doctor/build/test/start/version`，但不能再次 `package`。完整规则见 [本地源码发布](docs/source-release.md)。

## 8. 进一步阅读

| 主题 | 权威文档 |
|---|---|
| 首次机器与依赖安装 | [docs/windows-wsl-install.md](docs/windows-wsl-install.md) |
| 构建、manifest 与测试门禁 | [docs/build-test.md](docs/build-test.md) |
| 原生机动与 KSP 节点接口 | [docs/native-maneuvers.md](docs/native-maneuvers.md) |
| 完整演示、端口与数据协议 | [docs/runtime-protocol.md](docs/runtime-protocol.md) |
| 星历 raw、manifest 与 cache 边界 | [third_party/ephemeris/README.md](third_party/ephemeris/README.md) |
| 第一方星历 metadata | [resources/ephemeris/README.md](resources/ephemeris/README.md) |
| 本地确定性源码 release | [docs/source-release.md](docs/source-release.md) |
| Windows source / WSL state 边界 | [docs/wsl_development.md](docs/wsl_development.md) |
