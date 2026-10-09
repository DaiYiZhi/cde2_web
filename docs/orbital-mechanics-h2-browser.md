# H2 A/H1 与 C：同请求浏览器配对测量

2026-10-09。本文补充 [H2 服务报告](orbital-mechanics-h2.md) 尚未完成的
浏览器配对证据，保留原报告和原始数据。本次只新增诊断夹具与本文，未修改
已有物理、协议、前端实现或 H2 候选代码，也未开始下一轮优化。

在本机固定快照、可读轨道视图和 headless Chromium 下，warm 请求从真实
“更新预览”按钮输入到完整轨迹的下一次 rAF 边界，Earth median 从
**271.25 降到 197.10 ms（降低 27.34%，74.15 ms）**，Rail7 从
**586.25 降到 384.20 ms（降低 34.46%，202.05 ms）**。Earth 首次有效
轨迹的帧边界提前 64.25 ms；Rail7 仅提前 2.65 ms，没有明显的实际首显收益。
参考查询后的首个 Rail7 预览，其首显反而慢 13.85 ms，单列保留。

这是**固定快照预测链路的浏览器端到端测量**。真实生产 frontend、Dashboard
WebSocket/outbox、ManeuverService 和 native worker 都参与；固定快照适配器
直接连接 Dashboard 命令入口与 service，未包含生产 streamer 转发/TCP 跳、
Jolt live 执行和持续遥测。帧边界是呈现机会的代理，未测量 GPU 完成或显示器
扫描输出。H2 原来的 73.3%/75.7% 服务收益不能作为这里的浏览器收益。

## 先核对的基准、冻结场景和安装

| 现有材料 | 可复用部分 | 不能直接作为本次配对结果的原因 |
| --- | --- | --- |
| [maneuver-runtime.spec.ts](../tests/frontend/maneuver-runtime.spec.ts) | 真实 Dashboard/streamer、REBOUND/Rail 操作与显示验收 | 使用 Vite 前端，场景和输入为长时间拖动；每个后端的验收观测不能代替冻结 H2 A/C 配对 |
| [orbital-p3.spec.ts](../tests/frontend/orbital-p3.spec.ts) | Worker 解码、轨迹组装、投影、geometry 观测 | 合成的单体 8192 点夹具，不是本次 H2 请求；不能跨场景相减 |
| [orbital-h1.spec.ts](../tests/frontend/orbital-h1.spec.ts) | 相机 A/B/A 与投影缓存语义 | 检查本地缓存，不覆盖两份不可变安装的完整交付链路 |
| [orbital_h2.py](../tools/benchmarks/orbital_h2.py) | 场景、请求语义、安装验证和 FP64/事件指纹 | 服务基准没有 socket、生产浏览器和显示终点 |

本次新增 [Python 驱动](../tools/benchmarks/orbital_h2_browser.py) 和
[Playwright 驱动](../tools/benchmarks/orbital_h2_browser.mjs)。前者复用冻结
H2 的两个 `main` 场景及 [maneuver_preview.py](../tools/benchmarks/maneuver_preview.py)
中的 `scene`、`plan`。未把 64 点 interactive、1024 点 reference、旧 JSON
和结果重放扩展为新的浏览器性能结论，也不宣称连续拖动性能改善。

| 冻结项 | 本次保持的内容 |
| --- | --- |
| 后端 | Earth：REBOUND/IAS15；Rail7：原七源 Rail、vendored IAS15；native 强制启用 |
| 数值和采样 | SI、FP64、`ias15-accepted-trajectory-v1`、`linear-v1`、`single-v1` |
| 请求 | `maneuver.preview`、`purpose=confirm`、`cde2.prediction-chunks.v1`、8192 点、12000 s、effective time 0、Earth 参考体、不替换已执行计划 |
| 飞船初态 | x=7,000,000 m、vy=7,546.053 m/s；dry 850 kg、fuel 100 kg；引力 test-particle mass 与物理质量分离 |
| 计划 | revision 1，稳定 ID `node-0/1/2`；600/5000/10000 s 三次 impulse，各 5 m/s、RTN T 方向、ISP 300 s |
| 浏览器 revision | 每次预览 edit/display revision 5、context revision 0；selected node 为 `node-2`；测量后的真实数值编辑另验 revision 前进 |
| 显示语义 | 完整覆盖 0–12000 s、8192 个时刻、事件左右状态、三次 impulse 对应四段路径、完整且非 stale 后才可确认 |

