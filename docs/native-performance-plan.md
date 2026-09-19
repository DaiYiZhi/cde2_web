# 核心性能库调研与原生迁移计划

调研日期：2026-09-13。源码基线：`a299f990cf77cc0c65972625be0bebe4de2fc315`。
实施日期：2026-09-13—14。状态：C++ 主线 M1–M5 已落地；最终公共门禁与启停验证记录见下文。

## 实施记录与边界

| 阶段 | 已交付 |
|---|---|
| M0 | 同源码 Python/C++ 对照、两轮各 20 次完整预览、规模与 Dashboard 基准；库源码语义审查及本地可用性核验 |
| M1 | 独立 C++17 `cde2_flight_core`、版本化 C ABI、同一已加载 REBOUND 的函数入口、结构布局校验、构建/安装/摘要验证 |
| M2 | 只读 mmap Rail、批量线性采样、原生外部引力、实时/预览共用；所有 IAS15 力评估直接进入 C++ |
| M3 | 不可变计划数组、累计冲量与燃料查询、方向/脉冲/燃烧、事件时刻查找、原生 IAS15 完整检查点及失败恢复 |
| M4 | 独立后台 future worker 复用、死亡/超时回收、最多 8 个输出时刻的批量推进、动态体/Rail 混合采样与独立输出数组 |
| M5 | 每帧一次批量轨道要素/引力计算、REBOUND 与显示语义适配、CSPICE 独立对照；沿用既有 JSON/future binary 协议 |

数值调用不经 Python 力回调。Python 仍负责事件准入、稳定节点 ID、燃料和执行历史的
发布、revision 生效与取消、预览 token、持久化和进程监督。原生试探步不修改这些
权威账本；只有接受的推进边界才更新，因此失败恢复无需重放已经发布的历史。
批量推进严格停在下一个事件之前，事件端点仍通过原有控制层处理；保留
`exact_finish_time=1`。交互预览保留协作预算，批量推进用于正式/参考/后台预测。

本轮没有安装或编译 GSL、Tudat、orjson，也没有宣称紧凑实现比这些库更快。
本地探测为 GSL 未发现、tudatpy/orjson 不可导入、SpiceyPy 可用。结合下面的接口/物理
语义审查，主线复用已锁定的 REBOUND；均匀 Rail 表与独立燃料账本采用 C++ 适配。
**原计划中 GSL/Tudat 的实编性能对照、orjson 协议/速度对照未实施，保留为可选后续项。**
ASSIST 原始 JPL 接入、SIMD/OpenMP、IAS15 步内插值、Fortran 分支也未启用。

### 2026-09-14 性能结果

环境：Intel Core Ultra 7 255H，WSL2 Linux x86_64，Python 3.11.15，vendored REBOUND
4.6.0，GNU C++ 14.4.0。Release 使用 `-O3 -DNDEBUG -fno-fast-math -ffp-contract=off`，
继承锁定 Conda 工具链的 `-march=nocona -mtune=haswell`；原生循环未引入 OpenMP。
OMP/BLAS 线程覆盖变量未设置；这些基准没有 BLAS 数值工作。所有数据均为合成 SI
场景，没有采用新 Rail、提交真实机动或变更原始 kernel。

第一轮各场景预热后 20 次，中位数 / p95，单位 ms：

| 完整预览（含恢复、积分、采样、服务通信） | Python | C++ | 中位耗时降低 |
|---|---:|---:|---:|
| 地球单飞船，3600 s | 11.45 / 12.00 | 6.00 / 7.27 | 47.6% |
| 地球三节点，12000 s | 14.05 / 14.59 | 7.24 / 8.17 | 48.5% |
| 32 Rail 引力源单飞船，3600 s | 418.08 / 429.20 | 33.87 / 52.62 | 91.9% |

第二轮交换后端测量顺序，各预热后 20 次，中位数分别为：地球 10.48 → 6.23 ms，
三节点 14.02 → 8.46 ms，Rail 411.38 → 33.28 ms。Rail 第二轮 p95 为
429.82 → 52.03 ms。没有从单次最快结果推断性能。局部交互场景受毫秒级 IPC/调度
影响：地球两轮 Python 中位 2.98–3.19 ms、C++ 3.10–3.26 ms；三节点分别
3.51–4.24 ms、3.31–4.34 ms；Rail 分别 38.47–38.57 ms、5.44–5.59 ms。

