# 下一轮轨道优化研究与实验计划

原始计划日期：2026-10-07（Asia/Shanghai）。当日状态：研究与计划完成，实验尚未实施。

2026-10-08 执行更新：用户单独选定的跨领域 **H1、H2** 已完成进一步研究、实施和
完整验收，见 [H1：轨迹依赖与跨请求复用](orbital-mechanics-h1.md)与
[H2：分块保留与消费者边界物化](orbital-mechanics-h2.md)。H2 以 H1 为基线，
六个服务性能场景通过；尚未测得配对浏览器端到端收益。本文保留原始 R 系列计划，
这些结果不表示下面的全部实验已按原建议顺序执行。

扩展研究：[从其他领域重新思考轨道优化](orbital-mechanics-cross-domain-research.md)
把候选范围延伸到增量数据库、编译器、几何查询、信号处理与实时系统；该文是
探索池，供重新选择研究方向，不表示下面的实验已经实施或必须先做完。

建议本轮以**端到端交付成本、原生 Rail 热循环**为两条主线，把**接受步系数交付**
作为高潜力探索。先用同一工作负载建立成本分解，再决定是否投入共享内存、手写
汇编、Chebyshev Rail 或粗粒度分组。以下门槛是建议预先冻结的实验目标，不是
已经取得的收益；论文中的加速比也不是 CDE2 的性能预测。

## 1. 已核实的起点

本次在 Windows PowerShell 核实源码/Git 根为当前 checkout；工作树已有 P4–P6
相关改动，全部保留。只读 `cde2.ps1 version` 返回 Release runtime
`b81d93cd5f2d1dced7b704c14d1693bb7cdea8b3daab44a54172a3dd75cba394`，
与 [P6 收尾报告](orbital-mechanics-optimization-report.md) 相符。版本查询只确认
安装记录身份，不等于本次重新跑过性能或完整性门禁。

| 证据 | 对下一轮的影响 |
| --- | --- |
| P6 数值 Earth/8192 点 median 3.871 ms；Rail/128 艘 16.030 ms；Rail/32 源 1.845 ms | 输出点驱动积分的主要浪费已消除，不能再把接受步采样作为新优化 |
| P6 service/7 源/8192 点首结果 20.560 ms、完整 269.250 ms、完整 p95 288.966 ms | 交付和组装值得优先剖析；这些值与 Earth 数值场景不同，不能相减归因 |
| `orbital_p2.py` 的 service 测量还含 poll、JSON 编码与基准消费端组装 | “worker IPC”历史表不是纯 IPC 时间，也不是浏览器完成时间 |
| P5 顺序分组在 16/128 艘和混合场景分别慢约 3.841/4.445/3.829 倍 | 先降低每组固定成本并测困难轨道占比，不能直接加线程期待翻盘 |
| P4 Hermite 插值单次求值成本增加，没有足够积分收益抵消 | 更光滑/更精确与更快要分别立项和验收 |
| vendored REBOUND 为 4.6.0；IAS15 已包含 PRS23 并默认采用 | 2024 年步长论文已在现有技术栈内，不能重新计为新收益 |

上述耗时是历史报告记录，本次没有重测。后续对照以 P6 为新基线，保留 P0–P6
旧报告及其失败结论；不继续用 P3 前的慢版本证明下一轮的收益。

