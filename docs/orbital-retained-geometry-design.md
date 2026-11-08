# 月级轨迹：持久几何与显示变换分离

设计日期：2026-11-01；实测更新：2026-11-03。状态：**首选实现方向；独立 Worker/WebGL
原型的精度与持久交付机制已通过，主线程应用与端到端收益仍待生产集成验证。**
完整记录见[原型实测](orbital-retained-geometry-prototype.md)：稳定帧静态交付/上传归零，
含三次重建的 48 帧总几何载荷减少约 86.9%；稳定帧主线程 median 仅下降约 33.3%，
含重建后的主线程 p95 四场景均回退，不能将 Worker 的约 98.6–98.8% 降幅当作产品
加速。当前生产代码未修改。

目标从“最终 Float32 尾部碰巧不变时复用”提高为：**一份预测资源常驻，焦点移动、
自动取景和镜头交互不再重建、交付、上传全部轨迹。** 首先实现这一完整表示改造，
随后让窗口/LOD 只改索引。原[逐字节尾部方案](orbital-future-geometry-research.md)
保留作对照和备选，不再是唯一推荐方案，也不是启动本方案前必须完成的一轮。

## 1. 改变表示边界

当前 [Worker](../src/frontend/src/workers/streamStore.worker.ts) 将下面两步放在每帧中：

```text
形状：q(t) = p(t) - r(t)                   // 参考系内轨迹，FP64
显示：v(t) = axes(q(t) - focus_now) * scale_now
```

第一步由预测源、参考预测及参考体决定；第二步的大部分是公共仿射变换。
把第二步烘焙进所有最终 Float32 顶点，才导致 moving focus / auto-fit 让缓存失效。
下一实现应把 focus、scale 和相机从几何资源身份中移出。

| 变化 | 新路径的工作 |
| --- | --- |
| 新预测、参考预测替换、参考体切换 | 一次 FP64 参考相对计算，建立/替换当前资源 |
| live focus、auto-fit scale、镜头平移/旋转/zoom | 更新少量显示参数与 GPU uniforms，静态 xyz 不动 |
| 时间窗口、horizon、stride 或后续 LOD 改变 | 更新选点索引/drawRange，已有顶点池保留 |
| 实时首点移动 | 更新独立的少量动态顶点，维持当前 future 参考插值语义 |
| 事件进入/离开窗口 | 更新分段与索引；左右状态是不同顶点，保持断线 |

参考预测覆盖外的 live fallback 也可以留在持久表示中：预测命中点存
`q=p-r_pred(t)`，fallback 点存 `q=p` 并附类别标记；显示时后者另减 live reference。
这两类点的平移各自更新，不必因为 live reference 移动就全量重发。
参考预测替换时重新判定类别，不能永久冻结旧覆盖关系。

源缓存仍保存 FP64，物理积分、事件和确认执行不从 GPU 反推。新显示表示不再要求
最终 Float32 数组与旧布局逐位相同，改用明确的投影误差合同；这是新候选的表示能力，
不修改已经完成实验的判定，也不放宽原生数值精度。

## 2. 首选精度路线：局部原点 + high/low + 相机相对变换

每条轨迹先用一个固定 FP64 局部原点 `O`，事件分段共享原点，初版不因此增加 draw calls。
新源或参考曲线改变时，CPU 只做一次：

```text
q_i = FP64(p_i - r(t_i))
d_i = FP64(q_i - O)
high_i = float32(d_i)
low_i  = float32(d_i - float64(high_i))
```

两组 vec3 长期驻留 GPU。当前 `axes=A` 为 `[x,z,-y]`，相机 scene 位置为 `c`，
则概念上的相机位置为 `C = focus + inverse(A)(c)/scale`。实际每帧 CPU 不先构造
巨大的 C，而是以 FP64 依次算 `T=(O-focus)-inverse(A)(c)/scale`；fallback 类别依次算
`T=((O-live_reference)-focus)-inverse(A)(c)/scale`，避免小相机位移提前消失。
T 拆成 high/low uniforms，shader 在相消边界组合高低位：

```text
delta_i ≈ combine(high_i + T_high, low_i + T_low)
eye_i   = viewRotation * axes(delta_i) * scale
clip_i  = projection * vec4(eye_i, 1)
```

`viewRotation` 是相机 world rotation 的逆，即当前 `matrixWorldInverse` 的旋转部分。
`combine` 需要按实际 shader 精度验证，可用补偿求和；不能先把两项加回大绝对 float，
也不能随后再用带大平移的普通 model-view matrix 重做一次相消。fallback 类别使用
对应的 live-reference 偏移；实时首点沿同一表示小量更新。