仅测 `FlightDynamics.advance` 的规模对照（不含恢复、IPC、JSON），各 20 次：

| 动态体 / 引力源 / 燃烧段 / 每段推力关键帧 | Python 中位 ms | C++ 中位 ms | C++ p95 ms |
|---|---:|---:|---:|
| 1 / 1 / 0 / — | 0.536 | 0.044 | 0.057 |
| 10 / 32 / 0 / — | 21.07 | 0.688 | 0.750 |
| 100 / 32 / 0 / — | 179.68 | 7.781 | 8.055 |
| 1000 / 128 / 0 / — | 总预算超时 | 268.44 | 271.75 |
| 1 / 1 / 1 / 2 | 1.401 | 0.123 | 0.223 |
| 1 / 1 / 32 / 32 | 1155.27 | 30.07 | 32.24 |
| 1 / 1 / 128 / 256 | 总预算超时 | 1177.43 | 1194.83 |

超时指该后端整组（首次 + 20 次）未在 30 秒内完成，不是单次延迟，不计算其加速比。
规模结果包含事件控制层开销；力评估计数保存在报告中。方向曲线/参考系另由数值测试覆盖。

Dashboard 打包 + 批量数值调用 + 结果字典，各 20 次：

| 天体 / 正质量源 | Python 中位 ms | C++ 中位 ms | C++ p95 ms |
|---|---:|---:|---:|
| 2 / 2 | 0.0098 | 0.0211 | 0.0548 |
| 10 / 10 | 0.0585 | 0.0285 | 0.0369 |
| 100 / 32 | 1.073 | 0.178 | 0.239 |
| 1000 / 32 | 10.729 | 1.882 | 2.061 |

两体时批量调用存在约 0.011 ms 固定开销。1000 体的既有 JSON 编码仍约 7.65 ms，
不能把数值加速比解释成 Dashboard 或浏览器整体加速比。显示更新频率、公开字段、
整数 ID、非有限数转 null、future binary 与 token/快照规范化序列化均未更换。
轨道适配复用 REBOUND 的相对状态/角动量结果，保留原有偏心率向量、圆轨道角度、
双曲轨道周期空值等约定；没有直接照搬 REBOUND 不同的角度/退化定义。

报告保存在 managed WSL `temp/reports/`，不会复制回源码：
`native-performance-final-{python,native}.json`、`native-performance-repeat-{python,native}.json`、
`native-dashboard-final.json`、`native-flight-scale-final.json`。预览报告含 CPU、Python、
源码逐文件 SHA-256 和首次/连续请求；规模/显示报告含 fixture 与共享库 SHA-256。
当前可运行输入摘要为 `7cecdb6e61257c9aec7bd34f1dbbd1e38dc9e43cec5016f26a2de4a332df8906`，
Release runtime 摘要为 `e39d935bdf01a9ac6afcad4bd18cbd5707f1d1a349833060a3c0f0152b233199`。

### 验证与复现

M1–M5 的阶段构建/完整测试已通过。M4 第一次完整门禁有一项模拟 WebSocket 的接收间隔
断言失败（69 ms，阈值 85 ms）；保持代码与阈值不变复验，56 项浏览器测试全部通过。
测试用的是接收时钟，产品节流用发送时钟；该失败不调用预测内核，最终门禁仍须完整通过。
原生数值与 Dashboard 共 31 项对照测试已在 Release 和 ASan/UBSan 下通过。
Sanitizer 未报告越界或未定义行为；CPython 进程关闭时的分配不作为 LSan 门禁，
`detect_leaks=0`，另有 100 次独立/并发 context 创建、恢复和释放计数检查。
REBOUND 反序列化的函数指针重绑提示是已覆盖的预期警告。
2026-09-14 最终公共 `doctor`、`build -Config Release`、`test -Config Release`
全部通过：56 项 Playwright、31 项原生数值/Dashboard 对照、40 项机动单元测试，
以及完整 first-party 合同/集成测试。真实 REBOUND/Rail TCP、预览/执行一致性、
revision、燃料、预测崩溃隔离、100 次 preview/commit/execution 和 Jolt TCP 验收均通过。
`start -NoBrowser` 达到完整 ready，Ctrl+C 触发本 run 的清理，Operator 确认退出。
PowerShell 取消命令的退出码为 1，按既有行为保留诊断日志；这不是服务退出失败。