A/C 的浏览器请求逐字段相等，只忽略各进程/各次请求必须不同的
`stream_instance_id`、`request_id`。生产前端导入计划时补齐空 `thrust_curve`、
`point_m`、`keys` 等默认字段，因此不把浏览器 wire 文本说成与旧服务夹具
逐字相同；confirm 不使用 interactive 的 work budget。每一条完整数值输出
还必须匹配旧 H2 冻结报告的指纹，避免仅在两个新运行之间相等却偏离原场景。

冻结服务报告为 `orbital-h2-performance-first.json`，SHA-256：
`86ec2b1a59d7a2747e00300b1fb9aa978d2bdbb19f13a5aed174b39ba1848c21`。

| 身份 | A / H1 | C / H2 |
| --- | --- | --- |
| runtime digest | `b1c04a856638adaaaaf38b428aed713fcc4e22e9b90c0d148e22f328b650199c` | `a7f349c4ef4888607ad96d81994e8448355ba19d0f5570ee96fcfda5c77a99bb` |
| runtime manifest SHA-256 | `79c7c053b968b1cad7f0a7e1961f184835dbd7939c2e0a4ddb0431219bf50d2c` | `f81d2324aaf4b9f7ed355e2e6e2a64a068931b01f95524b31f74f245db5d2a88` |

安装路径从冻结报告读取，可由参数指定相同身份的安装；测量前后都逐文件验
manifest/hash，拒绝额外文件和 symlink。两份安装的生产 frontend 文件及 SHA
完全相同，直接提供其原始字节，没有用 shadow 源码或 Vite 替换。Python/native
从对应不可变安装加载，环境不自动回退。C 的 runtime input digest 为
`829c9507d32fcc49165383893530043173a4b002cdef24bd076148d8f16851d9`。

工作区 HEAD 为 `4f3685d466ea3bb77d2e4b7dc923fde98f1f4b61`。开始时已有 H2
代码、测试及文档的未提交变更，均保留；HEAD 不能单独代表本次候选身份。

## 输入、显示终点与测量方法

每个后端场景有 8 个独立 A/C 配对块，顺序交替 A→C、C→A。每版本每块重新
启动浏览器、Dashboard/service 进程和 native worker，先经生产 interaction port
导入计划、选节点和设参数，点击“机动编辑”，等待 reference 完成及相机稳定。
setup 不发 preview。随后真实点击“更新预览”26 次：第 0 次单列为“参考查询
后的首个预览”，后 25 次为 warm。总计 **832 条输出、416 对**，其中
800 warm、32 首次；每后端每版本有 200 warm 和 8 首次。

第 0 次已完成 reference 查询、浏览器加载及布局，**不是进程/浏览器冷启动**。
JSON 中 `first_after_reference_setup=true` 是准确含义；汇总对象仍保留内部
键名 `comparisons[].cold`，读取时必须使用这里的定义。所有 800 条 warm 请求
均命中 H1 `trajectory_cache_hit`，native integration timer 为 0；其余恢复、
采样和交付仍发生。warm 不代表没有计算，也不代表未命中缓存的首次体验。

时钟从按钮 `pointerdown` 捕获开始。探针包裹浏览器 WebSocket、Worker、
`JSON.parse`、`postMessage` 和 rAF，在真实 overlay 完成路径更新后的现有
`cde2.maneuver.prediction-input-to-render` 标记处观察。它读取内部不可变
readonly snapshot，不在计时区复制完整 public snapshot。

| 终点 | 定义 |
| --- | --- |
| `first_geometry_ms` | 本请求响应开始更新后，首次得到 revision 匹配、已连接 DOM、有线段的候选轨迹；其屏幕可见范围在计时后验证 |
| `full_geometry_ms` | 收到 final，完整结果已显示，revision 匹配、`complete=true`、`canConfirm=true` 且非 stale 的 geometry 标记 |
| `first_frame_ms` | 首个有效 geometry 后，下一个原生 rAF 回调边界相对输入的时间 |
| `full_frame_ms` | 完整 geometry 后，下一个原生 rAF 回调边界相对输入的时间 |

