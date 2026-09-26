# 轨道力学 P2：输出交付、有界传输与恢复

本页记录 [改进计划](orbital-mechanics-improvement-plan.md) 的 P2 实施。输入、误差预算
与性能口径沿用 [P0 合同](orbital-mechanics-p0.md)，快照和数组所有权沿用
[P1](orbital-mechanics-p1.md)。P3–P6 不在本阶段范围内。

## 实施范围

1. 预测进程 → 服务：有界增量二进制分块 IPC，终结清单关闭一代。
2. 服务 → streamer → Dashboard → 浏览器：JSON 分块与逐块校验组装，确认资格只在完整终结。
3. REBOUND/Rail streamer：单写者有界 TCP，编码前合并展示遥测，可靠消息保序，断线后
   后台重连并在仿真边界发送基线。
4. 已执行但响应丢失：`maneuver.result` 按 request_id 查询，前端标记交付状态未知，
   事件带序号，重连基线给出切点。

积分、事件边界、每个输出时刻的精确积分、IAS15 精度、线性 Rail、单 simulation、燃料、
revision 与确认语义均不变；显示点数仍决定积分终点，解耦属于 P3。协议细节见
[运行协议](runtime-protocol.md#streamer-tcp-delivery) 与
[机动协议](native-maneuvers.md#分块交付与结果查询)。

## 预测分块

- 预测进程（[delivery.py](../src/cde2/maneuvers/delivery.py)）把每次发布的新增行切成约
  256 KiB 的块，带 `job_id / generation / sequence / start_index / coverage`；终结帧只含
  元数据、实体集合、总点数和最终覆盖，不再附带第二份轨迹。单帧 pickle 最大 32 MiB，
  写入限时 2 秒；无法写完整帧时进程直接退出，不在半帧后追加错误帧，服务报告崩溃并重建。
  一次性进程的读端只在所有者轮询时读取，写入期限等于作业期限。
- 服务读线程（`_ResultMailbox`）逐块校验代、序号、起始索引、实体、时间单调、有限值与
  覆盖，并用独立字节保存状态；单代累计不超过 32 MiB 和 262144 个位置点，邮箱待处理
  不超过 32 MiB 和 512 条。增量块按序保留，绝不“只留最新”；只有已校验的终结可以替换
  尚未交付的增量，服务随后只发送线上切点之后的后缀。
- 服务（[service.py](../src/cde2/maneuvers/service.py)）对声明 `progress_protocol` 的
  客户端按相同行数发 JSON 块，每次轮询最多 4 块；未声明的旧客户端只收到一个完整终结。
  取消或上下文变化时，以一个失败终结关闭当前代并丢弃未发片段；等待中的预测无法启动或
  交付不变量被破坏时，返回失败结果，不向权威仿真循环抛出异常。按 request_id 重放
  返回完整旧式结果。
- 前端 [`PredictionAssembly`](../src/frontend/src/domain/predictionDelivery.ts) 执行同样
  校验；任何故障都以 `prediction_delivery_incomplete` 终止该请求，关闭后拒收迟到片段。
  参考查询只在完整后生效，正式预览的中间覆盖只用于显示，不获得 token。

## 展示 TCP 交付

- [`TCPSink`](../src/cde2/runtime/delivery.py) 取代两个 streamer 中各自的同步 `sendall`。
  仿真线程只提交独立副本并按保守字节计费；编码、发送、命令读取和 socket 关闭都由唯一
  写线程完成。待发与在途合计不超过 256 条、64 MiB，单帧 16 MiB，单帧发送 2 秒，命令
  256 行、1 MiB。关闭时只要写线程仍在推进就等待排空。
- `reliable` 从不合并或丢弃，超限、超时或断线在下一次写入时明确失败。`display` 在可靠消息
  屏障之间把未编码的 `snapshot / maneuver_state / future_trails` 合并为最新值；超限、
  超时或断线只关闭该消费会话，仿真继续推进，写线程后台重连。重连清空旧会话队列，下一
  仿真边界先发 `create_bodies`（新 `metadata_revision`、`event_sequence`）、快照、机动
  状态与计时基线。展示快照省略半径、外观、标签和名称，按 `metadata_revision` 依赖基线；
  Dashboard 拒收缺少基线的快照，并在每个连接的首个基线和断线时发 `stream_delivery`。
- Operator 在 streamer 指向 Dashboard 监听端口时传入 `--tcp-delivery display`；其他 TCP
  目标保持 `reliable`。Jolt 二进制链不经过此发送端，不采用展示合并规则。
- Dashboard 每个浏览器的有界发件箱把在途消息计入 64 MiB 字节预算；streamer 断线时清除
  缓存的初始化和状态，避免把两个连接的状态拼在一起。

## 故障矩阵与测试

| 阶段出口 | 覆盖 |
| --- | --- |
| 长任务 IPC 字节随输出线性 | `test_delta_bytes_scale_linearly_and_final_is_not_a_second_trajectory`；下文基准 8× 输出对应 7.92× 字节 |
| 最后块丢失、final 提前、重复、乱序、旧代、实体或覆盖不符、NaN | `test_bad_chunk_never_publishes_complete`（8 种）；`prediction-delivery.spec.ts`（6 种，另含关闭后迟到块） |
| 取消后迟到片段 | `test_terminal_and_cancelled_generations_reject_late_chunks`；`test_cancel_or_context_change_closes_an_active_wire_generation`（取消与上下文变化） |
| 线上分块与旧式终结一致 | `test_service_wire_chunks_reassemble_to_the_single_legacy_terminal`（8192 点，逐值相等） |
| IPC 读端停止 | `test_stopped_ipc_reader_has_finite_write_budget`；`test_worker_stops_after_a_partial_frame_instead_of_appending_an_error` |
| 队列有界、控制可响应 | `test_slow_tcp_does_not_block_producer_and_reconnect_requires_boundary_baseline`；`test_pre_encoding_coalescing_preserves_reliable_barriers_and_ownership`；`test_reliable_overflow_is_explicit_and_never_coalesces`；`test_reliable_close_drains_the_queue_and_unsupported_values_fail_explicitly` |
| 已执行但响应丢失、重放窗口耗尽 | `test_request_result_query_does_not_repeat_commit_and_expiry_requires_resync`；集成测试 `test_display_reconnect_continues_physics_and_recovers_lost_command_result`（REBOUND/Rail 真实 TCP） |
| 重连时继续推进 | 同上集成测试：新连接的首个包是基线，之后快照继续推进 |
| 连续 100 次请求 | `test_real_worker_output_and_repeated_generations_match_direct_calculation`（邮箱与组装器每次清空）；下文 100 次 RSS 序列 |
| 启动失败不冲击权威循环 | `test_waiting_prediction_start_failure_is_a_result_not_a_streamer_crash` |
| 基线切点与会话通知 | `test_feed_announces_one_delivery_session_and_rejects_telemetry_without_its_baseline` |
| Operator 交付模式 | `tests/contract/test_operator_commands.py` |

测试集中在 [P2 单元测试](../tests/unit/test_orbital_p2.py)、
[机动运行集成测试](../tests/integration/test_maneuver_runtime.py) 与
[前端组装测试](../tests/frontend/prediction-delivery.spec.ts)。

## 测量

[orbital_p2.py](../tools/benchmarks/orbital_p2.py) 只读校验两个 Release 安装的 manifest
与全部文件摘要，每种情形、每个版本各用一个新进程，经实际服务 → 预测进程 IPC → JSON 交付
测量首个结果、完整结果、父进程实际接收的 IPC 字节、JSON 字节、物理结果哈希与父/子进程
RSS。数值参数和输出量不变，全部物理结果按 IEEE754 逐位一致。不含 Dashboard、网络与浏览器。

```powershell
.\tools\wsl\run.ps1 -WorkspaceRoot $PWD.Path -DevArguments @(
  "exec", "--", "env", "PYTHONPATH=src:.", "python", "tools/benchmarks/orbital_p2.py",
  "--baseline-installation", $p1Installation, "--candidate-installation", $p2Installation,
  "--repeats", "20", "--output", "temp/reports/orbital-p2.json"
)
```

基线为保留的 P1 安装（runtime digest
`bd8a26ec66bc11a7be6a1afe5d4f4c193d0ee60d31de2b4ec18477b14cfe6135`），候选为 P2
（`9a73c76b22514bda8be7f89cece4f0f6e375269be03995afc80a51780d967ec0`）。2026-09-26，
Intel Core Ultra 7 255H、WSL2、16 个逻辑 CPU，时域 12000 s 三节点计划，每版本 20 次暖运行：

| 情形（输出位置点） | P1 首个结果 median / p95（ms） | P2 首个结果 | P1 完整结果 | P2 完整结果 | IPC 字节 P1 → P2 | JSON 字节 P1 → P2 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Earth，256 点（512） | 6.89 / 7.41 | 6.99 / 7.67 | 6.89 / 7.41 | 7.04 / 7.74 | 29,861 → 32,964 | 42,026 → 47,428 |
| Rail 7 源，1024 点（8192） | 29.95 / 50.87 | 29.90 / 49.43 | 29.96 / 50.87 | 31.45 / 50.69 | 405,491 → 411,815 | 365,203 → 376,110 |
| Rail 7 源，8192 点（65536） | 105.14 / 111.34 | 61.31 / 62.33 | 329.18 / 369.48 | 283.46 / 303.23 | 7,990,257 → 3,263,208 | 7,161,243 → 2,951,175 |

- 同一实体集合输出增加 8 倍时，P1 的 IPC 字节增加 19.71 倍（累计前缀反复复制），P2 为
  7.92 倍，满足“近似线性”（基准门槛 8 × [0.8, 1.25]）。长任务 IPC 与 JSON 字节均减少 59%。
- 小任务每次多出约 3–6 KB 的块描述和终结清单；Earth-256 完整结果 median 增加 2.2%、
  p95 增加 4.5%，Rail-1024 p95 持平，均在 10% 轻场景上限内。
- 100 次暖运行（`orbital-p2-100.json`）中，每 20 次的空闲 RSS 中位数：Rail-1024 候选为
  119.4 → 128.9 → 129.5 → 129.5 → 129.5 MiB，Rail-8192 为 179.6 → 181.9 → 182.1 → 182.1 →
  182.2 MiB，均已平稳。Earth-256 两个版本都按约 4.6 MiB/20 次增长（P1 +18.7、P2 +17.8
  MiB），来自服务既有的有界响应缓存：每个 Earth 结果计费约 206 KiB，32 MiB 上限约在
  160 次后填满。300 次复测（`orbital-p2-300.json`）证实该曲线在缓存填满后持平：第 181–300 次
  P1 保持 119.8–119.9 MiB、P2 保持 120.6–120.7 MiB；另两个情形全程平稳，IPC 比值仍为 7.93，
  物理结果全部一致。P2 的 IPC 邮箱和组装器每次请求后清空，不产生额外累积。

真实链路沿用 P0 的 [rail_delivery.py](../tools/benchmarks/rail_delivery.py) 参数（已采用
Rail、3 艘动态飞船、time_scale=30、30 Hz、每窗 2 s、21 窗、未来轨迹关闭），新增
`--tcp-delivery` 选择发送端合同，默认值不变。同一汇总口径复算 P0 报告得到与 P0 页相同的数值：

| 30 Hz，20 个暖窗口 | 各窗间隔 median 的中位数（ms） | 最大窗口 p95（ms） | 最大单次间隔（ms） | 失败 |
| --- | ---: | ---: | ---: | ---: |
| P0（同步 `sendall`） | 33.353 | 34.424 | 50.776 | 0 |
| P2 `reliable` | 33.318 | 34.470 | 50.645 | 0 |
| P2 `display`（生产路径） | 33.339 | 34.556 | 98.019 | 0 |

`display` 有两个窗口出现约 98 ms 的单次间隔。两窗的 streamer → Dashboard 原始间隔最大
34.4 ms，但原始首帧为 t=3 s 而不是 2 s，即恢复运行后的第一帧没有到达 Dashboard。按代码
路径，计时版本变化时 `RealtimePacer` 重新锚定而不等待，streamer 连续产生两帧，展示发送端
在编码前只保留较新的一帧。这是展示合同允许跳过中间样本的情形，发生在恢复运行的切换处；
稳态中位数和 p95 与 P0 相同。三份报告中每窗 WebSocket 最大间隔约 46–51 ms，而原始间隔
不超过 35.1 ms；报告未保存逐帧时间，无法逐一归因这部分差值。

| 报告（managed `temp/reports/`，不提交） | SHA-256 |
| --- | --- |
| orbital-p2.json（20 次） | `04835d5a0207104e78006ffa2bf296e6ff571e1c24e742d8580856edefe37b29` |
| orbital-p2-100.json（100 次，内存趋势） | `4658e1197ae2c6e2742f8ee2c2176ec1e04ecc1c0f495d32b5a4eec0962a6e8f` |
| orbital-p2-300.json（300 次，缓存填满后的平台） | `32403b8c46dcf81f0f6d954095a9593c136944943f5b28ab41fc4483e4c65d3c` |
| orbital-p2-delivery-30-reliable.json | `ed66403ab872d14a2d70cee5600608d98a50b6bfb082a0ee375e490343c62ebb` |
| orbital-p2-delivery-30-display.json | `262bc528abf3224a7e349c35f4332af98d8c7022c43921fe6e0c7c603fc7554b` |

## 最终门禁（2026-09-26）

Windows 根入口 `build -Config Release` 生成 runtime digest
`9a73c76b22514bda8be7f89cece4f0f6e375269be03995afc80a51780d967ec0`（runtime input
`58c4cc4401e4352b56162642bd4509b86fbcffc0b7d907f6712baa82b13d5aff`）。随后
`doctor` 的 Windows 与 WSL 检查全部通过（WSL 30 passed、0 warnings、0 failures），
`test -Config Release` 成功退出：

- Playwright：70 项通过，包括前端分块组装测试。
- Python：23 个第一方文件逐一隔离运行，共 279 项通过，其中 P2 单元测试 23 项、机动运行
  集成测试 9 项（含 REBOUND/Rail 展示断线重连与响应找回）。
- 真实 Jolt TCP：3 项通过；构建/运行配置合同检查通过；无跳过项。

首次完整门禁中新的断线重连集成测试两例失败：内核在测试 `accept()` 之前已完成重连，
基线在断线时刻生成，其快照时间可以等于断线前的时刻，而测试断言它严格更晚。只修正了测试
断言（新连接的首个包必须是基线，之后的快照继续推进），运行实现和安装未改变；该测试随后
连续三次通过，完整门禁重跑通过。

由于 streamer 发送线程和 Operator 启动参数有变化，另外验证了 `start -NoBrowser`：
就绪检查通过；运行中从 WSL 连接 Dashboard WebSocket，4 秒内收到 init、121 个推进的状态帧、
机动状态和 5 个二进制 future 帧，状态帧的显示名称由基线补齐，streamer 命令行含
`--tcp-delivery display`。随后 `stop` 只停止本次运行拥有的组件，前台 `start` 正常退出；
第二次 `stop` 报告已停止并成功返回，之后 doctor 显示全部端口空闲。前台 `Ctrl+C` 路径
需要交互控制台，本次未在自动化环境中执行。

## 未解决与后续

- 仿真线程仍对每个包做一次 Python 层独立复制和字节计费；编码与 socket 写已移出，但大块
  预测 JSON 的复制成本尚未单独测量。
- 单 socket 的队头阻塞仍在：已开始发送的帧不可抢占。每个预测 JSON 块对应约 256 KiB 的
  二进制状态，远低于 16 MiB 单帧上限，发送期限 2 秒；是否需要独立预测通道留待测量后决定。
- JSON 块重复携带节点与飞船状态等低频元数据，随块数线性且有界。
- 浏览器每收到一块就重建一次显示几何；前端解码与几何成本属于 P3。