2026-09-19 恢复任务后，连续两次 `stop` 均以 0 退出并确认已经停止。
再次 `doctor` 的 WSL 检查为 30 passed / 0 warnings / 0 failures，Windows 检查也全部通过；
7777、7778、7779、7780、8787、8788 均无监听占用。当前运行输入摘要仍与上述通过
完整门禁的版本一致；收尾仅更新文档并检查 diff、链接及说明一致性。

公共构建/完整测试仍使用文末的根命令。以下仅为已有 managed WSL 执行层的诊断用法：

```powershell
.\tools\wsl\run.ps1 -WorkspaceRoot $PWD.Path -DevArguments @(
  'exec', '--', 'env', 'PYTHONPATH=src', 'python',
  'tools/benchmarks/maneuver_preview.py', '--backend', 'native',
  '--flight-core', 'temp/build/linux/flight-core-v1/Release/libcde2_flight_core.so',
  '--repeats', '20', '--summary', '--output', 'temp/reports/native-preview.json'
)
```

同一入口可执行 `flight_scale.py --flight-core <artifact> --output temp/reports/scale.json`、
`dashboard_numeric.py --flight-core <artifact> --output temp/reports/dashboard.json`，
或 `native_sanitize.py`。Sanitizer 使用独立 `temp/build/linux/flight-core-sanitize`，
不会覆盖 Release 库或安装。诊断中的 `--backend python` 是显式参考路径，不是失败后的
自动回退；已安装运行时从受验证 payload 加载相邻共享库，构建/测试入口设置匹配的
`CDE2_FLIGHT_CORE`。不从其他 clone 或任意历史安装搜索共享库。

## 结论与选择

现成库能够覆盖积分、点质量引力、推力/质量流率、插值和轨道要素等基础功能。
在本次核对的库中，未发现能直接替换 CDE2 的 `CDE2TRK1` Rail、独立燃料账本、
RTN/VNB 方向曲线、精确事件边界、未来 revision 和隔离预测的完整组件。
这不等于这些物理功能没有高性能实现，而是基础数值能力和项目执行合同需要分开评估。

已采用 **现有 REBOUND C 内核 + C++ 批量数值适配层**：

- 保留 vendored IAS15；轨道要素优先复用 REBOUND 已有 C 函数。
- 对 Rail 线性插值和外部引力，先比较现成库适配与保持原公式的紧凑批量实现。
- 将持续燃烧的曲线、方向、质量查询和事件推进下沉到原生层，保持现有机动合同。
- 预测服务继续使用隔离进程；进程复用与序列化采用独立优化，不要求把服务整体重写。
- Fortran 作为同一 C ABI 下的数值内核备选，不同时维护两套权威执行引擎。

本计划遵守 [原生机动合同](native-maneuvers.md)、[运行时合同](runtime-protocol.md)
和 [构建测试合同](build-test.md)。三自由度、单位、力模型、插值阶数和事件语义均以当前合同为基线。

## 现成库核验

下表的“可用”表示查到了文档或源码实现，不表示已在本项目中完成编译、兼容测试或测速。
外部 `main/master/latest` 页面反映本次查询内容；实施时必须锁定具体提交和依赖，不能直接跟随上游最新版。

