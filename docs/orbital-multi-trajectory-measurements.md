# 多物体、双管线月级轨迹测量

日期：2026-10-29 至 2026-10-30。状态：七个预登记场景各取得一次有效观察；六个接纳场景
首次背景和编辑器预览均完整显示，一个超预算场景按原限制拒绝。新增测量工具、验证器和
本报告，未修改生产采样、协议、调度或渲染算法，未采用任何性能候选。

用户要求直接进入多个物体、多条轨迹的测量，因此从
[L1 生产者诊断](orbital-long-horizon-review.md#2026-10-29l1-月级生产者诊断)
转到本次矩阵，没有先补跑原计划的一船 L2。此次覆盖真实生产双管线、4/8 艘船、5–36 条
背景轨迹、混合 1/30 天、缩放、参考系切换和 90 天边界；它不等于原 L2–L4 全部完成。

## 主要发现

1. **共享时间网格已经造成实际显示分辨率损失。** 默认 1 天/720 点与两条 30 天/8192 点
   同时请求时，生产包为 32 × 8192 点、统一间隔 316.445 s；浏览器短轨迹实际各为
   **274 点**，不是配置中的 720 点。总显示点数为 `30 × 274 + 2 × 8192 = 24604`。
2. **重复生成背景几何是明确的成本来源。** 4 船、32 条 30 天轨迹只有一个背景结果 ID，
   约 40 s 中却产生 325 个带背景的 viewer frame，累计向主线程传递 **487.5 MiB**
   背景位置数组。初始阶段 Worker 定时任务 p95 为 138.9 ms；5 条轨迹为 27.0 ms。
   这是两个单次负载的观测差异，不是 A/B 提速倍率。
3. **90 天有独立的下游延迟问题。** 背景生产者约 7.725 s 就产出完整包，首次场景绘制
   却到 17.492 s。相同结果的 feed→浏览器 WebSocket 回调估计为 **9.377 s**；目前
   没有细分 Dashboard 出站排队、发送和浏览器消息派发，不能把这段时间直接归因于
   积分、网络或某个主线程函数。
4. **最新结果仍有显示缺口。** 六个接纳场景的首次预览均完整显示；参考系变化触发的
   后续请求中，8 船优先集合的 revision 10、90 天的 revision 9/10 后端均完成，观察
   结束仍未完整显示。缺失延迟保留为 null，没有用部分结果或观察窗口长度补成成功样本。

## 冻结条件与证据身份

所有测量使用原 A 的只读 Release payload：
`7399124a5b020801c8133e452d8f46325f4195635b78579e36048037c600a44a`，
runtime inputs digest 为 `1412ca5b984d894225a9d92585704103ce99a29f161b1ee02d77df11205cde07`。
正式 `solar_system_de440.trk` SHA-256 为
`f80351e2f79694e71ad87c4f87a192eb360ba5b3d6bdcfd54fa2e8a79278a020`。
它是 28 引力源、ECLIPJ2000、cm/cm/s/kg 的 Hermite Rail，覆盖 0–31536000 s。
既有 0.4 和 Rail 缓存候选继续不采用，`CDE2_PREDICTION_RAIL_CACHE=0`。

- 每例新建一次可丢弃的 Rail streamer、生产 TCP reader/Dashboard、原安装前端和测试
  Chromium。通过生产命令在空场景前向跳到 t=120 后暂停、添加船体，再以 1 倍、30 Hz
  配置运行。没有提交/执行机动，没有修改 Operator 或持久计划。
- 第 i 艘船初始半径 `7000 + 100*i` km，相位 `i*pi/4`，倾角 `(i mod 4)*pi/12`，
  相对地球圆轨道初速；干重/燃料为 850/100 kg，引力质量为零。实际初态、单位和添加
  命令都在各例 `fixture.json`。所有 28 个引力源均保留，显示集合不改变物理模型。
- 使用 native IAS15 / `single-v1`。一个活动编辑器预览第一艘船的零 Δv 节点，scheduled
  effective=720，包含 600 s 前缀；其输出仍包含 32/36 个实体。背景显示 5/9 个优先
  实体（船和地球）或全部 32/36 个实体。此次没有并行打开多个独立编辑器。
- 同次输入提交背景配置和编辑器预览；按 native job 区间确认两条链确实重叠
  3.636–7.640 s。背景刷新间隔为 3600 仿真秒，每例观察约 40 s，六例各只有一个
  背景结果 ID。初始阶段后，约 20 s 缩小十倍，25 s 切惯性参考系，30 s 恢复地心和缩放。
  操作以实际记录时间为准；总墙钟为 40.454–42.271 s，不能当成 30/90 天实时推进。
- 原生请求截止仍为 30 s；单例 supervisor 为 180 s；raw browser heap 512 MiB、DOM
  50000、streamer 进程树 RSS 2 GiB、各诊断日志 64 MiB。未放宽限制、减少请求点数
  或重复已完成场景寻找更好结果。

Chromium `149.0.7827.55`，1600×1100、DPR=1，headless，ANGLE Vulkan **SwiftShader**。
浏览器执行文件 SHA-256 为 `2d18db9d8608b052b6a552ee00ec1e830f93692e928b65ecc67d693bd33fe801`；
安装中的 Worker bundle SHA-256 为
`1e5bbfb6ab50c2f83114f4970664b81df14539e19cad4e9796c77837a885ca56`。
边界探针仅注入测试响应，不修改安装文件。CPU/OS 文件缓存状态未控制，探针开销未扣除，
这些结果不能证明硬件 GPU 帧率或稳定尾延迟。

## 首次完整结果

“背景首显”是输入到带对应结果 ID 的场景 draw submission；“预览完整显示”按 request、
revision、完整终态及渲染标记关联。它们都不代表 GPU 完成或屏幕扫描输出。Worker 列仅取
初始 concurrent 阶段中已有背景的定时任务，从 timer callback 开始到 viewer postMessage，
主要包围 viewer 构建，**不是孤立的采样函数计时**。p95 使用 nearest-rank；这是单次运行
内部的任务分布，90 天只有 23 个定时任务样本。

| 场景 | 背景实体 × 输出点 | CDE2FT1 实际字节 | 背景生产者完整包 | 背景首显 | 预览完整显示 | Worker p95 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 4 船，优先集合，30 d | 5 × 4096 | 664256 | 4.156 s | 4.392 s | 4.255 s | 27.0 ms |
| 4 船，全部，30 d | 32 × 4096 | 4205104 | 3.726 s | 4.208 s | 3.806 s | 138.9 ms |
| 8 船，优先集合，30 d | 9 × 4096 | 1188840 | 4.929 s | 5.304 s | 5.234 s | 51.8 ms |
| 8 船，全部，30 d | 36 × 4096 | 4729696 | 5.830 s | 6.229 s | 5.931 s | 192.3 ms |
| 4 船，混合 1/30 d | 32 × 8192 | 8407616 | 4.231 s | 4.738 s | 4.346 s | 36.1 ms |
| 4 船，全部，90 d | 32 × 4096 | 4205104 | 7.725 s | 17.492 s | 17.234 s | 165.1 ms |
| 8 船，全部，30 d 超限 | 请求 36 × 8192 | 无完整包 | 拒绝 | 无 | `preview_too_large` | 无样本 |

六个背景结果均核对原始 horizon、每实体首末时刻、点数和 source/feed/WebSocket 的
结果 ID/metadata/字节数一致；预览核对同一 generation 的有序连续块、实体列表、原始
coverage 和完整终态。它们证明本次交付完整性，不证明物理误差或折线投影误差达标。
表内混合场景 preview 仍为 30 d/4096；其背景显示点数只有 24604，不能把较低 Worker
耗时当成保留同等质量的优化收益。

超限例的 `36 × 8192 = 294912` 超过现有 262144 点上限。背景 `future_request` 返回
false，日志明确记录 required future entities exceed point budget；三个预览 revision
都收到 `preview_too_large`。未静默降采样，未输出成功延迟。结束时前端 error 字段已被
后续参考系流程清空、displayedRevision=-1、背景为空；不能声称产品提供了持续可见的
背景预算提示。本例只观察到一次背景接纳拒绝，未发现可据以判断的重复请求风暴。

## 计算、交付和显示分别发生了什么

首次 native 作业的代表性分段如下。restoration、integration、sampling 为既有 Worker
标量诊断区间；底层 `integrate_wall_ns` 已包含在 integration 内，不能再次相加。不同
管线的并发区间也不能相加为用户等待时间。

| 场景 / 作业 | restoration | integration | sampling | 接受/拒绝步 | 300 s 事务 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 4 船全部 30 d / preview | 1.760 s | 1.510 s | 0.108 s | 17288 / 0 | 8641 |
| 4 船全部 30 d / future | 1.758 s | 1.542 s | 0.106 s | 17287 / 0 | 8640 |
| 8 船全部 30 d / preview | 2.203 s | 3.012 s | 0.197 s | 17288 / 0 | 8641 |
| 8 船全部 30 d / future | 2.217 s | 3.039 s | 0.200 s | 17287 / 0 | 8640 |
| 4 船全部 90 d / preview | 1.963 s | 5.143 s | 0.169 s | 51848 / 0 | 25921 |
| 4 船全部 90 d / future | 1.960 s | 5.208 s | 0.173 s | 51847 / 0 | 25920 |

更多船确实增加积分工作；不能把所有问题都称为“只在渲染”。同时，本次 90 天约 9.38 s
下游间隔明显超出其 7.73 s 的生产者完整输出时间，继续优化积分不能自动解决它。
跨进程时钟用五次取最小 RTT 的 offset 估计，半 RTT 为 1.60–2.75 ms；90 天为 1.75 ms。
90 天观测中的最大主线程 long task 为 198 ms，没有测到一个持续 9 秒的单次任务。

在 4 船全部 30 d 的初始阶段，125 个带背景 viewer frame 重复传递 187.5 MiB 背景数组，
其 Worker timer p95 138.9 ms；缩小十倍后为 133.0 ms，惯性参考系 45.7 ms，恢复地心
201.2 ms。缩放后每帧仍为 32 × 4096 点，尚无随投影尺寸减少这部分点数的证据。
主线程 Worker 回调 p95 约 0.1 ms、初始 render callback p95 约 1.4 ms；前者不含随后
Vue flush，后者不含 GPU 完成，不能据此宣称主线程全部工作只有这些时间。

同一例整个窗口的 WebGL bufferData/bufferSubData 共 85.920 MiB，5 条优先轨迹例为
121.175 MiB。这个数覆盖**所有场景 buffer**，还受实际帧数、裁剪和其他几何影响；
不能与仅背景的 Worker transfer bytes 当成同一个分母，也不能把 32 条的较低 GPU
上传总量解释为每帧成本更低。此次并未孤立测量真实硬件 GPU 执行成本。

## 最新性、资源和可见性缺口

| 场景 | 权威推进工作 p95 / max | 遥测 source→main p95 / max | raw heap 峰值 | DOM 峰值 |
| --- | ---: | ---: | ---: | ---: |
| 4 船优先 30 d | 0.607 / 5.658 ms | 164.6 / 1765.0 ms | 96.28 MiB | 16927 |
| 4 船全部 30 d | 2.167 / 14.096 ms | 220.9 / 1184.5 ms | 74.48 MiB | 10055 |
| 8 船优先 30 d | 3.218 / 8.864 ms | 2362.6 / 5895.9 ms | 76.29 MiB | 16485 |
| 8 船全部 30 d | 2.906 / 9.787 ms | 338.0 / 1187.7 ms | 75.07 MiB | 13098 |
| 4 船混合 1/30 d | 1.859 / 12.548 ms | 166.7 / 1146.0 ms | 93.80 MiB | 16040 |
| 4 船全部 90 d | 1.483 / 4.531 ms | 4975.0 / 9671.4 ms | 79.53 MiB | 15097 |
| 8 船 8192 超限 | 0.599 / 13.547 ms | 59.5 / 153.6 ms | 69.51 MiB | 15176 |

推进工作指 `advance_to_boundary` 调用耗时，非 Jolt 工作、IAS15 单步或整帧延迟。
遥测按同一仿真时刻关联源端 snapshot 和 viewer 主线程回调，包含整个观察窗口及视图
操作，使用上述跨进程时钟估计。它暴露最新性问题；不能拿不同运行长度/操作的本表
替代旧 0.4 冻结门槛，旧拒绝结论不变。

8 船优先例最后只显示 revision 10 的 2663/4096 点，90 天最后为 4022/4096 点，
`complete=false`。这些请求发生在约 25/30 s，剩余观察只有约 10–15 s，所以只能说
“窗口结束仍未完整显示”，不能称为触发了 30 s 产品截止。90 天 revision 9 也未取得
完整显示标记；后端完整结果与用户已看到完整结果分列在摘要中。

所有七例均未触发 TCP 容量断开和预登记 heap/DOM 停止条件；streamer 进程树采样峰值
142.31–339.39 MiB。正常出口、reader 停止和所属进程组无存活 PID 均留档，运行后另查
未遗留 headless Chromium。40 s 和定时资源采样不证明长期无泄漏，也不替代接触碰撞
权威、100 次机动执行或硬件浏览器验收。

截图已实际查看：
[4 船 32 条 30 天](D:/Code/cde2_runtime/temp/long-horizon-multi-20261029/matrix-02/four-all-30d/concurrent.png)、
[混合时域](D:/Code/cde2_runtime/temp/long-horizon-multi-20261029/matrix-03-resumed-20261030/four-mixed-1d-30d/concurrent.png)、
[90 天交付中](D:/Code/cde2_runtime/temp/long-horizon-multi-20261029/matrix-03-resumed-20261030/four-all-90d/concurrent.png)。
90 天交付中的橙色多圈轨迹形成密集环带，遮挡地球投影，难以辨别单圈分支；仅凭此图
不能声称物理穿地或积分错误。测试 Linux 字体缺少部分中文，截图有方框字。
尚未验证 0.5 CSS px、远期拾取、事件两侧显示、近遇/高偏心或有推力场景。

## 执行记录与失败保留

证据根目录为 `D:/Code/cde2_runtime/temp/long-horizon-multi-20261029/`，生成数据全部
在源码外。原始日志保持不变，离线分析不重新执行生产负载。

| 记录 | 实际状态与处理 |
| --- | --- |
| `tool-smoke-01` | 工具仅改本地设置，漏发 future settings；未覆盖背景，不能作为双链成功；保留 assessment |
| `tool-smoke-02` | 修复发送、加双链完整结果断言后的短工具自检通过；不并入性能表 |
| `matrix-01` | 夹具试图向后 seek，被运行时正确拒绝；未进入测量；修为前向 t=120，保留失败与实际脚本 |
| `matrix-02` | 完成 4 船优先/全部 30 d；第三例停在启动阶段，无 fixture/input/result，不算性能失败或成功；中断原因未确认 |
| `matrix-03-resumed-20261030` | 检查无残留进程后，显式跳过已完成两例，只执行剩余五例；未重跑挑优 |

两个有效批次的 `registration.json` 在各自请求前落盘，绑定安装、Rail、场景、限制和
脚本 SHA；`executed-tools-v2`、`executed-tools-resumed` 保存各自执行版本。
分析器拒绝重复有效 case ID，不从多次结果中挑较优者；未完成显示的延迟保持 null。
最后仅修正可复用工具的 Rail 前置覆盖检查，把 t=120、40 s 窗口和 600 s 前缀计入，
不改变已执行场景或结果；本次 Rail 余量充足，六例原始实际覆盖已独立核对。

可复用工具：
[Python 运行器](../tools/benchmarks/orbital_long_horizon_multi.py)、
[浏览器脚本](../tools/benchmarks/orbital_long_horizon_multi.mjs)、
[边界探针](../tools/benchmarks/orbital_long_horizon_probe.mjs)、
[离线摘要](../tools/benchmarks/orbital_long_horizon_multi_report.py)、
[防误判测试](../tests/unit/test_orbital_long_horizon_multi.py)。
在 Windows 源根通过现有 `tools/wsl/run.ps1` 的 `exec --` 诊断入口运行，运行器显式要求
`--installation`、`--rail` 和源码外的新 `--output-dir`；`--case` 选择单例，`--skip-case`
用于保留既有结果的续跑。离线摘要接收批次目录和新 `--output`，禁止覆盖已有证据。
这不是新的公共启动路径，也不替代根 doctor/build/test。

主要入口：
[离线汇总 JSON](D:/Code/cde2_runtime/temp/long-horizon-multi-20261029/analysis-20261030.json)、
[续跑说明](D:/Code/cde2_runtime/temp/long-horizon-multi-20261029/resume-20261030.json)、
[有效批次一登记](D:/Code/cde2_runtime/temp/long-horizon-multi-20261029/matrix-02/registration.json)、
[有效批次二登记](D:/Code/cde2_runtime/temp/long-horizon-multi-20261029/matrix-03-resumed-20261030/registration.json)。

## 下一项的范围

最有直接测量支撑的性能候选是 **Worker 背景几何的重复重建边界**：先明确结果身份、
参考系、时间裁剪、显示设置和所有权失效条件，再单独试验几何复用。相机缩放、时间推进
和参考系变化不能笼统认作可复用，不能破坏 FP64、clone isolation、旧结果隔离或 latest
revision。需另行冻结等价性、响应、资源与停止门槛后再采用；本轮没有实现该候选。

共享网格的 274/720 质量损失需要单独的分实体采样/表示设计；90 天 feed→main 的约
9.38 s 则需要进一步切分交付边界。二者都保留，不能承诺一次几何缓存同时解决它们。
3600 倍刷新、长时间资源、屏幕误差和远期事件/拾取仍是未测范围。

## 工程验证

新增 11 项验证器检查已通过，覆盖损坏二进制、超预算保持拒绝、缺终态、截短覆盖、
混合 generation、重复块和缺失实体。随后从 Windows 源根执行公共
`doctor → build -Config Release → test -Config Release`：doctor 32 项、49 个 Python
测试文件共 632 项、80 项 Playwright、3 项真实 Jolt TCP 全部通过，零跳过。原生机动
运行验收包含在完整测试中；保留既有 REBOUND 二进制恢复回调的三条 warning。
运行 payload 和 runtime inputs digest 与测量时一致；Windows 安装绑定因工具/测试/
文档的源码记录更新。测试后只补本段文档与外部证据记录，未重跑已完成测量或未变代码。

38 个范围外已有文件、正式 Rail 和 Operator 配置哈希保持；三个批次的 15 个归档脚本
均与原登记哈希匹配。250 个原始证据/执行版本文件已建立
[哈希索引](D:/Code/cde2_runtime/temp/long-horizon-multi-20261029/raw-evidence-index.json)。
见[完整验证与保全摘要](D:/Code/cde2_runtime/temp/long-horizon-multi-20261029/verification.json)。
工程门禁通过不代表本轮性能、最新性或显示质量通过，更不改变旧候选拒绝结论。
