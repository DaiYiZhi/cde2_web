# 当前版本 Rail 精度修复与成本报告

本轮复用现有 `hermite-v1` 三次 Hermite 插值，将新生成 Rail 的默认节点间隔
设为 120 秒，并完成当前 28 天体、365 天正式 Rail 的替换。精度按冻结的 P4
预算验收，加载与预测成本单独记账。历史 P4 性能出口仍为失败，H3/P5 的默认
状态不变。本轮不是重新申报那一轮性能优化通过。

冻结配置日期为 2026-10-15；原始日志各自保存 UTC 时间。本文收尾日期为
2026-10-16。全部源码编辑和 Git 操作在 Windows 主 checkout 完成；构建、
数值验证和计时通过 Windows runner 使用受管 WSL 环境。

## 方案与实际修改

[NAIF SPK 文档](https://naif.jpl.nasa.gov/pub/naif/toolkit_docs/C/req/spk.html)
说明了利用位置和速度约束的 Hermite，以及采用 Chebyshev 多项式的 SPK 表示。
对本轮现有数据，已有三次 Hermite 的位置多项式与其速度导数能够满足冻结预算。
更高阶或 Chebyshev 路径需要新的数据/解码合同，并没有本轮实测收益支撑，故未
引入另一套格式或插值内核。这是当前范围内的工程选择，并非算法全局最优结论。

- Python、flight core、Jolt 继续使用已有 Hermite 数学路径及严格浮点约束。
- CLI、Operator 新配置和前端默认改为 `hermite-v1` / 120 秒。星历页增加参数
  预设按钮，并说明 28 天体一年文件约 337 MiB；其他范围需要重新验证。
- 保存的旧配置缺少策略字段时继续解释为 `linear-v1`，缺少间隔时保留旧的
  1 小时语义。已有 `CDE2TRK1` 文件没有被改标签或按 Hermite 重新解释。
- 当前 Rail 的替换不再把节点间隔当作播放速度或预测调度间隔，保留当前
  runtime、输出和 future 配置；只在新覆盖范围不足时截短 future horizon。
- Jolt 原本对每帧执行 seek/read 来校验有限值。全年密集数据在 Windows/WSL
  路径上触发约 32 秒加载。现在通过同一个已打开文件执行约 1 MiB 的有界顺序
  分块读取，仍校验每个状态值；新增块交界、末行 NaN 和合法整文件回归。

## 冻结对象、预算与验证方法

保持 28 个天体的顺序、质量、半径、epoch、参考系和源 kernel 不变：

| 属性 | 旧文件 | 本轮文件 |
|---|---|---|
| 插值/节点间隔 | `linear-v1` / 3600 s | `hermite-v1` / 120 s |
| 格式 | `CDE2TRK1` | `CDE2TRK2` |
| epoch | 2026-05-21 00:00:00 UTC | 相同 |
| 覆盖 | 0–31,536,000 s | 相同 |
| 坐标与光行差 | ECLIPJ2000 / SSB / NONE | 相同 |
| 单位 | cm、cm/s、kg、s | 相同 |
| 帧数 | 8,761 | 262,801 |
| 字节数 | 11,782,522 | 353,212,532 |
| MiB | 11.24 | 336.85 |

文件约扩大 **29.98 倍**。通过实际生产生成器生成候选，单次生成、写出及验证
耗时 40.40 秒；这是一条观察记录，不是生成延迟分布。

沿用 [P4 profile](../tools/benchmarks/orbital_p4.json) 的预算，其 SHA-256 为
`54c116a35f02eed92031a54f0ac6e88c0eb2fe17243d88a24e371a6fbb1c7d10`。
本轮 [profile](../tools/benchmarks/orbital_rail_accuracy.json) 不放宽门槛。

| 对象 | 位置 max / p95 | 速度 max / p95 |
|---|---:|---:|
| 地球、月球各自 | 0.01 / 0.005 m | 1e-5 / 5e-6 m/s |
| 其余每个天体 | 1 / 0.5 m | 1e-3 / 5e-4 m/s |
| 3 个航天器用例 | max 0.1 m | max 1e-4 m/s |

对实际写出的全年文件，每个天体查询 **291,470** 个时刻，共 8,161,160 个
天体状态：包含每个区间中点、P4 非对称分层点、精确节点和节点两侧 nextafter、
首末区间、水星近日点日网格窗口，以及年内四个快速卫星窗口。每个窗口分别
检查 max 和 p95，旧文件在完全相同的时刻计算误差。另用生产生成器验证 164.4 秒
覆盖的非整尾段。所有 kernel 的大小、哈希及 SPICE 结构均按 manifest 验证。

参照为相同 kernel 的直接 CSPICE 状态查询。诊断向量计算与真实 Python/native
consumer 在 4096 个同一时刻逐位一致；Jolt 对重复、倒序、端点和节点邻域的
8 个查询也与 Python 逐位一致。有限时刻和窗口的验收结论保存为
`sampled_accuracy_passed=true`，不扩展为连续全域或任意任务的通用认证；
`accuracy_certified=false` 保留。

## 精度结果

28 个天体的全部规定窗口和短尾段通过。下表是同一查询集的全年最大位置误差，
新文件同时列出最坏窗口 p95，便于核对更严格的窗口预算。

| 天体 | 旧位置 max（m） | 新位置 max（m） | 新最坏窗口位置 p95（m） | 新速度 max（m/s） |
|---|---:|---:|---:|---:|
| 地球 | 9,981.369 | 0.001285 | 0.001199 | 1.1782e-6 |
| 月球 | 14,940.738 | 0.001312 | 0.001255 | 1.0816e-6 |
| 水星 | 101,598.459 | 0.002423 | 0.002353 | 3.9838e-7 |
| 火卫一 Phobos | 803,227.175 | 0.016816 | 0.015413 | 4.2223e-4 |
| 土卫一 Mimas | 1,859,600.328 | 0.012127 | 0.004211 | 3.5436e-4 |

Phobos 最坏窗口速度 p95 为 `4.1522e-4 m/s`，低于 `5e-4 m/s` 门槛；因此
不能仅凭地月毫米级结果忽略快速卫星的速度预算。所有天体的原始误差数组、
查询时间和逐窗口汇总都已保留。

3 个一小时/257 点航天器用例使用直接 CSPICE 外力的 IAS15 作为参照；这是
独立外力查询，**不是独立积分器**。用例使用的 7200 秒 Rail fixture 与正式文件
前 61 帧的状态 payload、天体元数据和单位已核对，逐位相同。

| 用例 | 位置 max（m） | 速度 max（m/s） |
|---|---:|---:|
| 地球圆轨道 | 0.002968 | 2.7941e-6 |
| 地球偏心轨道 | 0.001288 | 5.4076e-7 |
| 月球飞掠 | 0.0006625 | 2.3699e-7 |

这些结果只覆盖所列一小时场景，不代表长期航天器轨道精度认证。

## 加载和预测成本

冻结 28 源、单航天器、12000 秒预测、1024 个输出点、`rand_seed=17`。
4 个独立进程 block 交替顺序，每个 variant 共 20 次完整 Rail 加载、每个预测
模式 48 次后续调用；首次预测各 4 次单列。没有清空 OS 页缓存，因此“首次”
仅表示进程/缓存内的首次调用，不表示物理磁盘冷启动。

`uncached` 为 `cache=None`，每次恢复均重新加载和校验；`rail_reuse` 关闭整条
轨迹复用，每次确实重新积分；`trajectory_hit` 经断言确认命中封存轨迹。三种
模式在同一候选内的物理输出哈希完全相同。诊断与计时分开，结果层之间不相加。
不同插值候选会改变轨迹，未要求新旧文件物理结果逐位相同。

### 实际 Windows 数据卷，经受管 WSL /mnt/d 访问

这是本机正式 DataRoot 所用的存储边界。数值为 **p50 / p95，单位 ms**。

| 测量边界 | linear 3600 s | Hermite 120 s |
|---|---:|---:|
| RailTable 完整加载，含 SHA-256/验证，n=20 | 53.490 / 65.511 | 1439.685 / 1789.611 |
| 不复用 Rail 的完整 calculate，n=48 | 56.859 / 67.976 | 1475.226 / 1791.873 |
| 复用 Rail、实际重新积分，n=48 | 4.419 / 4.746 | 5.303 / 6.102 |
| 完整轨迹缓存命中，n=48 | 1.325 / 1.742 | 1.591 / 2.089 |

Rail 复用模式的首次预测 p50 / max：旧文件 `52.333 / 64.801 ms`，新文件
`1547.951 / 1592.101 ms`（各 n=4）。新文件重新积分保留了一个 `16.176 ms`
最大值，没有将其从样本中删除。缓存后的 p50 增量约 0.885 ms；未复用 Rail 时，
文件的全量扫描主导约 1.48 秒的 calculate 成本。

### 同一 WSL 原生 ext4 存储下的控制组

同样为 p50 / p95、ms。加入同节点 Hermite 3600 秒，仅用于区分插值算法和
文件增密成本；它未取得本轮精度采用资格。

| 测量边界 | linear 3600 s | Hermite 3600 s | Hermite 120 s |
|---|---:|---:|---:|
| RailTable 完整加载 | 4.627 / 6.401 | 4.818 / 6.346 | 120.190 / 121.912 |
| 不复用 Rail 的 calculate | 7.253 / 8.153 | 7.977 / 9.110 | 122.997 / 127.047 |
| 复用 Rail、重新积分 | 3.037 / 3.496 | 3.599 / 3.964 | 3.604 / 4.197 |
| 完整轨迹缓存命中 | 0.789 / 0.990 | 1.083 / 1.352 | 1.100 / 1.416 |

旧/新均为 89 个接受步、0 个拒绝步；force calls 为 2483/2504。没有观察到
积分步数收益。native attach p50 为 0.081/0.260 ms（各 n=4）。28 天体一次
查询的批量均摊 p50 为 0.702/1.086 μs，包含 ctypes 边界；不能当作单次查询
尾延迟。以上均不包含进程 IPC、服务队列、JSON 编码或浏览器绘制。

### Jolt 加载修复的独立对照

固定同一个 Hermite 120 秒全年文件，旧/新二进制各 4 次、交替顺序，计时包含
进程启动、完整文件有限值校验和 8 次查询。样本少，列 p50 / **max**（ms）：

| 存储 | 逐帧 seek/read | 顺序分块读取 |
|---|---:|---:|
| WSL 原生 ext4 | 126.823 / 128.762 | 40.467 / 45.933 |
| Windows 卷 /mnt/d | 31614.188 / 32936.962 | 1442.806 / 1589.452 |

Windows 路径 p50 降低约 95.4%，全部查询输出逐位一致。前一轮独立成本测量
中的约 32.22 秒 p50 原始记录也保留，未用修复后的数据覆盖。这些是独立加载
探针结果，不应加到 Python calculate 延迟上，也不代表整套演示启动时间。

### 内存

重新积分短窗时两者进程 RSS 约 53 MiB；在随后遍历全年随机查询后，新文件
进程 RSS 约 339–340 MiB，其中约 262 MiB 为 private clean 映射页，旧文件约
91 MiB。原始 `/proc/self/smaps_rollup` 快照区分 RSS/PSS/clean/dirty；这些是
指定阶段的观察，不是最大 RSS 测试或泄漏证明。不能宣称文件增密没有内存成本。

## 正式采用、配置与回退证据

正式文件已由现有 `RailAdoption` / Operator 采用流程在消费者停止后全量验证、
在 DataRoot 内暂存并原子提升，最后保存配置。配置 revision **17 → 18**；
语义差异仅是生成策略 `hermite-v1` 和 `sampleDtHours=120/3600`。

当前正式路径为 `D:\Code\cde2_runtime\data\rails\solar_system_de440.trk`。
runtime 3600 倍速、30 Hz、streamer `dtOut=120 s`、future `horizon=86400 s`、
`samples=720`、`every=3600 s`、`workers=4`、`maxPoints=24000` 全部保持原值。
生成输出仍使用原逻辑 temp 路径；消费者使用正式 data 路径。

- 新文件 SHA-256：`f80351e2f79694e71ad87c4f87a192eb360ba5b3d6bdcfd54fa2e8a79278a020`。
- 旧文件 SHA-256：`6d90cbb1f9468d9e2d2f5cf4d5c8206a46a8f65778c59abbe073aa582142ef0f`。
- 旧正式 Rail、原配置、原生成输出及其哈希保存在下述证据根的
  `adoption-v2/backup/`；成功后事务 journal 已清理。回退时应停止消费者并显式
  采用该已验证旧 Rail，按需恢复原生成参数；不要给新文件改标签。
- 首次本地采用脚本把报告附带的 path/bytes 字段传给严格 descriptor 比较，
  因身份不等在提升前被拒绝，旧正式哈希未变。修正脚本后成功采用；失败记录和
  两次操作脚本均保留。这不是放宽生产身份校验。

## Release 门禁、运行验证与身份

最终版本完整执行 `doctor`、`build -Config Release`、`test -Config Release`。
doctor 全部通过；42 个 Python 测试文件合计 **583 passed**、Playwright
**76 passed**、真实 Jolt TCP **3 passed / 0 failed**。完整机动验收包含
REBOUND/Rail TCP、预览/实际执行、revision、燃料、崩溃隔离与 100 次循环。

正式新 Rail 的 `start -NoBrowser` 达到完整 ready：Dashboard、JSONL streamer、
Jolt、binary producer 均 ready。随后发送真实 PTY Ctrl+C，观察到 5 个所属 PID
全部结束、6 个端口关闭、实例 sidecar 清理；再执行两次 `stop`，均返回 0。
Ctrl+C 导致前台 shell 返回中断码 1，退出验收依据是所属进程/端口/sidecar 的
实际清理结果，未将其伪报为正常自然退出。当前运行时处于停止状态。

最终 runtime digest：
`b342d4c22e7f4b1e066573956a972a2dd4c889a3b7b37e9214721205b3a07553`。
runtime input digest：
`f7ce3cdc02decddc33adaef5a84d634d1ff4bfed6add2a6fec2e397b4da249aa`。

精度和 Python/native 预测成本首先测于不可变版本
`485e6ed597df340883b61f968f3572312691bb7906f3885ec5459116e92d361f`。
最终版本与其相比，非 pycache payload 仅改动 Jolt、Operator controller/models；
68 个相关数值/生成文件（含 flight core、REBOUND/REBOUNDx、streams 和 generator）
哈希一致。因此前述数值结果适用于最终版本，Jolt 加载另外重测。所有安装 payload
均验证 manifest；未把不同算法版本的结果混为同版本性能对照。

门禁后仅补写本文及当前行为说明，按文档变更规则检查 diff/链接，不再重建未变的
运行输入。开始任务时存在的 11 个修改/未跟踪文件逐个核对哈希，保留原工作。

## 可复查文件

受管诊断入口是 Windows checkout 内的 `tools/wsl/run.ps1 -DevArguments
@('exec','--', ...)`；源码只在 Windows 修改。主验证工具为
[orbital_rail_accuracy.py](../tools/benchmarks/orbital_rail_accuracy.py)，参数必须
显式提供 installation、baseline Rail、ephemeris-root 和新的受管 temp/reports
输出目录；工具不采用数据。复现旧/新对照应使用备份的旧 Rail，不能把已替换的
正式路径继续当作 linear baseline。

本机证据根：`D:\Code\cde2_runtime\temp\reports\rail-accuracy-repair-20261015`。
不将原始 Rail、误差数组、运行状态或日志纳入 Git。

| 相对证据根的路径 | 内容 |
|---|---|
| `evidence/report.json` | 冻结 profile、kernel 身份、28 天体窗口、短尾、航天器、ext4 成本 |
| `evidence/quality/` | 每天体原始误差和共同查询时间 |
| `storage-evidence/report.json` | 实际 Windows 卷的逐进程/逐调用成本和物理哈希 |
| `jolt-evidence/report.json` | 最终 Jolt 旧/新交替结果、数值 payload 等价证明 |
| `spacecraft-file-prefix-parity.json` | 短窗 fixture 与正式 Rail 前 61 帧逐位等价 |
| `adoption-v2/report.json` | 采用结果、旧/新身份、配置 revision、备份及设置保留断言 |
| `build-jolt-fix.log`、`test-final.log`、`doctor-complete.log` | 最终完整公共门禁 |
| `lifecycle-*.json`、`lifecycle-*.log` | ready、所属 PID、Ctrl+C 和重复 stop 证据 |
| `public-gate-final.json`、`closeout-evidence-sha256.json` | 最终门禁摘要与证据哈希清单 |

后续如换 epoch、覆盖范围、天体集合或航天器任务，应针对新范围重新冻结预算和
采样验证。这里不启动新的优化轮次。
