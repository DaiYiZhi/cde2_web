# 运行中的预测交付与容量控制：0.4 执行报告

首次执行与收尾日期：2026-10-26 至 27（Asia/Shanghai）；用户授权的一次复测见文末。对应
[计划第 0.4 节](orbital-mechanics-next-round-plan.md#04-2026-10-26运行中的预测交付与容量控制)。

**本候选不采用，四个生产文件已经恢复。** 一次有效的 80 s 短运行中，8192 点最新完整预览
在 1484.2 ms 显示，44 个块完整有序，TCP 无背压断开；但遥测年龄和 Jolt 步工作超过登记的
绝对预算。按“先通过短功能与运行出口”的条件停止扩展，没有启动两对独立 5 min AB/BA
或 25 轮资源对照，首次执行没有重跑有效运行寻找通过值。工程门禁与此采用结论分开记录。

## 身份与唯一候选

- 原默认安装：`7399124a5b020801c8133e452d8f46325f4195635b78579e36048037c600a44a`。
- 候选安装：`51f5a736e5874e0f5bf80b0f5c6a152c4b99c0709d48d4c5369f4f5ead363aa3`。
- 正式 Rail：28 个天体，CDE2TRK2 / hermite-v1 / 120 s，SHA-256
  `f80351e2f79694e71ad87c4f87a192eb360ba5b3d6bdcfd54fa2e8a79278a020`。
- 场景沿用 0.3：单动态飞船、1 倍时间、30 Hz 源输出，独立 Jolt Rail 链 60 Hz，关闭
  background future trails，独立 loopback 端口和 disposable 数据目录。没有改用户活动配置。

[执行登记](D:/Code/cde2_runtime/temp/capacity-control-20261026/execution-registration.json)
冻结了唯一候选、窗口、输入与停止条件。候选只改 ManeuverService、TCPSink 和 Rail/REBOUND
调用适配；未修改 JSON/分块协议、FP64、点数、浏览器冻结、confirm 策略、交互时钟、预测
worker 生命周期、积分器或正式 Rail。

候选在物化前以原 freeze 计费规则计算元数据与轨迹形状的费用，在同一锁/连接 epoch 下预留
两份对象费用，覆盖临时输入与分离后的对象。接纳时重新核对 epoch、上下文和请求原截止。
暂时没有容量时只保存一个未物化的续发描述，不生成新的数组、不推进序号、不等待网络。
同一权威仿真时刻的两次 poll 共用最多 4 包、8 ms 已用工作预算；已开始的单包不能抢占。
暂停时每 50 ms 有一次机会。另为控制/遥测保留 4 MiB 和 8 条消息的余量。

64 MiB 总计费、256 条消息、16 MiB 编码帧、2 s 单帧发送期限和请求原 30 s 硬截止保持。
最终 worker 结果已到达也不解除交付截止；final 接纳后才发布 token 和完整结果缓存。
已排队的可靠终止回复仍先于新的预测块，未越过可靠屏障重排。取消、上下文变化、epoch
变化、关闭和超时覆盖等待最终结果的阶段。

候选补丁、源码和专用回归保存在
[candidate.patch](D:/Code/cde2_runtime/temp/capacity-control-20261026/candidate.patch)与
[候选归档](D:/Code/cde2_runtime/temp/capacity-control-20261026/candidate-source-hashes.json)。
测试断言修正后的最终版本另存为
[test_orbital_capacity.final.py](D:/Code/cde2_runtime/temp/capacity-control-20261026/candidate/test_orbital_capacity.final.py)。
归档是实验记录，不表示当前默认实现采用了这些接口。

## 短诊断及正确性检查

一次 256 点控制与一次 8192 点请求的详细计时在
[diagnostic-v1](D:/Code/cde2_runtime/temp/capacity-control-20261026/diagnostic-v1/registration.json)。
基线 8192 请求再次触发累计字节背压，最高单包计费 2,390,404 bytes，队列计费峰值
64,890,796 bytes。该请求物化、detach/计费、writer 编码、编码结束至发送完成的 p50 分别约
0.815、5.413、5.256、3.560 ms；记录有嵌套、并行和部分未发送数据，不能把这些数相加。
细项包装仅用于定位，不作为性能采用样本。

此诊断的浏览器夹具未设置适当轨迹缩放，显示完成点漏记；256 点的 TCP final 已到达。
内部交付证据有效，但两个浏览器观察超时都不能转成显示延迟。问题随后修正；没有重跑
基线以寻找通过值。候选短运行复用已有正确设置相机的生产浏览器哨兵。

候选回归覆盖容量满后续发、重复重试不物化、两份所有权费用、控制屏障、接纳时上下文/
epoch/断开/关闭变化、worker 已完成后的取消与硬截止、最终缓存和 token 发布。
同一冻结输入分别通过原列表输出和真实 TCP 续发路径，比较 FP64 字节、负零、事件左右侧、
覆盖、点数和序号。包含 29 体构造数据和真实 IAS15 单船冻结快照；没有改变数值算法。
旧 P2、H2 和 Dashboard 交付回归也通过。

保留两个工具问题，不计为产品失败或性能样本：

- 首次定向命令没有绑定已验证 flight core，13 项依赖原生库的检查无法启动；另 46 项通过。
  补上显式安装库路径后，第一批 59 项定向回归通过。
- 扩充原生事件检查后，62 项中 61 项通过，一项错误地直接比较内存 tuple 与 JSON list。
  修正期望容器表示后，两条完整 TCP 逐位比较通过，包含独立的事件两侧 FP64 字节比较。
  该失败发生在启动短运行之前。日志见
  [unit-v2.log](D:/Code/cde2_runtime/temp/capacity-control-20261026/unit-v2.log)、
  [断言修正记录](D:/Code/cde2_runtime/temp/capacity-control-20261026/unit-v3-expectation-correction.json)及
  [后续检查与运行日志](D:/Code/cde2_runtime/temp/capacity-control-20261026/candidate-short-v2.log)。

## 唯一有效候选短运行

[candidate-short-v1 汇总](D:/Code/cde2_runtime/temp/capacity-control-20261026/candidate-short-v1/capacity-summary.json)
覆盖墙钟 80.117416 s、仿真 80.083333 s。运行进程退出码均为 0，读取线程关闭，无浏览器或
读取错误；显式确认后的隔离计划完成，燃料 100 → 97.3268429890 kg，预测 worker 重建为 0。
它是进入后续正式实验前的短出口，不是完整 5 min 运行或性能 A/B。

| 项目 | 样本与结果 | 冻结出口 |
| --- | --- | --- |
| 8192 点最新完整结果 | 1484.2 ms；44 块；无缺块/重复；final_is_latest=true | ≤5000 ms，通过 |
| 权威推进调用 | 1603 次；p95 0.442 ms，max 6.322 ms | ≤50 ms，通过 |
| 权威推进间隔 | max 72.332 ms | ≤100 ms，通过 |
| Jolt 步工作 | 4807 次；p95 2.176 ms，max 43.300 ms；2 次超限 | ≤16.667 ms，失败 |
| 源写入至浏览器主线程年龄 | 1596/1596 匹配；p95 57.249 ms，max 169.680 ms；15 次超限 | ≤100 ms，失败 |
| viewer 最长没有新状态的间隔 | 84.500 ms | ≤100 ms，通过 |
| 普通操作最新首显 | n=3；p50 205.4 ms，p95/max 232.2 ms | ≤250 ms，通过此短样本 |
| 停手完整结果 | n=3；p95/max 270.8 ms | ≤1000 ms，通过此短样本 |
| TCP 计费峰值 | 8,927,448 bytes（8.514 MiB，含预留），队列采样最多 5 条；0 次断开 | 原 64 MiB/256 条，通过 |
| 上游 mailbox | 采样最高 4,297,198 bytes / 15 条；无错误，0 次 worker 重建 | 未把积压转成上游失败 |
| 浏览器原样资源采样 | max 79.553 MiB / 8635 DOM，大结果成功显示后取样 | 512 MiB / 50,000；只证明本短样本 |
| worker 与服务资源采样 | worker RSS/HWM 46.348/69.641 MiB、9 FD；service RSS 68.523 MiB | 原上限内；不替代 25 轮资源验证 |

源端和 feed 各有 2406 个状态，viewer 有 1596 帧。既有 viewer 周期为 50 ms，不能把
30 Hz 源端与约 20 Hz viewer 的数量差当丢帧。新状态连续性同时包含测量窗口的首尾缺口。
时钟对齐不确定度 ±1.70 ms；即使考虑这一范围，最大遥测年龄仍明显超过 100 ms。

离线关联显示，15 条遥测超预算均处于大结果交付窗口：对应 source→feed 为 2.21–27.56 ms，
feed→main 为 81.59–159.72 ms。证据把这批剩余延迟定位到 feed 之后的交付/消费窗口，
尚不能区分 Dashboard 编码、WebSocket、Worker、主线程或渲染的单独贡献。
详见[同时间戳关联](D:/Code/cde2_runtime/temp/capacity-control-20261026/telemetry-over-budget.json)。

两次 Jolt 超预算发生在运行开始后约 2.146/2.190 s，早于约 12.12 s 开始的大预览；对应
physics.Update 仅 0.699/0.533 ms。它们仍是运行预算失败，但不能据此归因于该大预览，
也不能当作碰撞积分耗时升高的证据。没有追加计时改动或复跑。

## 停止、恢复和工程收尾

[判定](D:/Code/cde2_runtime/temp/capacity-control-20261026/disposition.json)为
`rejected_short_running_budgets`。候选证明了这一次大结果能在原容量内完整交付，
没有通过全部运行预算。不能把旧基线的 30 s 缺失截止填成延迟计算加速比；也没有成对的
小预览 p50/p95 回归结论、四次 5 min 证据或两个候选进程的 25 轮资源证明。

四个生产文件与开始备份逐字节恢复；候选专用测试随补丁归档，避免默认源码引用已撤回接口。
保留可复用诊断、运行驱动、离线连续性汇总及两项报告回归。既有哨兵只新增可选 helper
路径，默认入口保持原值。

恢复后从 Windows 根完成 Release build、doctor、full test；执行前也已完成一次根 doctor。
最终 doctor **32 passed / 0 warnings / 0 failures**，Release 构建成功，46 个 Python 测试
文件共 **600 pytest**、**80 Playwright**、**3 项真实 Jolt TCP** 通过，无跳过。原生机动
运行验收包括真实 REBOUND/Rail 预览与执行、preview/live、revision、燃料、崩溃隔离和
100 次循环。当前公共安装重新选回 `7399124a…`；完整门禁不改变本候选的预算失败判定。

生成的门禁批处理第一次使用了不适合此 PowerShell 参数签名的数组展开，尚未进入根命令
就失败；改成显式命名参数后才执行上述三个完整步骤。首次包装错误另存于
[gate-wrapper-v1-invalid.json](D:/Code/cde2_runtime/temp/capacity-control-20261026/gate-wrapper-v1-invalid.json)，
不算产品失败，也不算已执行门禁。

最终 4 个候选生产文件恢复，27 个其他既有文件、正式 Rail 和 Operator 配置的哈希均未变。
门禁完成后只补文档与证据，没有再次运行已完成的性能或工程检查。可直接复核
[完整门禁](D:/Code/cde2_runtime/temp/capacity-control-20261026/final-gate.json)、
[检查计数](D:/Code/cde2_runtime/temp/capacity-control-20261026/final-gate-counts.json)、
[保存与恢复校验](D:/Code/cde2_runtime/temp/capacity-control-20261026/final-preservation.json)及
[证据索引](D:/Code/cde2_runtime/temp/capacity-control-20261026/evidence-index.json)。

下一步若另立任务，应先围绕同一大预览窗口补齐 feed→WebSocket→Worker→主线程的请求/
仿真时间关联，再选择一个瓶颈；本轮未启动第二个候选。Jolt 的独立尖峰也需保持原始记录，
不能通过重新运行或放宽预算消除。此前冻结标记、大轨迹浏览器候选与 Rail 缓存的拒绝/
默认关闭结论不变；这份短样本不覆盖 3600 倍配置、多船或长期稳定性。

## 2026-10-27：用户授权的一次波动复测

首次收尾后，用户明确要求“再跑一次……？没准是性能波动”。据此另立
[单次复测登记](D:/Code/cde2_runtime/temp/capacity-repeat-20261027/repeat-registration.json)，
只追加一个独立进程的约 80 s 短运行；首次原始证据和拒绝判定保持原样。
直接复用归档的 `51f5a736…` 不可变安装，校验完整安装 manifest、Rail 和五个夹具脚本
哈希均与首次相同。负载、输入顺序、1 倍时间、单船、容量和绝对预算保持原值。
没有重新施加候选补丁或切换公共安装，也没有启动正式 AB/BA 或 25 轮资源实验。

复测有效完成：墙钟 **80.126560 s**、仿真 **80.083333 s**；两个运行进程退出码均为 0，
reader 已关闭，无浏览器或读取错误。显式确认和隔离执行完成，最终燃料仍为
**97.3268429890 kg**。原始结果见
[本次运行汇总](D:/Code/cde2_runtime/temp/capacity-repeat-20261027/run-01/capacity-summary.json)，
两轮数值及逐时间戳关联见
[comparison.json](D:/Code/cde2_runtime/temp/capacity-repeat-20261027/comparison.json)。

| 项目 | 首次短运行 | 本次复测 | 原预算与解释 |
| --- | --- | --- | --- |
| 8192 点最新完整显示 | 1484.2 ms | **1631.3 ms** | 两次均 ≤5000 ms；均为 44 块、8192 点、完整有序且最新 |
| Jolt 步工作 | max 43.300 ms；2 次超限 | **max 9.465 ms；0 次超限** | ≤16.667 ms；首次尖峰未复现 |
| 遥测年龄 | p95 57.249 ms；max 169.680 ms；15 次超限 | **p95 59.034 ms；max 273.218 ms；21 次超限** | ≤100 ms；两次均失败 |
| 普通操作最新首显 | n=3；max 232.2 ms；0 次超限 | **n=3；max 264.3 ms；2 次超限** | ≤250 ms；本次失败 |
| 停手完整结果 | max 270.8 ms | max 245.2 ms | ≤1000 ms；两次均通过 |
| 权威调用 / 推进间隔 | max 6.322 / 72.332 ms | max 10.993 / 72.710 ms | ≤50 / 100 ms；两次均通过 |
| viewer 最长没有新状态 | 84.5 ms | 98.3 ms | ≤100 ms；两次均通过 |
| TCP 计费峰值 | 8,927,448 bytes | 8,927,448 bytes | 含预留；两次均无容量断开 |
| 浏览器原样资源采样 | 79.553 MiB / 8635 DOM | 75.241 MiB / 6802 DOM | 只覆盖两个短样本，不构成 25 轮资源证明 |

本次 1593/1593 遥测帧与源端相同仿真时间戳匹配，时钟对齐不确定度仍为 ±1.70 ms。
**21 次遥测超限全部位于大结果交付窗口**（运行开始后约 12.132–13.764 s），对应
source→feed 为 **6.31–36.79 ms**，feed→main 为 **74.45–266.52 ms**。
这与首次 15 次异常全部落在大结果窗口的观察一致；目前仍不能拆分 Dashboard 编码、
WebSocket、Worker 和主线程各自的耗时。普通首显的两次超限分别为 `ordinary_1000`
的 **262.6 ms** 和 `final_1000` 的 **264.3 ms**，均有最新完整结果，保留为延迟超限。

Jolt 的最大值确有明显轮间变化，首次尖峰没有再次出现；仅两个独立短运行不足以证明
尖峰原因。但遥测超限重复出现，本次普通首显也越过原门限，不能把整轮失败归结为
一次偶然尖峰。本次判定为 `telemetry_age`、`ordinary_latest` 失败，**候选仍不采用**。
两轮均保留，不选择其中较好的一轮，不合并平均值消除超限；这不是 baseline/candidate
成对性能对照，也没有追加第三轮。

本次只新增外部运行证据和文档记录，没有修改运行代码、测试、依赖或配置。公共安装仍为
`7399124a…`；四个生产文件、其余既有源码、正式 Rail 和 Operator 配置均做哈希复核。
首次完整 Release 门禁记录继续保留，本次没有重复运行该门禁。复测判定、保存检查和证据
索引分别见 [disposition.json](D:/Code/cde2_runtime/temp/capacity-repeat-20261027/disposition.json)、
[preservation-after.json](D:/Code/cde2_runtime/temp/capacity-repeat-20261027/preservation-after.json)和
[evidence-index.json](D:/Code/cde2_runtime/temp/capacity-repeat-20261027/evidence-index.json)。
