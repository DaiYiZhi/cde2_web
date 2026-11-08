# 不变未来轨迹的几何交付与应用研究

日期：2026-11-01（Asia/Shanghai）。状态：**逐字节等价路径的研究备选，尚未实现。**
当前首选已升级为[持久几何与显示变换分离](orbital-retained-geometry-design.md)：移动
focus、auto-fit 和相机交互只更新显示状态，允许在明确像素误差预算内改变显示表示。
本页的源码/证据审计及所有权问题仍有效；其逐字节门槛只约束本页备选，不套到新表示。

本研究承接[帧内参考位置复用](orbital-future-transform.md)和
[多物体双管线测量](orbital-multi-trajectory-measurements.md)。本页研究的窄路径是背景
`futureSegments` 的**版本化尾部保留与实时首点更新**，贯通 Worker、主线程接收和
Three.js 应用。它是一个交付/消费候选；不是三个独立优化的收益拼接。

## 1. 当前证据能支持什么

本次从 Windows 核对源码根与 Git 根均为 `D:/Code/cde2_web`；公共只读 `version`
确认当前 Release 为 `6ea80d22c52a5f191cbb0b88e98d90e98448af29dc415af4b06b46788f498494`。
下一实验的 A 应以这个已采用版本为起点，重新登记当时源码/安装身份。
旧 A `7399124a…` 仅用于解释上一轮变化，不作为新候选的性能基线。

离线复核了
[production-comparison.json](D:/Code/cde2_runtime/temp/future-transform-20261030/production-comparison.json)、
[revision-10-tail.json](D:/Code/cde2_runtime/temp/future-transform-20261030/revision-10-tail.json)，
以及同目录 `production-A/`、`production-B/` 的 `four-all-30d/browser.jsonl`。

| 已有观测，旧 A / 当前采用版 B | 正确解释 |
| --- | --- |
| 背景源包各 1 个，均 4,205,104 B | 32 体×4096 点、30 天的同一结果在各自窗口内反复使用 |
| 带背景的 viewer frame 358 / 631 个 | Worker 计算变快后，实际发布频率增加 |
| 每帧背景位置数组 1,572,864 B；累计 537.0 / 946.5 MiB | 仅 `futureSegments` 的逻辑 Worker→main 数组载荷，不是 WebSocket 网络流量或 GPU 上传量 |
| 全场景 GL 上传累计约 96.134 / 147.267 MiB | 旧 GL 探针混有历史线、网格等，不能据此计算 future-only 上传成本 |
| revision 10 最新完整预览 1909.9 / 2728.3 ms | 单个请求的退化证据，不是 p95；旧记录保留 |
| 同请求 final feed→WS 57.4 / 684.9 ms | 尚不能区分 Dashboard 等待和浏览器事件派发，不能断言重复几何是唯一根因 |

`full_frame_ms` 的实际起点是 WebSocket 发出 `maneuver.preview`，终点是验证最新完整
SVG 几何后的下一 rAF；不应写成鼠标输入起点或 GPU 完成。定义见
[汇总器](../tools/benchmarks/orbital_long_horizon_multi_report.py)与
[浏览器观测器](../tools/benchmarks/orbital_browser_observer.mjs)。

旧探针只保存参考系名称、点数、长度等，没有保存坐标字节、scale、focus、窗口选择或
事件签名。因此证据证明了**同源反复生成和交付**，没有证明整条最终折线逐字节不变。
本次没有用这些缺失字段推算缓存命中率或预先宣称提速。

另有两个测量修正必须进入新夹具，而不改写旧样本：

- 原 `phase` 是主线程收到消息时的操作标签。A/B 各有 2 个地心帧落入惯性标签、2 个
  惯性帧落入恢复地心标签。新记录须同时保留操作标签、帧内实际配置与 transition。
- `main_callback_ms` 只包 Worker 消息回调，未包后续 Vue flush 和 Three 几何更新。
  它接近零不能证明主线程几何应用没有成本。

## 2. 重复工作在哪里

