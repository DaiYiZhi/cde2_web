# 轨道力学 P0：输入、所有权与基线合同

本页是 [轨道力学改进计划](orbital-mechanics-improvement-plan.md) 的 P0 实施合同。
P0 保持 IAS15 精度、精确输出终点、线性 Rail、单 simulation 和现有执行事务。
P1–P6 的性能目标不作为 P0 已取得的收益。

## 数值输入与所有权

外层 streamer 的 `craft_input` 只提取稳定 ID、粒子索引、干质量与燃料质量，
构造不可变 `CraftInput`。位置、速度、引力质量仍由 REBOUND simulation 持有；
单位和惯性系由不可变 `Units` 指定。标签、组件树、名称、网格不进入力回调。
`register_input` 只在第一次登记建立 Craft；重绑定索引不补充燃料、不改变既有
干质量，不把 REBOUND 的零引力测试粒子质量改成物理湿质量。

| 对象 | 可写拥有者与跨边界规则 |
| --- | --- |
| REBOUND/IAS15 工作区、Rail 求值 scratch | 一个 simulation/context 独占；并发调用同一实例禁止 |
| Craft、Execution、revision、燃料和历史 | FlightDynamics 执行适配拥有；试探力评估不能扣油或写事件 |
| snapshot envelope | 导出方拥有；simulation 是不可变二进制，Units 不可变，映射和账本均为独立副本；提交后调用方不得修改 envelope |
| 预测恢复状态 | worker 独立恢复；不借用实时可写工作区 |
| NativeSampler 输出 | 调用方拥有的连续 Float64 数组；不返回 Rail/shared scratch 别名 |
| 轨迹 packet/cache | 当前保留边界 deepcopy；进度和终态不借用可继续修改的轨迹列表 |

快照中现有复杂计划和 render_indices 留在适配/执行层；没有创建第二个物理燃料账本。
P0 没有声称 envelope 本身已变为不可变数据类型，也没有提前删除 P1 所需检查点或复制。

## 调用链与指标口径

`ManeuverService.handle → snapshot → snapshot_identity → PredictionWorker.submit`
负责接收与身份；worker 的 `calculate → restore → FlightDynamics.advance`
调度事件，`NativeSampler.batch → cde2_fc_batch → cde2_fc_advance`
仍逐输出点调用精确积分。Rail/燃烧推进在积分前调用 REBOUND 二进制 copy。
输出采样之后还会转 list、构造独立 packet、pickle/IPC，再由服务、streamer、
Dashboard 和浏览器交付。P0 不改变这条链的数值结果或确认协议。

`NativeContext.diagnostics()` 是进程内显式诊断开关；开启清零、关闭保留读数。
`metrics()` 返回独立字典；预览仅在内部请求带 `_diagnostics` 时增加诊断字段。

| 指标 | 含义与边界 |
| --- | --- |
| accepted_steps / rejected_steps | IAS15 实际接受步/拒绝试探；不是最大迭代告警或从回调次数估算 |
| checkpoints / checkpoint_bytes | 对当前被观察 simulation 的完整 copy 次数/实际序列化字节；不额外序列化来估算 |
| force_calls | 原生 additional_forces 调用次数，包含无推力 callback；不能叫每一对引力源运算次数 |
| rail_queries / rail_evaluations | Rail 查询次数/未命中同时间缓存而实际求值次数 |
| advances / samples / sampled_rows / batches | 非零推进调用、采样调用、body 行数、批次调用 |
| rollbacks | 原生失败后的完整恢复次数 |
| checkpoint_wall_ns | 检查点创建/copy 墙钟时间 |
| integrate_wall_ns / integrate_cpu_ns | REBOUND integrate 的墙钟/当前线程 CPU 时间 |
| sample_wall_ns | 原生选定 ID 状态采样；不包含 Python list/packet 构造 |
| restoration / integration / sampling | 现有 Python 计时；integration 包含 batch 内采样，不能与原生计时相加 |
| packet_copy_ms | 单个独立 packet 的构造时间；progress 累计值另报 |
| export / identity / input_pickle | 快照导出、现有身份编码+哈希、输入传输编码的独立分布 |
| first_result / complete | 在明确的被测层首次结果与完整结果；数值基准和 service 基准分别标注 |
| peak_rss_kib | 每个独立基准子进程生命周期峰值，包含 Python、数值工作区和结果；不是纯 native allocator 峰值 |

