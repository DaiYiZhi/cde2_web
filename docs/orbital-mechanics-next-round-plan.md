# 下一轮轨道优化研究与实验计划

原始计划日期：2026-10-07（Asia/Shanghai）。最近复核：2026-10-15；执行状态更新：2026-10-15。

**本轮先用[更可信的轨道验证程序](orbital-validation.md)建立可解释的基线：修正未测
精度却显示通过、配置不控制真实时长的问题，扩展独立参考、联合规模和长期压力。
Nightly 已完成后，下一步先修订测试契约与精度矩阵，再决定 Dashboard 调度或原生
引力内核的下一项优化。**

用户选择日常/隔夜分层，允许 2–8 小时长测；新长期场景先记录误差，不虚构新的
工程精度门槛。旧 H1/H2/H3 与分组终点结果、性能采用状态保持各自报告的边界，
新验证不回写历史失败，也不自动启用 H3。
2026-10-13 至 14 的验证收尾：Standard、补充 custom profile 与完整 Nightly
均已完成，Nightly 为 44/44 场景、正确性全通过，见[验收与误差记录](orbital-validation-results.md)
及外部[完整 Nightly 性能报告](D:/Code/cde2_runtime/temp/reports/orbital-validation-rerun-20261013-1791897585531/performance-report.md)。
Nightly 把三个需要先处理的边界固定下来：实际采用的 3600 s 间隔 linear Rail 对
CSPICE 的位置误差达到 Earth 9.98 km、Mimas 1859 km；30 Hz 开放输入只有 1 个
完整结果在接收时仍是最新 revision；浏览器的 494/831 ms 只来自最后请求且包含
WebSocket 重连，不能当作 p95。下一项先定义用途/天体的精度预算、节点密度候选、
新鲜度指标和稳定连接浏览器夹具，再按分层瓶颈择 Dashboard 或原生引力内核；不把
这些测量自动变成默认策略更改。