当前 Windows 查询 CPU 为 Intel Core Ultra 7 255H、16 个逻辑处理器。
[Intel 200H 官方资料](https://edc.intel.com/content/www/tw/zh/design/products-and-solutions/processors-and-chipsets/core-ultra-200h-and-200u-series-processors-datasheet-volume-1-of-2/intel-advanced-vector-extensions-2-intel-avx2/)
列有 AVX2；这不是 WSL 进程可用指令的现场检测。实现前仍须在 managed WSL
记录 CPU flags/OS 向量状态支持、编译器和实际生成指令；先考虑 FP64 AVX2
四路计算，不把 AVX-512 当本机默认前提。

## 2. 研究给出的新思路

### 2.1 新论文与适用边界

| 文献 | 已核实的内容 | CDE2 的采用判断 |
| --- | --- | --- |
| Dagli & Rein，2026-09-21，[A Very Fast Symplectic Integrator for Planetary Systems: WHFast512 in x86 Assembly](https://arxiv.org/abs/2609.25339)；[全文](https://arxiv.org/html/2609.25339v1) | 汇编、寄存器驻留、减少分支；特定太阳系长时积分较标准 WHFast 超过 8 倍 | 借鉴小内核布局与反汇编指导优化；不能将其收益移植到 IAS15。新预印本的结果限于作者测试 |
| Cassese、Rice、Lu，2025-09-23，[A High-Precision, Differentiable Code for Solar System Ephemerides](https://arxiv.org/abs/2509.19549)（jorbit） | JAX 实现的可微轨道工具；按所需时域提取 Chebyshev 系数并组织为数组 | 借鉴星历系数数据路径和灵敏度研究；不迁移积分权威到 JAX，也不把角精度换算成未经验证的米级预算 |
| Holman 等，2025-06-02，[Sorcha: Optimized Solar System Ephemeris Generation](https://arxiv.org/abs/2506.02140) | 针对大规模巡天，避免逐目标逐曝光的全量搜索，利用分级筛选与空间索引 | 启发按实际可见对象/显示需求组织昂贵工作；当前几十至百艘飞船不直接引入其巡天索引系统 |
| Pham、Rein、Spiegel，2024-01-05，[A new timestep criterion for N-body simulations](https://arxiv.org/abs/2401.02849) | 利用加速度、jerk、snap 估计时间尺度，改善有限精度下的步长选择 | 已包含于 PRS23；本轮用于核对算法身份与高 epoch/近地点测试，不再立重复实现任务 |
| Holman 等，2023，[ASSIST: An Ephemeris-Quality Test Particle Integrator](https://arxiv.org/abs/2303.16246) | 以 REBOUND/IAS15 在预先给定星历场中积分测试粒子，包含变分方程 | 支持当前 Rail + IAS15 方向；参考外力导数实现与独立数值验证思路，不能直接比较不同力模型的误差 |
| 2025-10，[Ephemeris and Almanac Design for Lunar Navigation Satellites](https://arxiv.org/abs/2510.25161) | 月球导航星历中研究 Chebyshev/Fourier 表示 | 作为系数压缩的扩展阅读；专用轨道拟合不是通用机动/近遇的现成加速器 |

论文与官方页面检索截至 2026-10-07；没有声称穷尽这一时期全部研究。

WHFast512 的[当前官方教程](https://rebound.hanno-rein.de/ipython_examples/WHFast512/)
明确列出 AVX-512、至多 9 粒子、不支持测试/变分粒子等限制，和本项目工作负载
明显不同。其近似倒平方根用于特定行星相互摄动；CDE2 Rail 可能承担主要引力，
且外部源不会获得反作用更新，不能套用同一舍入误差论证。仍以严格 FP64
sqrt/div 作为第一组实验；长期误差不能只看一次力计算的相对误差。

本地 4.6.0 与上游 5.x 之间还存在粒子身份、积分器接口等变化，见
[REBOUND changelog](https://rebound.hanno-rein.de/changelog/)。本轮采用窄改动，
不为取得汇编实现而整体升级 vendored 包、破坏现有 C ABI/快照/observer。

### 2.2 最值得改变的计算表示

P3 已做到“积分一次、采样很多点”。还可以继续问：这些点是否必须全部变成
Python 对象、在进程间复制、在浏览器再次转换？平滑轨迹本来是少量接受步的
多项式。把它保持为连续数组，进一步把已封存的段交给展示端求值，可能同时
降低 Python 对象数、传输字节和重复几何重建。这是本轮最值得探索的结构变化。

物理误差、Rail 误差、显示误差仍独立验收；展示端的重采样不能用于碰撞权威、
机动确认或正式物理 reference。Jolt、REBOUND/IAS15 与用户确认的职责不变。

## 3. 实验顺序与出口

| 顺序 | 实验 | 优先级与依赖 | 建议预先冻结的成功条件 |
| --- | --- | --- | --- |
| R0 | 同场景分层测量与基线 | 必做；后续实验的共同入口 | 能区分原生计算、对象物化、IPC、JSON、浏览器成本，并留存原始样本与身份 |
| R1 | 连续数组保留至真正的协议边界 | 第一主线 | P6 同口径大预览完整返回 median 至少降低 30%、p95 至少降低 20%；旧客户端仍正确 |
| R1 后续 | preview/reference 二进制、轨迹几何按版本更新 | JSON/几何在 R0 中占浏览器总延迟至少 20% 时逐项启动 | 各项浏览器完整显示 p95 至少降低 20%；首可见结果与输入响应不退化 |
| R2a | Rail 标量 sqrt 与跨飞船 SIMD | 第二主线；先过力计算占比筛选 | 冻结的原生重场景目标 median 降低 20%，至少 10% 才值得采用；p95 不退化 |
| R2b | 成功路径不反序列化检查点 | checkpoint 占数值总耗时至少 15% 才启动 | 完整数值任务 median 至少降低 10%；成功/失败事务合同全部保留 |
| R3 | 接受步系数展示协议 | R1 后的小规模探索 | 新能力路径大预览字节至少降低 70%、可见轨迹完成 p95 至少降低 25%；全部显示/事件预算通过 |
| 条件项 | 保活取消、共享内存、粗分组、Chebyshev、PGO | 分别由测量触发 | 每项独立登记目标；只有主线通过而仍存在对应瓶颈时继续 |

每个实验单独对照未包含它的候选，再对最终组合与 P6 比较，不把百分比相加。
R1/R2 未达性能出口即保留失败记录、停止默认推广；不要求把表中所有候选全部实现。
下列更严格目标仅用于新实验，不能回写修改 P4/P5 的冻结出口。

R1 主目标固定为 P6 service 的 7 源/8192 点，R2a 主目标固定为
`rail-128-ships`，其余冻结场景全部作回归守护。R2b/R3 的新夹具在 R0 结束时
封存精确参数与预算，候选运行后不能再挑选更有利的样本。R0 成本占比决定是否
开展某项实验，不能用于事后删掉失败场景。

### R0：让计时能够指导取舍

复用 [P0 profile](../tools/benchmarks/orbital_p0.json) 的全部冻结场景和四类
误差预算，另增本轮专用 profile；旧 profile 不改。保留 64/256/1024/8192 点、
1/16/128 艘、1/32 源、混合困难轨道、事件/燃料/revision/high epoch。

对同一快照、源数、实体数、输出数，建立三条互不替代的测量链：

1. 原生/`calculate`：恢复、完整检查点、Rail 求值、力回调、IAS15 接受/拒绝步、
   轨迹段保存、显示采样、连续数组组装。
2. service：提交、队列等待、worker 计算、编码/发送、父进程接收/组装、终态
   转列表、缓存复制、JSON 编码；保留原 P2 harness 的总耗时作同口径指标。
3. 浏览器：请求至首个有效可见轨迹、请求至完整轨迹显示、解码/拼块/几何/绘制；
   用浏览器本地时钟测端到端，跨进程以 request/revision ID 关联各自持续时间，
   不直接相减 Windows 与 WSL 的不同计时器读数。

计时区间有包含关系时给出树形关系或 exclusive 时间，不能把 integrate 和包含
它的 batch 时间相加。报告实际发送/接收字节、数组/list 对象数、复制字节、
缓存命中/失效、取消到退出延迟、steady-state RSS 与峰值。

新增故障/体验夹具：固定频率连续拖动，取消后马上新请求，旧 generation 延迟到达，
旧 JSON 客户端重连，慢消费者，事件密集轨道，长时循环与缓存驱逐。先精确冻结
操作频率、持续时间、镜头和可见对象，避免候选随性能结果改变负载。

先做 Amdahl 筛选：若热点占比为 f、局部提速为 s，整体上限是
`1 / ((1 - f) + f / s)`。例如热点仅占 10%，即便变为零耗时也最多约 1.11 倍。
这是数学上限示例，不是当前热点占比。每个复杂候选先证明端到端存在值得回收的
成本；只有微基准变快，不足以推进。

本机过去 VTune 曾受 WSL ptrace 限制，见 [P0](orbital-mechanics-p0.md)。先用
已有窄计数器与分层计时；perf/VTune 可用则补采样和 PMU，不为分析自动修改系统
安全策略。缺失硬件计数器时明确证据限制，不把源码中的 `pow` 直接称作实测热点。

### R1：避免反复物化完整轨迹

源码入口（行号以本次审查快照为准）：

- [service.py](../src/cde2/maneuvers/service.py)：`poll` 的分块 JSON 转换，终态
  `trajectory_lists`，以及 `_remember` 的 deepcopy；约第 321、374–378、95 行。
- [preview.py](../src/cde2/maneuvers/preview.py)：worker 的增量块、封存结果、前缀缓存。
- [delivery.py](../src/cde2/maneuvers/delivery.py)：约第 161、176 行的逐块
  `tobytes` 封存与终态重新 `tobytes/join`；评估保留一次封存的块，按需建立完整视图。
- [future_wire.py](../src/cde2/runtime/future_wire.py)：已有连续数组二进制编码。
- [orbital_p2.py](../tools/benchmarks/orbital_p2.py)：约第 57–98 行的 service 计时边界。

先建立一种拥有独立生命周期的、封存后不可写的连续 Float64 结果对象。
缓存保存该对象与小型元数据；对真正需要完整 JSON 的边界才构造列表。分块客户端
终态保留清单和确认所需内容，按能力协商避免重复附加完整点集。旧客户端请求完整
结果时仍须返回完整数据，不能通过少交付数据伪造旧合同下的加速。

这需要显式调整当前缓存复制合同，不能简单删除 deepcopy 并暴露可变别名。
调用方不得改写共享数组；工作区继续写入前必须完成所有权分离。对象、缓存与
重连结果有可测的字节上限，按字节管理比仅按条数更能控制大预览内存。

验收逐值/逐位保留 Float64、实体序、事件左右状态、完整点数和燃料/历史；注入
调用方修改、缓存驱逐、worker 退出、重连与终结清单不完整，验证结果不会被改写或
提前确认。取消/revision 的结果身份规则不能弱化。

若物化/复制合计占 service 完整返回不足 20%，结束大重构，转到真正占比最高的
环节。若 R1 后实际进程传输/复制仍超过 25%，再比较“连续二进制 Pipe”与
“共享内存槽 + 小型控制消息”，不要只因 NumPy 数组大就先引入共享内存。

共享内存必须有发布后只读语义、slot generation、确认后复用、长度/形状/摘要
验证、明确的 close/unlink 所有者，以及崩溃/取消/超时清理；小消息保留简单路径。
[Python 3.11 官方接口](https://docs.python.org/3.11/library/multiprocessing.shared_memory.html)
可支持这类传输，但页面功能不意味着现有 worker 已满足生命周期合同。不得在
3.11 方案里使用后来版本才增加的参数。此实验仍保持预测进程隔离。

在共享内存/系数协议之前，还有两项更小的交付实验，分别计量：

- **preview/reference 的 Float64 二进制能力。** `future_trails` 已有二进制，
  机动预览/参考仍经过 JSON 块和浏览器对象转换。比较相同查询点/事件/终结清单下
  的 JSON 与 Float64 buffer；沿用 request/generation/sequence/coverage，补齐
  能力协商与未知版本拒绝。浏览器已支持 ArrayBuffer transferable，复用现有层。
- **按版本更新轨迹几何。** [streamStore.worker.ts](../src/frontend/src/workers/streamStore.worker.ts)
  的 `buildViewerFrame`（约第 1375 行）仍遍历历史/future 并分配线段。将动态
  body 更新与未变轨迹分开；轨迹窗口、参考系、focus origin、缩放、目录、事件变化
  明确失效。已有 [trajectoryChunks.ts](../src/frontend/src/domain/trajectoryChunks.ts)
  的惰性视图和 [maneuverProjection.ts](../src/frontend/src/domain/maneuverProjection.ts)
  的缓存继续复用，不能把它们重新算作新增优化。固定镜头与移动参考系各自验收。

当前 `pickle` protocol 5 仍使用内嵌 buffer；单改协议号不会获得跨进程零复制。
带外传输须显式连接 producer/consumer 与 buffer 生命周期，见
[PEP 574](https://peps.python.org/pep-0574/)。二进制 wire 与共享内存是两个实验，
不可合并后把收益全部归给 IPC。共享内存的只读保证也不能只靠 NumPy 的
`writeable=False`，必须处理仍持有可写映射的生产者。

### R2a：严格 FP64 的 SIMD，再决定是否写汇编

[flight_core.cpp](../src/native/jolt_consumer/flight_core/flight_core.cpp) 的 Rail
加速度循环约第 95–106 行，对源与飞船计算 `std::pow(r2, -0.5)`，再形成
`inv * inv * inv`。这提供了一个窄且可撤回的实验点。

标量替换先做最小探针；只有 Rail 力在目标数值任务中占至少 20%，且探针/机器码
分析支持足够的局部收益，才投入 SoA/SIMD 重构。20% 的占比本身不保证有净收益。

逐项实验，不一次混改：

1. 检查现有 Release 反汇编和向量化报告，确认编译器实际生成的代码；比较
   `pow(r2, -.5)` 与 `1.0 / sqrt(r2)`。保留零距离/非有限输入的既有处理。
2. 给 callback 使用的小块位置/加速度 scratch 做 SoA 或 AoSoA，跨四艘飞船
   执行 AVX2 FP64 sqrt/div。每条 lane 独立计算一艘飞船，维持该飞船的源求和
   顺序，避免第一步就用跨源水平归约改变加法次序。
3. 小规模用标量，适合规模使用向量核；阈值由冻结规模阶梯决定，包含 1/3/4/5、
   16、128 艘和奇数尾部。打包、scatter、dispatch 的耗时全部计入。
4. 只有反汇编显示仍有明显溢出到栈、不必要加载或分支，并且 microbenchmark
   证明可回收时，才为一个叶函数写汇编；保留 C++ 标量/向量 reference 和运行时
   指令检测。手写汇编还须比 intrinsics 的完整任务有至少 5% 稳定收益才采用。

`1/sqrt` 与 `pow` 不保证逐位相同；保持源求和顺序也不等于保证全轨迹逐位一致。
严格数据移动实验应逐位相同，数学实现变化则走原四类预算、独立 reference、
preview/live、事件账本验证，单独记录差异及步数变化。

[CMakeLists.txt](../src/native/jolt_consumer/flight_core/CMakeLists.txt) 当前明确
`-fno-fast-math -ffp-contract=off`。不全局打开 fast-math/FMA，不改 IAS15
补偿求和、epsilon 或物理终点。近似 rsqrt、FMA 是后续独立数值实验，不能混入
“纯布局优化”；尤其 AVX2 与论文的 AVX-512 rsqrt14 不是同一指令能力。

若显示采样本身才是原生热点，可先做一个风险更窄的备选：按接受步分段遍历单调
时间数组、一次加载系数并跨多个查询时间做 Horner，乱序查询保留原入口。保持
精确端点/事件侧优先规则和有界 staging，不删除失败时输出不变的保护。其总任务
median 至少改善 10% 才采用；这项不能与引力 SIMD 的收益混记。

数值扩展测试先在保守静态二体系统检查更长时间的相位/能量误差及有符号漂移，
再检查移动 Rail/有推力场景的独立真值与业务状态。外部时变场/有推力系统不能
用“能量应守恒”当作通用验收。CPU 支持检测、标量 fallback、尾部、对齐及异常
输入都必须覆盖；不可发布仅能在本机 `-march=native` 下运行的未标记构建。

### R2b：成功时只保存完整检查点字节

[rebound.c](../third_party/rebound/src/rebound.c) 的 `reb_simulation_copy`（约
429–447 行）经过序列化再反序列化。[flight_core.cpp](../src/native/jolt_consumer/flight_core/flight_core.cpp)
每个推进事务使用完整 simulation copy 建检查点。

假设：正常成功路径只需要一份可恢复状态，并不需要立即得到一个可运行的副本。
比较“保存完整二进制字节，失败时才恢复对象”与当前 copy。保留完整 IAS15 历史、
补偿量和全部事务状态；不是只拷位置/速度，也不是删除检查点。

先审计 REBOUND 内存序列化 API、函数指针恢复、额外上下文/组状态、轨迹暂存、
燃料/revision 的实际所有权，以及 OOM/恢复失败的现有行为。序列化 blob 不会
自动包含所有外层 C++/Python 状态；新流程必须保留原有共同事务。

失败注入包括创建检查点、力回调、轨迹分配、积分失败与恢复失败，要求失败后
完整恢复或保持明确不可继续的错误状态，不发布部分轨迹/账本。成功路径必须
证明不改变采样/步数/结果；记录失败恢复延迟的变化。若占比不足或异常复杂度
显著增加，终止此项。它是条件候选，不预设为 P1/P3 检查点设计有误。

### R3：把已接受轨迹段交付给展示端

[trajectory.h](../src/native/jolt_consumer/flight_core/trajectory.h) 已封存每步每体
42 个 double（起点、补偿项、系数、精确终点），但当前 C ABI 未提供系数导出。
可新增独立能力版本，逐封存窗口导出自有不可变 buffer；不能把内部 vector 指针
交给生命周期更长的消费者。继续保留 16 MiB sealed + 16 MiB staged 上限，并
另行限定外层累计交付/缓存；不能为了传完整时域而无限延长 native 缓存。

粗略体积模型，B 为动态体数、S 为接受步数、N 为输出时刻数：

```text
当前 preview 数组的数值主体 ≈ N × (48 B + 8) bytes
直接携带现有段结构         ≈ S × (336 B + 24) bytes
```

这里 B 是体数变量，bytes 是单位。忽略协议头、实体映射、事件等开销时，交叉点
约为 N/S > 6.4–7。以 B=1、S=33、N=8192 仅作算例，分别约 448 KiB 与
11.6 KiB；约 38.6 倍是**理想数值主体体积比**，不是 CDE2 已实现的压缩或加速。
64 点、事件密集/近遇导致 S 很大时，系数路径可能更大，需按实际体积选择表示。
现有 future 二进制只带 t/xyz，不能用上述含速度的 preview 体积冒充它的基线。

首个原型只支持一个动态体的平滑无事件展示，先在浏览器复现与 native sampler
完全相同的固定查询时刻，再扩展事件/混合 Rail，最后才研究自适应点数：

- 浏览器以 Float64 求值、保留坐标/时间基准；在既有渲染精度边界处理 GPU 数据。
  显示细分可按屏幕误差和物理弦误差双重预算，正式 reference 仍在隔离 IAS15 中。
  高阶曲线不能只检查弦中点就声称全段误差合格；须使用经过验证的区间界/细分
  策略，并以独立密集查询验证高曲率、近遇、缩放及参考系变化。
- 事件必须独立保存左/右状态、节点/revision 与覆盖范围，不能跨脉冲画一条平滑线。
- Rail 天体在当前采样中走 `rail->selected`，不由 IAS15 段代表；需另封存已采用
  Rail 插值段或保留它们的采样，不能假设所有返回实体都有 IAS15 系数。
- capability、段 schema、采样/数值策略、源摘要、实体序、时间基准均进入身份；
  验证有限值、长度、覆盖、重叠/乱序/缺失、取消/revision、缓存与终结清单。
- 旧 JSON/点协议继续完整可用；“新能力路径变快”与“旧路径变快”分别汇报。

若浏览器求值/细分抵消传输收益，或事件复杂度超过本轮预算，保留原型结论并停止。
先做 CPU/JS 展示端原型，不把主引力计算搬到 WebGPU。

## 4. 条件候选与暂缓方向

| 方向 | 何时值得启动 | 必须避免的误判 |
| --- | --- | --- |
| 协作取消、保活 worker | 拖动夹具证明 terminate/spawn 与前缀缓存丢失主导延迟 | 取消已有实现；新内容是安全边界退出后保活。旧 generation 不得进入新结果，超时仍可终止隔离 worker |
| 精确前缀缓存细化 | 高频编辑重算大段未变前缀且已有 4 项缓存命中率低 | 已有 prefix cache 不能重复算新功能；先找失效原因，身份必须含状态、计划前缀、Rail、策略/后端与revision |
| PGO/LTO、布局/分支优化 | native CPU 时间足够大，严格浮点下仍可改善 | 用未参与训练的场景验收；记录 compiler/profile/flags 摘要进入身份。遵循 [GCC 官方选项](https://gcc.gnu.org/onlinedocs/gcc/Optimize-Options.html)，不靠 fast-math 取得收益 |
| 2–4 个粗分组 | 少数困难轨道拖慢大量平滑轨道，且 R2b 等先降低每组成本 | 独立性不代表应一艘一组；共享的是只读 Rail 系数，不能用不同时间的近似值代替力求值；仍在共同边界事务提交 |
| Chebyshev Rail | 真实 Rail 插值/数据访问/结点导致的拒步被证明是热点，或另有明确精度需求 | 先测 query、force、accepted/rejected；光滑表示不是天然更快，P4 失败仍有效 |
| 一阶灵敏度的拖动预估 | R1–R3 后精确重算仍无法满足交互体验，且常为固定事件拓扑的小参数变化 | 默认仅未确认的显示预估，fresh 精确预览后才能执行；不能把线性近似当 commit 依据 |

Chebyshev 研究应先消费受验证的原始系数/构造可追溯候选，按
[NAIF SPK Required Reading](https://naif.jpl.nasa.gov/pub/naif/toolkit_docs/C/req/spk.html)
区分 Type 2（位置系数及求导速度）、Type 3（位置/速度独立系数）、中心/参考系、
时间基准、覆盖和段优先级；不可把不同 SPK 段当统一数组直接拼接。使用 CSPICE
在结点内外、反向查询和覆盖边界独立核验。保持 raw manifest 校验及候选→明确
采用事务；生成不等于采用，不能改写当前正式 Rail。

灵敏度研究还缺实际外力导数：vendored REBOUND 有变分接口，但 CDE2 原生 Rail
力循环当前把 `sim->N` 条目作为物理坐标，分组路径拒绝 `N_var`。不能简单调用
`add_variation()` 就宣称正确；须补 Rail/推力/质量相关 Jacobian、事件跳跃及
耗尽时间变化，冻结适用域并实测误差。对于廉价精确积分，维护这些导数可能得不偿失。
理论背景见 Rein & Tamayo，2016，
[Second-order variational equations for N-body simulations](https://arxiv.org/abs/1603.03424)。

本轮暂缓 GPU 主积分、Barnes–Hut/FMM、全局 fast-math、放宽 IAS15 精度阈值、神经网络
替代物理、整体更换积分器。现有 Rail 是“有限外部源 × 测试飞船”，不是默认的
大规模全耦合 N² 问题；GPU/树方法须先有规模交叉点证据。未来千艘以上批量独立
轨道可另立吞吐目标，不能用批处理吞吐替代单次交互时延。

## 5. 统一验收与停止规则

1. **身份与测量。** 冻结 P6 安装及本轮 profile/脚本/源摘要。基线、单项候选、
   最终组合独立进程，关闭诊断测性能，另开诊断归因；记录 cold、warm、CPU/affinity、
   电源/线程环境与实际工作量。不得用不同源数/实体数/输出数的残差作归因。
2. **预注册样本。** 建议每个版本每场景 8 个 AB/BA 平衡块、每块 25 次 warm，
   共 200 次；cold 独列，浏览器夹具另冻结。报告每块与总体 median/p95/max、
   按块重采样的区间及异常。噪声触发时整组成对复测，保留首测；至多追加两轮，
   仍不确定则标为未证明，不反复测到出现通过值。
3. **性能护栏。** 各主线按第 3 节目标验收；轻场景 median/p95 回归最多 10%。
   R0 将本轮绝对 p95 上限冻结为 `max(1.25 × baseline p95, baseline p95 + 5 ms)`；
   候选不能重算上限。原有数值/协议合同不变的完整链保留同口径对照，新 capability
   或新显示质量档位另报。非目标重场景同样最多 10% 回归且满足冻结绝对上限。
   首结果/首可见轨迹、输入响应不得因完整返回变快而显著变慢：对应 median/p95
   同样最多 10% 回归。明确要求“不退化”的目标项采用不大于基线的门槛。
4. **数值正确性。** 纯数据移动/缓存改变要求逐位相同。数学内核/表示变化保留
   原 P0 四类预算、独立 Kepler/CSPICE reference、preview/live 与燃料/revision；
   不把“与旧实现很近”作为独立真值。新增工况必须在实验前定义误差预算。
5. **完整性。** 测试反向/随机查询、精确端点、事件两侧、取消、乱序/重复/缺失块、
   worker 崩溃、缓存驱逐、shared buffer 生命周期、未知 capability。RSS 必须在
   缓存填满后长期观察，不能拿一次峰值证明无泄漏。
6. **工程门禁。** 有代码/测试/配置改动时，从 Windows 唯一源码根执行下面完整
   gate；managed sync/build/test 期间源码稳定。直接微基准不替代 gate，且全部
   Python/Node/native 执行走文档规定的 managed WSL 诊断路径。

```powershell
.\cde2.ps1 doctor
.\cde2.ps1 build -Config Release
.\cde2.ps1 test -Config Release
```

Playwright、真实 Jolt TCP、原生机动完整验收（含 100 次 preview/commit/execution
循环）缺失/跳过即失败。涉及运行编排时另做 `start -NoBrowser`、真实 Ctrl+C 和
幂等 `stop`。产物/报告保存在 managed ignored/external temp；不编辑 shadow、
immutable installation 或 manifest，不自动采用新 Rail，不触碰历史燃料/执行记录。

首轮实施应完成 R0，并依据结果推进 R1 与 R2a 的最小实验；只有测量支持时才启动
R2b/R3 或条件项。每个实验交付：可重放夹具、独立正确性证据、成对性能原始样本、
失败记录、采用/拒绝结论。复杂路径没有可复现净收益就收尾，避免持续维护无收益
分支。最后报告以 P6 为基线说明最终组合效果，不把论文数字或局部内核吞吐当成
用户最终得到的加速。

## 6. 本次计划交付的核验边界

本次仅新增此计划文档：核对了源码根、工作树、P6 报告/验证索引、安装版本、
相关源码及论文/官方资料；进行文档 diff、链接与指令一致性检查。没有修改运行
代码、构建配置、采用数据，也没有执行新的性能实验或重复运行 Release gate。
后续实验必须按本页第 5 节重新取得当轮证据。
