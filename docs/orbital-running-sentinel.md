# 游戏运行中的预测响应：0.3 混合哨兵

完成日期：2026-10-26（Asia/Shanghai）。对应
[下一轮计划第 0.3 节](orbital-mechanics-next-round-plan.md#03-2026-10-24冻结标记有界化与游戏运行中的预测响应)。

完整有效的 5 min 哨兵已完成。权威积分和 Jolt 的单次计算耗时未超过预算，但一次 8192 点
预测触发 TCP 队列保护，完整大预览没有返回，且出现遥测延迟。结论指向运行中的预测结果
交付/背压边界；没有采用调度、积分器或数值优化。先前[冻结标记候选](orbital-freeze-markers.md)
因 555.35 MiB 原样 heap 超过 512 MiB 而被拒绝的结论保持不变。

## 配置、覆盖和测量边界

- 安装：`7399124a5b020801c8133e452d8f46325f4195635b78579e36048037c600a44a`。
  相对恢复后的默认实现，仅新增默认关闭的 Jolt `--timing-log` 接口；原生算法、精度、协议、
  预测 worker 生命周期、发送时钟、冻结实现、队列预算与正式配置均未改动。
- 正式 Rail：CDE2TRK2 / hermite-v1 / 120 s，28 个天体，SHA-256
  `f80351e2f79694e71ad87c4f87a192eb360ba5b3d6bdcfd54fa2e8a79278a020`。
- 一个地球附近动态飞船，native IAS15 / single-v1；1 倍仿真时间，30 Hz 遥测输出；独立
  Jolt Rail 模式为 60 Hz、默认线程数，位置/半径比例 `1e-11`，地球作为局部原点。
  背景 future trails 关闭。用户原有的 3600 倍时间配置未被改动，本结果不覆盖该负载。
- 两条生产链分别运行：REBOUND/Rail 权威 → TCP → Dashboard → 生产浏览器；正式 Rail →
  Jolt 碰撞权威。没有新增机动飞船向 Jolt 的桥接，也不把可视化轨迹当碰撞权威。
- scheduled 模式通过现有 `ManeuverEditorPort` 输入。普通手势为固定 250/1000 ms，内部约
  30 Hz 输入；33 ms end/begin 是独立压力样本。一次 8192 点完整预览、停手、明确确认和
  执行均在隔离数据目录中进行。所有监听使用独立 loopback 端口，不连接用户 Operator。
- 观测复用已有有界浏览器观察器和生产 TCP 解析/重连流程。Python 包装实际权威推进、
  service 及 sink 调用；Jolt CSV 记录每步工作和其中的 physics.Update 耗时。数据在源端
  写入后与浏览器同仿真时间帧关联，时钟对齐最小往返区间的一半为 ±1.75 ms。

IAS15 是自适应积分器。50 ms 是现有实时权威控制窗口，并非内部积分步长；30 Hz 输出和
浏览器 rAF 也不是权威 tick。Jolt 步工作包含 physics.Update，service 与 sink 的计时也可能
包含其他区间，不能相加。调用间隔包含 pacing、系统调度及诊断输出开销，不能等同计算耗时。

## 完整有效记录

有效运行目录为
[`formal-v2`](D:/Code/cde2_runtime/temp/running-sentinel-20261025/formal-v2/summary.json)。
墙钟覆盖 300.115580 s，仿真推进 300.083333 s。以下均为这一条有限样本的描述，p95 使用
nearest-rank；7 次普通手势的 p95 等于最大值，不代表总体分布。

| 测量 | 数量 | p50 | p95 | 最大值 | 预登记预算及结果 |
| --- | ---: | ---: | ---: | ---: | --- |
| 权威推进调用耗时 | 6,003 | 0.161 ms | 0.473 ms | 10.138 ms | 50 ms，0 次超限 |
| Jolt 每步工作耗时 | 18,006 | 0.990 ms | 2.492 ms | 8.819 ms | 16.667 ms，0 次超限 |
| 其中 physics.Update | 18,006 | 0.202 ms | 0.361 ms | 4.619 ms | 包含于上一行 |
| 遥测源端写入至主线程 | 5,970 | 29.710 ms | 53.020 ms | 354.130 ms | 100 ms，3 次超限 |
| 普通手势最后输入至最新首显 | 7 | 253.4 ms | 266.8 ms | 266.8 ms | 250 ms，4 次超限 |
| 停手至完整最新预览 | 7 | 237.2 ms | 265.0 ms | 265.0 ms | 1000 ms，0 次超限 |

推进调用之间最长间隔为 104.256 ms，Jolt 步间最长间隔为 20.560 ms。高于名义周期的
间隔分别有 3,021/9,016 个，许多只是周期附近的调度抖动；这两个计数与“计算超预算为零”
分开保留。按恢复运行时的仿真/墙钟锚点计算，遥测名义进度落后最大 429.575 ms、6 次超过
100 ms；该值含恢复对齐误差，与上表同时间戳传输延迟的口径不同。5,970/5,970 个观测帧
均匹配了源端发送时间。

33 ms 压力样本的最新首显为 229.0 ms，停手完整结果为 187.8 ms。本条有效记录中预测
worker 重建数为 0；这不推翻旧夹具中已保留的恢复链慢样本，也不证明取消链问题已修复。

## 大预览失败和阻塞层

请求 `5791eaac-2bbe-42dd-9baa-cf73d0381a28` 的 8192 点结果交付触发
`TCP backlog exceeded byte/message budget`。保护触发前已有 pending 62,412,920 bytes、
in-flight 2,390,404 bytes、32 条排队消息；新消息加入会超过固定 67,108,864 bytes 上限。
已接纳数据的最高计费为 64,803,324 bytes，不能写成队列实际越过上限。

TCP 连接在测量期间恢复一次，浏览器 WebSocket 仍为同一连接。完整大预览在 30 s 观察期限
内没有返回，因而未满足 5 s 目标；保留为缺失/失败，不把 30 s 截止时间填成正常延迟样本。
后续普通预览和明确确认仍恢复成功。

最长的 104.256 ms 权威调用间隔落在该请求的交付窗口。该窗口内有 31.103 ms 的 service.poll
以及同请求若干次 sink 写入（单次最大 16.918 ms）。这定位了下一处应调查的结果物化、
脱离共享对象的复制、计费/入队及背压边界；不能把全部间隔归入一个函数，也不能由此启动
积分器、SIMD 或汇编替换。仍需在下一候选中保持 64 MiB 队列和既有浏览器资源上限。

隔离计划在 240.05 s 生效，20 s 后执行节点，最终状态 `completed`；燃料由 100 降至
96.11045886593377 kg。浏览器三个原样资源采样的最大值为 36.52 MiB / 6,873 DOM，未强制 GC；
它们不是连续峰值，也不覆盖此前 25 轮资源门槛。预测进程按秒采样的 RSS/PSS/HWM 最大为
46,992/30,749/71,552 KiB，FD 最大 9。两个运行进程退出码均为 0，读取线程关闭，无读取错误。

## 保留的无效尝试与工程验证

旧 `run-v1/v2/v3` 分别在模块导入、临时目录和原生库绑定处失败；该旧脚本使用小型静止 Rail，
缺少浏览器/Jolt，因此全部无效。`invalid-attempts.json` 纠正了“已有公共端口使隔离 Jolt 不可用”
这一未经证实的解释。

`preflight-v1` 只接收一次 TCP 连接，不能代表生产重连行为，已保留并淘汰；后续复用生产解析器
和重连流程。`preflight-v2` 保留大预览失败，同时验证了恢复后的确认/执行。首条正式尝试
`formal-v1` 在观测代码访问已关闭 `multiprocessing.Process.pid` 时退出，其顶层脚本当时错误地
返回 0；`formal-v1-invalid.json` 保留这个原始状态并明确判为无效。修复观测生命周期、异常退出
传播并通过两项回归后，才运行唯一完整有效的 `formal-v2`。没有因为有效性能结果失败而重跑。

复用工具：
[固定哨兵](../tools/benchmarks/orbital_running_sentinel.py)、
[浏览器序列](../tools/benchmarks/orbital_running_sentinel.mjs)、
[离线汇总](../tools/benchmarks/orbital_running_report.py)、
[生命周期回归](../tests/unit/test_orbital_running_sentinel.py)。
它们从参数接收已验证安装、正式 Rail 和新的外部输出目录，不把本机路径作为默认值。

通过 Windows 根的 managed exec 运行 `orbital_running_sentinel.py --installation <verified Linux payload>
--rail <adopted Rail Linux path> --output-dir <new external directory>`；`--preflight` 只作夹具检查。
正式完成后用同一入口执行 `orbital_running_report.py <evidence directory>` 生成离线摘要。
全部原始输入/结果、脚本哈希和清理记录位于
[`running-sentinel-20261025`](D:/Code/cde2_runtime/temp/running-sentinel-20261025/formal-v2/registration.json)。

最终从 Windows 根依次完成 `doctor`、`build -Config Release`、`test -Config Release`：
doctor 32 项通过；Release 构建成功；45 个 Python 文件共 598 项 pytest、80 项 Playwright、
3 项真实 Jolt TCP 通过，无跳过。机动运行验收 20 项通过，包含 100 次循环；新增关闭进程
观测回归的 2 项也进入了完整根门禁。相关既有源码、正式 Rail 和 Operator 配置共 28 项
哈希与开始记录一致。门禁和性能判定分别记录于
[final-gate.json](D:/Code/cde2_runtime/temp/running-sentinel-20261025/final-gate.json)、
[disposition.json](D:/Code/cde2_runtime/temp/running-sentinel-20261025/disposition.json)；
[证据索引](D:/Code/cde2_runtime/temp/running-sentinel-20261025/evidence-index.json)包含原始结果、
失败尝试、源码归档和日志哈希。仅在通过根门禁后补充这些文档结果，未重复未改动的运行测试。

本报告不改变精度采用，不替代长期稳定性、128/1024 船容量验证或性能 A/B；自动 confirm 合并、
interactive 专用时钟和新的交付候选均未实施。工程门禁通过不改变上述交付和响应失败。