两个 frame 指标包含软件浏览器调度及呈现机会等待；它们不是浏览器
Presentation Timing 或 GPU fence。首次显示不强制为固定一个 chunk：帧合并
会改变已到达的覆盖范围。warm 首显 coverage median Earth 为 7382.25 s，
Rail7 为 2934.44 s，A/C 对应 median 相同。原始每次 coverage/sequence 均保留，
不能把“首显”解释成已经完整显示 12000 s。

对每条输出，计时结束后才计算数值/显示 SHA，取完整证据、检查路径边界；仅在
每块第 0/25 次结束后截图。FP64 位置/速度、时刻、实体序、sample kinds、事件
两侧、节点、终态及燃料均与冻结 H2 指纹相同。A/C 完整显示的路径 SHA、四个
`M` 分段、revision、节点、覆盖、确认资格、燃料和覆盖文字也逐对相同。

每块结束再通过实际 `T Δv m/s` 输入框将最后节点 5 改为 6，验证确认资格先
失效、后以新 revision 恢复，节点 ID 稳定；32 个编辑护栏全部通过。没有发出
commit/update。预测完整燃料为 95.16867490574305 kg，编辑后的预测燃料为
94.84746155931191 kg；helper 退出时断言 live time=0、fuel=100 kg、无执行历史。

## 可见范围审查和保留的不利证据

第一份完整批次 `orbital-h2-browser-paired-20261009-first` 的 832 条输出通过
数值和配对检查，但人工检查截图发现 Rail7 自动 fit-to-all 把飞船轨道压到亚像素。
该批次**不用于用户可见性能结论**；原 report 未改，新增 `disposition.json`
记录失效原因。没有根据性能好坏删样本或调整门槛。

修正仅发生在夹具的相机初始化：保留所有远处 Rail 源及真实坐标，把视图缩放
设为 `1.15 * frame.fitExtent / 7000000`，使 Earth/Rail7 都以同样 7000 km
轨道尺度呈现。Earth zoom 1.15，Rail7 约 984.56。每条首次路径必须至少
16×16 px 且与 viewport 相交，完整路径至少 100×100 px。最终完整轨道约
323.12×322.86 px。边界读取放在计时后，不在探针里触发同步 layout。

修正后的 smoke 和最终完整批次均通过可见范围检查，并人工查看了 Rail 截图。
最终采用 `orbital-h2-browser-paired-20261009-visible`，以下所有性能表只来源
于该批次。第一轮 smoke 曾因 setup 的 `future_settings` 被错误视为非法指令
而失败；失败证据保留。固定快照夹具现对该自主 future 命令返回负 ACK，并保留
原始命令，不启动另一套 future producer，不修改真实 preview 请求。

## warm 浏览器端到端结果

单位 ms/请求；每版本每场景 n=200；p95 使用 nearest-rank。收益为
`1 - C median / A median`，不是把其他场景/服务/数值层中位数相减。

| 场景 / 输入到终点 | A median | C median | median 降低 | A p95 | C p95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Earth / 首个有效 geometry | 172.15 | 114.40 | 33.55% | 235.40 | 145.90 |
| Earth / 完整 geometry | 234.25 | 156.00 | 33.40% | 277.00 | 181.40 |
| Earth / 首个有效帧边界 | 228.85 | 164.60 | 28.08% | 277.50 | 183.60 |
| Earth / 完整帧边界 | 271.25 | 197.10 | 27.34% | 324.50 | 230.90 |
| Rail7 / 首个有效 geometry | 128.60 | 115.20 | 10.42% | 146.90 | 133.80 |
| Rail7 / 完整 geometry | 543.40 | 335.20 | 38.31% | 624.60 | 378.00 |
| Rail7 / 首个有效帧边界 | 180.90 | 178.25 | 1.46% | 201.00 | 198.10 |
| Rail7 / 完整帧边界 | 586.25 | 384.20 | 34.46% | 673.40 | 423.90 |

按对应进程块重采样，2000 次 bootstrap、seed=20261009，C/A median 比值的
95% 区间如下。区间只描述本机这八对块，不扩展为用户设备总体结论。

| 场景 | 首个 geometry | 完整 geometry | 首个帧边界 | 完整帧边界 |
| --- | --- | --- | --- | --- |
| Earth | [0.64834, 0.67601] | [0.63901, 0.68660] | [0.71031, 0.72635] | [0.71140, 0.77073] |
| Rail7 | [0.88932, 0.90792] | [0.60745, 0.62645] | [0.97515, 0.99779] | [0.64363, 0.66909] |

