# 高精度 Rail 大轨迹交付实验

实验与工程验证：2026-10-18 至 21；收尾复核：2026-10-22（Asia/Shanghai）。范围来自
[下一轮计划第 0.1 节](orbital-mechanics-next-round-plan.md#01-2026-10-17下一轮大轨迹交付优化)。

**本轮执行完成，唯一候选未采用，三个候选生产文件已恢复原默认字节。** 两个大输出主目标的
完整显示 p95 分别降低 23.41% / 25.08%，但 interactive 触发 5 个性能护栏条目，
候选另有 1 个浏览器堆内存上限条目，共 6 项未通过。1,808 对物理指纹与投影路径
全部相等。候选补丁、诊断、成功及失败样本均保留，没有调整门槛或启动第二候选。
工程门禁与性能采用分开记录；本轮不是新的轨道精度认证。

## 身份、工作负载与冻结规则

- A 为本轮实际默认 Release `e5074ac6d86a760305fae427ab753d1dfd683ab424c72d883ed9483a0fe52500`。
- B 为单个浏览器发布候选 `71e6b24fdce8daeadd6dc735e35e7b59614d7522c2ff6f6a499bdab777f9fe24`。
- 两版 Rail 均为已采用的 `CDE2TRK2 / hermite-v1 / 120 s`，28 天体全年，
  353,212,532 bytes，SHA-256 `f80351e2f79694e71ad87c4f87a192eb360ba5b3d6bdcfd54fa2e8a79278a020`。
- 派生 Rail 缓存明确关闭；IAS15、H3、数值策略和权威 Operator 配置保持不变。
  [安装比较](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018/installation-comparison.json)
  只发现前端主包及入口差异，Python/native 和工具链逐文件一致。
- 与上一轮旧 A `b342d4c…` 的短桥接包含 28 对同请求，物理与投影指纹全等，
  见[桥接核对](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018/history-bridge-check.json)。
  桥接不撤销上一轮缓存候选的护栏失败，也不充当本轮性能基线。

本轮沿用稳定 WebSocket、真实生产前端和 `ManeuverEditorPort`，服务端使用
正式原生预测 worker。固定 Earth 附近单船、850 kg 干质量、100 kg 燃料、
IAS15 `rand_seed=17`、29 个输出实体；单位由正式 Rail 元数据换算。
正常 confirm 为 3600 s/256 点，大输出 12000 s/8192 点；interactive 为生产
100 ms 限频、300 s/64 点，之后 8 次间隔 20 ms 的编辑并停止，测量 settle。
真实重新积分必须 integration > 0 且不是 trajectory hit；命中必须 integration = 0。

正式运行 8 个独立进程 AB/BA 配对块，每场景每块每版 25 次，首次 confirm 单列。
每进程 226 条记录，包括 `hit_prime` 和 `large_prime` 准备请求；准备请求只参加
语义核对，不参加性能出口。首次 confirm 已有初始 reference，不代表冷启动。
完整端点为最新完整几何之后下一 rAF；首显必须是最新 revision、有实际可见线段。
interactive 短弧按包围盒对角线至少 16 px，其他轨迹保留宽高各至少 16 px。
没有少发点或实体、降低精度、合并协议块或更改确认资格。

[选择登记](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018/selection.json)
先选择候选；随后完成两轮各 25 次的 A 基线，再在任何候选源码编辑前写入
[冻结登记](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018/candidate-registration.json)。
两个大输出完整显示 p95 比值均须 ≤ 0.8，p50 ≤ 1；其他首显/完整显示 p50、p95
比值均须 ≤ 1.1。绝对 p95 上限固定为 `max(1.25 × 冻结 A p95, 冻结 A p95 + 5 ms)`。
worker RSS/PSS/HWM 各 768 MiB、FD 64，service drain RSS 1536 MiB；浏览器
边界 JS heap 512 MiB、DOM nodes 50,000。门槛不随正式结果调整。

Intel Core Ultra 7 255H、16 逻辑处理器、affinity 0–15、Windows 高性能电源计划；
OMP/OPENBLAS/MKL 线程变量未设置，没有清空 OS 页缓存。Chromium 149.0.7827.55，
headless，1600×1100，deviceScaleFactor=1；每个进程核验同一浏览器 SHA-256。
正式批次期间源码、夹具保持冻结，未并行运行构建或其他性能实验。

## 诊断与唯一候选

[诊断探针](../tools/benchmarks/orbital_delivery_probe.py)在独立进程中细分
`_json_safe`、JSON 编码、UTF-8 字节计量、等锁、入队、锁内其他工作和剩余同步开销。
安全转换仍执行原函数字节码，只计外层调用；不逐元素/逐 read 写日志。
记录在内存聚合，关闭后输出。发送等待及异步 send 单列，不能与同步区间相加。
此探针仅用于本轮单客户端夹具，不是通用多客户端服务指标。

大轨迹诊断中安全转换约 130–240 ms，JSON 编码约 218–270 ms，而完整显示约
1.5 s；UTF-8 计量约 1 ms，锁和入队小于 1 ms。先选择的安全转换方向可回收成本
不足以支持两个完整端点各 20% 的目标，因此按计划转向浏览器发布，没有并行改编码。
Worker JSON parse 约 30–35 ms、post 约 22–40 ms；这些是边界测量，不能与全部
Vue/几何等待相加。详细同请求数据见
[归因记录](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018/diagnostic-attribution.json)。

CDP 主线程采样定位到 `freezeManeuverSnapshot` 的递归属性描述符遍历：
基线短诊断采样自耗时合计 2572.21 ms，候选 133.18 ms。它们是整段诊断累计，
不是单请求耗时，也不作为正式性能分布。详细探针与 CPU 采样在正式批次均关闭。

另按事先登记在 A 上完成 OFF/ON/ON/OFF 四个独立进程，不采 CPU profile。
每种状态每个热场景 n=6、首次 n=2；56 对物理/投影结果相等。完整显示的短对照：

| 场景 | OFF p50 / p95，ms | ON p50 / p95，ms | ON/OFF p95 |
| --- | ---: | ---: | ---: |
| 大输出重新积分 | 1388.30 / 1471.70 | 1387.50 / 1582.00 | 1.0749 |
| 大输出命中 | 1433.00 / 1634.10 | 1438.80 / 1511.50 | 0.9250 |
| interactive | 49.00 / 51.20 | 55.10 / 115.70 | 2.2598 |
| 停手 settle | 124.05 / 128.40 | 130.45 / 147.10 | 1.1456 |

这些结果包含进程间波动，不能用 n=6 宣称详细探针无开销，也不能把负差值解释成
探针带来的真实加速。比较对象是公共端点观测器，未测完全无观测器的产品时间。
全部场景首显、完整显示及服务端分布见
[开销分析](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018/probe-overhead-analysis.json)，
只用于解释诊断边界，不混入正式采用样本。

候选仅复用已验证轨迹块的深度不可变保证：接收器仍验证、复制并冻结每个 chunk，
私有 WeakSet 只登记该构造器创建的 root；发布快照时跳过这个已封存子树的重复遍历。
普通浅冻结对象、外部输入和 structuredClone 副本没有本地证明，仍递归冻结。
既有惰性展平、投影缓存、几何更新调度、协议和 worker 生命周期保持原样。
候选触发冻结退出条件后，核对工作区 diff 与预存补丁一致，只恢复上述候选的
三个生产文件；恢复后 SHA-256 逐一匹配实现前登记值。新增夹具、离线分析器和
两项不可变/所有权回归测试保留。见
[候选补丁](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018/candidate-production.patch)
及[恢复回执](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018/candidate-disposition.json)。

## 正式结果

以下均为 ms；首次每版 n=8，其余每项每版 n=200，准备请求不列入性能出口。
负的 p95 变化表示候选较快。完整显示为最新完整几何后下一 rAF：

| 场景 | A p50 / p95 | B p50 / p95 | p95 变化 |
| --- | ---: | ---: | ---: |
| 首次 confirm（非冷启动） | 169.45 / 207.50 | 138.95 / 166.70 | -19.66% |
| 正常 256 点重新积分 | 124.75 / 173.10 | 120.10 / 161.20 | -6.87% |
| 正常 256 点轨迹命中 | 116.25 / 167.60 | 61.15 / 131.40 | -21.60% |
| interactive 64 点 | 50.30 / 166.40 | 61.95 / 178.90 | +7.51% |
| 停手 settle | 127.40 / 153.30 | 126.45 / 157.20 | +2.54% |
| 普通 confirm 取消后恢复 | 152.30 / 1732.60 | 152.55 / 1877.80 | +8.38% |
| **大输出 8192 点重新积分** | **1515.10 / 1790.50** | **1224.60 / 1371.40** | **-23.41%** |
| **大输出 8192 点轨迹命中** | **1510.60 / 1812.10** | **1220.20 / 1357.70** | **-25.08%** |

同一批请求的首个有效可见几何后下一 rAF：

| 场景 | A p50 / p95 | B p50 / p95 |
| --- | ---: | ---: |
| 首次 confirm（非冷启动） | 95.50 / 121.40 | 87.85 / 114.80 |
| 正常 256 点重新积分 | 70.50 / 132.30 | 64.45 / 134.40 |
| 正常 256 点轨迹命中 | 65.60 / 127.60 | 59.20 / 126.60 |
| interactive 64 点 | 50.30 / 114.50 | 61.45 / 134.10 |
| 停手 settle | 125.70 / 137.10 | 125.35 / 140.80 |
| 普通 confirm 取消后恢复 | 151.75 / 1672.00 | 152.25 / 1814.20 |
| 大输出 8192 点重新积分 | 125.50 / 232.20 | 120.25 / 217.10 |
| 大输出 8192 点轨迹命中 | 120.90 / 221.00 | 118.55 / 215.50 |

完整逐块分布、所有层级及失败列表见
[原始配对汇总](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018/paired-complete.json)
与[冻结判定](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018/analysis-v1.json)。

下列为冻结判定全部失败项。比值按 B/A，首显和完整显示都包含对应几何后的下一 rAF。

| 护栏 | 实际值 | 冻结上限 |
| --- | ---: | ---: |
| interactive 首显 p50 比值 | 1.2217（50.30 → 61.45 ms） | 1.10 |
| interactive 首显 p95 比值 | 1.1712（114.50 → 134.10 ms） | 1.10 |
| interactive 首显 p95 绝对值 | 134.10 ms | 105.75 ms |
| interactive 完整显示 p50 比值 | 1.2316（50.30 → 61.95 ms） | 1.10 |
| interactive 完整显示 p95 绝对值 | 178.90 ms | 152.50 ms |
| B 第 6 组 large idle drain JS heap | 585.27 MiB | 512 MiB |

interactive 完整显示 p95 的相对比值 1.0751 没有超过 1.10；本项失败来自绝对上限。
同批 A 的 interactive 首显/完整显示 p95 为 114.50/166.40 ms，也超过这两个绝对
上限。保留这项不利证据，不能把 6 条失败等同于 6 个已证明由候选造成的退化。
首次、正常重新积分/命中、停手、普通取消及大输出首显均未触发本轮点估计性能护栏。

最近秩法计算 p95；以 8 个配对块为单位做 2,000 次 bootstrap，随机种子
20261018。大输出重新积分的 p95 B/A 为 **0.7659**，95% 区间 **[0.7071, 0.8221]**；
大输出命中为 **0.7492**，区间 **[0.7149, 0.7838]**。重新积分区间跨过 0.8，
因此即使合并点估计达标，也不能将至少 20% 的尾部收益解释成稳定保证。
interactive 首显 p95 区间为 [1.1012, 2.2268]；普通取消完整显示 p95 区间为
[0.8480, 11.2451]，反映重载尾部及块间波动，未触发点估计护栏不等于尾部已稳定。
本轮未更改原门槛为置信区间门槛；首次每版 n=8 的限制保留。

全部 16 个进程各有 226 条完整记录，合计 3,616 条、1,808 个同请求配对。
物理 FP64、事件、燃料、覆盖及身份指纹 1,808/1,808 相等；最终投影路径
1,808/1,808 相等。重新积分/命中状态、256/8192/64 点数、latest revision、
interactive 无确认资格、稳定单连接、无 commit/update、缓存默认关闭及关闭清理
均通过检查。没有浏览器错误或 helper stderr，终结错误只有预期的
`preview_superseded`（A 11 / B 14），A/B 19/22 个已观测 worker 均确认退出。

所有纳入端点统计的显示都是最新 revision。另统计所有 preview final 在主线程
接收时的新鲜度：A 2,026/2,414（83.93%），B 2,065/2,418（85.40%）。这包括编辑
过程中已过期的完成回执，不能把它们解释成实际显示；所选最新显示 100% 也不能
用来声称全部回执都新鲜。没有把服务端、Worker、Vue 和几何嵌套区间相加。

| 资源边界最大观测值 | A | B | 上限 |
| --- | ---: | ---: | ---: |
| worker RSS / PSS / HWM，MiB | 46.14 / 32.18 / 68.07 | 46.13 / 32.16 / 67.82 | 各 768 |
| worker FD | 9 | 9 | 64 |
| service drain RSS，MiB | 235.17 | 228.80 | 1536 |
| 浏览器 JS heap，MiB | 826.15 | 585.27 | 512 |
| 浏览器 DOM nodes | 77,360 | 47,545 | 50,000 |

A 在第 1、2、4、5、7 组有 heap 超限，第 1、4、5、7 组另有 DOM 超限；
B 在第 6 组有一次 heap 超限。两版完整记录均保留，候选没有因 A 也超限而豁免。
这些是正常请求段结束和大轨迹 idle drain 的边界快照，包含公共观测器与等待 GC
的对象，未强制 GC，不能据此证明或排除长期泄漏。

## 不利证据、验证和范围

- `diagnostic-v1` 最初用宽高均至少 16 px 判断短 interactive 弧，导致等待超时。
  原失败保留；修正为短弧对角线可见后才做冻结基线。没有更改生产几何。
- `baseline-freeze` 在会话中断时只完成 217 条记录，缺少正常清理证明，未用于冻结。
  恢复时确认无该批进程遗留，按事先登记重跑两轮完整 A 到新目录
  `baseline-freeze-v2`；不拼接中断样本。
- 冻结前两个 A 在 large idle drain 已有 JS heap 643.08/722.32 MiB 和 DOM
  52,353/52,239，超过预选上限。原证据与原上限均保留；不是候选新增退化证明。
  CDP 节点/heap 统计可能包含等待 GC 的对象，本轮未强制 GC，也不作长期泄漏结论。
- 外部 CPU 汇总脚本首次用混合整数类型键导致函数名为空；原摘要以
  `*-profile-summary-invalid-node-key.json` 保留，改用字符串键后从原始 profile 重算。
- `paired-v1` 在第 2 组基线中断，停在 157 条，浏览器关闭且 helper 收到 SIGHUP。
  `paired-resume-v1` 于 10 月 19 日再次在第 2 组的基线中断，仅 7 条；它使用
  反向 installation 参数保持 BA 顺序，所以原目录的 `00-candidate` 实际为 A。
  两次不完整进程及各自已完成的候选伙伴全部保留，不进入正式统计。
  10 月 20 日确认 WSL 已停止、夹具与候选哈希不变，再按
  [整对续跑登记](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018/resume-registration-v2.json)
  从第 2 组整对开始续跑；第 1 组使用原先完整 AB。10 月 20 日完成第 2–5 组后，
  `paired-resume-v2` 又在第 6 组基线的第 95 条中断；10 月 21 日按
  [第三次续跑登记](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018/resume-registration-v3.json)
  仅补第 6 组整对及余下第 7–8 组。所有中断伙伴均保留并排除，原 5 个完整配对
  不重测。有效配对来自 10 月 18、20、21 日，不能称为一次连续整批运行。
  续跑仅使用外部控制脚本，生产代码和夹具字节保持冻结；一度准备的 start-block
  入口改动在运行前已撤回，撤回登记保留，没有产生该版本测量。
- 原离线判定成功写出后，CDF 绘图因受管环境没有 matplotlib 失败。
  [原错误日志](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018/analysis.log)保留；
  没有改动锁定环境或重新采样。最终以完整数值表、区间和原始分布 JSON 交付，
  不声称已生成图像。

候选实现本身曾通过 Release build 和 11 项定向 Playwright（新增 2 项及既有
分块交付/调度测试）。冻结性能出口失败后恢复生产源码，在最终默认代码上完成
公共根门禁；未将默认代码的完整门禁报告成候选的完整门禁：

| 最终验证 | 结果 | 原始记录 |
| --- | --- | --- |
| `cde2.ps1 build -Config Release` | 通过；Vue/TypeScript、生产构建、Jolt/flight core 与安装身份校验完成 | [build-final.log](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018/build-final.log) |
| `cde2.ps1 doctor` | 32 passed，0 warnings，0 failures | [doctor-final.log](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018/doctor-final.log) |
| `cde2.ps1 test -Config Release` | 43 个文件共 593 项 pytest、78 项 Playwright、3 项真实 Jolt TCP 全通过，无测试跳过 | [test-final.log](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018/test-final.log) |

实施前已执行一次 doctor（32/32）；源码恢复后先 build 刷新所选安装，再完成最终
doctor 和完整 test，全部命令退出 0。原生机动 REBOUND/Rail TCP、预览/实时一致、
revision 边界、燃料核算、崩溃隔离和 100 次预览/提交/执行均属于这次完整根门禁。
新增两项前端测试在恢复默认后仍通过，验证所有权、FP64、共享前缀、克隆隔离、
未知浅冻结对象和惰性 getter 的既有合同。没有运行 Quick 替代门禁。

日志中的 artifact-integrity 故意失败属于篡改/路径穿越拒绝的负向合同测试，
相应测试均 PASS。另有既有前端 chunk 大小提示和 3 条 REBOUND 二进制载入时
函数指针重设 warning；原日志保留，不计为新的性能结论。

2026-10-22 公共
[version 复核](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018/version-final-20261022.log)
仍选择默认 `e5074ac6d86a760305fae427ab753d1dfd683ab424c72d883ed9483a0fe52500`；
正式 Rail 和 Operator 配置字节与初始记录一致，三个生产文件与冻结基线相同，见
[最终权威核对](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018/final-authority-check-20261022.json)。
完整门禁之后只补充本报告和计划执行记录；没有再改运行输入。
证据文件哈希及来源见
[证据索引](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018/evidence-index-20261022.json)。

证据总目录：
[rail-delivery-20261018](D:/Code/cde2_runtime/temp/reports/rail-delivery-20261018)。
[Python 夹具](../tools/benchmarks/orbital_delivery.py)、
[浏览器夹具](../tools/benchmarks/orbital_delivery.mjs)和
[离线分析器](../tools/benchmarks/orbital_delivery_report.py)保留可复查输入及严格判定。
工具必须通过 Windows 根文档的 managed WSL `exec` 使用；安装、Rail、输出目录均
由显式参数提供，不把本机路径作为公共默认值，不写 shadow 或 immutable payload。

固定快照夹具不包含 live streamer/Jolt 转发；下一 rAF 是浏览器绘制机会，
不是物理屏幕/GPU 完成。截图的中文字体在受管 headless 环境中存在缺字，
不以截图证明产品字体兼容性。窗口边界资源观测不证明长期无泄漏。
保留 `accuracy_certified=false`，没有扩展误差传递、重试 Rail 缓存采用、开启 H3、
修改 worker 生命周期或追加完整 Nightly/长测。既有故障退出与新请求重叠的
`prediction_crashed / Broken pipe` 窗口仍是单独问题，本轮没有自动重试或宣称修复。