vendored REBOUND 增加窄诊断 observer：线程局部、绑定明确 simulation，
只在 flight core 推进期间安装，作用域结束释放。它不改变 simulation/IAS15
结构布局、存档格式、epsilon、运算顺序或积分公式；不开启时不读取时钟、不在力
回调日志输出。计数包括失败尝试，故回滚不撤销已经发生的计算成本。
原 C ABI v1 与五个 REBOUND API 绑定保持兼容；诊断使用独立附加符号绑定。
源码/运行输入身份覆盖这些修改；开发环境需按安装文档顺序更新 vendored
REBOUND、REBOUNDx，immutable build 仍自行组装匹配包。

## 冻结的工作负载与误差预算

机器可读权威是 [orbital_p0.json](../tools/benchmarks/orbital_p0.json)，
工具为 [orbital_p0.py](../tools/benchmarks/orbital_p0.py)。
报告保存 profile SHA-256、source/build identity、原生与 REBOUND 库摘要、
Rail 内容摘要/线性策略、完整参数、快照摘要、质量、单位、IAS15 参数、
机器/CPU affinity/线程环境和实际输出量。不把临时路径或 mtime 当作 Rail 内容身份。

固定场景包括 Earth 长滑行、e=0.7 近地点、混合困难/普通轨道；
1/16/128 艘飞船、1/32 外部源；64/256/1024/8192 输出点；
脉冲、恒推力、推力/方向关键帧、恰好耗尽燃料、未来 revision；
相同相对问题平移到 1e8 秒；可显式加入只读已采用 Rail 上的地球近轨飞船。
一小时覆盖不因性能结果缩短，默认 epsilon 不放宽，输出必须完整且数量匹配。

四类预算分别验收，均为最大值/p95 绝对误差：

| 类别 | 固定场景与参考 | 位置 max / p95 | 速度 max / p95 |
| --- | --- | --- | --- |
| 轨道积分 | Earth、7000 km 近地点、e=0 或 0.7、3600 s，独立 Kepler 解析解 | 0.01 / 0.005 m | 1e-5 / 5e-6 m/s |
| Rail 插值 | 384400 km 圆形 Moon、27.321661 d 周期、60 s knots、3600 s，非 knot/反向查询 | 2 / 2 m | 6e-6 / 6e-6 m/s |
| 物理参考查询 | Earth 圆轨道、3600 s 内 64 个非显示网格时刻，精确查询对 Kepler | 0.01 / 0.005 m | 1e-5 / 5e-6 m/s |
| 显示曲线 | Earth 圆轨道、3600 s，64/256/1024/8192 点的弦中点对解析曲线 | 各自 5000/300/20/0.3 m，max 与 p95 同限 | 不作为物理速度 |

已有 preview/live 一小时 0.1 m、1e-4 m/s 门槛继续由完整 gate 验证。
合成 Moon 插值测试不证明真实 SPICE Rail 精度。真实已采用 Rail 在 P0 只测
现有策略成本、身份和诊断开关结果一致性；P4 在默认切换前必须另行冻结逐天体、
逐时域 CSPICE 精度预算并实测。未有预算和独立误差结果的场景不能切换默认算法。

每个数值场景独立进程；一次冷运行、至少 20 次关闭诊断的预热运行，
另做开启诊断的归因运行，逐位比较轨迹、事件、燃料和终态。
报告 median/p95/max、峰值 RSS、异常或有界超时；超时只有下界，不伪造分布。
四类精度预算超限即失败。不得将诊断版耗时当作默认性能收益。