这是成熟的大坐标渲染思路。Cesium 的
[GPU RTE 源码](https://raw.githubusercontent.com/CesiumGS/cesium/main/packages/engine/Source/Shaders/Builtin/Functions/translateRelativeToEye.glsl)
先分别相减位置与相机的高低位，再组合；[deck.gl 坐标系统](https://deck.gl/docs/developer-guide/coordinate-systems)
区分数据空间与随交互变化的显示空间。这里借鉴表示方法，不引入 Cesium/deck.gl 依赖。

high/low 不是 IEEE binary64，也不需要将整个 shader 改成软件双精度。
[luma.gl 的说明](https://luma.gl/docs/api-reference/shadertools/shader-modules/fp64)
明确区分两项 float 展开与 CPU double。这里只在大数相消处使用展开，后续局部旋转、
缩放和投影使用常规 shader 运算。

### 用像素验证，而不是凭名称宣称精度

显示表示门槛：**同一 FP64 源点、参考插值、相机和选点下，GPU 投影相对 CPU FP64
投影的最大偏差 ≤0.25 个绘图缓冲像素。** 11 月 3 日独立原型在四个合成场景、
SwiftShader 和 DPR 1 下已通过；真实参考插值、Three 相机与硬件 GPU 仍待集成验证。
首版保留原点集合，因此可以逐点验证，不先掺入 LOD 误差。

当前 [ThreeOrbitView](../src/frontend/src/components/ThreeOrbitView.vue) 使用正交相机，
`unitsPerPixel=20/frameArea.height`。若视平面原始单位误差为 e，实际 renderer pixel
ratio 为 D（代码上限 2），则：

```text
error_buffer_pixels = D * e * scale * camera.zoom / unitsPerPixel
```

检查实际 WebGL 输出，不只计算 CPU 的 `Math.fround`。事件左右、时刻、分段及裁剪
拓扑不能由像素预算豁免。极端近距视图超预算时，对该轨迹重定位原点或拆成更小原点块；
这属于表示的自适应更新，不把正常移动焦点退回全量每帧构建。

本次做了一个纯算术示例：在约 100 AU（cm 单位）附近保留 12345.5 cm 的差，先转
单 float 再相减得到 0；直接全局 high/low 得到 12346 cm；局部原点 high/low 得到
12345.5 cm。这里只演示为何局部原点有价值，**不是 GPU 精度证明或全场景误差上界**。
可复算表达式与结果见
[算术示例](D:/Code/cde2_runtime/temp/retained-geometry-research-20261101/arithmetic-illustration.json)。

## 3. 连 auto-fit 的全点扫描也一起消掉

Worker 的 `extentOfPoint` 求每轴绝对值最大值，不是欧氏半径。对于当前选中的固定
尾部，缓存每轴 min/max 后即可得到它在移动 focus 下的精确背景贡献：

```text
extent = max_axis(abs(min_q - focus), abs(max_q - focus))
```

有限值下减法的单调性允许只处理极值；沿用现有 FP64 操作顺序。fallback 类别保留
`(p_extreme - live_reference) - focus` 两步，不能随意合成一次减法。
实时首点另外计入。窗口/stride/event 集合变更时更新摘要，稳定期间只做每体常数工作。
初版可在选择改变时扫描一次，不必先实现区间树。

这样同时减少背景坐标转换、分配、交付、主线程复制、bounds 扫描和 GPU 上传。
历史轨迹扫描、其他组件和 GPU 顶点绘制仍有成本，不能把整个 viewer frame 宣称为 O(体数)。
自定义 shader 的包围体也必须由 canonical bounds 与当前变换计算，不能让 Three
误用单独的 high 属性做世界坐标裁剪。

## 4. 一个首实现候选，直接验证数量级目标

最小架构为三种独立身份：`resourceVersion` 管形状，`selectionVersion` 管窗口/索引，
`viewState` 管 focus/scale/camera；实时首点单独更新。主线程持有私有资源，普通帧只
引用资源，不重新 materialize 全部 `.points`。保留接收端修改隔离、完整重同步与清理。
它们是同一个持久表示实现的必要部分，不再分成多轮局部缓存实验。

首实现包括 canonical 顶点池、高低位材质、选择索引、动态首点和背景极值摘要。
不改物理积分或源采样；只对当前形状建立资源，不先实现多参考系历史缓存。
需要接触的主要边界仍是 Worker、stream store、ViewerFrame 合同与 Three future 分支；
机动编辑器继续消费原 FP64 预测，其最新预览延迟是整链收益指标。

以已有 32×4096、631 帧窗口作结构估算：

| 项目 | 旧路径 | 持久表示模型 |
| --- | ---: | ---: |
| 静态位置主体 | 每帧 1.5 MiB | 每个资源版本 3 MiB high/low |
| 三次参考形状建立 | 混在每帧全部重发中 | 约 9 MiB 坐标主体 |
| 统一 Uint32 索引上限 | 无独立索引载荷 | 每套约 0.5 MiB；索引不变不重发 |
| 32 个 high/low 动态首点 | 混在 1.5 MiB 内 | 768 B/帧；631 帧约 0.462 MiB |
| 原窗口背景位置累计 | 946.5 MiB | 按三次建资源估计，坐标/索引/类别等为十几 MiB 量级 |

该模型没有包含所有消息头、资源切换、重新定位和其他 viewer 字段；也不假设新旧发布
帧数相同。它说明目标值得定在**背景几何交付量降低至少 95%**，而不是满足于省一半。
正式结果仍统计相同墙钟窗口的实际 wire bytes、GPU bytes、帧数和重建原因。

实施顺序直接收敛为：

1. 独立 Worker/WebGL 原型已验证 moving focus、auto-fit 与 zoom 期间静态 xyz
   交付/上传为零，窗口只更新选择。下一步按实测报告接入生产 store/Three，并覆盖
   真实插值、消息合并、相机、裁剪及资源恢复；保持原点集合与事件。
2. 用当前采用版 `6ea80d22…` 和原四船 30 天双管线对照。目标为实际背景 wire/GPU
   上传各减少至少 95%，背景专属 CPU 构建/应用 median 与 p95 减少至少 80%。
   GPU high/low 增加 ALU/属性带宽，SwiftShader 和硬件 WebGL 分别记录，不能把字节
   模型当帧率收益。首显、最新完整预览与遥测必须独立报告和保护。
3. 显示精度与工程回归通过再决定采用。性能登记沿用既有身份、失败留存与资源上限，
   不以补跑全矩阵作原型前置。旧逐字节候选的“相同最终 Float32”门槛不套到新表示；
   原始物理/事件/时间数据仍精确相同，新增误差预算只约束显示变换。

源码与测试改变后仍按 [构建测试合同](build-test.md)完成 Windows 根 doctor、Release
build、完整 test。该工程要求不妨碍直接做原型；本次研究没有运行新的 build/test。

## 5. 持久资源之后，进一步减少点数并修复采样质量

下一能力是**按时间块建误差层级，只切换索引 LOD**。对无事件块 [a,b]，用同时间
误差而不是仅用点到线的最近空间距离：

```text
alpha_i = (t_i - t_a) / (t_b - t_a)
e_time  = max_i norm(q_i - ((1-alpha_i)*q_a + alpha_i*q_b))
e_css   <= e_time * scale * zoom * frameArea.height / 20
```

对已有分段线性折线，同时间差在每个小段内线性，范数的最大值由端点上界控制；
因此该指标可以约束整个源折线块。多圈重叠也保留时间参数，事件双侧切开树。
镜头变化只重新选索引，不重新发送 xyz。裁剪面相交块需继续细分/保留原段。
[Three BufferGeometry](https://threejs.org/docs/pages/BufferGeometry.html)已有索引和 drawRange，
无需把每个树节点做成一个 draw call。

LOD 只能简化已有折线，不能补回未采到的近地点和短时域细节。另一项后续改动应解除
每体共享时间网格：CDE2FT1 已按 trail 保存 offset/count，点内自带 t；真正的统一
网格约束在 [workspace](../src/frontend/src/stores/workspace.ts) 的请求合并和
[preview](../src/cde2/maneuvers/preview.py) 的 output_times/矩形输出，不是二进制布局
完全做不到。逐体采样仍须定义新的请求与 dt/coverage 语义并保证参考体同时间求值。

30 条 1 天/720 点和 2 条 30 天/8192 点，独立需求为 37,984 点；当前统一请求为
262,144 点，结构上相差约 **6.90 倍**，短轨迹还能从实际 274 点恢复到请求的 720 点。
这是采样点数模型，不是已测积分提速或新的物理精度保证。

更远一步可以利用已有 IAS15 accepted-step 与正式 Hermite Rail 查询，在服务端按时间
块生成可细化的非均匀显示数据；相机需要细节时查询同一物理身份的区间，不重新积分
整个月。无需一开始把全部高阶系数搬到浏览器。总显示误差必须分清源采样、LOD 和数值
渲染三部分；只有中点检查不构成连续物理曲线误差证明。

本轮研究把第一步明确为持久几何架构，把 LOD/逐体采样放在其上继续推进。11 月 3 日
已完成独立原型与一次登记的精度/计时测量，详见[实测及接入边界](orbital-retained-geometry-prototype.md)。
生产优化和双管线保护尚未执行；原始记录、工作区保留和文档验证分别存档。