| 库或已有组件 | 已确认的能力 | CDE2 适配判断 | 建议 |
|---|---|---|---|
| REBOUND，C | IAS15、内部引力、`reb_orbit_from_particle_err` 轨道要素 | 当前已 vendored；`reb_orbit` 包含 a/e/角度/P/n/h/d/v/rhill 等。Dashboard 的空值、退化轨道及角度约定仍需映射 | 直接复用，增加批量调用层 |
| REBOUNDx，C | 自定义原生 force/operator、参数插值、多种附加力 | 当前已有源码；本地插值实现是自然三次样条，`modify_mass` 修改粒子引力质量，并非当前解析燃料账本 | 可复用扩展机制，不能直接用这两个功能替代 Rail 线性插值或燃料 |
| ASSIST，C | REBOUND IAS15 + JPL 星历外部引力、非引力项、积分步内输出插值 | 架构最接近；当前上游支持 JPL 二进制及 SPK。未发现直接支持 CDE2TRK1 的入口，天体集合、时间/单位、默认力项及 callback ownership 需要适配 | 保留为 JPL 直读方案和性能对照；不自动替换已采用 Rail |
| Tudat，C++ | 点质量引力、推力大小/方向、由推力得到质量流率 | 有可复用的低层函数和模型，但完整模型带环境、发动机、方向及时间缓存；需审查 IAS15 试探状态更新和质量语义 | 有限适配候选；不直接接管传播器 |
| Basilisk，C/C++ | 推力器、燃料箱、引力和航天器动力学 | `thrusterDynamicEffector` 明确不支持可变步长；`thrusterStateEffector` 支持，但引入一阶发动机响应状态及其状态管理体系 | 现阶段不直接接入；未来姿态/发动机建模时另评估 |
| Fortran Astrodynamics Toolkit，Fortran | 轨道转换、Lambert/Kepler、参考系、第三体引力等 | 有可复用算法；已核对的第三体函数是相对原点的差分加速度，且采用 km，与当前直接求和不能机械互换 | Fortran 方案的参考与候选组件 |
| GSL / Boost.Math，C / C++ | GSL 有线性插值；Boost 有多种高阶插值 | GSL 标量接口仍需批量封装及端点处理；样条替代线性会改变当前物理输入 | GSL 作为等价实现候选；首轮保持线性 |
| CSPICE，C | 星历查询和 `oscltx_c` 轨道要素 | 当前 Linux lock 已含 CSPICE/SpiceyPy；其单位、奇异状态和输出约定需要适配 | 轨道要素独立对照，星历工具继续复用 |
| heyoka / pykep，C++ 内核 | 编译后的 Taylor 传播、低推力动力学和优化相关能力 | 有高性能数值实现，但传播器与当前 IAS15 不同 | 本次不替换积分器；独立轨道优化需求时另评估 |
| orjson / Numba | 原生 JSON 编解码 / 编译 C 回调 | orjson 可减少序列化开销；Numba 可生成原生 callback，但对象、文件和 ABI 适配仍要做 | orjson 单独验证；Numba 仅作可选对照，不是现成机动库 |

资料依据：