性能对照固定为：慢场景 median 至少改善 20%、p95 不退化；
Earth-64 和 Rail 单飞船轻场景耗时回归不超过 10%。
每个初始基线报告同时保存绝对 p95 上限
`max(1.25 × baseline p95, baseline p95 + 5 ms)`；
比较时绑定基线报告 SHA-256，候选运行不能重新计算上限。
若 p95/median 大于 1.25，应复测两边以排除机器噪声。
P1/P3/P4/P5 对应 workload 名称已固定在 profile；P2 另看真实传输与 IPC，
不以单纯积分耗时判断。

## 已有基准的审查结论与诊断命令

- `maneuver_preview.py`：已有 service 级冷/暖首结果、完整结果和 disposable worker；
  范围包括服务/worker，排除 Dashboard/浏览器。其旧 Rail 夹具使用 individual
  自适应模式；数值 P0 v2 使用生产 Rail 的 PRS23，不能相减推导 IPC 成本。
- `flight_scale.py`：只测 advance，合成源与规模；不是实时传输成本。
- `rail_epoch.py`：本工作树已经 tracked；包含动态飞船和 epoch 对照。
  步窗口来自同一连续推进，不能误称独立 20 次相同快照重复。
- `rail_delivery.py`：本工作树已经 tracked；真实 Rail + 动态飞船经
  TCP/Dashboard/WebSocket。现增加 10/30/60 Hz 参数、20 次窗口及库/Rail 摘要。
  每个窗口使用新 producer；“暖”仅指系统缓存，不能声称长期 producer 预热。
  报实际移动帧数和间隔，不能把请求 Hz 当作达到的 Hz。
- `dashboard_soak.py`：Rail-only enrichment/JSON，不能代表动态飞船积分或浏览器。
- 当前数值报告的 pickle 字节/时间为编码测量，不是实际 IPC/socket wait。
  service 总耗时包含进程/IPC，但相减残差也不能冒充纯 IPC。
  浏览器解码/几何、慢读 socket 归因和增量协议故障矩阵属于 P2/P3 的专门基准，
  P0 没有提前声称这些优化通过。

从 Windows 根使用 [安装文档](windows-wsl-install.md) 的 managed 内部诊断入口。
`$manifest`、`$flight` 取本次 root build 打印的确切 WSL artifact 路径；
`$rail` 为显式指定的只读已采用 Rail，不搜索任意旧安装。示例：

```powershell
.\tools\wsl\run.ps1 -WorkspaceRoot $PWD.Path -DevArguments @(
  "exec", "--", "env", "PYTHONPATH=src:.", "python", "tools/benchmarks/orbital_p0.py",
  "--flight-core", $flight, "--build-manifest", $manifest,
  "--rail", $rail, "--output", "temp/reports/orbital-p0.json"
)
.\tools\wsl\run.ps1 -WorkspaceRoot $PWD.Path -DevArguments @(
  "exec", "--", "env", "PYTHONPATH=src:.", "python", "tools/benchmarks/maneuver_preview.py",
  "--flight-core", $flight, "--repeats", "20", "--summary",
  "--output", "temp/reports/orbital-p0-service.json"
)
.\tools\wsl\run.ps1 -WorkspaceRoot $PWD.Path -DevArguments @(
  "exec", "--", "env", "PYTHONPATH=src:.", "python", "tools/benchmarks/rail_delivery.py",
  "--flight-core", $flight, "--rail", $rail, "--epochs", "0",
  "--samples", "0", "--hz", "30", "--time-scale", "30",
  "--seconds", "2", "--repeats", "20",
  "--output", "temp/reports/orbital-p0-delivery-30.json"
)
```