Rail7 首帧区间虽略低于 1，实际 median 只提前 2.65 ms，不能宣传为明显首显
提速。完整显示的改善远大于首显，与 H2 原服务报告首块收益小的观察一致，
但这里的量值来自新的同请求浏览器计时。

### 参考查询后的首个预览

每格 n=8，p95 实际为八次中的最大值，尾部分位证据弱。该组不混入 warm。

| 场景 / 输入到终点 | A median | C median | A p95 | C p95 |
| --- | ---: | ---: | ---: | ---: |
| Earth / 首个有效帧边界 | 219.35 | 183.20 | 228.60 | 222.80 |
| Earth / 完整帧边界 | 257.25 | 211.55 | 265.40 | 267.00 |
| Rail7 / 首个有效帧边界 | 156.50 | 170.35 | 164.20 | 182.10 |
| Rail7 / 完整帧边界 | 483.50 | 376.85 | 532.50 | 397.90 |

保留 **Rail7 首显 median 变慢 13.85 ms（8.85%）**、Earth 完整显示 p95
略差的结果。不能从 warm 改善推断首次预览所有阶段都改善。完整首次层数据和
geometry 终点仍在 JSON 中，未裁掉。

## 同一批请求的浏览器层

探针名中的 `cpu_ms` 表示同步调用包围区间的 wall-clock 时间，不是 CPU 周期
或线程 CPU 时间。跨 Worker 的时间使用 `performance.timeOrigin + now()`。
表中每格为 **A / C**；服务和浏览器、不同包的排队与计算可以重叠，等待量是
逐包累计，不能把表的中位数相加，也不能把它们当成排他的关键路径占比。

| 指标 / 原始字段 | 包围的边界和限制 |
| --- | --- |
| 输入→send / `input_to_send_ms` | 按钮 pointerdown 至 WebSocket.send |
| send→首/终 socket / `send_to_first_ws_ms`、`send_to_final_ws_ms` | 浏览器 send 至相应轨迹帧到达浏览器；包括服务/传输/调度，不是纯网络 |
| ingress wait / `worker_ingress_wait_sum_ms` | 逐包 socket 到 Worker JSON.parse 开始；包括转交和排队 |
| decode / `worker_decode_cpu_ms` | Worker 原始 JSON.parse |
| dispatch / `worker_dispatch_cpu_ms` | parse 结束至 Worker postMessage 开始 |
| clone/post / `worker_post_clone_cpu_ms` | Worker postMessage 同步调用；不含接收后排队 |
| Worker→main wait / `worker_to_main_wait_sum_ms` | 逐包 postMessage 结束至主线程消息 handler 开始；不可称为纯 structured clone 成本 |
| assembly/store / `assembly_store_cpu_ms` | 主线程原消息 handler 的同步区间，包括 PredictionAssembly 和 store 更新 |
| Vue flush / `vue_flush_wall_sum_ms` | handler 结束到排在本次更新之后的 microtask；包含 Vue 调度/发布/更新，未分离具体函数 |
| render callbacks / `render_callbacks_cpu_ms` | 输入至 full frame 期间 rAF 回调同步区间的和；合并投影、path/DOM、WebGL 提交及其他回调，未分离 GPU |
| final main→geometry / `final_main_to_geometry_ms` | 最后一条主线程消息完成至完整 geometry；与其他区间有包含关系 |
| geometry→frame / `full_geometry_to_frame_ms` | 完整 geometry 至下一次 rAF 呈现机会，含调度等待 |

| Earth / ms | median A / C | p95 A / C |
| --- | ---: | ---: |
| 输入→send | 0.300 / 0.300 | 0.400 / 0.400 |
| send→首 socket | 140.100 / 68.700 | 179.300 / 73.500 |
| send→终 socket | 202.000 / 112.800 | 247.300 / 143.600 |
| ingress wait sum | 5.000 / 4.701 | 6.301 / 6.500 |
| Worker decode | 2.500 / 2.400 | 3.200 / 3.200 |
| Worker dispatch | 0.000 / 0.000 | 0.200 / 0.200 |
| Worker clone/post | 3.100 / 2.900 | 3.700 / 3.500 |
| Worker→main wait sum | 48.350 / 51.400 | 109.500 / 118.700 |
| assembly/store | 3.700 / 3.700 | 5.800 / 8.200 |
| Vue flush wall sum | 29.600 / 29.850 | 39.600 / 42.100 |
| render callbacks | 11.050 / 10.750 | 19.200 / 17.300 |
| final main→geometry | 8.500 / 9.200 | 22.700 / 24.400 |
| full geometry→frame | 45.700 / 46.300 | 51.300 / 51.000 |

