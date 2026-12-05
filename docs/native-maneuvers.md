# 原生机动与可视化节点接口

原生机动由 `src/cde2/maneuvers/` 实现，使用 vendored REBOUND IAS15。
该模块负责推力、燃料、方向、事件边界和方案版本；轨道数值积分仍由 REBOUND
完成。当前支持三自由度质点飞行，不计算姿态转动惯量、发动机响应延迟或自动
轨道优化。GMAT 已退出 CDE2 的运行、环境、构建、测试和源码发布依赖。

## 从地球轨道示例开始

先从 Windows 源码根执行公共工作流：

```powershell
.\cde2.ps1 doctor
.\cde2.ps1 build
.\cde2.ps1 test
.\cde2.ps1 start
```

默认完整演示继续使用无量纲 `many_body_100.bin`。进行物理机动时，在
Operator 中停止当前工作负载，打开组件配置，选择：

| 设置 | 值 |
|---|---|
| Streamer source | REBOUND |
| REBOUND input | `examples/inputs/maneuver_earth_orbit.json` |
| Integrator | `ias15` |
| Input units | `auto` |
| t end | 至少 `3600` 秒 |
| Future backend | `native` |
| Time scale | 首次试用建议 `1` |

保存配置，启动使用当前配置的用户工作流，然后打开 Dashboard。
“完整演示”动作使用固定示例，不采用这里的用户输入。

1. 在机动面板选择 `ship`，点击“暂停并规划”，等待运行时确认暂停。
2. 展开“保存与装载方案”，导入
   [earth_transfer.json](../examples/maneuvers/earth_transfer.json)。
3. 检查参考天体 `earth`、方案时序和方向，点击“预览 Preview”。
4. 查看预测轨迹、节点数与结束燃料，点击“确认执行”。
5. 恢复时间推进，观察运行时回传的位置、速度、当前推力与剩余燃料。

示例包括一次 20 m/s 的顺轨脉冲，以及偏移 600 秒开始、持续 120 秒的梯形
推力燃烧。示例飞船干质量 850 kg、燃料 100 kg，REBOUND 引力质量为零。
恒星、行星和大型 Rail 本体不能作为可机动目标；动态飞船可以。

## 单位与方向

机动计划统一使用米、秒、千克、牛顿和秒比冲，标准重力常数
`g0 = 9.80665 m/s²`。输入轨道可以使用 cm、m 或 km；相应速度必须是
cm/s、m/s 或 km/s，时间为秒，质量为 kg。

`streamer.inputUnits` 支持 `auto/cm/m/km`。auto 读取输入 metadata；
显式选择与 metadata 冲突时拒绝机动。界面距离单位、`positionScale` 和
Three.js 相机缩放只影响显示，不决定推力或 Δv 的物理单位。无量纲演示
不能靠改变显示单位获得物理含义。

| 方向模式 | 合同 |
|---|---|
| 轨道参考系 | 只使用 RTN 或 VNB，指定参考天体，积分子步实时重算轨道局部轴 |
| 绝对方向向量 | 在计划的 `scene_frame` 惯性系中保持方向 |
| 绝对空间目标点 | `point_m` 为固定惯性坐标点，随飞船运动重算指向 |
| 方向曲线 | 在惯性系、RTN 或 VNB 中定义单位方向关键帧，关键帧之间作球面插值 |

RTN 的 X/Y/Z 分别为径向 R、顺轨 T、轨道法向 N；VNB 的 X/Y/Z 分别为
速度 V、轨道法向 N、副法向 B。退化轨道轴、零方向、目标点与飞船重合会
返回错误。相邻方向恰好反向时必须增加中间关键帧，以明确转动路径。

推力关键帧之间线性插值。燃料用曲线的解析积分
`∫T dt / (Isp × g0)` 核算；脉冲使用火箭方程核算耗油。
积分回调只计算瞬时加速度，不能在 IAS15 试探子步中重复扣油。
节点、推力/方向关键帧和修改生效时刻都是明确的积分边界。
预览和实况均以“方案历元 + 节点偏移”得到的双精度绝对时刻判定事件。
燃烧区间含起点、不含终点。关机时按完整燃烧时长结算，同一时刻的脉冲随后扣油。
提前预约时，新版本在生效时刻接收旧版本执行到该时刻左侧的燃料余额。
若实况已经执行脉冲，在同一时刻确认修改会保留这笔耗油。
若不同的计划时刻在当前历元舍入成同一时刻，校验返回 `time_precision`。