传输对照固定为三档 Hz、3 艘动态飞船、time_scale=30、每窗 2 s、21 窗，
未来轨迹关闭以单独观察发布链；预测压力使用数值/service 基准另报。
报告留在 managed `temp/reports/`，不复制回源码、不修改用户采用数据。
基准不能替代 `doctor → build -Config Release → test -Config Release`。

## 2026-09-24 实测基线

本机 Intel Core Ultra 7 255H，WSL2 Linux 6.18.33.2，Python 3.11.15，
可用 affinity 为 16 个逻辑 CPU；逐场景单 worker、顺序运行，未限制到单核。
以下是关闭诊断的 20 次暖运行，冷运行单列在原始报告。
17 个场景全部完成，四类冻结精度预算全部通过；每个场景另做诊断归因运行，
其轨迹、速度、事件、燃料与终态均与关闭诊断时逐位一致。

| 数值预测场景（均为 3600 s） | 输出时刻数 | median / p95（ms） |
| --- | ---: | ---: |
| Earth 单飞船 | 64 | 1.005 / 1.274 |
| Earth 单飞船 | 8192 | 116.478 / 121.498 |
| 合成 Rail，1 源、1 艘 | 256 | 6.677 / 9.559 |
| 合成 Rail，1 源、16 艘 | 256 | 24.977 / 28.792 |
| 合成 Rail，1 源、128 艘 | 256 | 179.451 / 185.114 |
| 合成 Rail，32 源、1 艘 | 256 | 18.948 / 24.575 |
| 相同相对问题平移到 epoch=1e8 s | 256 | 6.566 / 9.050 |
| 真实已采用 Rail、近地单飞船 | 256 | 21.397 / 26.551 |

真实 Rail 为 28 个源、8761 帧、3600 s knot 间隔、ECLIPJ2000、cm/cm/s/kg，
实际返回 29 × 256 个 body 状态。该场景中的 `spec.sources=1` 是初始化夹具参数，
实际源集合以 Rail 内容为准；后续报告同时保存 Rail header 与 body_count。
初次 individual 模式的校准报告 `orbital-p0.json` 已作废，以
`orbital-p0-v2.json` 为有效数值基线。此修正仅使夹具匹配生产模式，未修改
运行时算法、epsilon 或任何误差预算；测试固定这一对应关系。

诊断归因说明后续改动应验证的结构成本：

- Earth 64 → 8192 点时，接受步数 133 → 16386，力回调 4214 → 360457。
  当前输出点仍决定精确积分终点，P3 的解耦尚未发生。
- Rail 单飞船 256 点执行 255 次完整检查点，复制 1,221,596 字节；
  128 艘时仍是 255 次，但累计 43,302,284 字节。
  单飞船归因运行的检查点墙钟约 2.70 ms、积分约 1.71 ms；
  128 艘分别约 6.07 ms、118.16 ms。归因运行不能当作普通耗时分布。
- 真实 Rail 的 256 点同样有 255 次检查点，接受步 516、力回调 11324；
  积分线程 CPU 约 4.61 ms。其余端到端开销含恢复、Python 组装与复制，
  不能把残差全部归为网络或 IPC。
- 高 epoch 的位置 max/p95 为 0.001565/0.001490 m，速度为
  1.687e-6/1.606e-6 m/s。合成 Moon 线性插值位置最大误差 1.226 m、
  速度最大误差 3.262e-6 m/s。精确物理查询位置最大误差 1.062e-8 m。
  64/256/1024/8192 点显示弦最大误差分别为
  3320.024/202.663/12.592/0.1964 m，不能用显示弦代替物理查询。

service 基准的 Earth 正式预览 median/p95 为 6.107/7.203 ms，
旧夹具的 32 源 Rail 为 31.726/51.978 ms，范围包括 worker/IPC。
真实 Rail → TCP → Dashboard → WebSocket 三档各完成 21 窗，无记录失败。
下表只汇总 20 个暖窗口；“最大窗口 p95”不是拼接所有间隔后的全局 p95。