| Rail7 / ms | median A / C | p95 A / C |
| --- | ---: | ---: |
| 输入→send | 0.300 / 0.300 | 0.500 / 0.400 |
| send→首 socket | 72.400 / 69.000 | 80.400 / 76.100 |
| send→终 socket | 502.050 / 290.350 | 578.300 / 332.400 |
| ingress wait sum | 6.949 / 6.202 | 9.200 / 9.000 |
| Worker decode | 6.600 / 6.650 | 8.200 / 8.500 |
| Worker dispatch | 0.100 / 0.200 | 0.300 / 0.400 |
| Worker clone/post | 8.600 / 8.600 | 10.400 / 10.000 |
| Worker→main wait sum | 119.951 / 156.299 | 207.301 / 242.898 |
| assembly/store | 9.700 / 10.001 | 15.400 / 16.200 |
| Vue flush wall sum | 81.200 / 83.150 | 122.100 / 118.700 |
| render callbacks | 25.050 / 22.200 | 34.600 / 33.300 |
| final main→geometry | 12.300 / 10.850 | 31.600 / 22.100 |
| full geometry→frame | 48.150 / 49.300 | 55.900 / 54.500 |

Worker decode、clone、assembly/store 并无明显改善。C 的 Worker→main wait
累计量还变差，Rail7 从 119.95 到 156.30 ms。服务更快交付可能使消息更集中，
但此解释尚需调度 trace 验证，不能仅凭累计等待量断言原因。当前没有独立的
projection/path geometry/public-copy 排他计时，不能拿旧 P3 数字补进此表。

## 同请求的服务与 native 层

以下来自同一浏览器请求的 helper 进程。`broadcast` 包含生产 Dashboard 的
递归 `_json_safe`、`json.dumps`、消息创建/入队；不包括浏览器收到消息。
`server_complete_ms` 为 service handle 入口至 final broadcast 返回；socket
outbox 后续发送与浏览器消费尚未完成，不能称为浏览器完整显示。

| 场景 / ms | median A / C | p95 A / C |
| --- | ---: | ---: |
| Earth / native worker total | 2.400 / 2.368 | 2.705 / 2.666 |
| Earth / service handle | 0.809 / 0.815 | 1.027 / 1.009 |
| Earth / service poll sum | 86.710 / 2.669 | 123.788 / 16.026 |
| Earth / Dashboard broadcast sum | 33.721 / 28.739 | 78.519 / 43.386 |
| Earth / final 入队完成 | 135.138 / 47.329 | 174.455 / 53.605 |
| Rail7 / native worker total | 5.594 / 5.559 | 6.823 / 6.633 |
| Rail7 / service handle | 7.451 / 7.953 | 9.872 / 9.876 |
| Rail7 / service poll sum | 229.553 / 26.894 | 284.974 / 46.996 |
| Rail7 / Dashboard broadcast sum | 105.359 / 77.675 | 165.846 / 91.922 |
| Rail7 / final 入队完成 | 367.070 / 120.662 | 426.528 / 138.206 |

两个版本每次 Earth 4 个 chunk、Rail7 13 个 chunk，另有 final。浏览器相关
JSON 字符串长度 median A/C 相同：Earth 1,253,396、Rail7 3,035,489 字符。
这是 JavaScript 字符计数，不是压缩后的网络字节或 TCP 帧计数。收益不是由
减少实体、采样点、精度或事件信息取得。

## 环境、复现和原始证据

Intel Core Ultra 7 255H，CPU affinity 0–15，Windows 高性能电源方案，WSL2
Linux 6.18.33.2、glibc 2.41、Python 3.11.15、Node 24.19。OMP/OpenBLAS 线程
变量未设置。Chromium 149.0.7827.55，headless、1600×1100、DPR=1。实际
WebGL renderer 为 `ANGLE / Vulkan / SwiftShader Device (Subzero)`。
截图有 WSL 字体缺少中文字形的现象，A/C 相同；未安装新字体改变环境。
测量期间没有并行 build/test，没有 cProfile/tracemalloc；诊断探针在两版本
均启用，尚未独立估计探针开销。因此不把本结果推广为 Windows 实际 GPU、
全部字体、完整 live runtime 或任意负载的绝对响应时间。

