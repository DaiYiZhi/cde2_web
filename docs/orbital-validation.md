# 轨道验证程序：精度、规模与持续负载

日期：2026-10-13（Asia/Shanghai）。本页描述首版实现合同与操作方法；运行证据
另见[本轮验收记录](orbital-validation-results.md)。测试专用的高精度参考不进入
生产物理路径，生产仍使用 vendored IAS15、原有 epsilon 与默认 Rail 策略。

## 运行与依赖

从 Windows 源码/Git 根执行。先按[安装指南](windows-wsl-install.md#数值验证专用依赖)
安装精确的测试 wheel lock，然后完成常规 Release doctor/build/test。

```powershell
.\cde2.ps1 test -Config Release -OrbitalValidation Standard
.\cde2.ps1 test -Config Release -OrbitalValidation Nightly
.\cde2.ps1 test -Config Release -OrbitalValidation Nightly -ValidationBudgetMinutes 240
```

Standard 扩展预算默认 30 分钟，Nightly 默认 360 分钟；自定义预算至多 480
分钟。预算从完整 gate 成功后的扩展阶段开始。`-Quick` 不接受扩展档位，预算
参数也不能单独使用。一次根命令只同步一次；运行期间保持源码稳定。

配置为 [orbital_validation.json](../tools/benchmarks/orbital_validation.json)，入口为
[orbital_validation.py](../tools/benchmarks/orbital_validation.py)。每次创建独立目录，
不覆盖旧报告。公共入口输出 `<TempRoot>/reports/orbital-validation-*`，包含
`report.html`、`report.json`，各场景的 request/result/progress、原始采样和日志。
HTML 内嵌 SVG，不从 CDN 加载代码。raw 记录不塞进 HTML；摘要保留证据文件哈希。

需要定向排查时，可按[WSL 内部诊断方式](windows-wsl-install.md)调用
`tools/benchmarks/orbital_validation.py --installation <verified-payload> --profile
Standard --case <id>`。`--case` 总是标记 subset/incomplete，不能代替公共 gate 或
完整 profile。内部 `--output` 必须指向不存在的新目录，`--profile-file` 可提供
研究配置；运行报告保存其完整内容和摘要，不能冒充冻结 profile。

## 为什么新建验证体系

历史基准适合特定优化的回归和性能采用，不代表所有规模和长期数值任务：P0
主要是一小时；128 船与 32 源没有联合放大；H 系列公共夹具是一艘船和静止源；
原压力仅约 30 秒且逐请求等待完成。全年 P4 CSPICE 证据属于星历插值候选，
不是默认生产飞船全年积分认证。

本轮修正 P0 的 `budget_passed` 为 True/False/None，并新增准确的 accuracy
状态；None 表示未检查，旧性能消费者只把显式 False 当作精度失败。P0 报告
升级 v2，历史 profile 和报告不重写。P4 CSPICE 报告升级 v2，真实读取每个飞船
的 horizon、采样数、推进窗口及预算，补齐非整窗口的最终边界，并记录实际覆盖。
它仍是 IAS15 + 直接 CSPICE 力参考，不标成独立积分算法。

## 场景和精度参考

| 维度 | Standard | Nightly 追加 |
| --- | --- | --- |
| 解析动力学 | 圆/高偏心椭圆/双曲线、弹道、推力、冲量 | e=0.99、1/100/10000 圈 |
| 运动源 | 7 源原生 linear Rail 与独立参考 | 近距离掠过、30 天/365 天 |
| 船数 | 1/16/128（固定 7 源） | 512/1024 |
| 源数 | 1/7/32（固定 16 船） | 1024 船×32 源容量探索 |
| 输出 | 64/1024/8192；128 船×8192点 | 保留同配置作交叉对照 |
| 坐标变换 | 组合等价变换 | 平移、旋转、boost、epoch、单位分别测 |
| 输入负载 | 2/10/30 Hz 各10秒、浏览器与实时流 | 各30秒、2小时自然GC持续压力 |
| 实际星历 | 已采用 Rail 的 CSPICE held-out 查值 | 同样保持实际采用策略及数据身份 |

全部数字是执行请求，最终以报告 actual 为准。容量和交付分开记账；没有精度
oracle 的容量场景不获得精度通过。每个场景在新进程中加载 verified immutable
runtime，记录实际加载路径。种子显式固定，原生默认与实验状态不改变。

解析参考使用 mpmath 双档精度与残差核验。复杂运动 Rail 的独立参考使用 heyoka
Taylor 方法，128/192 bit 两档；力与分段插值由测试参考独立表达。相同初值和
常数提升精度时保留原 FP64 输入值，避免把初值舍入差异误算成积分错误。参考
缓存按输入、源代码、版本和精度识别，只写完整且可信的结果，不缓存失败。
默认缓存隔离在本次报告目录；内部研究配置可显式指定 `reference_cache_dir`
以复用同身份的完整参考。不同报告默认不会共享缓存。

已有明确预算的短时轨道保留 1 cm / 1e-5 m/s 最大误差要求；其他新长期场景
只报告 measured。不同参考之间的差异也写入结果，不能仅看被测端对某个参考的
差。参考未收敛、缺依赖或没有覆盖不能变成精度通过。

查询包括独立非网格点、窗口与事件左右侧及可表示邻点；逐体报告位置/速度误差
及最差时刻。有限探针不构成连续区间误差上界。能量/角动量诊断仅用于适用的
无推力保守问题；运动外场的机械能变化不能直接判成积分缺陷。长期混沌场景的
参考失可信范围应单独标记，不能借统计相似替代单条轨迹的准确预报。
相位误差为采样时刻的包裹角差，不是累计丢失圈数的证明。

实际 Rail/CSPICE 对照固定 kernel 哈希、参考系、观测中心、时间与单位。缺少
明确的 adopted Rail 或 kernel 时记录原因并保持不完整；不下载、不生成替代
数据、不更新 Operator 配置或正式采用目录。实际 linear 与候选 Hermite 的精度
证据分别归属。简化动力学与 JPL 物理模型的差别不是同模型数值误差。
旧 CDE2TRK1 若省略 `units.time`，仅按已有 `*_seconds` 格式合同确认秒并记录
来源；显式错误单位仍拒绝。密集轨迹读取遵守 native 每次 262144 个体×时间行
的上限，分块消费全部查询，不改变传播窗口或丢弃探针。

容量 case 可以显式设置 `oracle=heyoka` 与 `reference_samples`。此时完整的
native 查询/输出仍按 `samples` 执行，固定抽样的船和时刻才进入独立高精度
参考；报告同时记录 `requested_query_times`、`reference_query_times`、
`checked_state_rows` 和 `output_points`。这让规模正确性有哨兵覆盖，又不会把
百万行的完整参考成本冒充吞吐或积分耗时。
误差曲线仅包含实际执行了独立参考的时刻，未抽查的输出时刻不填成零误差。

## 负载、资源与边界

开放输入按预定时间发送，上一条没完成也不等待。记录计划时间、实际发送时间、
最终最新结果完成时间与取消/合并结果。产品允许淘汰旧预览，故不要求所有旧
请求完成；要求旧结果不覆盖新 revision，停止输入后能恢复有效最终结果。

负载结果同时保存 `metrics.revision_latency`：所有完整结果和接收时仍为最新
 revision 的结果分别给出 count/min/p50/p95/p99/max，另记录首个有效分块、
 `revision_age`、最新结果比例和停止输入后的 `settle_time_ms`。原始
 `requests.jsonl` 的每个响应带有 `latest_revision_at_receive`、版本年龄和
 `latest` 标记；因此开放输入的总体 p95 不会再被误读为“用户看到的最新结果”
 p95。`arrival_mode=closed_loop` 的场景只在上一条当前结果完整后发送下一条，
 用于测服务自身的产能。

输入窗口持续到配置的 `duration_s`，最后一次输入提前完成不会缩短窗口；最终
结果在停止输入前已完整到达时，settle 明确记为 0。首块/完成明细即时写入
`revision-latencies.jsonl`，服务关闭、资源采样结束后才计算全量分位数，避免
测试工具持续保留明细而污染 RSS 曲线。报告内只嵌入最后 8192 个完成行，分位数
仍覆盖完整日志；外层整个验证进程的峰值可能包含事后汇总，应与窗口资源曲线分开。

浏览器负载把稳定 WebSocket 与主动重连作为独立 case；重连 case 的结果用于恢复
正确性，稳定 case 才能进入稳定连接的性能比较。两者仍以真实 Dashboard、
WebSocket、Worker、geometry 后下一次 rAF 为边界，rAF 是呈现机会，不是 GPU
扫描输出。

独立的 [Rail 质量—成本矩阵](../tools/benchmarks/orbital_rail_matrix.py) 使用冻结
[profile](../tools/benchmarks/orbital_rail_matrix.json)，通过本文的 managed WSL
诊断入口运行，不包含在 Standard/Nightly 默认档位中。它复用 adopted Rail 的
kernel、时间基准、天体和同一批 held-out 查询，对 3600/1800/900 秒的 linear 与
Hermite 候选分别记录误差、文件大小、加载、无缓存预测、全体 Rail 查询和诊断。
4 个成本块交替正/反顺序；每候选每块 12 次 warm，cold 与诊断另列。query 统计
的是每批 4096 次查询的平均耗时的分布，包含 ctypes，不是单次查询延迟的 p95。
候选位于 managed `temp/ephemeris/tests`，不采用到 DataRoot；输出目录必须新建，
失败证据保留。示例中的路径由本次安装身份和实际输入提供：

```powershell
.\tools\wsl\run.ps1 -DevArguments @(
  'exec','--','env','PYTHONPATH=src:.','python','tools/benchmarks/orbital_rail_matrix.py',
  '--installation','<verified WSL Release installation>',
  '--rail','<adopted Rail WSL path>',
  '--ephemeris-root','<verified manifest/kernels WSL root>',
  '--output-dir','temp/reports/<new report name>'
)
```

service 压力轮换缓存失效、换船、取消、worker 恢复、慢消费者。采集实际可得的
RSS、文件描述符、队列/缓存与子进程指标；不可得指标明确缺失，不构造估算值。
默认自然 GC，不能用强制 GC 掩盖持续增长。browser 通过真实 production frontend
与 Dashboard WS，live 另覆盖隔离 streamer/TCP/持续遥测。浏览器显示边界使用
geometry 后的 rAF，表示呈现机会，不表示物理屏幕发光或 GPU 完成。

live 场景的 Jolt contact 生命周期不包含在负载数字中，仍由完整 Release gate
的真实 Jolt TCP/原生机动验收独立覆盖；不称作完整 Jolt 长时压力认证。

每 case 有父进程截止与进程组清理，按此次创建的 session/pid 清理，不按端口
或名称杀进程。内存上限默认当前可用内存的一半，上限 8 GiB，下限 512 MiB；
受控进程组超过上限保留证据并中止场景。长 Nightly 预留配置的 soak 时间。
预算不足不能缩短 duration 后报成功，原始超时、部分进度和未运行项全部保留。

## 报告与验收语义

执行状态与 accuracy/correctness 检查分开。精度状态为 `passed`、`failed`、
`measured`、`not_evaluated`、`inconclusive`；没有预算就是 measured，没有参考
就是 not_evaluated，参考不可信就是 inconclusive。执行完成不是精度认证。

顶层 `completed` 只表示完整所选 profile 执行完成、无失败或不可信参考；所有
场景都取得具名 oracle 的精度通过才可能 `accuracy_certified=true`。包含容量和
负载的综合 profile 正常也不会声称全部精度认证。`failed` 保留明确失败；缺
case、超时、subset、参考不可信标记 `incomplete`。公共命令遇两者均返回非零。

HTML 生成误差随时间、耗时随规模、最新结果延迟随负载、资源随墙钟四类图，
无数据时明确显示缺口。吞吐/容量的单安装测量不能声称优化加速。后续性能采用
仍需不可变 A/B 安装、冻结请求、平衡顺序、计时与 profiling 分离及既有出口。
规模图的 elapsed 包含夹具构造、诊断、采样、参考计算与证据写入，是整项验证
成本；不能解释为纯积分耗时或生产吞吐率。

短回归验收测试程序自身：配置必须改变实际运行；未测不能通过；参考与真实
执行不可缺；单位/事件/燃料/稠密输出等已知故障必须被检查捕获；报告转义用户
文本，部分 JSONL 尾行损坏不抹掉之前证据。原 H1–H3 未通过的性能出口继续保留。

方法依据：[IAS15](https://arxiv.org/abs/1409.4779)、
[heyoka arbitrary precision](https://bluescarni.github.io/heyoka.py/notebooks/arbitrary_precision.html)、
[NAIF spkezr](https://naif.jpl.nasa.gov/pub/naif/toolkit_docs/C/cspice/spkezr_c.html)、
[坐标等价验证研究](https://arxiv.org/abs/2608.17032)。这些是方法来源，不是本机验证结果。
