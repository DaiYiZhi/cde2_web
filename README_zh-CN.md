# cde2_web

cde2_web 是 CDE2 的 Web 仪表盘和本地物理运行时工作区。这里维护浏览器仪表盘、REBOUND/Jolt 流式工具、SPICE 星历转换、JoltConsumer 运行时测试，以及后续网页端飞船/探测器机动控制功能。

Unreal 相关插件、桥接服务和 UnrealJolt 集成不放在本仓库，请放到 `cde2_unreal`。

## 当前进度

- `launcher.py` 会在 `http://127.0.0.1:8787` 启动仅限本机访问的 Web Operator，用工作流页面管理 Dashboard、Streamer、JoltConsumer、Ephemeris Import 和 GMAT，并集中显示命令预览、进程状态和有界日志。
- Dashboard 前端已经迁移到 Vue 3 + Vite；生产构建输出仍由 `server.py` 从 `static/` 提供。
- 高速 WebSocket 数据由 `streamStore` Web Worker 解析和缓存；Orbit View 使用 typed-array 帧渲染，左侧表格刷新率可手动调整。
- Orbit View 已迁移到 Three.js/WebGL，支持右键聚焦、设置参考系、轨迹拖尾长度、预测轨迹采样参数、自适应网格/坐标轴、表格与 viewer 宽度拖拽，以及独立 viewer 窗口。
- 本地 SPICE 导入支持多个 BSP 文件、断点续传下载、坏 BSP 校验，以及 `CDE2TRK1` rail cache 生成。
- NASA GMAT 现在是项目必需的本地第三方运行时，用于后续机动控制和高保真任务分析接入；默认安装位置是 `third_party/gmat/R2026a`。
- `rebound_to_jolt.py` 已支持用 GMAT 作为动态对象未来轨迹预测后端，同时保持浏览器收到的 `future_trails` 数据格式不变。
- 大天体的目标路线是预烘焙 ephemeris rails：运行时只采样位置，在 Jolt 中作为 kinematic bodies 或 trigger volumes。
- 飞船、探测器、碎片和玩家对象属于动态实体，应由游戏逻辑、REBOUND、Jolt、GMAT 或自定义飞行动力学层驱动。
- 碰撞、接触、交会等生产事件必须来自 JoltConsumer 或后续 Jolt 驱动运行时，不应由前端距离阈值推断。

## 目录结构

```text
cde2_web/
  dashboard.py                  Web 仪表盘入口
  launcher.py                   本机 Web Operator 入口
  cde2_operator/                配置、命令构造、进程监管和本地 API
  server.py                     aiohttp 静态文件与 WebSocket 服务
  data_feed.py                  JSONL 回放、TCP 客户端和 TCP 监听适配
  orbital.py                    纯 Python 轨道根数计算
  grouping.py                   天体显示分组
  gmat_future.py                基于 GMAT 的动态对象未来轨迹预测
  frontend/                     Vue 3 仪表盘、stream Worker 和 Three.js viewer 源码
  static/                       构建后的浏览器资源，由 server.py 提供
  rebound_to_jolt.py            REBOUND -> JSONL streamer
  rails_to_jolt.py              CDE2TRK1 rail cache -> JSONL streamer
  rebound_binary_stream.py      面向 JoltConsumer 的二进制轨迹 streamer
  scripts/download_gmat.py      下载/校验必需的 NASA GMAT 运行时
  scripts/run_gmat_batch.py     并行运行多个 GMAT 脚本
  scripts/download_spice_kernels.py
                                可断点续传的 NAIF/SPICE kernel 下载器
  docs/gmat_parallel.md         GMAT 并行化与 TechPort 17827 接入说明
  scripts/create_solar_system_from_spice.py
                                将本地 BSP 转为 snapshot、REBOUND input 和 rail cache
  scripts/create_many_body_input.py
                                生成可复用 REBOUND 输入
  JoltPhysics-master/JoltConsumer/
                                Jolt 碰撞/事件运行时消费者
  temp/inputs/                  跟踪的可复用输入 fixture
  third_party/gmat/             本地 GMAT 安装目录，git 忽略
```

## 快速开始

启动本机 Web Operator：

```powershell
.\.conda\python.exe launcher.py
```

它只监听 `127.0.0.1:8787`，通常会自动打开浏览器。配置保存在
`temp/operator/config-v1.json`。关闭浏览器标签不会停止后台监管器或其子进程；
请使用页面里的显式关闭操作，或在启动终端按 Ctrl+C，以停止全部托管进程并退出。

也可以手动开两个 PowerShell。

终端 1，启动 dashboard：