2026-10-14 执行更新：R0-前置的第一批测试契约已经实现并通过 Release 根 gate。
service 现在逐 revision 记录新鲜度、版本年龄、首块/完整结果分布和 settle；新增
闭环输入 case。浏览器把稳定连接与主动重连分开；128/1024 船和 8192 点容量保留
完整输出，同时对固定船/时刻执行 34 点 heyoka 精度哨兵。Standard 复验为 27/27
完成，correctness 全通过，`accuracy_certified=false` 仍保留。报告见
[R0 复验记录](orbital-validation-results.md#2026-10-14-r0-前置实现与-standard-复验)。
这些改动修订测量和 profile。2026-10-15 又完成同一批 4096 个 CSPICE 时刻、
3600/1800/900 s linear/Hermite 的质量—成本矩阵，详见
[矩阵结果](orbital-validation-results.md#2026-10-15-rail-节点密度插值质量与成本矩阵)。
Hermite 900 s 最差 Phobos 位置仍约 48.8 m，同节点 warm 预测 p50 比 linear 高
6.3%–13.9%，没有步数收益；生产默认、Rail、积分器与 H3 保持原状态。
最终补充验收进一步确认：30 Hz 重负载的 420 个完整结果中仅 1 个仍为最新；
闭环 30 s 完成 431 次。三个容量场景均保留全量输出及 34 个实际参考时刻，误差图
不再给未抽查时刻填零。最终完整根 gate 为 572 pytest、76 Playwright、3 Jolt TCP
通过，见[最终 R0 记录](orbital-validation-results.md#2026-10-15-最终-r0-补充验收与门禁)。
完整依据、安装身份和独立正确性事项见
[H1–H3 结果复核](orbital-mechanics-h1-h3-review.md)。2026-10-11 的复核只更新计划。

2026-10-12 执行更新：[分组共同终点合同修复](orbital-mechanics-grouped-endpoint.md)
已完成，范围限于既有 independent Rail/IAS15 入口的实际终点及分组事务合同。
20 项新增定向回归、Release build 与本轮完整根 gate 通过。H3 默认关闭，默认
路径原冻结护栏未决项及 a7f349… 性能采用对照继续保留。本轮结束，未自动启动生产
优化；Nightly 暴露的测试口径修订和精度候选进入下一轮的前置项。

2026-10-11 执行更新：[H3 机动窗口专门化](orbital-mechanics-h3.md)已完成实现、
配对研究和工程收尾；数值逐位一致，最终完整工程 gate 通过，但完整请求性能及
默认路径冻结护栏未达出口，保持实验关闭。既有分组时间边界问题的历史复现和
当时未修复状态见该报告；当前独立修复见上述记录。不将微区间减少当成端到端加速。

2026-10-08 执行更新：用户单独选定的跨领域 **H1、H2** 已完成进一步研究、实施和
完整验收，见 [H1：轨迹依赖与跨请求复用](orbital-mechanics-h1.md)与
[H2：分块保留与消费者边界物化](orbital-mechanics-h2.md)。H2 以 H1 为基线，
六个服务性能场景通过。2026-10-09 的
[同请求浏览器配对](orbital-mechanics-h2-browser.md)进一步测得 Earth/Rail7 完整
帧边界 median 改善 27.34%/34.46%；Rail7 warm 首显仅改善 2.65 ms，参考查询后
首次首显反而慢 13.85 ms。结论限于固定快照和 SwiftShader/rAF 代理终点，不能
推广为全部 live/GPU 体验。下列 R 系列保留设计细节，执行优先级以本次复核为准。

扩展研究：[从其他领域重新思考轨道优化](orbital-mechanics-cross-domain-research.md)
把候选范围延伸到增量数据库、编译器、几何查询、信号处理与实时系统；该文是
探索池，供重新选择研究方向，不表示下面的实验已经实施或必须先做完。

H1 完成分支复用与 H2 消费者边界物化已采用；本轮不重复实现或重复计算它们的
收益。接受步系数交付、共享内存、手写汇编和远场展开仍需各自的成本证据。
以下尚未执行项目的门槛是建议预先冻结的目标；既有 H1/H2/H3 出口以各自报告
为准，不能用本页新计划回写更改。论文中的加速比不是 CDE2 的性能预测。

## 1. 2026-10-07 的研究起点（历史）

原始研究时在 Windows PowerShell 核实源码/Git 根；当时工作树已有 P4–P6
相关改动，全部保留。当时只读 `cde2.ps1 version` 返回 Release runtime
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

上述耗时是历史报告记录，本次没有重测。P6 是原始研究基线；H1/H2 采用后的
后续对照应使用第 3 节的新身份规则，保留 P0–P6 旧报告及其失败结论。

原始研究的 Windows 查询 CPU 为 Intel Core Ultra 7 255H、16 个逻辑处理器。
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
降低 Python 对象数、传输字节和重复几何重建。H1/H2 已完成其中的保留/物化
部分；系数 wire 与几何重建还没有实施，优先级受最新浏览器成本证据约束。

物理误差、Rail 误差、显示误差仍独立验收；展示端的重采样不能用于碰撞权威、
机动确认或正式物理 reference。Jolt、REBOUND/IAS15 与用户确认的职责不变。

## 3. 更新后的实验顺序与出口

最后通过性能采用出口的 H1+H2 C 安装是
`a7f349c4ef4888607ad96d81994e8448355ba19d0f5570ee96fcfda5c77a99bb`。
2026-10-11 当前安装是
`f8b22c846b114ea2bcc46db02b8dbc6abaea63162cd7a65661c4fced8d9a6802`：
H3 默认关闭、完整工程 gate 有通过记录，但默认路径冻结性能护栏未通过。
后续若从当前代码继续，报告增量收益时仍保留 a7f349… 的采用对照，不能仅把
f8b22… 换成新基线来消除旧失败。本次不切换安装或回滚代码。

分组终点一个 ULP 的合同冲突是独立正确性事项，2026-10-12
[窄修复及验收](orbital-mechanics-grouped-endpoint.md)已完成；现有复现与原失败
见复核记录。H3 性能未决未因该正确性修复关闭。

| 顺序 | 实验 | 优先级与依赖 | 建议预先冻结的成功条件 |
| --- | --- | --- | --- |
| 前置质量项（已完成） | 分组共同终点合同修复 | 独立正确性修复，本轮验收通过；H3 默认护栏未决记录保留 | 实际接受状态、精确共同时间、事件左右侧、轨迹覆盖和恢复/回滚合同通过；完整根 gate 通过 |
| R0-前置 | Nightly 结果收口与测试契约修订 | 已完成 Nightly 后必须先补齐；不改生产代码 | 把开放输入的 freshness、浏览器重连、稳定连接、冷/热启动和重复块样本分开；大规模场景加入抽样精度哨兵；Rail 候选固定节点/插值/误差矩阵 |
| R0 主体 | 同请求互斥计时与调度关联 | R0-前置完成后；复用已完成的 H2 浏览器夹具 | 拆安全转换/编码/字节计费/入队及 Worker/Vue/帧等待，保留首次与缓存未命中对照；不得相加包含区间 |
| R1 主体 | 不可变块保留至消费者边界 | 已由 H2 C 完成并采用 | 原六场景冻结出口已通过，保留服务与浏览器两种独立结论，不重做该项 |
| R1 后续 + H9 | Dashboard 交付或浏览器调度的窄改动 | R0-前置与 R0 定位后一次只选一个环节；新二进制/几何协议条件启动 | 新候选完整显示 p95 目标降低至少 20%；首显/输入响应按预先冻结护栏，完整数值与显示语义保持 |
| R2a + H4 | Rail 标量 sqrt、布局与跨飞船 SIMD | 条件主线；只针对需要真实积分的原生重负载 | 冻结的完整数值任务目标 median 降低 20%，至少 10% 才值得采用；p95 不退化 |
| R2b | 成功路径不反序列化检查点 | checkpoint 占数值总耗时至少 15% 才启动 | 完整数值任务 median 至少降低 10%；成功/失败事务合同全部保留 |
| R3 / H8 | 接受步系数展示协议 | 后置；编码/字节量足以抵消新协议成本才启动 | 新能力路径大预览字节至少降低 70%、可见轨迹完成 p95 至少降低 25%；全部显示/事件预算通过 |
| 条件项 | 保活取消、共享内存、粗分组、Chebyshev、PGO | 分别由测量触发 | 每项独立登记目标；只有主线通过而仍存在对应瓶颈时继续 |

每项对照未包含该项的安装，并保留已采用 H1+H2 C 的组合对照；P6 仅用于明确
复现的历史累计比较，不把不同夹具的百分比相加。H3 机动分派专门化停止扩展，
不列为 R2a 的必经步骤。新候选未达出口就保留失败，不要求全部实现。
本页目标仅用于尚未冻结的新实验，不能回写修改 P4/P5/H1/H2/H3 的出口。

交付后续先用 H2 浏览器 Earth/Rail7 8192 点同请求夹具；R2a 原生规模候选仍包含
`rail-128-ships`，先独立确认真实计算占比。新夹具、绝对护栏和预算在测候选前
冻结，不能根据结果挑选样本。R0 决定是否开展某项实验，不用于事后删失败场景。

### R0：让计时能够指导取舍

已完成的 H2 service 与 browser 层测量直接复用，不从零重跑整套矩阵。先分析
两个浏览器主场景，区分 warm、reference/setup 后首次与真正冷启动；另加一个
参数编辑导致未命中的对照。核对探针开销，按 request/revision/sequence 关联
互斥同步区间、队列等待与呈现机会；累计等待不能当作排他的关键路径占比。

数值候选继续保留 [P0 profile](../tools/benchmarks/orbital_p0.json) 的四类误差
预算与原冻结语义；原生规模、困难轨道、高 epoch 等性能扩展仅在对应假设需要时
启动。旧 profile 不改，完整工程 gate 也不由小性能矩阵替代。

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

### R0-前置：把 Nightly 暴露的测试缺口变成可复现指标（首批已完成）

Nightly 的 44 个场景已经足以暴露容量、淘汰、长期资源和 Rail 精度现象，但它还
不能直接回答“候选是否让用户体验变快”。本次已落实 service 新鲜度、stable/
reconnect 拆分、容量哨兵和 Rail 矩阵；多块浏览器分布及更长资源对照仍待完成。
本轮不启动汇编、SIMD 或共享内存候选：

1. **开放输入的最新结果契约。** 保留 2/10/30 Hz 开放输入作为压力场景，但同时
   记录每个 revision 的 `first_chunk`、`final`、`final_is_latest`、结果年龄、
   superseded/stale/cancel 原因、停止输入后的 settle time 和连续最新结果比例。
   另加一个闭环编辑场景（收到最新结果后才发下一次编辑），将“服务产能”与“只
   显示最新结果的合并策略”分开。30 Hz 的 386 个完整结果不能再单独作为最新预览
   的 p95；`latest_final=1` 必须单列为饱和/新鲜度信号。
2. **浏览器分布与连接状态。** stable WebSocket、主动重连、慢消费者分别作为
   三种 fixture；每种做预注册的 AB/BA 块和多次输入，逐请求记录首有效几何、完整
   几何、Vue/Worker/rAF 标记。重连只用于故障恢复验收，不能混入稳定连接的性能
   基线；单次最后请求只作诊断观察。
3. **大规模场景的精度哨兵。** 128/1024 艘船和 8192 点场景继续测容量，但在
   固定的船、源、端点、近遇点和非网格时间上抽样，与已核验的 CSPICE/heyoka/
   mpmath 参考比较位置、速度、事件边界和燃料。这样可以防止“全量没有 oracle”
   掩盖规模相关错误，同时不把百万行全量对照的成本混进吞吐数字。
   当前已落地并复验的是固定第一艘船、34 个稀疏时刻（含两端）的独立参考；
   未抽查的船和时刻不作通过声明。更多代表性船和联合机动事件仍需对应场景。
4. **Rail 质量—成本矩阵与长期资源。** 3600/1800/900 s linear/Hermite 矩阵
   已完成，28 天体共享 4096 个 CSPICE 查询时刻，query、force、IAS15 接受/拒绝步
   分层保留；没有形成默认切换依据。2 h soak 继续作为回归基线，再增加 6–8 h
   或分段可恢复长测，包含缓存填满、驱逐、worker 重启和空闲 drain，记录 RSS/PSS、
   分配器台阶、FD、队列和最终回落。自然 GC 下保留峰值，不把回落一次解释成“无泄漏”。

R0-前置首批的产物是冻结 profile、输入摘要、每个 case 的原始 JSONL、指标定义和
一份“哪些数字可以用于 A/B 采用”的报告；Standard 复验与 Rail 矩阵已完成。
稳定浏览器多块分布和 6–8 小时资源对照仍未完成。本轮不改变 Rail、积分器、H3
开关或服务调度，也不构成性能采用结论。

### R1：已采用的物化消除与尚待定位的下游成本

H2 C 已实现本节最初的主体设计，详见 [H2 报告](orbital-mechanics-h2.md)。当前入口：

- [trajectory_blocks.py](../src/cde2/maneuvers/trajectory_blocks.py) 保存不可变数值块与封存元数据。
- [service.py](../src/cde2/maneuvers/service.py) 以 `retain_blocks=True` 接收；缓存保留
  `SealedPrediction`，分块消费者只物化未发范围；旧 JSON/结果查询仍返回独立完整列表。
- [delivery.py](../src/cde2/maneuvers/delivery.py) 已避免服务路径终态重新拼接数组。
- [server.py](../src/cde2/dashboard/server.py) 的 `broadcast` 仍组合执行安全转换、
  JSON 编码、UTF-8 字节计费和入队；这里是新的窄测量入口。
- [浏览器夹具](../tools/benchmarks/orbital_h2_browser.mjs) 已有输入、消息、geometry
  与 rAF 标记，但 Vue flush 和跨线程等待仍需进一步拆分。

下一项先保持现有协议，从已定位的一个环节减少重复工作。安全转换的 NaN/Inf
语义、消息字节上限、可靠结果顺序、事件屏障、revision/确认资格必须保留。
可以合并内部发布/绘制，但不能丢掉仍属当前结果的轨迹块或越过可靠消息屏障。

只有同请求证据显示编码、复制或几何成本值得承担协议变化时，才进入下面的
二进制/几何候选。当前约 46–49 ms 的 geometry 到下一 rAF 间隔不是可直接删除的
固定等待，真实 GPU 与浏览器调度需要单独验证。

若互斥测量显示实际进程传输/复制仍超过 service 完整返回的 25%，再比较“连续二进制 Pipe”与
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
  的 `buildViewerFrame` 仍遍历历史/future 并分配线段。将动态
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

2026-10-11 调整：这是未命中缓存、原生重负载的条件主线。H3 的 Rail/burn
插桩对比支持进一步筛选引力成本，尚未证明 `pow` 占主导或向量化有完整请求收益。
当前浏览器 warm 命中轨迹缓存、没有积分，不能作为本节的收益场景。

[flight_core.cpp](../src/native/jolt_consumer/flight_core/flight_core.cpp) 的 Rail
加速度循环位于 `forces` 与独立的 `detailed_forces`，对源与飞船计算 `std::pow(r2, -0.5)`，再形成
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

1. **身份与测量。** 按第 3 节保留 H1+H2 C 采用对照，冻结当轮安装及 profile/脚本/源摘要。基线、单项候选、
   最终组合独立进程，关闭诊断测性能，另开诊断归因；记录 cold、warm、CPU/affinity、
   电源/线程环境与实际工作量。不得用不同源数/实体数/输出数的残差作归因。
2. **预注册样本。** 建议每个版本每场景 8 个 AB/BA 平衡块、每块 25 次 warm，
   共 200 次；cold 独列，浏览器 stable/reconnect fixture 另冻结。报告每块与总体
   median/p95/max、按块重采样的区间及异常；开放输入另报 freshness、settle 和
   latest-final 比例，不能只报所有 completed 的延迟。诊断阶段只做能区分假设的小
   矩阵；因新改动或明确测量问题复验时，预先限定范围、保留首测和原门槛。H3 原
   失败不因本页更新而重开；不反复测到出现通过值，不用新批次更慢的基线放宽旧
   绝对上限。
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
   worker 崩溃、缓存驱逐、shared buffer 生命周期、未知 capability。RSS/PSS 必须
   在缓存填满、驱逐、重启和空闲 drain 后长期观察；2 h 结果只能是回归基线，不能
   拿一次峰值或一次回落证明无泄漏。大规模负载至少保留固定精度哨兵。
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

下一步先完成 R0-前置和 R0 补充，先用稳定连接、多块分布、最新结果新鲜度和 Rail
质量—成本矩阵建立可用基线，再只推进一个已定位的交付/调度小实验。原生 R2a 和
R2b/R3 必须等 Rail 力成本占比与规模精度哨兵有证据后按各自条件启动。每个实验
交付：可重放夹具、独立正确性证据、成对性能原始样本、失败记录、采用/拒绝结论。
复杂路径没有可复现净收益就收尾，避免持续维护无收益分支。最后报告相对本轮采用
对照的组合效果；P6 的历史累计比较须重新保证同口径，不把论文数字或局部内核吞吐
当成用户最终得到的加速。

## 6. 计划更新的核验边界

2026-10-07 完成原始研究；2026-10-11 核对 H1/H2/H3 报告、7 份原始 JSON 的
摘要和 SHA-256、H3 最终 gate 日志、当前安装身份和相关源码后更新计划，证据
索引见 [复核记录](orbital-mechanics-h1-h3-review.md)。本次仅修改文档，检查 diff、
链接和指令一致性，没有改运行代码、构建配置或采用数据，没有因本计划复核而重复
Release gate。2026-10-13/14 的完整 Nightly 由独立任务执行，源码前后摘要、HEAD
和安装选择一致；本次据其结果更新测试契约与实验顺序。后续实现须按第 5 节取得
当轮证据。