| 请求发布频率 | 各窗间隔 median 的中位数（ms） | 最大窗口 p95（ms） | 最大单次间隔（ms） |
| --- | ---: | ---: | ---: |
| 10 Hz | 99.973 | 100.592 | 100.942 |
| 30 Hz | 33.353 | 34.424 | 50.776 |
| 60 Hz | 16.665 | 17.650 | 51.007 |

这是关闭 future 的短窗口交付基线，包含连接时的初始状态，不能推断长时稳定性、
慢读者背压、浏览器绘图性能或最坏延迟保证。相关故障矩阵留在 P2/P3。

实测报告的绑定身份如下；均位于 managed `temp/reports/`，不提交生成文件：

| 报告 | SHA-256 |
| --- | --- |
| orbital-p0-v2.json | `06c28a494f51acca00bf47269f7d92010a0033f518a0993a1bbe1fbcc7d5ff9d` |
| orbital-p0-service.json | `b1b8ff8874bb341c45e3696d89e8c223b199dd2044b79f0cee0778a3bf2abc6a` |
| orbital-p0-delivery-10.json | `aac5fc83c4e6815fd4dc454d4fbd527e92e7a09fe61141e0be639e1700420ab0` |
| orbital-p0-delivery-30.json | `893a21f0bcc5e21bb3dcb7591f9d630b44871dd88c545b8334992c8eae16a60d` |
| orbital-p0-delivery-60.json | `3c6919cfd9048614c7b1a4c1bc2c5abd01a33bd83ed551648e7a75cbdfbbf1a3` |
| orbital-p0-provenance.json | `49d37c95eded01d105f893f1c43d89ab495af1cd5be0d657ed8900e5a9a0901c` |

provenance companion 在测量结束且源码未再修改时生成，保存完整同步源清单、
基准脚本摘要和上述报告摘要，弥补最初报告未保留 source file 清单摘要的问题。
运行时 digest 为 `0cd8503ae29df580b3c9d5111f3b605a0ce7cc4f791db93b07b0109abbcdde1a`。
后续仅扩充了报告身份/header 字段；正式基线保留原样，候选比较必须绑定上述摘要。
多项短任务的 p95/median > 1.25，未来声称性能改进时须在同一环境复测基线与候选。

已尝试本机 Intel VTune 2026.3 的 Linux 用户态 collector，因 WSL ptrace
限制以退出码 2 结束，没有可用热点结果；未更改系统 ptrace 策略。
`orbital_profile.py` 保留作为 managed WSL 外部 profiler 的显式诊断入口，
本次归因结论仅来自上述计数器与分层计时。

## 最终验证（2026-09-25）

Windows 根入口 `doctor`、`build -Config Release`、`test -Config Release`
均成功退出。doctor 的 WSL 检查为 30 passed、0 warnings、0 failures；
完整 gate 包含 63 项 Playwright、234 项 pytest、3 项真实 Jolt TCP 测试，
并通过构建/运行配置合同检查，无跳过项。原生数值测试 29 项、P0 输入/所有权
测试 8 项均通过；既有机动验收覆盖 REBOUND/Rail 执行、未来 revision、
preview/live、燃料、预测崩溃隔离与 100 次预览/提交/执行循环。

报告元数据扩充后，对合成单源 Rail 和真实已采用 Rail 各重跑 20 次暖运行，
确认 source manifest/code 摘要、Rail header 和 1/28 个真实源数量正确。
该检查保存为 `orbital-p0-metadata-check.json`，不替换已冻结的性能基线。
数值主报告使用逐值精确比较；另对全部 17 场景的时间、轨迹、速度、事件、
燃料与终态按 IEEE754 binary64 编码比较（包括正负零），全部通过。
证据 `orbital-p0-bitwise-check.json` 的 SHA-256 为
`da0017f3b13fe33b1ac37652c1beaed9f76f9f275d559c316c852e5100d7673c`。

最后仅补充本页验证记录；源码 diff 无空白错误，本页与计划页的本地链接均有效。