- [REBOUND C 轨道要素示例](https://rebound.hanno-rein.de/c_examples/orbital_elements/)
  与本地 [rebound.h](../third_party/rebound/src/rebound.h)。
- [REBOUNDx C 扩展示例](https://reboundx.readthedocs.io/en/latest/c_examples.html)
  与本地 [interpolation.c](../third_party/reboundx/src/interpolation.c)、
  [modify_mass.c](../third_party/reboundx/src/modify_mass.c)。
- [ASSIST 项目及格式说明](https://github.com/matthewholman/assist)、
  [ASSIST API](https://raw.githubusercontent.com/matthewholman/assist/main/src/assist.h)、
  [ASSIST 步内输出插值](https://assist.readthedocs.io/en/latest/c_examples/interpolation/)。
- [Tudat 推力模型](https://docs.tudat.space/en/stable/user-guide/state-propagation/propagation-setup/translational/thrust-models.html)、
  [点质量引力接口](https://raw.githubusercontent.com/tudat-team/tudat/master/include/tudat/astro/gravitation/centralGravityModel.h)、
  [推力加速度实现](https://raw.githubusercontent.com/tudat-team/tudat/master/include/tudat/astro/propulsion/thrustAccelerationModel.h)。
- [Basilisk dynamic 推力模块](https://avslab.github.io/basilisk/Documentation/simulation/dynamics/Thrusters/thrusterDynamicEffector/thrusterDynamicEffector.html)、
  [state 推力模块](https://avslab.github.io/basilisk/Documentation/simulation/dynamics/Thrusters/thrusterStateEffector/thrusterStateEffector.html)。
- [Fortran Astrodynamics Toolkit](https://jacobwilliams.github.io/Fortran-Astrodynamics-Toolkit/)、
  [第三体引力源码](https://jacobwilliams.github.io/Fortran-Astrodynamics-Toolkit/sourcefile/gravity_module.f90.html)。
- [GSL 插值](https://www.gnu.org/software/gsl/doc/html/interp.html)、
  [Boost 三次插值](https://www.boost.org/doc/libs/1_86_0/libs/math/doc/html/math_toolkit/cardinal_cubic_b.html)。
- [CSPICE oscltx_c](https://naif.jpl.nasa.gov/pub/naif/toolkit_docs/C/cspice/oscltx_c.html)、
  [pykep 数值传播](https://esa.github.io/pykep/propagation.html)、
  [heyoka.py](https://bluescarni.github.io/heyoka.py/)。
- [orjson](https://github.com/ijl/orjson)、[Numba C 回调](https://numba.readthedocs.io/en/stable/user/cfunc.html)。

### 接入时不能忽略的差别

1. **ASSIST 不是任意 Rail 播放器。** 使用原始 JPL 星历代替已采用 Rail，会改变
   插值结果及数据来源。其太阳、行星等力项和 AU/day 时间单位需要明确配置与转换；
   当前 CDE2 的高频时间仍须保持相对秒。ASSIST 的 `assist_attach` 还会设置
   REBOUND 的附加力等回调，不能与 FlightDynamics/REBOUNDx 互相覆盖。
   依据：[初始化源码](https://raw.githubusercontent.com/matthewholman/assist/main/src/assist.c)。
2. **库的缓存不一定适合直接放进 IAS15。** 同一时刻可能出现不同试探位置和速度。
   Rail 源状态可以按时间缓存，但依赖飞船状态的引力、RTN/VNB 和推力方向不能只按时间缓存。
   Tudat `ThrustAcceleration::updateMembers` 的时间缓存和下层模型必须正确失效。
3. **质量有两种含义。** CDE2 动态飞船的 REBOUND 测试粒子质量保持零；干质量与燃料
   单独决定推力加速度。不能用 REBOUNDx 的 `modify_mass` 替代物理质量/燃料账本。
4. **插值阶数是物理行为的一部分。** 首轮保留每个位置/速度分量的现有线性插值，
   不能自动改成样条，也不能将插值速度改为位置插值的导数。
5. **FAT 第三体函数包含原点加速度扣除。** 当前外部引力是惯性场景中的直接求和；
   误用相对第三体公式会改变方程。复用时须匹配坐标系、软化项和退化输入行为。
6. **现成几何库也需要语义适配。** Eigen 的 quaternion slerp 用于旋转；当前机动
   曲线插值的是单位方向向量，反向向量必须报错，不能直接替换为四元数最短路径规则。
   依据：[Eigen 几何接口](https://eigen.tuxfamily.org/dox/group__TutorialGeometry.html)。

## 性能基线与未测部分

本次任务前的同会话诊断使用现有 [maneuver_preview.py](../tools/benchmarks/maneuver_preview.py)，
经 Windows managed WSL 入口运行 `--repeats 5`，REBOUND 报告版本 4.6.0。
以下为连续请求中位数，单位 ms；不是候选库的实测，也不是正式性能门禁。

| 场景 | 局部交互预览 | 正式完整预览 | 一次性进程完整预测对照，3 次 |
|---|---:|---:|---:|
| 地球单飞船，完整时域 3600 s | 7.5 | 10.7 | 116.3 |
| 地球单飞船三节点，完整时域 12000 s | 4.3 | 13.0 | 124.8 |
| 32 Rail 引力源单飞船，完整时域 3600 s | 37.7 | 405.0 | 494.3 |

Rail 正式预览的积分阶段中位数约 334.8 ms，外部引力回调约 320.3 ms；
每次运行的回调/积分耗时占比中位数约 95.8%。Rail 采样累计约 191.3 ms，
大量位于回调内部。上述计时有嵌套，不能相加或视为精确的独占 CPU 时间。

局部交互请求命中了计划前缀缓存；完整 Rail 预览输出 8448 个位置，地球场景为 512 个。
一次性进程对照包含启动、导入、缓存及通信差异，不是纯启动成本。
上述结果不能用来宣称库间加速比。多飞船持续燃烧、实际 Rail、Dashboard 和浏览器
端到端耗时尚需在 M0 补齐。

## 推荐原生边界

已新增独立的共享库目标 `cde2_flight_core`，按现有原生目录约定将代码放在
`src/native/jolt_consumer/flight_core/`。该目标与 JoltConsumer 分开编译、链接，
数值核心不依赖 Jolt 的碰撞实现。Python 适配器放在 `src/cde2/maneuvers/`，
原生/集成测试放在 `tests/native/`、`tests/integration/`，性能工具放在 `tools/benchmarks/`。
这些位置现已有实现和测试；下面保留各阶段设计要求，实际采用/未采用部分以上面的实施记录为准。

| 层 | 保留或迁移的职责 |
|---|---|
| Python 控制层 | JSON/schema 入口、预览 token、实例/context/revision 校验、计划存储、进程监督、TCP/WebSocket |
| C++ 数值与执行层 | Rail 采样、外部引力、推力和方向、纯函数质量查询、精确事件推进、批量状态与轨迹采样 |
| REBOUND C | 唯一轨道积分器 IAS15、普通场景内部引力、可复用轨道要素函数 |
| Jolt C++ | 继续负责权威接触与碰撞 |

C ABI 暴露有版本的 context/plan 及批量数组入口；完整 checkpoint 在原生推进内部管理。
Python 以 ctypes 调用控制与批量接口；原生 attach 函数直接设置 C 函数指针，
不能通过 Python 包装函数逐次转发力回调。仿真推进期间不创建 Python 对象、不获取
Python 状态、不在回调中解析 JSON。接口明确 `double`、长度、布局、所有权和有效期。

每个仿真实例独享执行 context 和可变 scratch；只读 Rail 数据可以受控复用。
多个仿真不可同时推进同一个 context。禁止跨 ABI 抛异常，回调错误写入 context，
在安全边界返回结构化错误并执行已有失败回滚语义。

## 分阶段实施

### M0：补齐基线和有限库验证

- 固定源码、REBOUND ABI、编译选项、CPU、线程数及数据身份；冷热启动分开报告。
- 覆盖 1/10/100/1000 动态体、1/32/128 引力源，单独测试无推力、脉冲和持续燃烧；
  组合按代表场景选取并设置超时，不要求跑完整笛卡尔积。
- 计划覆盖 1/32/128 段，推力/方向曲线覆盖 2/32/256 关键帧；区分积分调用、
  力评估次数、Rail 缓存命中、回调、采样、IPC、JSON、Dashboard 及浏览器延迟。
- 正式性能样本至少预热后 20 次，报告 median/p95/max 和独立运行间的波动。
- 在隔离诊断中比较 REBOUND 批量轨道要素、GSL 线性插值适配和原生均匀表采样；
  检查 Tudat 点质量/推力低层模型能否轻量接入，记录最小依赖闭包和状态缓存策略。
- 库保留标准：数值语义通过对照、力回调不回到 Python、无数据格式或积分器迁移、
  锁定后的构建可复现，并且端到端收益值得新增依赖。无法满足时记录原因，采用下面的等价实现。
- ASSIST 仅作为明确使用 JPL 数据的可选验证项，不下载未被 manifest 接纳的 kernel，
  不为验证而修改正式 Rail 的采用状态。

### M1：共享库、ABI 和恢复路径

- 接入现有 build/payload 管线，建立原生 context、错误接口、批量 buffer 和所有权。
- 使用 vendored REBOUND 同一构建的头文件及同一已加载共享库；检查版本和必要 ABI 信息。
  不把第二份 REBOUND 静态编进扩展后与 Python 内的仿真指针混用。
- attach/detach、复制、拓扑重建、checkpoint 恢复都重建正确回调；不能序列化裸指针。
- 首轮仍由 Python 驱动已有事件边界，验证一条原生力回调链，再逐步扩大边界。

### M2：Rail 插值与外部引力

- 以只读内存映射或有界帧缓存读取 CDE2TRK1；首轮保持原来的 clamp、单帧和末帧行为。
- 用一次索引计算得到线性权重，批量处理连续 `float64` 数据；保持
  `a + (b - a) * alpha` 的基线运算规则。参考天体查询、引力和输出采样共享同一时刻源状态。
- 引力源元数据只在构造/拓扑变更时整理；预留批量 source/target 数组和 scratch，
  每次力评估不分配堆对象。直接访问 REBOUND 粒子数组，完成累加后批量写回。
- 实时执行与预览/参考查询共用相同原生实现，消除当前两套 Python 引力循环。
- 只对 Rail 的零内部引力模型设置 `gravity=none`；所有积分器重置、恢复、脉冲、
  燃烧切换和失败回滚后恢复该模式。普通 REBOUND 场景保留真实内部引力。
- 先通过标量双精度版本，再评估 SIMD 和按动态体分工的 OpenMP。
  同一动态体的源求和次序先保持稳定；线程并行设置阈值，避免小场景调度成本。

### M3：持续推力、燃料、方向及事件推进

- 在计划提交/修订边界把段、关键帧和事件时刻编译成连续不可变数组；稳定 node ID
  与数组索引建立映射，输出仍保留原 ID。
- 为推力曲线预计算分段斜率和累计冲量。按段存储质量变化的前缀变换，
  正确保留脉冲火箭方程与有限燃烧的先后顺序；不能简单把所有质量损失相加。
- 任意时间的质量查询由计划前缀与当前段解析得到。段定位使用二分或可回退的游标，
  不假设 IAS15 试探时间总向前。只有接受的事件/推进边界更新权威燃料和执行历史。
- RTN/VNB、惯性向量、目标点和单位方向向量球面插值在原生层按当前试探状态计算；
  保留零向量、退化参考系、反向关键帧等错误行为。
- 先迁移纯力与质量查询，再迁移 `_due/_next_boundary/advance` 数值执行循环。
  token、用户确认和 revision 准入留在 Python；一个时刻只能有一份可变权威执行状态。
- checkpoint 包含积分器状态、燃料、已执行/已观察节点、待生效 revision 及事件状态。
  错误时恢复整组状态，不能只恢复位置速度。

### M4：预测进程与输出采样

- 编辑器 preview/reference、后台未来轨迹共同调用原生核心。
  将 `ManeuverFuture` 的一次性预测进程改为受监督的可复用进程，保留后台任务隔离，
  避免长后台任务占据交互预览唯一执行槽。
- 各进程保留独立可变仿真、只读 Rail 缓存和有界前缀缓存；继续保留最新等待需求、
  过期结果丢弃、协作预算、外层超时与后台回收。
- 一次原生调用完成一批推进/采样，以连续双精度数组输出；按稳定 ID、snapshot、
  context、revision 和完整物理状态验证缓存，不复用候选预览的积分终态作为正式起点。
- ASSIST 的 IAS15 步内输出插值可作为后续研究方向：仅在无不连续事件的区间使用，
  推力切换、脉冲、revision 和其他事件仍精确停步。首轮不全局关闭 `exact_finish_time`。

### M5：Dashboard 与传输

- 通过一次批量 C 调用复用 REBOUND 轨道要素函数，保持当前字段、角度范围、
  中心天体选择、空值和退化状态语义；用 CSPICE 与解析轨道作独立对照。
- Dashboard 引力估算可复用原生批量点质量核，保持它仅为显示诊断。
  优先保持既有更新频率，再依据测量减少相同数据的重复处理。
- 对 orjson 做协议对照，验证 UTF-8、bytes/str、整数键、非有限数及 NumPy 类型。
  它持有 GIL，不能把单次编码加快等同于线程并行。快照身份、token 签名和规范化哈希
  的序列化不随传输编码器一起替换。
- 继续复用现有 future binary 协议，减少中间列表和深拷贝；共享只读数组需明确生命周期，
  不能让后续推进覆写正在发送或展示的预测结果。保留公开接口要求的隔离副本。

## Fortran 备选实施方式

C++ 为首选，原因是现有 C/C++ 工具链、REBOUND C 结构与回调、原生资源生命周期更易统一。
不能仅凭语言推断 Fortran 会更快；现有 lock 中的 `libgfortran` 运行库也不代表已安装 Fortran 编译器。

若 M0 或 M2 的相同数据/精度基准证明 Fortran 内核更适合：

1. 保留 C++ 的 Rail I/O、REBOUND 适配和执行状态管理；Fortran 实现无副作用的
   `rail_sample_batch`、`gravity_batch`、`thrust_batch` 和曲线/方向计算。
2. 使用 `ISO_C_BINDING`、`BIND(C)`、`real(c_double)` 和明确的值/引用参数；
   C++ 保持 REBOUND 结构封装，Fortran 只接收有长度与布局约定的数值数组。
3. 显式处理 C/Fortran 的行列存储次序、索引和数组 stride；禁止隐式临时拷贝进入力评估循环。
   context/scratch 由调用方持有，避免可变 `SAVE` 全局状态和并发串扰。
4. 锁定 Fortran 编译器及运行库，纳入 managed WSL 工具链、共享库依赖验证和 immutable payload。
   CMake 的 Fortran 目标继续由同一个 `cde2.ps1 build` 驱动，不新增 bootstrap 路径。
5. 通过相同的数值/性能验收后只选定一套生产数值实现；另一套作为有界诊断参考，
   不在运行失败时自动切换引擎或重放已执行机动。

互操作依据：[GNU Fortran C 互操作](https://gcc.gnu.org/onlinedocs/gfortran/Interoperability-with-C.html)、
[可互操作过程与参数](https://gcc.gnu.org/onlinedocs/gfortran/Interoperable-Subroutines-and-Functions.html)。

## 验收、构建与发布

### 数值与行为验收

- Rail：边界/单帧/首末帧、非单调试探时间、同一时刻重复调用、软化、相同坐标、
  单位 cm/m/km、引力源与动态体数量变化。浮点容差须依据 M0 与已有数值合同固定，
  不通过放宽 IAS15 精度或改变插值来获得性能收益。
- 机动：无推力、脉冲、有限燃烧、方向关键帧、同刻相邻事件、未来 revision、取消、
  失败回滚、燃料耗尽、计划前缀查询及退化参考系。
- 继续满足地球轨道一小时预览/实际执行误差 < 0.1 m、速度误差 < 1e-4 m/s；
  其他场景补充旧/新实现及解析解对照，不能把旧实现本身视为全部真值。
- 保留真实 REBOUND/Rail TCP、浏览器机动流程、预测进程崩溃隔离，以及 100 次
  preview/commit/execution 周期；没有旧进程、句柄、缓存或回调的持续泄漏。
- 可用原生 sanitizer 检查句柄/内存生命周期；所有诊断均通过文档的 managed WSL 入口。

### 性能验收

M0 固定比较场景和统计方法，再据此评审切换。建议初始目标为：32 源 Rail 场景
完整预览中位耗时至少降低 50%，p95 同向改善，小型普通 REBOUND 场景无可重复的显著回退。
本轮完整 Rail 预览已超过该目标，实测范围与限制见上文。多动态体、复杂持续燃烧与 Dashboard
分别报告收益，不能只用单个回调 microbenchmark 代替完整预览和实时链路。

### 接入现有命令和身份机制

- Windows 仅编辑源码、操作 Git 和运行根入口；Linux 编译/测试仍由 managed WSL 完成。
- 扩展 [dev.py](../tools/build/dev.py) 的原生构建、工具链指纹和产物验证；
  扩展 [install_payload.py](../tools/runtime/install_payload.py) 安装并验证共享库及依赖。
- 当前 [source_digest.py](../tools/build/source_digest.py) 仅将
  `src/native/jolt_consumer/` 纳入原生 runtime inputs；拟议目录位于该前缀内。
  若实施时另设目录，须同步更新目录约定、source/runtime identity、release 文件集合和合同测试。
- 新库/头文件/编译选项/REBOUND ABI 进入 runtime identity；路径从已验证安装及参数发现，
  不硬编码源码、Conda、WSL 用户或工作站路径。共享库加载只接受匹配的 immutable payload。
- 依赖采用 vendored 固定提交或 Linux 精确 lock，保留 upstream attribution/license。
  REBOUND、REBOUNDx 仍分两次按顺序安装；原生扩展在同一 ABI 确定后构建/组装。
- 每个可运行实现阶段均须执行 Windows 公共门禁：

```powershell
.\cde2.ps1 doctor
.\cde2.ps1 build -Config Release
.\cde2.ps1 test -Config Release
```

涉及预测进程/运行时编排的阶段另外验证 `start -NoBrowser`、`Ctrl+C` 和幂等 `stop`。
迁移回退通过已验证版本和显式选择完成；任何失败都不得自动改变物理后端、正式 Rail 或已执行历史。

本次交付包含运行时代码、构建/安装集成、对照测试和诊断工具；须通过公共 Release 门禁，
不能以文档检查、内部诊断或 sanitizer 代替完整测试。