## 计划、预约与修改

方案 schema 是 `cde2.maneuver-plan.v1`：

```json
{
  "schema": "cde2.maneuver-plan.v1",
  "id": "transfer-1",
  "name": "顺轨抬升",
  "revision": 1,
  "body_id": "ship",
  "scene_frame": "Earth-centered demonstration inertial",
  "segments": [{
    "id": "node-1",
    "kind": "impulse",
    "start_s": 0,
    "duration_s": 0,
    "isp_s": 300,
    "delta_v_m_s": 20,
    "direction": {
      "mode": "frame",
      "frame": "RTN",
      "reference_body_id": "earth",
      "vector": [0, 1, 0]
    }
  }]
}
```

每个机动段有稳定 ID。段之间的空隙是无推力滑行；支持最多 128 段，每条曲线
最多 256 个关键帧。段按开始偏移排列且不能重叠。一个飞船同一时刻只有一个
活动方案，多个飞船可以分别执行自己的方案。脉冲是零时长事件，燃烧段必须
有正时长，输入方案必须能由可用燃料和仿真/Rail 时间覆盖完整执行。

暂停规划使用当前运行时刻作为生效时刻。运行中预约使用未来仿真秒作为
`effective_time_s`，应给预览与人工确认留下足够时间；加速倍率越大，
需要留出的仿真时间越长。

运行中修改使用“编辑生效后的剩余计划”。新草稿保持方案 ID，revision
增加 1，并截取生效时刻之后的曲线。预览和编辑期间旧方案继续执行。
确认后旧方案仍执行到指定未来边界，再切换为新版本。已经花费的燃料、
施加的脉冲和执行历史不可被新草稿撤销。一个目标同时最多有一次已确认、
尚未生效的修改。终止机动立即停止后续推力和待执行事件，但不撤销既有 Δv。

## 控制协议

Dashboard 通过 `useStreamStore().sendCommand()` 发送下列字段，经
Dashboard 命令通道转发给拥有动态实体的 streamer：

```json
{
  "type": "command",
  "target": "streamer",
  "command": "maneuver.preview",
  "request_id": "unique-request-id",
  "stream_instance_id": "runtime-instance-id",
  "body_id": "ship",
  "effective_time_s": 120,
  "replace_active": false,
  "horizon_s": 3600,
  "samples": 256,
  "plan": {}
}
```

上例 `plan` 必须替换为完整方案。预览先返回 `queued: true`，完成后返回
同一 request_id 的 `maneuver_result`。成功结果包含 `preview_token`、
`context_revision`、计划 ID/revision、SI 轨迹、节点和预计结束状态。
samples 范围为 2–8192，所有天体合计最多 262144 个预览位置点，预测超时
为 30 秒；超限时缩短时域或降低采样数。

### 连续编辑与分级预览

