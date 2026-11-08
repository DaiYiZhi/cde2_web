# 高精度 Rail 预览加载与恢复实验

执行日期：2026-10-16 至 17（Asia/Shanghai）。范围来自
[下一轮计划第 0 节](orbital-mechanics-next-round-plan.md#0-2026-10-16采用高精度-rail-后的下一轮)。

**结论：完成一个 WSL 原生文件系统派生 Rail 缓存候选，保留为默认关闭的实验。
已有副本时，worker 重建后的最新完整可见结果 p95 降低 79.0%，但非目标护栏
未全部通过，不能采用为默认。正式 Rail、IAS15 数值策略、协议及 H3 开关未变。**

## 冻结身份与候选选择

- A：已采用的 Release `b342d4c22e7f4b1e066573956a972a2dd4c889a3b7b37e9214721205b3a07553`。
- B：开启候选的测量安装 `88981bd63127dc4825c1476267f8bc05079cb8250c0c65c6182475ad735ecf10`。
- 两版使用同一正式 `CDE2TRK2 / hermite-v1 / 120 s`、28 天体全年 Rail，
  353,212,532 bytes，SHA-256
  `f80351e2f79694e71ad87c4f87a192eb360ba5b3d6bdcfd54fa2e8a79278a020`。
- Windows source/Git 为 `D:\Code\cde2_web`；全部项目执行通过 Windows 根入口
  或文档规定的 managed WSL 诊断入口。无 Windows Python/Node 开发执行。

先用真实 Dashboard/WebSocket/原生预测服务诊断普通编辑、confirm/reference
取消和故障恢复。逐次读取写日志的探针明显拉长了 Rail 扫描，因此早期看到的
普通取消重启频率不能直接用于选择生命周期改动。关闭探针后，普通 confirm
通常在后续取消到达前已完成；不可避免的 worker 重建中 restoration 才占主导。
本轮因此只尝试存储候选，没有改取消策略、worker 生命周期或交付协议。

正式样本进一步印证这一范围：每版 200 次普通 confirm 取消，A/B 分别只有
6/5 次取消到活跃 job；另各有 8 次刻意取消正在加载的 reference。
不能把恢复收益推广成每次普通编辑都快 79%。

预登记见[原冻结文件](D:/Code/cde2_runtime/temp/reports/rail-lifecycle-20261016/candidate-registration.json)。
主目标是“已有派生副本、已确认旧 worker 退出后的首次最新完整可见预览”：
p95 比值不超过 0.8，p50 不退化。其他首显/完整显示 p50、p95 比值不超过 1.1；
同时沿用实现前冻结的绝对 p95 上限，不以本批更慢的基线重算。

## 工作负载和计时边界

[Python 夹具](../tools/benchmarks/orbital_rail_lifecycle.py)和
[浏览器夹具](../tools/benchmarks/orbital_rail_lifecycle.mjs)加载已验证的不可变安装，
使用正式生产前端、稳定 WebSocket、`ManeuverEditorPort` 和 native IAS15 worker。
固定单船在 Earth 附近，850 kg 干质量、100 kg 燃料，`rand_seed=17`；正式 Rail
原始单位为 cm，夹具按元数据换算。快照时间不前进，不允许 save/commit/update，
不执行真实飞行或更改正式 Operator 状态。

- 8 个独立进程配对块，交替 AB/BA。每版每块 25 次热循环、25 次崩溃恢复；
  大输出每块 3 次，首次 confirm、reference 取消、超时恢复各 1 次。
- 正常 confirm 为 3600 s/256 点，大输出为 12000 s/8192 点，29 个输出实体。
  拖动使用生产 100 ms interactive 限频、300 s/64 点路径，8 次间隔 20 ms 的编辑，
  从停手到最新完整结果记录 settle。
- `hit_prime`、`large_prime` 明确保留为准备请求，纳入数值/语义核对，
  不纳入性能出口。实际命中必须 `trajectory_cache_hit=true` 且积分时间为 0；
  改参和恢复必须确实重新积分。
- 浏览器以同一本地时钟，从输入/停手到有效几何更新后的下一 rAF。
  几何必须有实际线段、包围盒可见、revision 为最新、完整覆盖与点数正确。
  服务 restoration、integration、queue、poll、broadcast 通过 request ID 关联；
  这些区间存在嵌套，不能相加。
- Intel Core Ultra 7 255H，16 个逻辑处理器，affinity 0–15，Windows 高性能电源计划；
  OMP/OPENBLAS/MKL 线程变量未设置。所有有效运行 Chromium 版本、可执行文件 SHA、
  viewport 均相同，详见 registration/result。没有清空 OS 页缓存。

执行会话在原第 8 块的最后一个基线进程中断：15 个进程已完整结束，最后一项只写入
129 条样本，没有正常关闭证明。原目录全部保留；续跑前未发现本次基准或
multiprocessing 遗留进程。仅以新目录补跑第 8 块整对 BA，保持配对内处于同一时段，
不拼接中断进程的样本；原第 8 块完整候选也保留但不进入最终配对统计。
见[续跑登记](D:/Code/cde2_runtime/temp/reports/rail-lifecycle-20261016/resume-block7-registration.json)。

最终为 16 个完整进程、2,592 条记录、1,296 对同请求结果。
[汇总输入](D:/Code/cde2_runtime/temp/reports/rail-lifecycle-20261016/paired-complete.json)
显式记录每个进程的原始证据目录，
[离线分析器](../tools/benchmarks/orbital_rail_lifecycle_report.py)检查请求、FP64 指纹、
投影路径、真实积分/命中、新鲜度、资源、退出及原冻结护栏，并执行 2,000 次配对块重采样。

## 结果与未通过项

以下为浏览器最新完整几何后下一 rAF，单位 ms；A/B 每列为 p50 / p95。

| 场景 | 每版 n | A | B |
| --- | ---: | ---: | ---: |
| 首次 confirm（已有初始 reference） | 8 | 146.25 / 172.70 | 169.40 / 202.60 |
| 热重新积分 | 200 | 119.90 / 171.20 | 121.60 / 171.90 |
| 完整轨迹命中 | 200 | 113.60 / 149.40 | 114.25 / 164.30 |
| 拖动停手 settle | 200 | 128.05 / 173.60 | 127.70 / 151.30 |
| 普通 confirm 取消后停手 | 200 | 150.95 / 181.10 | 152.55 / 174.80 |
| 大输出重新积分 | 24 | 1492.10 / 1646.10 | 1502.65 / 1691.80 |
| 大输出轨迹命中 | 24 | 1479.55 / 1693.80 | 1469.70 / 1640.20 |
| 活跃 reference 取消后恢复 | 8 | 2148.10 / 2288.30 | 507.85 / 586.00 |
| worker 崩溃后重建（主目标） | 200 | 2021.15 / 2328.30 | 427.30 / 488.70 |
| 超时后恢复 | 8 | 2005.75 / 2236.90 | 440.70 / 488.10 |

主目标 p50/p95 降低 78.86%/79.01%。配对块 bootstrap 95% 比值区间分别为
`[0.2076, 0.2161]` / `[0.2016, 0.2190]`。主目标首显 p50/p95 从
1976.70/2278.10 降至 379.40/424.60。worker restoration 从
1747.51/2026.21 降至 165.84/173.24，说明此恢复收益与加载路径变化一致。

**整体出口失败，共 6 个护栏条目：**

| 项目 | 观察结果 | 原门槛 |
| --- | --- | --- |
| 首次 confirm 完整帧 p50 | 169.40 / 146.25 = 1.1583 | ≤ 1.1 |
| 首次 confirm 完整帧 p95 | 202.60 / 172.70 = 1.1731 | ≤ 1.1 |
| 轨迹命中首显 p95 | 128.90 ms | ≤ 87.125 ms |
| 轨迹命中完整帧 p95 | 164.30 ms | ≤ 148.75 ms |
| 大输出重新积分首显 p50 | 185.65 / 148.45 = 1.2506 | ≤ 1.1 |
| 大输出重新积分首显 p95 | 257.90 ms | ≤ 241.375 ms |

当批 A 也超过部分旧绝对上限，例如轨迹命中首显 128.60 ms、大输出重新积分首显
258.70 ms。原冻结样本较少，当前尾部与其并不完全相同；这不能证明所有超限都由
候选造成，也不能据此放宽原上限。首次 confirm 仅 8 个样本，median 比值区间
较宽，同样不作普遍因果结论。按已登记规则仍判失败，停止此候选的性能采用，
不另跑批次寻找通过值。逐块 p50/p95/max、首显、几何、服务层和区间均见
[完整分析](D:/Code/cde2_runtime/temp/reports/rail-lifecycle-20261016/analysis-v1.json)。

### 首次构建成本完整单列

每个候选独立进程从空的派生缓存目录开始。初始 reference 的请求到浏览器终端包接收
p50/p95 为 A **1903.55/2073.80**，B **2400.05/2705.00** ms；
候选 median 多 496.50 ms，约 26.1%。这是包接收端点，不是可见几何，不能与上表
rAF 端点混称。对应 worker restoration 为 A 1725.19/1900.92、
B 2227.90/2528.03 ms，包含首次源读取、复制、完整校验和恢复。

独立读取探针只用于归因，不计入上述性能分布。
[读取计数](D:/Code/cde2_runtime/temp/reports/rail-lifecycle-20261016/candidate-read-counts.json)
记录首次 source 读取 353,212,532 bytes，stage/final 副本共验证读取 706,425,064 bytes。
后续完整重建只对权威文件打开并核对 stat，源数据读取为 0；每次仍完整读取并验证
353,212,532 bytes 的副本。正式副本不是靠文件名里的 hash 获得信任。

## 完整性、资源和实现边界

全部 1,296 对请求的 FP64 时间、位置、速度、事件、节点、燃料、覆盖与终态指纹相同，
全部 1,296 对投影路径也相同。每个进程只有一条稳定 WebSocket，未发现浏览器错误；
选中计时的最新完整显示全部匹配目标 revision。

编辑期间全部完成预览的接收时新鲜度为 A 1554/1918（81.02%）、
B 1566/1920（81.56%）。这一分母包含仍在编辑时已被更新输入取代的结果；
它不等于选中计时端点的最新显示比例，不能拿全部 completed 的延迟充当最新预览。
正常执行记录中的终结错误为预期的 `preview_superseded` 和 `prediction_timeout`；
每版 8 个超时注入均终结并成功恢复。

| 资源 | A 最大观测 | B 最大观测 | 冻结限制 |
| --- | ---: | ---: | ---: |
| worker RSS / PSS，KiB | 47232 / 33114 | 52032 / 33892 | 各 768 MiB |
| worker VmHWM，KiB | 69196 | 73916 | 768 MiB |
| worker FD | 9 | 9 | 64 |
| service drain RSS，KiB | 237008 | 231348 | 1536 MiB |
| service VmHWM，KiB | 237480 | 239644 | 单列峰值 |
| 关闭并确认退出的 worker | 246 | 245 | 退出后存活 0 |

每个候选缓存根仅有当前权威的一个 353,212,532-byte、`0444` 副本，另有小型 binding
和 lock，未遗留 `.part`。32 MiB 轨迹缓存预算未改变，不能把它当进程总内存上限。
上述是边界采样与内核高水位，不是长期无泄漏证明，没有扩展 6–8 h 长测。

[实现](../src/cde2/streams/rail_cache.py)通过 `/proc/self/mountinfo` 发现 Windows 卷；
仅 Linux、显式 `CDE2_PREDICTION_RAIL_CACHE=1`、大于等于 32 MiB 的 CDE2TRK2
输入进入实验路径。默认未设置、`0` 或其他值均沿用正式文件直读。
`CDE2_RAIL_CACHE_ROOT` 可指定 Linux 原生绝对目录，缺省为受管 `state_root/cache/rails`；
不得放入应用、shadow/安装或权威 DataRoot 内，不接受符号链接根。

每个权威路径仅保留一个当前副本。5 s 有界文件锁协调并发创建；复制后完整验证
descriptor/SHA-256/有限性，再原子替换。返回表的权威路径和 descriptor 不变，
验证的副本打开句柄直接供 native 映射使用；源文件 dev/inode/size/mtime/ctime
及副本打开句柄变化均会失效。损坏副本从权威重建；身份不一致和复制期间源变化
拒绝使用。存储或锁可用性错误退回已完整验证的权威直读，不掩盖身份错误。
测试覆盖空格/Unicode 路径、并发、损坏、替换、读取中变更、符号链接、锁超时及
默认关闭/显式启用。该开关是 Linux 预测进程的实验环境变量，没有新增 Operator
产品开关或自动 Windows 环境转发。

## 保留的不利证据和工程门禁

证据总目录为
[rail-lifecycle-20261016](D:/Code/cde2_runtime/temp/reports/rail-lifecycle-20261016)。

- `diagnostic-v1`：逐 read 日志显著放大加载时间，不能用于正式性能采用。
- `baseline-freeze-v1`：夹具错误解释 cm 单位，且把 reference 的 busy 状态误当成
  完整几何未出现；`baseline-freeze-v2`：new draft 的 reference 同步发出，时间戳取晚。
  修正测量后才使用 `baseline-freeze-v3` 冻结护栏，旧目录保留。
- 初始单元测试把缓存放在逻辑 app-root 内，被正确拒绝；测试隔离 app/data roots 后
  通过，没有放宽生产路径保护。
- `candidate-smoke-v1`：刚 kill 的进程 `/proc/fd` 读取发生权限竞争。
  修为“资源暂不可读”，不虚报为已经退出；v2 完成。
- `paired-v1`：第 22 次基线故障注入中，kill 信号尚未完成时新请求到达，安全返回
  `prediction_crashed / Broken pipe`，夹具却继续等待成功几何。保留该边界证据；
  后续仅在注入控制内 `join(2 s)` 确认旧进程已死，再开始新输入计时。
  该终止窗口没有被本次缓存代码修复，也没有加入自动重试。
- `paired-v2` 最后进程中断和单块续跑见上文；未覆盖任何原始记录。
- `analysis-v1.json` 保留 6 个失败护栏，最终默认关闭，不撤销失败。

最终公共工程门禁全部通过：

- `doctor`：Windows 和 WSL 检查全部通过，WSL 32 passed / 0 warnings / 0 failures。
- `build -Config Release`：完成不可变安装和 Windows 安装身份核验。
- `test -Config Release`：43 个 Python 文件合计 **593 passed**，其中缓存专项
  **10 passed**；Playwright **76 passed**；真实 Jolt TCP **3 passed / 0 failed**。
  必需测试没有跳过，包含 REBOUND/Rail TCP、preview/live、revision、燃料、
  预测崩溃隔离与 100 次 preview/commit/execution 循环，未使用 Quick 替代。

最终默认关闭的 runtime 为
`e5074ac6d86a760305fae427ab753d1dfd683ab424c72d883ed9483a0fe52500`，
runtime input 为 `4deb1a6e98324a29ce6e6d6bff305cf9c390d1e004947d7f31b682ad885e49e9`。
性能表对应上面的开启候选安装 B；最终版本关闭默认开关，并将额外 fd 失效检查
限定到派生副本，没有把最终默认路径当作 B 宣称收益。

日志见 [build-final.log](D:/Code/cde2_runtime/temp/reports/rail-lifecycle-20261016/build-final.log)、
[doctor-final.log](D:/Code/cde2_runtime/temp/reports/rail-lifecycle-20261016/doctor-final.log)、
[test-final.log](D:/Code/cde2_runtime/temp/reports/rail-lifecycle-20261016/test-final.log)。
最初 doctor 的 stale-build 失败保留在 `doctor.log`，由公共 build 修复。
正式 Rail 和 Operator 配置再次核对原采用回执，哈希与字节数未变，见
[权威身份收尾](D:/Code/cde2_runtime/temp/reports/rail-lifecycle-20261016/authority-final.json)。
门禁后仅补写文档和外部证据索引，检查 diff/链接，不重建未变化的运行输入。
无运行编排改动，不增加 start/stop 生命周期实验；不追加全 Nightly。

固定快照不含 live streamer/Jolt 转发，headless Chromium 的 rAF 代表渲染机会，
不代表 Windows GPU 物理上屏。误差传递按用户决定暂缓，原
`sampled_accuracy_passed=true` / `accuracy_certified=false` 含义保持不变；
H3 原失败和默认关闭状态保持。本轮到此候选及证据收尾，不自动启动下一候选。