```powershell
.\.conda\python.exe dashboard.py --listen 127.0.0.1:7777 --port 8788
```

终端 2，启动实时 streamer：

```powershell
.\.conda\python.exe rebound_to_jolt.py `
  --input temp\inputs\many_body_100.bin `
  --mode tcp `
  --host 127.0.0.1 `
  --port 7777 `
  --include-static-source `
  --realtime `
  --dt-out 0.1 `
  --t-end 3600
```

浏览器打开：

```text
http://localhost:8788
```

## 必需的 NASA GMAT 运行时

GMAT 用于后续网页端飞船/探测器机动控制和高保真任务分析接入。GMAT 二进制体积较大，不进入 git；项目默认把它安装在 `third_party/gmat/R2026a`。

下载并安装默认版本：

```powershell
.\.conda\python.exe scripts\download_gmat.py
```

校验本地安装：

```powershell
.\.conda\python.exe scripts\download_gmat.py --check
```

预期文件：

```text
third_party/gmat/R2026a/bin/GMAT.exe
third_party/gmat/R2026a/bin/GmatConsole.exe
```

Web Operator 的 GMAT 工作流也提供下载、校验、启动 GMAT GUI、选择 `.script` 后运行 `GmatConsole.exe`，以及并行运行 GMAT batch 的操作。

### 并行 GMAT Batch

NASA TechPort 项目 17827，`Parallel Enhancements of the General Mission Analysis Tool`，是本项目接入 GMAT 并行化路线的参考。当前先实现项目级并行：用多个 `GmatConsole.exe --run` 进程并发执行独立脚本，适合参数扫描、Monte Carlo、离散分析、launch-window sweep 和大规模 targeting case。

直接传多个脚本：

```powershell
.\.conda\python.exe scripts\run_gmat_batch.py `
  --script path\to\case_a.script `
  --script path\to\case_b.script `
  --jobs 4 `
  --output-dir temp\gmat-batch
```

或使用一个文本文件，每行一个 GMAT script 路径：

```powershell
.\.conda\python.exe scripts\run_gmat_batch.py `
  --script-list temp\gmat_studies\cases.txt `
  --jobs 8
```

每个任务会输出独立 stdout、GMAT log，并写入 `temp/gmat-batch/summary.json`。哪些能力应该交给 GMAT、哪些仍应保留在浏览器/Jolt/SPICE rail runtime，见 `docs/gmat_parallel.md`。

### GMAT 预测轨迹后端

浏览器仍然接收普通的 `future_trails` 包。对于 REBOUND streamer，可以把预测后端从本地 REBOUND-copy predictor 切到 GMAT：

```powershell
.\.conda\python.exe rebound_to_jolt.py `
  --input path\to\dynamic_scene.bin `
  --mode tcp `
  --host 127.0.0.1 `
  --port 7777 `
  --include-static-source `
  --realtime `
  --future-horizon 3600 `
  --future-samples 720 `
  --future-every 60 `
  --future-backend gmat `
  --future-gmat-units auto `
  --future-gmat-central-body Earth `
  --future-gmat-groups ship,probe,debris
```

Web Operator 的 Run 工作流也有对应控制项：`future-backend`、GMAT units、中心体/中心体 index，以及允许交给 GMAT 预测的 metadata group。`auto` 单位会读取 `.bin` 旁边的 metadata JSON。当前第一版 GMAT 后端会把选中的动态对象转换到单一中心体相对状态中预测，再映射回 streamer 的全局坐标；大天体和 SPICE rail 仍然作为 kinematic ephemeris bodies。

## Orbit View 操作

- 在左侧天体列表右键，可以聚焦视角或把参考系设置到该天体。
- `Trail` 滑条和数字输入控制轨迹拖尾长度。
- 预测轨迹的 horizon、samples、更新间隔和最大点数可在网页里调整，用于避免长时间预测时过卡或轨道线多边形化。
- 表格和 viewer 中间的分隔条可以拖拽，调整 viewer 区域占比。
- `Popout` 会打开独立 viewer 窗口：`/?viewer=1`。
- `All` 会清除聚焦并回到全局视图。
- 网格和坐标轴会随当前视图尺度自适应，适合从地月系缩放到整个太阳系。

## 本地 SPICE 星历和 Rail Cache

默认下载：

```powershell
.\.conda\python.exe scripts\download_spice_kernels.py
```

列出可下载 kernel：

```powershell
.\.conda\python.exe scripts\download_spice_kernels.py --list
```

下载常用太阳系扩展：

```powershell
.\.conda\python.exe scripts\download_spice_kernels.py `
  --kernel de440 `
  --kernel naif0012 `
  --kernel mars_moons `
  --kernel jupiter_moons `
  --kernel saturn_moons `
  --kernel asteroids_300 `
  --kernel pluto_moons
```