| 源码入口（研究时行号） | 当前工作 | 候选应减少的工作 |
| --- | --- | --- |
| [Worker](../src/frontend/src/workers/streamStore.worker.ts) `visibleFuturePoints`，877 | 当前时间裁窗、stride 采样、事件双侧、live 首点 | 保留原选择语义，识别尾部是否相同 |
| 同文件 `buildViewerFrame`，1400、1465 | 每帧对所有 future 点投影并分配 Float32Array | 仅失效时构建/发送完整尾部 |
| 同文件 `postViewer`，1710 | 每个 viewer frame 都 transfer 全部 future arrays | 保留帧发布和实时状态，仅缩小几何载荷 |
| [stream store](../src/frontend/src/stores/stream.ts)，61–68 | 接收后直接用 `markRaw` 替换整个 ViewerFrame | 同步接纳版本更新，发布完整可消费视图 |
| [ThreeOrbitView](../src/frontend/src/components/ThreeOrbitView.vue)，503–518 | 每个新帧对象都应用全部线集合 | 保持 meshes/history/maneuver 行为，只减少 future 写入 |
| 同文件 `updateLine`，297–321 | 全量 `position.set`、全 live prefix upload range、bounds 扫描 | 同版本只写首点，复用尾部 bounds |

现有 transfer 已经转移 ArrayBuffer 所有权，不能把它误称为每帧深拷贝整个缓冲。
但生产者仍重新分配/填写数组，消费者仍执行复制、bounds 与上传。
[MDN transferable 说明](https://developer.mozilla.org/en-US/docs/Web/API/Web_Workers_API/Transferable_objects)
也明确：转移后发送端不能继续使用原 buffer。

当前锁定 Three.js 0.184.0。其
[r184 WebGLAttributes 源码](https://github.com/mrdoob/three.js/blob/r184/src/renderers/webgl/WebGLAttributes.js)
会按 attribute version 和 updateRanges 提交上传；无范围时上传整个 attribute。
设置 `DynamicDrawUsage` 本身不会识别哪些点没变。
[BufferAttribute 文档](https://threejs.org/docs/pages/BufferAttribute.html)中的局部更新能力
可以复用，无需更换 renderer。

## 3. 什么条件下尾部才算不变

`visibleFuturePoints` 不是直接展示原 prediction：它插入 live 首点，再删去不晚于
`simTime + tolerance` 的未来点。未来首点的参考坐标也不等于 body mesh 坐标：
前者尝试当前时刻的**参考预测插值**，后者直接使用 live reference。
首点补丁必须继续走原 future transform，不能从 `bodyPositions` 复制。

尾部身份至少包含以下依赖，比较精确值，不量化时间/坐标，也不以点数相同代替内容身份：

| 依赖 | 失效条件与首版处理 |
| --- | --- |
| Worker 会话、catalog/body 映射、解析后的 trail | init/import、Worker 重建、idx/ID remap 时 reset；不用 body ID 单独作缓存键 |
| 已接纳 future 源代次 | JSON、binary、import 每次替换源都递增；同 ID、相同点数的新坐标也替换 |
| timed/untimed 模式、hasLiveAnchor、first/last/stride、末点追加及首点过滤边界 | 任一选择改变就替换该 body 的全部分段；不能只检查输出长度 |
| 可见事件集合、左右侧顺序、分段拓扑 | 事件进入/离开窗口或跨事件首点时替换；不跨事件接线 |
| reference 模式、解析后的参考预测及其代次 | 任一改变即替换；预测覆盖不足时，保守走完整构建/交付 |
| 当前 focus 的精确 xyz | 相对参考体移动时尾部也变；精确值改变即替换 |
| 已按现有路径算出的 scale | auto-fit 或 view extent 导致变化即替换；不得为提高命中而冻结 scale |
| group、idx、part、点数等输出元数据 | 活动清单和物体身份必须同步更新，消失的段必须删除 |

源 generation 不使用 `state.version`：后者每次 live state 都会变化。每次接受源时
递增的本地代次比逐帧遍历百万坐标做 hash 更适合这里。描述符必须能复现原选择；
无法廉价证明相同的边界直接完整刷新，首版不追求所有场景命中。

描述符捷径只用于已确认有限、严格递增时间轴及合法事件的源。untimed JSON 走原有
提前返回分支，不插 live 首点；非单调/重复采样时间或其他无法证明选择一致的输入走
原完整路径，不为缓存新增拒绝合法输入的规则。事件左右同时间仍按独立事件数据处理。

维持 `(point - reference) - focus` 两次 FP64 减法，随后原轴变换、scale，最后写入
Float32。不要将大绝对坐标先转 Float32 再用 GPU 平移；也不要用 JSON 字符串化的
数值签名丢失 `-0`。`sampleWindow` 的原末点追加、JSON/binary 各自结果、重复时间
分段及不足两点的丢弃行为都按现状对照，不借此顺带修采样问题。

主生产夹具的 source `t0=120.1`、`dt≈632.967 s`，观察时 simTime 约 124–161 s，
没有跨下一网格时刻。地心参考且 focus 为地球时，尾部有复用机会；切惯性后 focus
仍为移动的地球，应预期更多失效。**auto-fit 仍逐帧按原算法计算**，只有算出的 scale
精确相同才可复用。本次旧记录不足以证明它在整个地心窗口中恒定。

相机 zoom 是另一个边界：既有夹具约 20 s 的操作只改 camera zoom，并未改变
Worker 的 `viewExtentOverride`。纯相机缩放/旋转不必重发世界几何；Worker scale 改变
则必须更新。参考系、focus、seek/auto-fit 的影响分别核对，不能合并成一个“缩放失效”。

## 4. 逐字节路径备选及所有权

候选保持当前每段一个 `THREE.Line`，不拆出额外 connector draw call。第一段确实
包含 live 首点时，把首点和其余尾部分开交付；事件后的静态分段可完全保留。
没有 live 首点的段不得把第一个预测采样误当动态首点。

建议在内部 Worker 消息中协商一个版本化能力；未协商的完整帧路径保持可用。
每个几何消息包括 session epoch、单调 frame sequence、完整活动段清单和段版本：

- `replace`：新版本的尾部、点数/分段元数据及本帧首点，冷启动或失效时使用。
- `head`：引用已知尾部版本，只携带本帧按原算法计算的 Float32 首点。
- `retain`：引用已知版本，不写坐标；活动清单中缺席的旧段删除。
- `reset/full`：重建或显式完整请求使用；必须同步重置/建立版本，不能发无版本 full
  后继续引用含义不明的旧版本。

Worker 仅保留源数据、依赖描述符和版本，不保留已 transfer 的显示 buffer。
主线程在**每一次消息回调内**先验证并接纳所有更新，再发布视图，不能等 Vue watcher
运行时才解释 delta。Vue 合并中间帧、组件隐藏或重建后，最新视图仍必须自含其所需
尾部句柄和首点，renderer 不应依赖“刚好看过上一帧”。

未知段版本、过期 epoch、重复/倒序 sequence、缺失替换不能静默沿用旧几何。
过期会话丢弃；当前会话缺依赖则不发布混合视图，发出最多一个在途 full 重同步请求，
失败有界报错。正常可靠 FIFO 路径不增加逐帧 ACK、等待或新调度器。

### 私有缓存与兼容读取

[现有真实 Worker 回归](../tests/frontend/orbital-future-transform.spec.ts)会故意
`points.fill(999)`，然后检查下一帧和 Worker 源仍正确。直接把公开可写 Float32Array
当作跨帧缓存会破坏这个合同；TypeScript `readonly` 不能隔离运行时写入。

建议由小型几何接纳模块私有持有尾部：

1. 只在 replace 时从原始消息复制一次，隔离其他 MessageEvent listener/探针对原数组
   的修改；把这次拷贝完整计入成本。私有缓冲不暴露给普通调用方。
2. 每个发布快照保存尾部句柄及自己的不可变首点值。renderer 用受控 copy/apply 接口
   写入自己的 BufferAttribute；更新首点不就地修改历史 ViewerFrame。
3. 如需保留 `.points` 兼容读取，使用按需 materialization 返回独立数组；它不写回
   私有资源，也不污染其他帧。wire validator、正式计数探针和正常 renderer 不触发
   该 getter。现有 H1/H2 经验用于维护合同，不重复计为本轮收益。
4. 显式 `request_viewer` 完整快照保持可用，原 poison 回归保留；新增优化路径的
   原始消息污染、兼容读取污染和历史快照读取测试，不能只靠 legacy 测试证明安全。

活动缓存只维护当前视图，不建跨场景历史 LRU；旧快照只按现有调用方引用自然存活，
没有全局 ID 表永久留住旧版本。建议缓存新增长驻尾部预算 8 MiB，超出时回退完整路径，
不拒绝原本合法的轨迹、不截点。replace 的短时双份、renderer capacity 和尚未消费的
消息分别计入资源；dispose/reset 清理归本会话所有的映射。预算须在实施登记中冻结。

### Renderer 的两个必要细节

- 同版本只写首点的 3 个 Float32 分量，并标记该范围；静态段不调用全量 `position.set`
  或 `needsUpdate`。尾部 bounds 在 replace 时算一次，随后与首点合成当前 bounds；
  按当前 `Box3→Sphere` 算法验证，包括 `-0`、退化线及空段，不引入少画/错误裁剪。
- **不能照搬每次 `clearUpdateRanges()`。** full replace 后 GPU 尚未上传，若随后首点
  patch 清掉范围，就会丢尾部更新。保留/合并所有尚未上传的脏范围，直到实际上传回调；
  让 offscreen、连续消息、容量增长和 context restore 都得到完整最新内容。

## 5. 其他路线为何暂不并入

| 路线 | 本次判断 |
| --- | --- |
| 只在 renderer 比较数组引用或 trajectory ID | 当前每帧新数组；ID 不覆盖窗口/坐标依赖，也不减少 Worker 交付 |
| 每帧构建后 hash/memcmp 全数组 | 可作小型正确性诊断，但仍保留大量生成、扫描和 Worker 缓冲，不作为主实现 |
| 下调 viewer 更新率、队列合并或新 ACK 限流 | 改变实时状态/交互时序；另立候选，不用减少帧数冒充去重 |
| GPU 平移焦点、共享内存、系数新协议 | 分别改变精度/所有权/表示，暂不与本项捆绑 |
| 重做机动编辑器的投影和 picking | 属于另一消费链；本项仅把其最新预览延迟作为必须保护的指标 |

数学/物理路径、后端 TCP/WebSocket 协议、队列上限、刷新配置、确认与执行合同、Rail、
IAS15、共享采样网格和显示点上限均保持原值。0.1–0.4 的失败与误差传递暂缓决定不变。

## 6. 实施时的最小验证与判定草案

以下仅为本页逐字节路径的**备选登记方案**；当前首选按新设计直接做贯通原型，
不需要先实现本页候选或重跑整个月级矩阵。这些条目
不是已执行实验或已写好的 registration；开始候选编辑前固化源码/安装、输入、脚本、
顺序、样本数、门槛和停止规则，保存当前脏文件/生产文件原字节。

### 确定性正确性与组件筛选

复用[真实 Worker 组件夹具](../tools/benchmarks/orbital_future_transform.mjs)，增加
实际消息接纳和 renderer 应用端。旧完整帧 A 与 B **接纳后重建的完整几何**比较元数据、
点序、事件拓扑、Float32 原始字节，不比较不同形状的 wire 对象是否相同。

必须覆盖：稳定同源只变首点；独立时间网格；大绝对坐标的小位移；首点参考插值与 live
reference 不同；移动 focus；参考预测缺失/fallback；auto-fit/scale/seek；跨采样与事件
边界；JSON/binary 各自的末点行为；同形状源替换/idx remap；隐藏/清空；init/import/
Worker 重建；未知版本/过期消息；接收数组污染；Vue 跳过中间帧；full→head 多次发生
在一个 rAF 前；裁剪期间更新后重新出现；容量增长/context restore；reset/dispose。
保留独立可手算坐标断言，不只与旧实现互相比对。

组件性能沿用每场景 8 对预热、40 对正式测量、交替 AB/BA，冻结输入序列，首次替换
与稳定重复分别统计。首个主场景为 32×4096、30 天、地心/focus 同体，binary 和 JSON
分别判断；惯性且移动 focus、独立网格、自动取景和频繁失效作为保护场景。

| 项目 | 建议门槛 |
| --- | --- |
| 正确性 | 每个观察点的完整输出逐字节等价；缺失/旧版本显示直接失败 |
| 机制检查 | 稳定依赖下首个 replace 后，重复完整尾部交付/CPU 写入/尾部 GPU 更新均为 0 |
| 稳定组件载荷 | future-only 实际 wire typed-array 字节与 GPU 更新字节各 ≤A 的 10%；全量首次上传另计 |
| 主线程 future 应用 | 主场景 median、p95 均 ≤A 的 70%，与 Worker 同步耗时分开报告 |
| Worker 与非目标场景 | Worker 构建及完整接纳/应用的 median、p95 各不超过 `max(1.10×A, A+1 ms)` |
| 冷启动/首次失效替换 | 同口径完整到达/应用 median、p95 不超过 `max(1.10×A, A+1 ms)` |

32 体每条 4096 点的旧坐标载荷为 1.5 MiB；若只需每体一个 Float32 首点，坐标部分
为 `32×3×4=384 B`。这是稳定条件下的结构算例，**不含段描述符、其他帧字段、全量
替换或协议开销，不是整帧大小/生产节省比例/提速的测量结果**。

### 真实双管线的有界验证

复用 `four-all-30d`：28 正式 Hermite Rail 源、4 船、32×4096 背景点、4096 点机动
预览、30 天、1x/30 Hz、约 40 s；沿用缩放、惯性和恢复地心操作，auto-fit 设置不改。
正式 Rail SHA-256 仍登记为
`f80351e2f79694e71ad87c4f87a192eb360ba5b3d6bdcfd54fa2e8a79278a020`，运行前另核实。

建议先登记两对独立运行，顺序 A1、B1、B2、A2（两对 AB、BA）；不是复测旧失败，
也不在结果出来后追加次数。编辑前冻结门槛公式、指标键及运行顺序；A1 完成后、B1
开始前解析并落盘绝对上限。A2 不能重算或放宽上限，配对相对门槛按各对另判。
A1 无效则保留并停止，不为候选寻找更慢的基线。
每版每个请求序号只有 2 个样本：逐请求/相位报告，不能称稳定端到端 p95 认证。
主线程及 Worker 的帧内分布可以报 median/p95，但不能当独立运行重复数。

- 全部背景和最新完整预览必须到达，旧结果不覆盖新结果。任何缺失记为失败/null。
- 相同墙钟窗口的 future wire 总字节与 future-only GL 上传总字节各以 ≤配对 A 的
  50% 为目标；同时报告 bytes/s、每实际帧字节和帧数，不能只报单帧节省。
- 每个对应请求的首显和最新完整预览均不得超过配对 A 的 `max(1.10×A, A+5 ms)`；
  Worker→main 等待和源→main 年龄按实际配置分相位，median/p95 采用相同保护式。
  另按上述顺序冻结 A1 得出的绝对上限 `max(1.25×A1, A1+5 ms)`，B 不能重算上限。
  旧退化值 2728.3 ms 不作为可放宽的性能目标；旧 100 ms 全局遥测预算仍单列。
- 原资源硬上限保留：raw browser heap 512 MiB、DOM 50000、streamer 进程树 RSS
  2 GiB、单诊断日志 64 MiB，保留30 s请求截止/180 s单例supervisor和有界清理。
  候选新增缓存另报峰值、活动/待上传/旧快照归属，检查替换与 dispose 后释放。

这两对用于本候选的生产接入、有限样本性能保护及资源筛选。即使全部通过，也不能宣称
全系统预算或长期尾延迟已经通过；若以后需要稳定端到端结论，再单独登记足够的同类
请求与独立块，而不是在本轮看到差成绩后补测选优。

### 观测必须随候选一起更新

原[探针](../tools/benchmarks/orbital_long_horizon_probe.mjs)把完整 `points.byteLength`
累计为交付字节。增量后必须从 wire 统计实际 transferred buffers，和逻辑完整点数分列；
不能读取兼容 getter 重新拼全数组，制造与优化相抵的测量开销。

记录 session/frame/geometry/source 版本、实际 reference/focus/scale、窗口/事件选择、
失效原因、replace/head/retain/remove 次数、actual wire bytes、私有接纳 copy bytes、
future CPU 应用/bounds 时间、实际 GL bufferData/bufferSubData 范围与字节、rAF 标记。
GL 归因需绑定 future 的 buffer 身份，首建、容量增长、context restore 都算入；只数
`addUpdateRange` 代表计划更新量，不能冒充已上传量。不得累计重复引用的同一个 buffer。

详细诊断与正式低开销对照分开；探针只存有界标量，不长期保存轨迹、frame 或 geometry。
同请求 feed→WS、WS→Worker/main、Vue/application、rAF 区间保持关联且不重复相加。

### 停止、工程门禁与交付

正确性、组件主目标或保护项失败即停止后续生产对照；保留原始失败。生产字节目标、
最新预览保护或资源上限失败则不默认启用候选，不以局部 Worker 变快覆盖它。
如需因明确实现错误修改候选，保留旧实现/结果，修订登记后另判，不同一实现重跑求通过。

源码/测试/诊断工具一旦修改，按 [构建测试合同](build-test.md)从 Windows 根运行
`doctor`、Release `build`、完整 Release `test`，其间源码稳定。真实 Playwright、Jolt
TCP、REBOUND/Rail 机动和 100 次循环不能跳过。拒绝并恢复生产代码后也完成相应根门禁；
工程通过与性能采用分开写。

候选交付应包含：原始源码/安装和配置身份、固定输入回归、两端重建等价、实际字节与应用
计量、请求级保护、资源/清理、失败记录及采用/恢复结论。本研究只更新文档，核对差异、
本地链接与已有文件保留哈希；没有重跑已完成性能样本，也没有重建未改的运行输入。