运行从 Windows source root 的 managed WSL 诊断入口发起，参数内的 `/mnt/d`
只用于读写外部证据，不作为交互 checkout。该入口不能代替公共 gate。
以下为本机的复验示例；输出目录必须改成尚不存在的新名字：

```powershell
.\tools\wsl\run.ps1 -WorkspaceRoot $PWD.Path -DevArguments @(
  'exec', '--', 'python', 'tools/benchmarks/orbital_h2_browser.py',
  '--frozen-service-report', '/mnt/d/Code/cde2_runtime/temp/reports/orbital-h2-performance-first.json',
  '--output-dir', '/mnt/d/Code/cde2_runtime/temp/reports/orbital-h2-browser-replay-NEW',
  '--blocks', '8', '--repeats', '25'
)
```

默认即 8 块×25 warm；非 smoke 拒绝少于 8、奇数块或少于 25 warm。
`--baseline-installation` / `--candidate-installation` 可指定安装位置，但
runtime/manifest 身份必须与冻结报告相同。工具没有编码本机 clone、用户、
distro 或 Conda 默认路径，复验时使用实际证据/安装位置；scene helper SHA
必须匹配冻结服务报告。开发可用 `--smoke --blocks 1 --repeats 1`，不作为
性能结论。输出目录排他创建，失败留下 report、已完成样本及诊断，不覆盖
旧目录。`passed` 表示执行、身份、语义与配对检查通过，不是另设的浏览器
性能阈值，也不等于复用了 H2 的服务性能门槛。

