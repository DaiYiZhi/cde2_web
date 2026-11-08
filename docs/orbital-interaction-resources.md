# 交互限频与浏览器资源归属：0.2 执行报告

执行日期：2026-10-22 至 23（Asia/Shanghai）。对应
[下一轮计划第 0.2 节](orbital-mechanics-next-round-plan.md#02-2026-10-22交互限频与浏览器资源归属)。

本轮交付有界浏览器观测器、两对短相位诊断和默认版本资源归属证据。**调度候选未实施，
正式调度 A/B 未启动**：有界观测器下，两次独立完成的默认 25 轮进程仍超过原资源上限，
触发预登记停止条件。50 轮有界运行通过，保留这一反向证据；结果不支持“每轮持续泄漏”
或“修复观测器即可解决全部资源问题”。原大轨迹候选仍未采用。

## 1. 冻结范围与证据身份

- 默认 A：`e5074ac6d86a760305fae427ab753d1dfd683ab424c72d883ed9483a0fe52500`。
- 旧 B：`71e6b24fdce8daeadd6dc735e35e7b59614d7522c2ff6f6a499bdab777f9fe24`，仅用于短诊断，
  不用新观测器重新裁决[旧候选失败](orbital-large-delivery.md)。
- Rail：`CDE2TRK2 / hermite-v1 / 120 s`，353,212,532 bytes，
  SHA-256 `f80351e2f79694e71ad87c4f87a192eb360ba5b3d6bdcfd54fa2e8a79278a020`。
- Chromium `149.0.7827.55`，headless，1600×1100，二进制 SHA-256
  `2d18db9d8608b052b6a552ee00ec1e830f93692e928b65ecc67d693bd33fe801`。
- 资源护栏仍为未强制 GC 的 JS heap ≤512 MiB、DOM ≤50,000；worker RSS/PSS/HWM
  ≤768 MiB、FD ≤64，service drain RSS ≤1536 MiB。GC 后数据只用于归属。
- 生产调度、封存、协议、Worker 生命周期、IAS15、H3、正式 Rail 和 Operator 配置均不修改。
  派生 Rail 缓存关闭；不发送 `maneuver.commit/update`。

[初始身份](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/initial.json)、
[执行预登记](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/execution-registration-v1.json)
保存源码/安装/夹具 hash、顺序、输入相位、资源门槛及“两个独立完成的有界进程超限即停止”规则。
计时与采样期间源码固定；后续堆快照读取器只改变离线分析，不改变冻结测量夹具。

## 2. 有界观测器修复

[观测器](../tools/benchmarks/orbital_browser_observer.mjs)从交付夹具独立出来。
每个计时端点完成后，先把完整原始记录（包括路径字符串）追加到外部 `observer.jsonl`，
成功后才确认释放浏览器引用。Node 汇总保存路径 SHA-256 和字符数，浏览器保留在途请求及
尚未完成的 rAF 回调。commands/edits/frames 只删除已导出的前缀，新到事件继续保留。
`last` 在 bounded 模式只持有 row/kind，不再持有完整 preview packet。

普通 ACK、queued 和 chunk 不作为请求完成；只有 final、明确失败或兼容的完整响应才能退休。
这也修复了原探针对非 queued/progress ACK 过早标记终态的问题。只释放 `__rail` 自有引用，
没有清产品 store、轨迹或投影缓存。两项 Playwright 回归覆盖在途/rAF 保留、原子确认、
导出期间新事件、1000 次退休和 ACK 非终态。

默认资源运行中的 legacy 是同版探针的旧保留策略对照，保留 rows/commands/edits/full packet，
**不是原历史探针的逐字节复现**。原始探针另存为
[observer-original.mjs](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/observer-original.mjs)。
legacy 在 5/25/50 轮分别积累 66/306/608 条请求记录，路径字符约 208/1039/2077 万
（精确值 2,083,136 / 10,388,800 / 20,769,344）。bounded 每次 drain 前最多
3 rows、6 commands、8 edits、131,104 路径字符；最终全部导出，未丢失 request ID。
完整采样和被后续 revision 覆盖、没有首帧的请求都留在 JSONL/trace 中。

## 3. 同请求交互相位诊断

顺序 AB、BA，四个独立进程，每相位每进程 6 次。每版每相位 12 次；合计 220 个选定
端点、110 对相同请求合同，物理指纹和投影路径全部一致。详细诊断开启，CPU profile 关闭。
表中单位 ms，输入到首显指最新 revision 的 geometry 后首个 rAF，**不是 GPU 实际呈现时间**。
p50/p95 直接从逐请求区间汇总，小样本 p95 在这里等于最大值，不能作为正式采用结论。

| 输入场景 | A 输入→发送 p50/p95 | B 输入→发送 p50/p95 | A 输入→首显 p50/p95 | B 输入→首显 p50/p95 |
| --- | ---: | ---: | ---: | ---: |
| 静默 ≥150 ms 后首交互 | 0.80 / 1.00 | 0.80 / 1.00 | 93.30 / 141.00 | 102.60 / 139.70 |
| confirm 派发后目标 +40 ms | 54.85 / 60.50 | 58.25 / 62.70 | 124.30 / 164.70 | 139.70 / 170.40 |
| confirm 完整显示后立即输入 | 4.30 / 4.50 | 4.35 / 31.00 | 67.60 / 71.20 | 68.20 / 114.10 |
| 12 次、目标 30 Hz 连续输入的最后 revision | 32.75 / 102.70 | 80.70 / 102.80 | 121.90 / 191.40 | 149.00 / 211.90 |
| 12 次快速 end/begin 的最后 revision | 1810.45 / 1975.90 | 1933.85 / 2076.30 | 1905.00 / 2097.30 | 2029.05 / 2164.80 |

目标 +40 ms 受主线程执行及 begin 调用影响，实际前次派发→输入 p50 为 A 48.20、B 43.40，
p95 为 57.30、51.40；不能把它称作精确等相位。A 有 4/12 输入仍 busy，B 为 0/12，均保留。
完整显示后输入的偏移 p50 两版均约 4.90 ms，busy 均为零。静默、30 Hz 和快速切手势的
全部命令/输入/接收/revision/目的见原始 trace。

快速切手势的 24 个最新显示结果**全部实际来自 confirm**，不能改记成 interactive 或删掉
约两秒的等待；end 后已经可确认，记录 `settle_reused`，不人为再造一次请求。
这暴露了当前目的切换与 busy 排队的等待，不能用一次发送时钟改动承诺解决。

发送后的成本也单独保留。例如目标 +40 ms 场景中，发送→首显 p50/p95 为 A 68.95/113.10、
B 80.35/115.20。下表是同请求互不重叠的分段，分位数之间不能相加或相减：

| 场景 / 版本 | 发送→首个主线程数据 p50/p95 | 主线程数据→首 geometry p50/p95 | geometry→rAF p50/p95 |
| --- | ---: | ---: | ---: |
| +40 ms / A | 9.35 / 21.30 | 42.35 / 50.90 | 16.10 / 51.90 |
| +40 ms / B | 9.30 / 25.70 | 39.60 / 52.30 | 38.50 / 52.60 |
| 完整显示后 / A | 14.20 / 19.10 | 32.70 / 36.40 | 16.15 / 17.20 |
| 完整显示后 / B | 13.90 / 16.40 | 32.20 / 36.40 | 16.55 / 50.20 |

共有时钟的跨目的等待可复现，但发送后 geometry/rAF 仍有显著成本。此诊断不能撤销旧 B
的 interactive 失败，也不证明“拆时钟必能通过首显 p95 门槛”。

证据：[完整相位报告](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/phases-v1/report.json)、
[逐块分析](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/phases-v1/analysis.json)、
[逐请求汇总](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/phase-aggregate.json)、
[busy 与实际输入偏移](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/phase-context.json)。

## 4. 默认 A 的原始资源与回收归属

5/25/50 轮均为独立进程，L/B、B/L、L/B 顺序，每轮保留正常 256 点交互和 8192 点大输出。
有效完整配对分别 46、226、451，共 723 对，物理与投影指纹全部一致。以下数据取大输出后
idle；先记录原样，再导出/释放观测器，最后独立强制 GC。普通阶段均未超过原门槛。

| 轮数 / 观测器 | 原样 heap MiB / DOM | 导出释放后 heap MiB | 诊断 GC 后 heap MiB / DOM | 原样护栏 |
| --- | ---: | ---: | ---: | --- |
| 5 / legacy | 520.57 / 44,577 | 506.64 | 242.92 / 4,892 | heap 超限 |
| 5 / bounded | 493.87 / 37,460 | 494.04 | 242.95 / 4,892 | 通过 |
| 25 / bounded，完整替换对 | 553.28 / 41,895 | 553.39 | 275.26 / 4,892 | heap 超限 |
| 25 / legacy，完整替换对 | 635.12 / 49,889 | 628.71 | 275.21 / 4,892 | heap 超限 |
| 50 / legacy | 608.57 / 49,648 | 611.58 | 275.30 / 4,892 | heap 超限 |
| 50 / bounded | 340.43 / 9,111 | 340.55 | 275.35 / 4,892 | 通过 |
| 25 / bounded，原中断对内已完成的单进程 | 644.09 / 53,063 | 644.20 | 275.26 / 4,892 | heap、DOM 超限 |

最后一行不进入 723 对统计。原 25 legacy 进程浏览器关闭、清理收到 SIGHUP，只有 189 条
样本，故整个 25 对被排除，随后一次性替换完整 B/L 对。原 25 bounded 是完整成功退出、
全部 226 个选定端点和 306 个请求均保留的独立进程，其资源失败不能随配对排除被抹去。
接受的配对集合只有一次 bounded 超限，分析文件的 `bounded_default_repeatedly_exceeds=false`
保留原值。预登记停止条件按**独立完成进程**计数；原 25 bounded 与替换 25 bounded
提供两次负面证据，故停止正式调度 A/B。没有拼接半对，也没有重跑已完成批次挑选通过。

50 bounded 原样通过，GC 后 25/50 又接近；可见原始峰值受分配与 GC 时机影响，不能据此
声称无界增长。释放观测器不会同步释放 V8 内存，释放后数值短暂增加也不能解释成修复失败。
worker 峰值 RSS/PSS/HWM 分别不超过 47,372/33,026/68,988 KiB，FD≤9；service drain
RSS 最大约 290.21 MiB。各进程一个 WebSocket，cache 文件零，全部正常完成进程的服务和
native workers 已退出；原中断进程仍按失败记录。

证据：[接受的完整资源对](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/resources-resume-v2/report.json)、
[资源分析](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/resources-resume-v2/analysis.json)、
[恢复登记](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/resources-resume-v2/resume-registration.json)、
[原中断批次](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/resources-v1/report.json)、
[独立负面证据验证](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/excluded-pair-complete-25-bounded-analysis.json)、
[停止决定](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/disposition.json)。

## 5. 保留路径与具体处理结论

另做一对固定 5 轮所有权运行，在释放前/后分别取快照。快照本身触发 GC，因此与上节原始
护栏分开。legacy 的 66 条历史记录及完整 last packet 在释放前仍存在，之后均为零；
`path_sha_input` 属性边从 48 条变成零。有界 5/50 轮释放后也均为零。

实际路径区分如下：

- **观测器历史路径**：`Window → __rail → rows → request_id → path_sha_input → ExternalStringData`。
  已修复这条自有保留链，不能把外部字符串 backing store 只按 JS 字符串包装对象大小计算。
  独立 5 轮 legacy 快照的 48 条属性边指向 28 个不同字符串：包装对象 1,456 bytes，外部
  存储 732,176 bytes，共约 0.70 MiB 可达存储，可能共享。释放前/后整个快照 self size
  为 249.58/248.62 MiB；同期 JSHeapUsedSize 为 243.22/242.96 MiB，二者口径不同。
  这不支持把原来数百 MiB 的峰值都归因于历史路径，也不能反推旧 585/826 MiB 的占比。
- **产品当前轨迹**：Vue/Pinia 状态中的 preview/reference 保有 `trajectory_chunks`，它们在
  观测器释放后仍存在。不能为了缩小数字删除用户仍在显示的轨迹。
  5/50 轮快照均有 470 条 `tracks_m` 和 470 条 `velocities_m_s` 属性边、2 条
  `trajectory_chunks` 边；number self size 均约 94.63 MiB。属性边数量包含块/包装层，
  不是预测版本数；该短序列没有表现出随轮数线性增加的轨迹属性数。
- **产品冻结标记表**：`#app → _vnode → type → setup → context → yn → WeakSet → table`。
  同一生产安装中，5 轮快照为 33,554,452 bytes，50 轮为 67,108,884 bytes。它是 WeakSet
  内部表自身的存储；弱键不是强保留历史轨迹的证据，也不能把该表直接叫作泄漏。
  [安装产物映射](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/ownership-resume-integrity.json)
  验证 minified `yn` 对应递归冻结函数。该 32 MiB 容量差与 GC 后总量约 32.39 MiB 的差值
  接近；这是容量保留线索，不能解释全部原样分配峰值。
- **DOM 与工具句柄**：原始 DOM 大量回落到 4,892；DevTools `InjectedScript → window/document`
  也出现在最短根路径中。经过工具根的路径不等于工具独占对象；需要看后续产品/观测器边。
  临时 SVG 构建/reconcile 与快照中的存活 DOM 分开解释。
  5/50 轮快照的 `detachedness=2` 节点均为 238；其中有标签名的元素均为 8，示例根路径
  指向纹理 canvas 和模板。部分 Blink 节点只显示为 InternalNode，不能把这 8 个当作全部
  detached DOM，或把 GC 前后全部差额精确分配给临时 SVG。

离线读取器使用流式数值表和临时 memory map 读取约 1.1 GiB 的快照，不把完整 JSON
展开成大量 Python 整数对象。最短非 weak 引用路径包含 V8 internal/ephemeron 边，
**不是 dominator retained size**；共享字符串和产品轨迹的可达存储不能相加。
早期 `heap-*.json` 只统计字符串包装对象；补充外部存储的 `heap-*-v2.json` 为最终离线归属。
原始快照从未修改，离线任务中断只重读同一快照，不重跑性能采样。

后续范围收敛为：优先针对 `freezeManeuverSnapshot` 的逐对象冻结标记表，提出一个保持
不可变合同、缩短标记存储生命周期的候选，独立验证原始 512 MiB/50,000 护栏；当前轨迹
表示另列观察项，不同批修改。同时保留
分配期峰值与 GC 时机证据。不得直接复活旧封存候选、清产品缓存或在计时里强制 GC。
资源收口之后才重新评估 interactive 专用发送时钟与快速手势的 busy/目的切换。

[独立所有权报告](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/ownership-v1/report.json)、
[释放与 GC 阶段](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/ownership-v1/analysis.json)、
[释放前引用路径](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/heap-legacy-before-v2.json)、
[释放后引用路径](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/heap-legacy-after-v2.json)、
[5 轮有界快照分析](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/heap-bounded-5-v2.json)、
[50 轮有界快照分析](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/heap-bounded-50-v2.json)。
方法解释参考 [Chrome 内存诊断](https://developer.chrome.com/docs/devtools/memory-problems)及
[CDP HeapProfiler](https://chromedevtools.github.io/devtools-protocol/tot/HeapProfiler/)。

## 6. 实现、验证与边界

实现位于 [observer](../tools/benchmarks/orbital_browser_observer.mjs)、
[交付夹具](../tools/benchmarks/orbital_delivery.mjs)、
[诊断驱动](../tools/benchmarks/orbital_interaction.py)、
[结果分析](../tools/benchmarks/orbital_interaction_report.py)、
[堆快照读取器](../tools/benchmarks/orbital_heap_snapshot.py)。
[Playwright 回归](../tests/frontend/orbital-observer.spec.ts)两项与
[堆快照回归](../tests/unit/test_orbital_heap_snapshot.py)三项已通过定向诊断；后者覆盖跨块读取、
外部字符串存储、weak-only 根与截断表拒绝。

2026-10-23 在 Windows 源码根完成公共 Release 门禁：

| 命令 / 检查 | 结果 |
| --- | --- |
| `.\cde2.ps1 doctor` | 32 passed，0 warnings，0 failures |
| `.\cde2.ps1 build -Config Release` | 退出 0，strict TypeScript、frontend、native 与 immutable payload 验证通过 |
| `.\cde2.ps1 test -Config Release` | 退出 0；44 个 Python 文件共 596 项 pytest、80 项 Playwright、3 项真实 Jolt TCP 通过，无跳过 |
| 原生机动完整验收 | 20 项集成测试通过，包含 REBOUND/Rail 执行、预览/live 一致、revision 边界、耗油及三个参数组合各 100 次 preview/commit/execution 循环；其余 unit/native 回归同时覆盖预测崩溃隔离 |

第一次 Release build 在 strict TypeScript 检查发现新增测试夹具未声明 `terminal` 字段；
仅补齐测试字段的 `number | null` 类型后重新 build/full test 通过。
[初次失败日志](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/build-final.log)
及[修复记录](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/release-gate-attempt1.json)
保留。冻结测量的四个脚本没有变化，见
[hash 复核](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/frozen-measurement-final-check.json)。
Vite bundle 大小提示和 REBOUND 快照函数指针警告仍保留；没有压制警告或把工程通过解释成资源通过。

[doctor 日志](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/doctor-final.log)、
[最终 build](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/build-final-v2.log)、
[完整 test](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/test-final-v2.log)、
[门禁完成记录](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/release-gate-done.json)、
[测试计数](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/release-test-summary.json)。

工程门禁后的源码变动仅为报告与计划结果补录。默认 runtime 仍为 `e5074ac6…`，
四个生产文件、正式 Rail 与 Operator 配置与初始 SHA-256 一致；另有 12 个原有工作区
修改文件保持原样，见[最终权威复核](D:/Code/cde2_runtime/temp/reports/interaction-resources-20261022/final-authority-check.json)。
这些结果验证有界观测器及当前默认工程状态，不表示未实施的调度候选已通过。

试跑问题均保留：快速手势只等待 interactive 导致超时，修正为记录实际目的；Playwright
CommonJS 下的 `import.meta` 路径和测试引用随数组 splice 改变的问题均已修正。
正式阶段另有一次 25 legacy 中断和一次离线读取中断，不删除失败，不修改门槛。
本轮是有限场景的测量与资源归属，不增加 Nightly/长测，不改变 `accuracy_certified=false`，
不提供一般连续时间精度或所有机器上的性能保证。
