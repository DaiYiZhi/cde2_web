# 轨道验证首版实施与验收记录

日期：2026-10-13（Asia/Shanghai）。本轮实现[验证程序](orbital-validation.md)，
不改变生产积分器、epsilon、Rail 默认、H3 采用状态或已有分组终点修复。

已完成代码、操作文档、完整 Release 门禁、冻结 Standard 的 25 个场景，以及
14 个补充实施验收场景。后者采用显式 custom profile，包含 1 万圈和 1024 船。
2026-10-13/14 另完成完整 Nightly；首版实现段与 Nightly 后续报告都正确保留
`accuracy_certified=false`。
本页先列 Nightly 与 2026-10-14/15 R0 后续，后半保留首版实施记录；当前验收以
[最终 R0 补充验收与门禁](#2026-10-15-最终-r0-补充验收与门禁)为准。

## 2026-10-13/14 完整 Nightly 后续

独立任务使用同一 Release 安装执行 `Nightly` profile：44/44 场景完成，44 项
correctness 通过，公共命令退出码为 0；源码前后 2193 个文件摘要、HEAD、Git
状态和 installation selection 一致，没有修改生产代码或 H3 采用记录。完整的
原始请求、进度、资源和浏览器证据见[完整 Nightly 性能报告](D:/Code/cde2_runtime/temp/reports/orbital-validation-rerun-20261013-1791897585531/performance-report.md)
及[Nightly JSON/HTML 报告](D:/Code/cde2_runtime/temp/reports/orbital-validation-nightly-20261013T132805Z-a877fcfa/report.html)。

这次结果改变了下一轮测试顺序，但没有给出性能采用结论：

- active Rail 的 3600 s `linear-v1` 插值误差再次由同一 kernel 的 CSPICE held-out
  查询确认，Earth 最大 9.978733 km、Moon 14.908942 km、Mercury 101.515620 km、
  Mimas 1859.321101 km；它是 Rail 数据误差，不是 IAS15 积分误差。
- 30 Hz、2 船、7 源、8192 点、30 s 开放输入发送 900 次，完整接收 386 次，
  superseded 514 次；只有 1 个完整结果在接收时仍是最新 revision。它说明当前夹具
  已进入饱和/淘汰区，不能把所有 completed 的 p95 当作“最新预览”p95。
- 两小时 2 Hz 压力实际发送 14,400 次、完成 14,355 次并通过注入的取消、缓存失效、
  worker 终止和慢消费者扰动；父 RSS 最大 123.164 MiB，约 106–114 分钟出现
  114.871 MiB 台阶后回落。该现象需要更长的缓存驱逐/重启/空闲 drain 对照，不能仅
  凭一次回落认证无泄漏。
- 浏览器 stable/reconnect 没有拆成可比较的多块分布；本次 494.2/831.1 ms 是含
  WebSocket 重连的最后请求首有效/完整 rAF 观察值，不是 p95，也不能与 service
  延迟相加或相减。

Nightly 的长期误差、容量和服务压力证据保留在外部报告中；下一轮先补稳定连接
浏览器分布、开放输入 freshness/settle 指标、大规模精度哨兵和 Rail 节点密度—
插值质量矩阵，再开始任何 A/B 性能采用实验。

## 2026-10-14 R0-前置实现与 Standard 复验

根据 Nightly 暴露的三个口径问题，验证器先完成了测试契约修订，没有修改生产
积分器、Rail、服务调度或 H3。新增代码和 profile 在同一 Release 安装上通过了
完整根 gate，并执行了 27/27 个 Standard 场景；报告、原始 JSONL 和 worker 日志
位于 [Standard R0 报告](D:/Code/cde2_runtime/temp/reports/orbital-validation-standard-20261014T043606Z-a680eac0/report.html)。
该次报告的 `status=completed`、`profile_complete=true`、`accuracy_certified=false`，
精度状态为 2 passed、9 measured、16 not_evaluated。

本次实现的可审计变化如下：

- service 每个响应记录接收时最新 revision、`revision_age` 和 `latest`；每个
  revision 的首个有效分块、完整结果、p50/p95/p99、最新结果比例和停止后的
  settle 指标分开保存。新增 30 秒闭环 case 发送 411/411、完成 411/411，所有
  完成结果都是当前 revision；它测得完整结果 p50 70.924 ms、p95 75.728 ms，
  不是开放输入的淘汰延迟。
- 浏览器主动重连与稳定连接拆为两个 case。相同 10 Hz、8192 点夹具中，重连
  case 最后请求首有效/完整 rAF 为 469.3/888.6 ms，稳定连接为 470.9/819.2 ms；
  它们仍是各自最后请求的观测值，不是 p95，也不能与 service 时间相加。
- 128 船×32 源、128 船×8192 点容量 case 仍执行完整 25,216 和 1,058,688
  状态行，但各自对第一艘船保留 34 个 heyoka 哨兵状态；报告分别记录
  `reference_query_times=34` 与完整 `output_points`，没有把全量高精度参考成本
  混入容量数字。
- 30 Hz 开放输入现在可直接看到旧结果污染程度：本次 Standard 的 300 次编辑中
  289 个完整结果只有 288 个在接收时仍是最新，`latest_complete_ratio` 为
  99.65%；这与 Nightly 的更重 8192 点 30 Hz 夹具一起保留，不能互相替代。

这一步收紧测量语义和精度哨兵，尚未进行 Dashboard、SIMD、汇编、共享内存或
Rail 默认策略的性能采用。随后完成的 Rail 矩阵见下一节。

## 2026-10-15 Rail 节点密度—插值质量与成本矩阵

固定当前 Release 安装、28 个天体、365 天范围及同一批 4096 个 CSPICE held-out
时刻，比较 3600/1800/900 s 的 linear/Hermite 六个候选。4 个正反交替成本块，
每候选每块 12 次 warm（合计 288 次），cold 与诊断另列。成本场景是固定 Earth
7000 km 初始圆轨道、12,000 s 传播、1024 显示点，`cache=None`，每次真实积分。
全年 Rail 状态误差与这项飞船预测成本分别测量；此处没有认证飞船相对 CSPICE 的
轨迹精度，也没有运行新的 P4 采用实验。

最终[原始报告及汇总](D:/Code/cde2_runtime/temp/reports/rail-quality-cost-20261014T171504Z/report.json)
为 `status=completed`、`accuracy_certified=false`、`adopted=false`。每个候选在
全部共同查询时刻的 Python/native 状态逐值相等（最大绝对差为 0）；3600 s linear 生成文件的 knot
数据与 adopted Rail 逐位一致。已采用文件运行前后 SHA-256 不变。80 个报告文件
从 managed WSL 复制到上述外部目录后逐文件验证 SHA-256；候选 Rail 留在 managed
`temp/ephemeris/tests/rail-quality-cost-20261014T171504Z`。

| 候选 | 最差位置 max（天体） | 最差速度 max（天体） | warm calculate p50 / p95 | 全体 Rail 查询批均值 p50 |
| --- | ---: | ---: | ---: | ---: |
| linear 3600 s | 1,859,321 m（Mimas） | 188.139 m/s（Phobos） | 7.627 / 8.664 ms | 0.822 μs |
| Hermite 3600 s | 12,306 m（Phobos） | 10.538 m/s（Phobos） | 8.687 / 10.744 ms | 0.871 μs |
| linear 1800 s | 465,437 m（Mimas） | 47.644 m/s（Phobos） | 11.678 / 13.269 ms | 0.949 μs |
| Hermite 1800 s | 779 m（Phobos） | 1.332 m/s（Phobos） | 12.647 / 14.170 ms | 0.999 μs |
| linear 900 s | 116,365 m（Mimas） | 11.944 m/s（Phobos） | 19.371 / 20.769 ms | 0.955 μs |
| Hermite 900 s | 48.8 m（Phobos） | 0.167 m/s（Phobos） | 20.594 / 22.435 ms | 1.025 μs |

同节点间隔的 Hermite/linear warm p50 比例为 1.139×、1.083×、1.063×；query
批均值 p50 比例为 1.059×、1.053×、1.073×。诊断采样段约为 1.83×、1.81×、
1.82×。六个候选均为 89 个接受步、0 个拒步，Hermite 力调用略多，没有观察到
足以抵消插值/采样成本的步数收益。文件大小随 3600/1800/900 s 为约
11.8/23.6/47.1 MB；无缓存预测包含恢复和文件校验，不能把其随文件大小增长的
耗时全归因于引力内核。独立诊断的积分约 1.17–1.33 ms、force 约 0.87–1.01 ms、
Rail/gravity 子段约 0.80–0.93 ms；这些是包含关系，不能相加。

结论是保留生产默认：3600 s linear 未取得厘米/米级精度认证；Hermite 900 s
仍超过既有 P4 其他天体 1 m 位置预算。细节点提高精度的同时增大文件与恢复成本，
本矩阵没有给出 Hermite 净性能收益。下一项先明确按天体/用途的精度预算、补稳定
浏览器多块分布和长时资源证据；生产调度、SIMD、汇编或默认插值变化须另立冻结实验。

首份无汇总报告 `rail-quality-cost-20261014T170321Z` 保留；中间
`rail-quality-cost-20261014T171129Z` 在 24 个成本块结束后因汇总字段名错误退出 1，
仍标为 failed。修正了 `h3_force_wall_ns`/`h3_rail_wall_ns` 读取后生成最终新报告，
没有覆盖失败记录或因性能值重测到通过。所有有限查询误差均不构成连续时间上界。

## 2026-10-15 最终 R0 补充验收与门禁

服务测量器最后修正了两个边界：输入窗口必须跑满配置的 `duration_s`；逐 revision
明细即时写入 `revision-latencies.jsonl`，关闭服务后才汇总分位数，避免持续保留
统计明细污染运行中的 RSS 曲线。报告嵌入最后 8192 个完成行，全量统计仍读取完整
日志。停止输入前已完成的最终请求，其 settle 明确为 0，而非缺失值。

冻结的[定向补充报告](D:/Code/cde2_runtime/temp/reports/orbital-validation-standard-20261014T231616Z-26da0b9a/report.html)
使用显式 custom profile，76.960 s 内完成 3/3 场景；它不是重新跑完整 Standard
或 Nightly。闭环与 30 Hz 负载均为 2 船、7 个运动源、8192 点、12,000 s 时域：

| 30 s 输入场景 | 发送 / 完整结果 | 完整时仍最新 / 已过期 | 全部完整结果 p50 / p95 | 停止输入后 settle |
| --- | ---: | ---: | ---: | ---: |
| 闭环 | 431 / 431 | 431 / 0 | 67.193 / 71.746 ms | 52.122 ms |
| 30 Hz 开放输入 | 900 / 420 | 1 / 419 | 97.499 / 115.420 ms | 86.096 ms |

开放输入另有 480 个 superseded。最新完整比例为 1/420（0.238%），完整结果
的 revision age p50/p95 为 2/3。最新完整结果只有 1 个样本，不能把总体 p95
115.420 ms 或单样本统计视为稳定的最新预览 p95。闭环约 14.4 次/秒表征该服务
夹具的产能；与旧 Nightly 完成数的差异不构成 A/B 性能收益。

复核原始结果时发现，新增稀疏哨兵选点后，旧图表仍为未抽查时刻填入了零误差。
实际 `errors.jsonl`、34 个参考状态与误差峰值未受影响；已修正为仅把实际独立
对照过的时刻写入 `error_samples`，并用真实 native/heyoka 回归逐条核对日志。
上述早期补充报告和此前 Standard 哨兵图表保留原状，容量误差曲线以最终
[容量复验报告](D:/Code/cde2_runtime/temp/reports/orbital-validation-standard-20261014T233131Z-68f7cb66/report.html)
为准：3/3 场景、34.763 s 完成，所有 correctness 通过。

| 容量场景 | 全量状态行 | 独立参考 / 图表时刻 | 位置 max | 速度 max |
| --- | ---: | ---: | ---: | ---: |
| 128 船 × 32 源，1 d | 25,216 | 34 / 34 | 0.337075 m | 3.64161e-4 m/s |
| 128 船 × 8192 点，12,000 s | 1,058,688 | 34 / 34 | 0.006608 m | 5.63211e-6 m/s |
| 1024 船 × 32 源，1 d | 201,728 | 34 / 34 | 0.337075 m | 3.64161e-4 m/s |

每项抽查固定第一艘船，并保留完整 native 输出。参考是相同分段线性外力模型的
heyoka 128/192 bit Taylor；两精度参考差分别约 6.18e-29 m、1.77e-30 m、
6.18e-29 m。三项均为 `measured`，没有新冻结的工程误差预算，也不能代表其余
全部飞船或连续时域通过精度认证。图表与原始误差时间戳逐条比对的结果保存在
[图表证据核验](D:/Code/cde2_runtime/temp/reports/orbital-validation-standard-20261014T233131Z-68f7cb66/plot-evidence-check.json)。

最终从 Windows 根目录完成 `doctor → build -Config Release → test -Config Release`，
三项退出码均为 0，见[公共门禁记录](D:/Code/cde2_runtime/temp/reports/rail-quality-cost-20261014T171504Z/public-gate-plot-fix.json)
及[完整测试日志](D:/Code/cde2_runtime/temp/reports/rail-quality-cost-20261014T171504Z/release-test-plot-fix.log)：

- doctor：32 passed、0 warnings、0 failures。
- 第一方 pytest：572 passed，含 20 项真实机动运行时验收及新增稀疏参考图表回归。
- Playwright：76 passed，无跳过；真实 Jolt TCP：3 passed。
- gate source digest：`daae668faff2b50e278ff4cb40e04105727209ffdf34bbdcb56daf746c1b31ca`。
- runtime digest 保持 `d7bc921ba4c620fc98e140ef1edd3071a37d9ea4f1dc5dadfbdf10b1b288cf87`，
  runtime input digest 保持 `a5b04ff36a440ac92066b6115fd7491f817d11cbf8522a2188f125122404b15d`。

此后只补报告与计划。一次源码同步竞态拒绝和一次手工诊断漏设原生库路径的失败
均单列于[收尾审查记录](D:/Code/cde2_runtime/temp/reports/rail-quality-cost-20261014T171504Z/closeout-review-notes.md)，
没有把失败调用计为通过；最终 gate 使用公共入口提供的完整环境。
本轮完成服务测量契约、容量哨兵和 Rail 矩阵这一批工作。稳定连接浏览器的重复块
分布、按用途/天体冻结的精度预算，以及 6–8 h 资源/驱逐/重启/drain 对照仍未完成。
生产默认、Rail 数据、积分器与 H3 采用状态保持原结论，`accuracy_certified=false`。

## 实现与判定

以下保留 2026-10-13 首版记录；后续新增与最终门禁见上面的 R0 章节。

- P0 未测精度改为 `budget_passed=null`；旧性能消费者只把显式 False 当作
  精度失败。P4 CSPICE 飞船测试真实使用配置中的时长、采样数、推进窗口与预算。
- 解析问题使用 mpmath 65/90 位十进制参考；运动 Rail 使用独立 heyoka Taylor
  128/192 bit 参考。相同 FP64 初值、原始 Rail 内容和参考收敛分别有证据。
- 多船、多源、输出密度、长周期、事件邻点、非网格点及坐标等价检查使用同一个
  版本化 profile。每项记录 requested/actual、逐体误差、实际终点与原始时序。
- 服务使用开放输入；浏览器使用生产 Dashboard、WebSocket 与编辑器调度。
  首次有效几何与完整可确认几何分别记录，实际 wire、点数、体集合和时间覆盖
  在计时结束后核对。live 另覆盖生产 streamer TCP，未把 Jolt 纳入这些负载数字。
- 父进程限制墙钟与所属进程组 RSS；超时/失败保留日志和部分进度。HTML 内嵌
  SVG，JSON 保存输入、代码摘要、安装身份、依赖和证据摘要。

新场景没有冻结工程预算时仅为 measured。容量/负载没有独立精度 oracle 时为
not_evaluated；完整执行和正确性通过都不能把它们提升为精度认证。

## 运行身份与正式门禁

Windows 源码/Git 根均核实为 `D:\Code\cde2_web`。安装身份如下：

| 项目 | 值 |
| --- | --- |
| 配置 | Release |
| runtime digest | `d7bc921ba4c620fc98e140ef1edd3071a37d9ea4f1dc5dadfbdf10b1b288cf87` |
| runtime input digest | `a5b04ff36a440ac92066b6115fd7491f817d11cbf8522a2188f125122404b15d` |
| 构建 source digest | `0a0197c76a83e881a624080b5494a060f9288a0976ab81dc9097bbb1a3507118` |
| 最终 gate source digest | `0aaf905f97c79a31eec347673826732c405e84474456dc3060f4f846202c9aa9` |
| 冻结 profile SHA-256 | `6fafb77de6b73f24f9d07f17226417bb4feb4c5ec3c0a81c7f08fe97d77b20ac` |
| 测试参考 | heyoka 7.13.2、mpmath 1.4.1，按独立 SHA-256 wheel lock 安装 |

最后一次采样修复只改测试工具和回归测试，因此 runtime 输入保持一致，公开
`test` 已重新校验安装与当前源码。随后仅补本文和操作说明，不重建相同运行输入。

从 Windows 运行的正式命令：

```powershell
.\cde2.ps1 doctor
.\cde2.ps1 build -Config Release
.\cde2.ps1 doctor
.\cde2.ps1 test -Config Release -OrbitalValidation Standard
```

首次 doctor 如实发现旧 build 过期；重新 build 后 Windows/WSL doctor 全部通过，
WSL 为 32 passed、0 warnings、0 failures。最终完整 test 退出码为 0，包含：

| 验收 | 结果 |
| --- | --- |
| 构建/源码/运行合同 | 全部通过 |
| Playwright | 76 passed，无跳过 |
| 第一方 Python pytest | 560 passed；其中本轮验证器 74 项 |
| 真实原生机动运行时 | 20 项通过，含 REBOUND/Rail、预览与执行一致、燃料、崩溃隔离、100 次循环 |
| Jolt TCP 直接不可跳过探针 | 3 passed，含 ContactListener 权威碰撞事件 |
| Standard 扩展 | 25/25 completed，156.50 秒（扩展本身，不含基础 gate） |

构建仍有原有 frontend 大 chunk 提示；原生测试中的 REBOUND 函数指针恢复警告
有日志保留，未出现测试失败或跳过。Standard 精度状态为 2 passed、7 measured、
16 not_evaluated；所有场景的正确性检查通过。

## 实际覆盖与数值结果

以下均为有限探针上的最大值，不是连续区间误差上界。容量耗时包含验证开销，
不是纯积分性能或优化加速比。

| 场景 | 实际覆盖 | 结果 |
| --- | --- | --- |
| 圆轨道 1 h | 321 个时间点 | 位置 `1.0528e-8 m`，速度 `1.0096e-11 m/s`；通过原 1 cm / 1e-5 m/s 预算 |
| e=0.7 椭圆 1 h | 321 个时间点 | 位置 `3.4552e-9 m`，速度 `6.0981e-11 m/s`；通过相同预算 |
| 7 个运动 Rail 源 | 1 h、134 个时间点 | 相对独立 Taylor：位置 `0.00181657 m`，速度 `2.60706e-6 m/s`；measured |
| 128 船×32 源 | 1 d、25,216 个状态行 | 全部完成；容量正确性通过，精度未评估 |
| 128 船×8192 显示点 | 12,000 s；含探针共 8271 个时间点、1,058,688 个状态行 | 全量分批读取完成；精度未评估 |
| e=0.99 高偏心 | 1 d | 位置 `5.6611e-8 m`；measured |
| 运动源掠过夹具 | 12 h，掠过区域增加邻点 | 位置 `0.0346653 m`；measured，参数距离不是实测最近距离认证 |
| 100 圈圆轨道 | 582,851.69 s | 位置 `9.12208e-6 m`；measured |
| 10,000 圈圆轨道 | 58,285,168.79 s（约 674.60 d）、2209 点 | 位置 `0.293489 m`，速度 `0.000316383 m/s`；measured |
| 1024 船×32 源 | 1 d、201,728 个状态行 | 全部完成；容量正确性通过，精度未评估 |

10,000 圈二体的最大能量相对偏差为 `1.35434e-14`，角动量为 `6.77171e-15`；
这不替代位置误差。其参考精度差远低于实测误差。

一天的单独坐标变换对照中，平移/旋转/boost/时间基点/单位缩放的最大位置差
分别为 `4.86570e-6 / 0 / 9.69294e-6 / 0.0150239 / 9.11023e-7 m`。时间基点
为 `1e8 s`；该项测量包含可表示查询时刻及浮点推进的差异，不直接归因于单个
内核。组合变换一小时为 `0.000556455 m`。等价检查保留独立基线检查状态。

### 现用 Rail 的独立对照

读取 active Operator 配置选择的 `solar_system_de440.trk`，未生成替代品或更改
采用配置。SHA-256 为
`6d90cbb1f9468d9e2d2f5cf4d5c8206a46a8f65778c59abbe073aa582142ef0f`。
其为 CDE2TRK1 / linear-v1，28 体、8761 帧、3600 s 间隔、365 d；固定
ECLIPJ2000 / SSB / abcorr=NONE 与 2026-05-21 UTC 起点。所有输入 kernel 按
清单重新检查哈希、字节数、结构及装载顺序，使用 CSPICE N0067 对照 4096 个
时间点，合计 114,688 个体状态。

| 天体 | 最大位置误差 | 最大速度误差 |
| --- | ---: | ---: |
| Earth | 9,978.733 m | 0.00215809 m/s |
| Moon | 14,908.942 m | 0.0176958 m/s |
| Mercury | 101,515.620 m | 0.130132 m/s |
| Mimas | 1,859,321.101 m | 149.243967 m/s |

这些是实际采用的小时级线性插值相对同一 kernel 状态的误差，不能归到飞船
IAS15 积分误差，也不是候选 Hermite 的结果。未为这批新测量临时设置合格线，
全部保持 measured。加速度没有等价独立 oracle，明确 not_evaluated。

## 开放输入、浏览器与持续负载

Standard 服务以 2/10/30 Hz 各输入 10 s，实际发送 20/100/300 次请求；允许旧
预览被合并，停止输入后最新请求均完整返回。浏览器 10 Hz、10 s 实际编辑
100 次，9 个体×8192 点、12,000 s 覆盖均与 wire/编辑器一致。最后一次编辑
的首有效几何+rAF 为 476.6 ms，完整几何+rAF 为 811.0 ms。live TCP 组实际为
1 源、2 船、1024 点和非零起始时刻，两个终点均为 716.7 ms。这些是本次最后
请求的观察值，不是 p95，也不能与服务耗时相加或当成 H2 的 A/B 收益。

补充 custom profile 共 14 项，448.95 s 全部完成，10 measured、4 not_evaluated。
其中 300 s 压力为 30 Hz、2 船、7 个运动源、8192 点、12,000 s 预测时域：

- 实际发送 **9000/9000** 次编辑，运行 **300.070 s**。完成 3653 个请求，
  5337 个旧请求被 superseded，另有 10 个受上下文失效影响的 stale 请求；
  不能把允许淘汰的旧预览都算作丢失。
- 实际注入 5 次取消、5 次缓存/上下文失效、5 次所属 worker 终止、4 次慢
  消费者扰动。最终 correctness passed、errors 为空；最后请求首有效服务
  结果 57.335 ms、完整服务结果 98.850 ms（从计划发送时刻计算）。
- 自然 GC，61 个资源采样点。父进程 RSS 约 46.64–148.08 MiB，末次约
  148.08 MiB；缓存最大约 31.26 MiB，队列深度最大 2，父进程 FD 最大 11。
  整个所属进程组 RSS 峰值 224100 KiB。保留启动到稳态的增长，不声称零增长
  或仅凭五分钟证明无泄漏。

浏览器/live 组另外实际执行 WebSocket 重连；上述服务 soak 没有浏览器或 TCP
重连，也不覆盖长期 Jolt 生命周期。

## 保留的失败与修复

1. 最早定向测试为 59 passed / 4 failed：旧 P4 清理接口调用不存在、可选
   相位 None 被当成数值、缓存 tuple/JSON list 身份不一致。修复后短诊断
   66 passed；最终所有新增 74 项进入完整门禁。
2. 真实旧版 Rail 省略 `units.time`。验证器现在只对 CDE2TRK1 使用已存在的
   `sample_dt_seconds/duration_seconds` 合同推定秒，并记录来源；显式错误
   单位或新版缺单位仍拒绝。没有修改实际采用数据。
3. 首轮公开 Standard 为 24 completed / 1 failed：128 船密集输出超过一次
   C ABI 采样允许的 262144 个体×时间行。仅修测试驱动，按体数分块读取同一
   sealed window；不减少样本、不改变传播、不扩大原生限制。新增跨上限实测
   回归，最终完整门禁与 25 项 Standard 复跑通过。第一份失败报告没有覆盖。

## 证据位置与下一步边界

本机证据根为：

```text
D:\Code\cde2_runtime\temp\reports\orbital-validation-implementation-20261013-042200
```

该目录包含 `validation-first.log`、`validation-second.log`、`smoke-first/`、
`doctor.log`、`doctor-after-build.log`、`build.log`、`full-standard.log`、
`full-standard-final.log`、`extended-profile.json`、`extended-first.log`、
`extended-first/report.html`、`extended-first/report.json` 及原始分项证据。
`preserved-work-hashes.json` 记录已有 groups/native/flight core/REBOUND/H3
代码与测试的摘要，与本轮开始时一致。

冻结 Standard 的失败与最终报告分别位于同一外部 reports 根下：

```text
orbital-validation-standard-20261013T071331Z-aefcccb9/report.html
orbital-validation-standard-20261013T072425Z-ed818c98/report.html
```

每份报告同目录的 JSON、分项 request/result、原始 JSONL 和日志可审计。
最终 Standard HTML 的 8 个内嵌 SVG 已解析检查，确认不依赖外部脚本，且显式
显示完整执行与 `All-case accuracy certified: False`。

完整 Nightly、2 小时 soak，以及 30/365 天运动源飞船的独立 Taylor 对照现在均已
执行；365 天现用 Rail 的 CSPICE 查值和 674.6 天静态二体传播仍不能替代这些不同
参考问题。尚未进行优化 A/B 性能采用测试、加速度精度认证或 Jolt 长时压力认证。

2026-10-15 已完成开放输入 freshness/settle、大规模精度哨兵和节点密度/插值矩阵。
接续事项是不同天体/用途的误差预算、稳定连接浏览器重复块分布和更长资源对照，
再用分层数据选择 Dashboard 或原生引力优化。现用 Rail 继续作为基线，候选未采用。