说明：

- `de440.bsp` 提供太阳、行星、月球和行星重心。
- `jup365.bsp` 用于木星大卫星，`sat441.bsp` 用于土星大卫星。
- `jup349.bsp` 和 `sat459.bsp` 不是默认大卫星列表所需的替代品。
- 下载器支持 `.part` 断点续传，并会校验 BSP 是否损坏。

转换为 snapshot、REBOUND input 和 `CDE2TRK1` rail：

```powershell
.\.conda\python.exe scripts\create_solar_system_from_spice.py `
  --bsp data\ephemeris\jup365.bsp `
  --bsp data\ephemeris\sat441.bsp `
  --bsp data\ephemeris\codes_300ast_20100725.bsp `
  --bsp data\ephemeris\plu060.bsp `
  --bsp data\ephemeris\de440.bsp `
  --tls data\ephemeris\naif0012.tls `
  --snapshot-json temp\inputs\solar_system_de440.json `
  --rebound-output temp\inputs\solar_system_de440.bin `
  --rails-output temp\rails\solar_system_de440.trk `
  --duration-days 365 `
  --sample-dt-hours 1
```

converter 会自动让 `de*.bsp` 行星 kernel 后加载，以匹配 CSPICE “后加载优先”的规则。

## JoltConsumer 角色

JoltConsumer 是计划中的生产碰撞/事件运行时。当前目标架构：

```text
REBOUND 或 rail 轨迹
  -> JoltConsumer
  -> Jolt sphere bodies / trigger volumes
  -> collision / proximity / encounter event
  -> dashboard event stream
  -> encounter / docking scene
```

当前 JoltConsumer 有两条路线：

- Stream mode：接收 `rebound_binary_stream.py` 的二进制 snapshot。
- Rail mode：直接读取 `CDE2TRK1`，按固定 physics dt 采样 kinematic rail bodies。

## 事件和碰撞策略

- REBOUND 负责轨道积分和轨迹生成。
- GMAT 负责后续高保真任务分析、机动设计或外部任务脚本验证。
- Jolt 负责接触、碰撞和事件触发。
- Dashboard 可以展示事件，但不要用前端距离判断、轨道交叉或表格状态来生成生产事件。
- 测试 JSONL 可以包含合成 collision packet，但需要明确它是 fixture。

## 下一步：网页机动控制

下一阶段重大功能是从网页操作飞船/探测器机动。第一阶段目标是打通“浏览器发命令 -> 运行时改状态 -> dashboard 看到轨道变化”的闭环。

计划中的第一版范围：

- 选择一个动态实体，例如飞船、探测器或碎片。
- 选择机动坐标系：惯性系、参考天体系，之后扩展 RTN。
- 执行立即生效的瞬时 `delta-v`。
- 在网页显示当前相对状态、命令向量和执行结果。

推荐命令流：

```text
browser Maneuver panel
  -> dashboard command endpoint / WebSocket command
  -> dynamic-entity runtime
  -> velocity/state update
  -> trajectory stream back to dashboard
  -> JoltConsumer collision/event runtime
```

后续扩展：

- 指定未来仿真时间执行机动。
- 有限推力燃烧：duration、thrust、Isp、fuel。
- 执行前轨迹预览。
- 与 GMAT 脚本/任务分析流程互相校验。
- 将动态实体状态和事件更完整地接入 C++/JoltConsumer。

重要约束：前端可以做 UI 和预览，但正式机动效果不能只是前端视觉偏移，必须发送给拥有动态实体状态的运行时。

## 构建和测试

默认使用本仓库的 `.conda`：

```powershell
npm run check
npm run test:frontend
.\scripts\run_tests.ps1 -Config Debug
npm run build
.\.conda\python.exe scripts\download_gmat.py --check
.\.conda\python.exe test_binary_protocol.py
.\.conda\python.exe test_collision.py --scenario two_groups --n 10 --t-end 1 --dt-out 0.2
```

如果 REBOUND import 失败：

```powershell
.\.conda\python.exe -m pip install -e rebound-main
```

构建 JoltConsumer：

```powershell
.\scripts\build_jolt_consumer.ps1 -Config Debug
```

## Git 说明

跟踪：

- 源码和文档
- static web assets
- vendored REBOUND/Jolt source trees
- `temp/inputs/` 可复用输入

忽略：

- `.conda/`
- `third_party/gmat/`
- `temp/streams/`
- `temp/test-output/`
- SPICE 下载半成品 `*.bsp.part` / `*.tls.part`
- 构建产物、Python 缓存和原生二进制输出