`maneuver.preview` 支持 `purpose: "interactive" | "confirm"`；省略时仍按
`confirm` 处理。声明 `progress_protocol: "cde2.prediction-chunks.v1"` 的客户端
按[分块交付](#分块交付与结果查询)接收轨迹，显式指定用途时还会在计算期间收到
已完成部分；未声明的旧客户端只收到一个完整终结回复，不接收中间进度。拖动节点时，Dashboard 每 100 ms 至多派发一次交互请求，
保留一个在途任务和一份最新编辑需求；持续输入不会重置派发期限。停止输入
250 ms 或松手后请求完整预览，手势结束前不能确认执行。
如果完整预测尚在计算时重新编辑，前端取消对应的旧预测并立即调度最新需求，
不让长时域正式预览阻塞恢复拖动后的反馈。

交互请求附带递增的 `edit_revision` 与稳定的 `selected_node_id`，局部轨迹
优先覆盖所选节点及其后最多 300 秒。轨迹输出最多 64 点，优先保留覆盖区间
内的事件时刻；事件过密时，全部事件仍由精确积分边界及节点记录表示。只输出
飞船、机动参考天体和观察参考天体。计算仍保留
全部引力源、动态实体、IAS15 精度和燃料规则，不因局部输出而改变物理模型。
交互结果允许在完整计划结束前返回，**始终不含 `preview_token`**。

结果携带 `snapshot_id`、`edit_revision` 和覆盖元数据：
`coverage_start_s`、`coverage_end_s`、`requested_end_s`、`complete`。
`progress: true` 表示同一请求的中间结果；终结结果不带该标记或为 false。
中间结果不释放前端在途槽位，也不能提供执行确认资格。交互结果中的完成状态
仅描述本次局部计算范围，不能替代完整计划的正式预览。

同一编辑手势、目标、节点和运行时上下文内，可以显示略落后于当前输入的
最新交互结果，覆盖范围和编辑版本不能倒退。未重新覆盖的旧尾段淡化显示。
任何草稿修改立即撤销确认资格；Esc 回滚、目标/参考系切换、断线和上下文
变化使不再适用的迟到结果失效。正式预览必须精确匹配当前草稿与生效时刻，
并完成完整计划检查后才允许用户确认。

每个机动服务复用一个受监督的隔离预测进程，并使用有界等待需求。交互计算
默认以 150 ms 为协作预算，在积分推进边界检查预算并返回已完成的部分；
单次 IAS15 推进不能被预算中途切断，30 秒进程超时仍提供外层保护。
工作进程缓存只读 Rail 和少量节点前检查点；缓存键包含完整权威仿真状态、
运行时上下文、计划前缀、节点时刻及参考天体要求。改 Δv 可复用未变化的前缀，
改节点时刻则保守地重新建立检查点。正式预览每次恢复新权威快照，不复用
候选计划的积分终态。进程回收在后台进行，不在权威仿真循环内等待退出。

后台 future 轨迹另有独立可复用预测进程，不占用编辑器的 worker；保留总点数上限、
context 过期丢弃、30 秒超时和崩溃后重建。默认数值后端为 C++ `cde2_flight_core`：
Rail 线性采样、外部引力、推力、方向与燃料查询直接在原生力回调中计算，仍使用
vendored REBOUND IAS15。完整/参考/后台预测在无事件区间内批量推进和采样，每批最多
8 个输出时刻；事件端点精确停步，输出数组拥有独立存储。失败时恢复完整 IAS15 检查点，
权威燃料与历史只在接受的边界更新。Python 保留准入、确认、revision 与持久化职责。

渲染与窗口同步复用不可变预测数组：新预测按版本发送一次，小型草稿更新
与两秒存活心跳不重复携带轨迹。公开编辑接口的 `snapshot/subscribe` 继续
提供隔离副本，内部 `readonlyState` 供渲染共享只读数据。

### 分块交付与结果查询

预测结果不再以累计前缀反复复制。预测进程把连续 Float64 状态切成约 256 KiB 的
有序块经 IPC 交给服务，服务再按相同行数切成 JSON 块写入 streamer。每次预测是
一代：`job_id` 为原请求的 `request_id`，`generation` 为封存快照身份。中间回复带
`progress: true` 和描述符：

```json
"trajectory": {"schema": "cde2.prediction-chunks.v1", "job_id": "preview-request-id",
  "generation": "snapshot-sha256", "sequence": 0, "kind": "chunk", "start_index": 0,
  "body_ids": ["ship", "earth"], "required_ids": ["ship", "earth"], "coverage": [120.0, 480.0]}
```

其 `preview`/`reference` 只含本块新增的 `times_s`、`tracks_m`、`velocities_m_s`
以及覆盖、节点等元数据。终结回复为 `kind: "final"`，不再携带轨迹，只给出同一代的
实体集合、`total_points` 与最终覆盖区间；完整正式预览的 `preview_token` 只出现在
终结回复中。

接收端逐块检查代、序号、起始索引、实体集合、时间单调、有限值与覆盖；终结清单
与已收到的点数和覆盖完全一致时，才发布完整结果和确认资格。重复、缺块、乱序、
提前终结、旧代片段或超过 262144 个位置点时，该请求以
`prediction_delivery_incomplete` 失败并需要重新预览，不拼接也不外推。失败、取消
和上下文变化都以一个失败终结关闭该代；此后迟到片段一律丢弃，服务也不再发送。
参考查询只在完整后生效。按 request_id 重放已缓存结果时，返回一个完整的旧式终结
回复。服务每次轮询最多发出 4 个块，控制命令在两次轮询之间处理。进程间单帧写入
限时 2 秒且读端持续排空；无法写完整帧的预测进程直接退出，服务报告崩溃并重建，
不会在半帧之后追加错误帧。

`maneuver.result` 按 `target_request_id` 查询原请求的已缓存结果，不重新执行。
结果仍在有界缓存中时返回 `delivery_status: "known"` 和原结果，否则返回
`"resync_required"`；两者都附带当前 `maneuver_state`。缓存缺失不能证明命令未执行。
服务端将已验证的 Float64 块和封存元数据保留到消费者边界：终结时不重新拼接
完整数组，分块客户端只物化尚未交付的 JSON 行。缓存同时限于 4096 条和 32 MiB，
按不可变块、封存元数据及所有权对象计费；结果重放、`maneuver.result` 和旧客户端
按需获得完整的独立列表。修改这些列表不会改变缓存，超预算结果移除原排队回复，
查询明确要求重新同步。物理采样、事件两侧和确认资格保持原合同。
确认、修改或终止的响应超时，或 streamer 连接中断时，Dashboard 把这些请求标为交付
状态未知，恢复连接后只查询、不重发。`maneuver_event` 带递增的 `event_sequence`，
重连基线 `create_bodies` 给出切点序号；断线期间未送达的事件不补发，以基线状态为准。

### 性能诊断

[核心性能库调研与原生迁移计划](native-performance-plan.md) 记录现成库适配结论、
C++ 实施边界、分阶段验收与性能结果；Fortran 分支未启用。实现保持本页的运行合同。

[`tools/benchmarks/maneuver_preview.py`](../tools/benchmarks/maneuver_preview.py)
通过实际预测服务测量首次与连续请求，覆盖地球单飞船、长滑行三节点计划和
32 引力源的合成 Rail。它也用一次性进程执行同一计算，以单独衡量反复建进程
的成本；这组对照不等于旧版本到新版本的整体加速比。诊断不提交机动，也不
修改正式采用的 Rail 或实时运行状态。

从 Windows checkout 使用文档中的 managed WSL 诊断入口：

```powershell
.\tools\wsl\run.ps1 -WorkspaceRoot $PWD.Path -DevArguments @(
  "exec", "--", "env", "PYTHONPATH=src", "python",
  "tools/benchmarks/maneuver_preview.py", "--repeats", "20",
  "--output", "temp/reports/maneuver-preview.json"
)
```

报告区分恢复、积分/采样及服务响应时间；服务计时不包含 Dashboard 网络传输
或浏览器绘制。真实 REBOUND/Rail 浏览器验收另外记录按住 RTN 手柄五秒期间的
可见轨迹版本数、请求到首次结果的延迟及松手到完整预览时间，附件随 Playwright
测试报告保存。上述诊断不能替代下述完整门禁。

| 命令 | 行为 |
|---|---|
| `maneuver.status` | 查询实例、能力、仿真时间和飞船实际执行状态 |
| `maneuver.preview` | 隔离进程中预测完整候选；不修改实际飞船 |
| `maneuver.cancel_preview` | 按 `prediction_request_id` 取消本目标的指定预测；不改变实际飞船或已确认方案 |
| `maneuver.commit` | 用 preview_token 确认新方案 |
| `maneuver.update` | 用 replace_active 预览的 token 确认未来修改 |
| `maneuver.abort` | 终止目标的活动方案与待生效修改 |
| `maneuver.result` | 按 `target_request_id` 查询原请求的已缓存结果；不重新执行 |
| `maneuver.save/list/load` | 保存、列出或装载方案文件；不点火 |

确认只携带 token、body_id 和相关请求/实例字段；运行时以预览中保留的完整
方案为准。request_id 重试具有幂等性，同一 ID 改变内容会被拒绝。
实例变化、拓扑/控制上下文变化使预览失效。晚于生效时间的确认返回
`preview_expired`，不能悄悄把点火时间移到“现在”。

主要拒绝码包括 `units_required`、`units_conflict`、
`integrator_required`、`ineligible_target`、`frame_mismatch`、
`time_coverage`、`stale_preview`、`preview_expired`、
`revision_conflict`、`revision_pending` 和预测失败/超时。
错误回复保留请求、目标和实例关联信息，前端不得接受不匹配的预览结果。

实际状态通过 `maneuver_state` 和普通位置/速度数据帧回传；执行完成、失败、
终止通过 `maneuver_event` 回传。连接中断后清除本地 token，重连查询状态，
不自动重发结果不明的确认，而是用 `maneuver.result` 按原 request_id 核对。关闭 Dashboard 不会自动终止已确认的运行时机动。

## 保存与迁移

保存文件在 `<DataRoot>/maneuvers/<plan-id>.json`，用临时文件、fsync 和
原子替换完成；单文件最多 1 MiB。它只保存可移植方案，不保存运行时 token、
自动点火时间、进程身份或继续执行指令。重启后装载为草稿，需要重新选择
运行时目标、绑定惯性系、预览并确认。

Operator 提供经过本地会话鉴权的文件接口，工作流停止时也可使用：

- GET `/api/operator/v1/maneuvers/plans`
- GET `/api/operator/v1/maneuvers/plans/{plan_id}`
- PUT `/api/operator/v1/maneuvers/plans/{plan_id}`

Operator 配置使用 `operator/config-v4.wsl.json`。旧 v1–v3 文件只读迁移，
旧 GMAT 配置不带入 v4；显式 `future.gmatUnits` 转换为
`streamer.inputUnits`，future backend 统一为 native。v3 自选 WSL 路径与
可移植设置保留。旧安装、环境和凭据不会自动删除。

## KSP 式节点扩展

正式入口是
[`ManeuverEditorPort`](../src/frontend/src/types/maneuvers.ts)，实现由
[`useManeuversStore().editor`](../src/frontend/src/stores/maneuvers.ts)
提供。表单和未来的三维节点手柄共享同一份草稿，不各自保留第二份执行状态。

```ts
const editor = useManeuversStore().editor;
const unsubscribe = editor.subscribe((snapshot) => {
  // snapshot.plan / effectiveTimeS / nodes / preview / canConfirm
  // 将 SI 位置变换到当前视图坐标后绘制，不写实际飞船位置。
});

editor.beginGesture();
const id = editor.addNode(1200, "impulse"); // 绝对仿真秒
editor.setNodeDeltaV(id, { radial: 0, prograde: 20, normal: 0 }, "earth");
editor.setNodeTime(id, 1230);
editor.endGesture(); // cancelGesture() 恢复拖拽前的草稿和选中节点

editor.preview();   // 异步预览
// 用户检查后：
editor.confirm();
unsubscribe();
```

节点投影包含稳定 `node_id/segment_id/plan_id/revision`、
`time_s`、`position_m`、`velocity_m_s`、惯性方向、
可选 RTN 基底、Δv、持续时间和可编辑能力。预览节点位置对应事件开始位置，
由后端预测得到；草稿变化后必须重新预览才能得到新的轨迹位置。
`snapshot()` 返回独立副本，消费者修改它不会改变 store。

接口还支持选中/删除节点、完整方向设置、手势取消和中止机动。RTN Δv
手柄用于脉冲，有限燃烧使用 RTN 方向手柄和推力曲线。渲染器负责拾取、显示坐标变换、
轨道线插值和手柄绘制；拖拽只修改草稿，确认仍走原有运行时协议。
轨道视图浮动操作栏中的“机动编辑”打开节点卡与 RTN 六方向手柄。“新建节点计划”创建空草稿，
选择“放置节点类型”后，点击带时间的未来轨道放置零 Δv 脉冲，或默认 60 秒、
100 N、RTN 顺轨方向的燃烧段。节点中心沿轨道调整脉冲/点火时刻；燃烧段
以加粗轨迹显示持续区间，拖动“关”标记在最新预测轨道上调整关机时刻。
关机拖动固定本次手势开始时的预测轨道，松手后由运行时重新计算完整轨迹。
缩放时长会同比缩放推力与方向关键帧时间，保持曲线形状；相邻节点限制完整燃烧区间。
六个手柄编辑 ±R/±T/±N：脉冲改变 Δv，燃烧段改变并归一化方向，保持推力大小。
T 是轨道面内顺轨切向，偏心轨道上不等同于速度方向。脉冲默认增益为
1 m/s/CSS px，燃烧方向为 0.01 分量/CSS px，Shift 为十分之一；Esc 取消本次手势。
端视或重叠手柄以屏幕引线错位显示，始终保持物理 RTN 分量语义。
节点和操作端属于现有 Three.js 场景的独立拾取层，使用 Raycaster；billboard 的
屏幕尺寸通过相机反投影计算。轨道采用 10 CSS px 容差与双精度时间拾取。
时间拖动限制在相邻机动段之间，轨道重叠时选择具体仿真时刻。节点列表按时间
显示编号、类型、开始时刻和燃烧时长，支持切换、删除和追加混合节点（最多 128 个）；
追加时默认位于计划末尾之后 60 秒。插入、移动和调整时长均检查整个占用区间，
失败不会部分修改草稿。选中节点改变后保留原轨迹和其他节点作为待更新显示，
预测参考仍包含所选节点之前的完整计划。投影重叠节点通过引线错位，保留稳定 ID。

空草稿不能保存、预览或确认，删除最后节点回到空草稿。新脉冲比冲默认 300 s，
可以在节点卡修改。燃烧节点卡可直接编辑点火、时长、峰值推力、RTN 方向、比冲和
推力关键帧；调整峰值保持原推力曲线比例。其他方向模式仍通过高级面板设置，
不会被方向手柄隐式转换，点火和时长仍可拖动。非 RTN 脉冲需以最新预览显式转换
为 RTN，转换保留当时的惯性 Δv 向量。默认暂停规划要等运行时确认，也可切换为
运行中预约。未来生效边界过期后要求重新选定时刻并预览，不自动推迟节点。

### 编辑参考查询与预测状态

`maneuver.reference` 是只读、无 token 的关联查询，沿用 `maneuver_result` 外层。
输入包含目标、`effective_time_s`、`horizon_s`、`samples`、`reference_body_id`、
可选 `view_reference_body_id`、候选 `plan`、`replace_active` 和 `before_segment_id`。
无候选计划时从权威快照预测；指定节点时只执行它之前的计划前缀，随后滑行。
修改中的旧计划执行到未来生效边界，其间耗油保持完整。空前缀仅在隔离预测子进程
内部采用零效应占位段，用户计划、节点输出和计划存储均不会出现占位段。

结果的 `reference` 包含双精度 `times_s`、SI `tracks_m` 与 `velocities_m_s`，
覆盖目标、物理参考天体和观察参考天体。正式 preview 也保证采样这些必需天体。
正式节点的 `reference_states` 给出所需天体在点火前同一事件时刻的位置和速度，
用于精确坐标转换及非 RTN 脉冲转换；手势期间固定锚点与计算基底。
查询不创建确认 token、不增加控制 context、不改变实际飞船或燃料；计算仍使用
现有 IAS15 预测进程和采样/超时限制。一个参考查询可等待在途预览完成，较新的
等待查询替换较旧等待查询，但参考查询不能中断正式预览。

拖动立即修改草稿和分量，每 100 ms 至多派发一次局部交互预测；停止约 250 ms
或松手后生成完整预览。一个在途任务配一份最新需求，任何修改立即撤销确认资格，
最近轨迹保留为淡化“待更新”展示。
参考缓存的签名包含计划前缀、实例、上下文、目标、参考天体、生效时刻和采样设置，
不包含当前节点自身 Δv；完整预览按完整草稿签名匹配，旧成功和旧失败均不能覆盖
新状态。轨迹与节点先在双精度 SI 中减去同批次参考状态，再进行显示缩放。
实体、轨迹、节点和网格共享仿真轴到 Three.js 场景轴的变换；XY/XZ/YZ 投影按
仿真的物理轴标注。运行中拖动固定操作锚点，自动视野缩放不会改变手势增益。

### 多窗口编辑

产品 UI 使用异步 `ManeuverInteractionPort`；同步 `ManeuverEditorPort` 保留为
主窗口内部核心。主窗口持有唯一草稿、预测调度器和 token，Popout 通过绑定的
owner/session BroadcastChannel 代理编辑。读取使用镜像 snapshot/subscribe，
写操作 Promise 表示主窗口已经应用或派发；运行时成功仍由后续协议响应确认。

手势开始先取得独占权限，新增节点等待主窗口返回真实 ID。数值字段从焦点进入到
失焦/Enter 也使用编辑事务，Esc 取消；其他位置的编辑入口暂时禁用。操作按编辑
版本校验和请求 ID 去重，结束等待前序写入。确认 token 不发送给 Popout。
主窗口离线后弹窗禁用写入和确认，不自动接管；持锁弹窗离线时取消未结束事务。
重新连接只拉取状态，不重放未确认操作，也不终止已确认的运行时计划。

## Rail 外力与当前数值默认

Rail native context 已关闭零质量动态体之间的无效内部成对引力，绑定及
`reset_integrator()` 后恢复 `gravity=none`；外部 Rail 引力和机动附加力继续生效。
普通 REBOUND 场景保留真实内部引力。相关恢复与实时/预览一致性由
`tests/native/test_flight_core.py` 和完整机动门禁验证。

当前采用 native IAS15 接受步轨迹采样和 `single-v1` 动态体组。新生成 Rail
默认采用 `hermite-v1`、120 秒节点；这是基于当前 28 天体/365 天数据的精度修复，
加载和预测成本见[Rail 精度修复报告](orbital-rail-accuracy-repair.md)。已有 Rail
继续由文件中的格式/策略决定，旧配置保留原生成参数；在星历页选择 120 秒
Hermite 参数、重新生成并显式采用，才会更新正式数据。替换当前 Rail 时保留
播放速度、输出频率和预测工作量，仅按新文件覆盖范围截短过长的预测窗口。
P4 的历史性能出口仍未通过；本次按精度预算采用不改变该记录。P5 分组继续是
显式实验选项。
正式 reference 仍从隔离快照精确推进；内部 `exact-output-stops` 与
`CDE2_FLIGHT_BACKEND=python` 保留用于回归/诊断，不作为原生失败的自动回退。
Python 参考与实时 Rail 适配共用源/单位及力规则，燃料和执行记录仍由外层唯一提交。

策略切换须在共同已接受边界完成并使旧 preview/token 失效。分组退回单组保存
已消耗燃料、历史和未来 revision；Hermite 退回线性必须明确采用已验证的旧文件，
不能修改文件标签来重新解释相同数据。P6 的采用范围和实测见
[收敛与回退记录](orbital-mechanics-p6.md)。

分组事务成功要求所有子 IAS15 会话实际接受到精确共同 `target`，再更新父镜像，
由外层唯一事件所有者提交该时间的冲量、燃料与 revision。事件左侧的子积分器
状态和右侧父镜像各自保持含义；展示查询不得修改子求解器。失败仍回滚所有子组，
目标之前的 USER/资源停止不能提交部分 epoch。2026-10-12 的
[终点修复记录](orbital-mechanics-grouped-endpoint.md)明确了 strict independent
入口、真实剩余区间积分、封存覆盖与序列化合同；20 项新增定向回归及本轮完整
根 gate 已通过。该独立正确性修复已完成，H3 默认性能护栏仍未决。
普通 REBOUND `integrate` 的既有终止行为、IAS15 算法/epsilon 和分组默认状态保留。

## 验收合同

完整 `cde2.ps1 test` 同时执行既有 Jolt/Playwright 门禁和原生机动验收：

- 解析火箭方程、曲线燃料和单位换算；
- 地球轨道一小时、不同输出步长的预览/实际执行偏差小于 0.1 m 和 1e-4 m/s；
- REBOUND/Rail 真实 TCP 暂停规划、运行中预约、确认、未来修改边界与燃料；
- 过期、重复、乱序或目标不符的确认；预览进程崩溃后实际运行继续；
- 100 次连续预览、提交、执行并回收预测进程；
- 浏览器表单、错误恢复、断线处理、节点 ID/时间/RTN Δv 与手势取消。
- 浏览器经 Dashboard WebSocket、命令转发与真实 REBOUND/Rail TCP 完成参考查询、
  画布创建、RTN 拖动、预测和确认；参考天体、观察参考天体与前缀节点 ID 必须完整透传。
- 预测分块缺最后块、提前终结、重复、乱序、旧代、实体或覆盖不符、非有限值时不发布
  完整结果；取消或上下文变化后不再发送旧代片段；IPC 字节随输出量线性增长。
- 展示 TCP 慢读端不阻塞推进且队列有界；REBOUND/Rail 断线后继续推进，重连先收到
  基线；丢失的命令响应经 `maneuver.result` 找回，超出窗口时要求重同步。

这些测试缺失或被跳过都不能满足完整门禁。`test -Quick` 是编辑循环检查，
不替代完整测试。