最终原始证据根目录为本机
`D:\Code\cde2_runtime\temp\reports\orbital-h2-browser-paired-20261009-visible\`：

- `report.json`：832 条完整记录、全部层耗时、原始时间戳/sequence、请求、
  revision、指纹、安装/工具/浏览器 SHA、相机参数、bootstrap。
- `<case>-<block>-<version>/samples.jsonl`：逐请求追加的原始样本；case 为
  `earth8192` / `rail7-8192`，block 为 0–7，version 为 `baseline` / `candidate`。
- 同目录 `result.json`：独立运行结果、编辑护栏、browser errors、helper 退出证据；
  32 个独立运行均无 browser error，cleanup exit 0。
- 同目录 `canonical-output.json`：计时后留存的完整数值输出；
  `display-0.png` / `display-25.png`：首次和最后一次完整显示截图；`driver.log`：驱动日志。

测量时 source manifest SHA-256 为
`af2792c4f1e73bcdf88ada900567dcff2238b329b721541f1d8630e9abd5d5ed`。
工具指纹如下，最终运行和最终 gate 使用相同脚本字节：

| 工具 | SHA-256 |
| --- | --- |
| `orbital_h2_browser.py` | `686bd8cbfec6b079e12b6745bf892cde9348a04f8ed8fd0403d7d81f37b34f67` |
| `orbital_h2_browser.mjs` | `f30e98757ed4d00a143a21673ec77b325af37ebacfd0279c0e16b5ba78f12bfb` |
| `orbital_h2.py` | `51a22e18ede52b46620663d5e852e9aa2df36481e530fafdbf9d7e0eda2e3950` |
| `maneuver_preview.py` | `d31b0dceed10156b03c7e2abd16c94f2b7c8ae96022876bcce5a740af38e5947` |

以下文件都在 `D:\Code\cde2_runtime\temp\reports\`，不进入源码；初始批次和
smoke 记录全部保留，没有覆盖旧 H2 报告。最终批次完成于本地时间 14:10:31。

| 相对证据路径 | SHA-256 |
| --- | --- |
| `orbital-h2-browser-paired-20261009-visible/report.json` | `0cd1256bec2307e3f244a8945ed410d9722c95f4253fff8014ef684139f08eac` |
| `orbital-h2-browser-paired-20261009-first/report.json`（视图不合格，不采用） | `3ccf00b91100061b00b860eb0f427bd473af13cbd0cca36f5eba89c5b1aed9ea` |
| `orbital-h2-browser-paired-20261009-first/disposition.json` | `ef5ee586ff7a3beec7499b5f11a9f2a2bf140069903bce1219c532df28d8dd50` |
| `orbital-h2-browser-smoke-20261009-03/report.json` | `77228679b273acf0d896030b8fcd0c7c59ff33989a64930d124e1c7e7c4f16a0` |
| `orbital-h2-browser-environment-20261009.txt` | `02336bbc3bd9425f378224e47c87de8d16d9eb15614edf08d2cb0fdb0c222765` |
| `orbital-h2-browser-doctor-20261009.log` | `b79461c2f454a4f921b0ff389133011813edec0e810626c8cd9cdcde3aea7e9a` |
| `orbital-h2-browser-build-evidence-20261009.json` | `be3c47642c7442a759caeda8f7327090df7bedee144faed9acf4cfea45e4c364` |
| `orbital-h2-browser-test-console-20261009.log` | `a52c1ff392f1efe84b555d738ae5120035543a9d8cd91a4fe58c5be17fd0608a` |
| `orbital-h2-browser-previous-gate-20261009.tar.gz` | `1d8b43b79140d04c6af3c685bc48752b8da1b40774999285e800ce140f1fa309` |

## 工程验证

按照 [build-test.md](build-test.md)，从 Windows 唯一源码根依次执行：

```powershell
.\cde2.ps1 doctor
.\cde2.ps1 build -Config Release
.\cde2.ps1 test -Config Release
```

- doctor：30 passed、0 warnings、0 failures。
- Release build：exit 0，复用同一 C 不可变 runtime，runtime input 未变；保留
  原有 Vite 大 chunk 提示。build 时 source digest 为
  `e9a74a8df6a524c4c63f42a9a643564d206629fe04207abfb8652120fb7b1127`。
- 完整 test：exit 0；32 个第一方 pytest 文件共 **460 passed、0 skipped**；
  **76 Playwright passed**；独立真实 Jolt TCP **3 passed、0 failed**。
  机动集成 20 项包含 REBOUND/Rail TCP、preview/live、revision、燃料、预测
  崩溃隔离和 100 次 preview/commit/execution 循环。测试中的预期拒绝/篡改
  检查会打印 `state=failed`，不代表最终 gate 失败。

根 build 的 `Tee-Object` 尝试没有生成完整 build 日志；工具控制台观察到成功
exit 0，已另存本轮新生成的 installation/build manifest 和文件 SHA 到上述
`build-evidence` JSON，**不声称存在原始 build 日志**。完整 test 控制台输出
由工具返回块原样拼接保存，只统一换行；PowerShell transcript 只含 wrapper
输出，不能替代 `test-console` 文件。没有为补日志重复运行已通过 gate。

运行完整 gate 前，已把旧 managed `temp/test-output` 归档到上述新 tar.gz，
验证可列出 48 项，包括旧 Playwright report/artifacts；旧独立 H2 JSON/log
未改。构建和测试期间源码稳定。gate 后只新增本文并检查链接、diff、哈希和
指令一致性；未更改运行编排，不另跑 start/stop；没有提交、tag 或 package。

## 证据支持的下一步

1. **先拆 Dashboard JSON 安全转换、编码与入队。** C 的 broadcast 同步包围
   区间 median 为 Earth 28.74 / Rail7 77.67 ms，已明显大于 warm native
   worker 的 2.37 / 5.56 ms。当前只证明这个组合区间大，尚未证明
   `_json_safe` 或 `json.dumps` 中哪一个占主导；下一次应记录互斥子区间，
   保留 NaN/Inf 处理、事件/确认与原 wire 语义，再决定是否值得改实现。
2. **拆浏览器 Vue 更新及消息排队。** C 的 Vue flush 累计 median 为
   29.85 / 83.15 ms；Rail7 Worker→main 等待累计反而增大。先区分 snapshot
   发布/冻结、Vue patch 和消息排队，再评估消息调度/合并。不能把累计等待
   当可直接移除的 156 ms，也不能提前声称某个函数就是瓶颈。
3. **验证真实呈现与首次请求。** 完整 geometry 到下一 rAF 约 46–49 ms，
   software renderer/调度会稀释首显改善。若要推广至桌面体验，需要相同
   安装/请求/视图在实际 Windows GPU 下补呈现证据，并保留首个 Rail7
   预览更慢这一组，不用 warm 掩盖它。

当前证据支持 H2 交付优化带来的完整显示收益；不支持优先继续优化 warm
数值核、汇编/SIMD，或宣称浏览器解码/组装算法已加速。以上为下一步测量
方向，未在本轮实施，也没有预报额外百分比收益。
