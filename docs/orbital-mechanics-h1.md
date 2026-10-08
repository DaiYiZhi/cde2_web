# H1：轨迹依赖与跨请求复用

日期：2026-10-08（Asia/Shanghai）。状态：进一步研究、实施、配对基准和完整工程验收完成。
范围来自[跨领域研究 H1](orbital-mechanics-cross-domain-research.md#h1-构建系统数据库与-cad让修改沿依赖图传播)。

**采用结论：** 在 native、`single-v1`、普通接受步采样的 `maneuver.preview`
中默认启用有界的完整分支复用，覆盖 interactive/confirm、REBOUND/Rail。
最终 8 个性能场景均通过实施前冻结的出口；正确性与完整根 gate 也通过。
固定快照下的重复回放收益明确，首次建立缓存仍有成本，完整 Rail service
响应没有测得显著改善。以下分别记录这些边界，不将数值层收益视作浏览器收益。

## 研究结论（实施前）

[DBSP（VLDB 2023）](https://www.vldb.org/pvldb/vol16/p1601-budiu.pdf)把数据库更新及
视图维护表达为流计算；[DeCo（OOPSLA 2026）](https://arxiv.org/html/2602.20866v1)
允许领域类型定义自己的变更结构，并对其演算证明结果保持。
[Build Systems à la Carte](https://www.microsoft.com/en-us/research/uploads/prod/2018/03/build-systems.pdf)
区分调度与重建判断。这些工作支持显式记录依赖、缓存中间成果和区分变更类型。
以下是对 CDE2 的工程推导，不是上述论文已经证明的 ODE 增量算法。

依赖链为：完整物理快照 → 机动前缀 → 封存接受步窗口 → 采样网格 → 相机投影。
快照身份继续涵盖 REBOUND 序列化的 IAS15 历史、步长、全部物体、燃料、事件、
单位、Rail 描述符、分组与数值策略。窗口只保留只读多项式和事件后的精确端点；
不持有可写求解器。真正的分叉仍恢复独立的完整前缀快照。

| 变更 | 重新计算的范围 |
| --- | --- |
| 快照、燃料、同组物体、Rail、策略或有效时刻变化 | 对应物理分支及其下游 |
| 选中后段机动的参数变化 | 已有前缀之后的独立积分；前缀优化不重复计为 H1 收益 |
| A/B/A 切回已完成分支 | 读取封存轨迹，再采样；无需恢复求解器 |
| 普通接受步输出密度变化 | 只重新采样；不改变接受步序、事件和燃料 |
| 相机/视窗变化 | 现有前端投影缓存；无需请求物理重算 |
| `exact-output-stops` | 保持原路径，输出网格仍决定积分停点 |

第一版限定 native、`single-v1` 的机动预览，覆盖 REBOUND 与 Rail；reference、
Python 兼容和实验分组保留原路径。完整分支按精确身份命中，取消/不完整/失败成果
不进入完成缓存。缓存有项数与字节上限，与既有前缀一起预算；超限仍正常计算。
不引入通用图框架、近似 ODE 更新、几何查询协议或共享内存。

## 冻结实验与验收

基线是当前 P6 Release 安装：
`b81d93cd5f2d1dced7b704c14d1693bb7cdea8b3daab44a54172a3dd75cba394`。
工作树已有的上一轮改动保留，比较安装逐文件校验；不拿 P3 前版本作本轮基线。

- 正确性：相同请求的点、速度、精确事件两侧、节点、最终状态及燃料逐位相同。
  不同密度与无缓存独立计算逐位比较；还覆盖后段编辑、A/B/A、身份失效、驱逐、
  Rail 文件变化、资源上限、原生对象释放、worker 连续任务和崩溃隔离。
- 结构目标：完成分支命中与密度变化新增积分次数为零；后段编辑保留已有前缀。
  普通采样与投影不改变物理身份，exact 兼容不使用接受步缓存。
- 性能：Earth/Rail 固定快照交互回放（后段 A/B/A、32/64 点），以及完整 8192 点
  回放。8 个 AB/BA 平衡块，每块 25 次 warm，冷启动独列。两版本独立进程，诊断
  与计时分开，保存全部原始样本、块分布与按块 bootstrap 区间。
  每次回放含四个请求，汇总周期耗时；下面的绝对余量按每请求定义，周期护栏相应
  为 1 ms 和 20 ms。另报每步样本；真实 service 场景只设不退化护栏。
- 采用目标：重复交互 median/p95 各降低至少 20%；无命中场景 median/p95 不超过
  `max(1.10 × baseline, baseline + 0.25 ms)`。绝对 p95 上限预定为
  `max(1.25 × baseline p95, baseline p95 + 5 ms)`。不把数值计算收益称为浏览器收益。
- 浏览器验证相机变化仅影响投影，记录实际浏览器耗时；worker 服务响应另测，
  不将两者相减估算 IPC。缓存填满后连续观察 RSS 与所有权计数。
- 工程出口：Windows 根 `doctor`、Release `build`、完整 `test`，不得跳过
  Playwright、真实 Jolt TCP 或机动 100 次验收。未改运行编排，不扩大为编排修改。

## 实施与结果

### 实际落地的依赖与所有权

[reuse.py](../src/cde2/maneuvers/reuse.py)定义物理分支身份、不可变元数据和封存
窗口集合；[preview.py](../src/cde2/maneuvers/preview.py)在恢复求解器之前查询完成
分支。身份包含完整快照标识、规范化计划、revision、有效/局部/结束时刻、
purpose、required bodies、替换标志及数值策略/后端。purpose 决定物理窗口
长度，因此也必须参与身份。已有 `FrozenSnapshot` 承担大快照封存；每次查询
只哈希请求元数据。exact 路径还把输出点数放入身份，普通采样密度则不参与。

[flight_core.cpp](../src/native/jolt_consumer/flight_core/flight_core.cpp)新增
`trajectory_retain/read/free`：接受步多项式用只读共享所有权保留，另存事件后
精确端点和 Rail 映射所有权。读取使用原有多项式求值器，结果暂存后一次发布；
失败不能部分覆盖调用方输出。Python 的
[SealedTrajectory](../src/cde2/maneuvers/native.py)不持有 Simulation/FlightDynamics。
Native 的新共享所有权在事务提交前分配，保持既有失败回滚边界。

完整分支命中返回重新采样的调用方独立结果；元数据由只读序列化快照恢复，
数组由不可写 bytes 支撑。采样预算重新检查，Rail 命中先重新验证外部文件。
取消、失败、不完整或超出保留预算的计算不发布完成分支。后段首次编辑继续使用
原有独立前缀恢复；已有的前缀收益与前端相机投影缓存没有重复计为本轮新功能。
预览复用不提供执行授权，确认 token 与新鲜上下文检查仍由现有 service 负责。

前缀最多 4 项、完成分支最多 4 项，两者与有限历史合计保留预算 **32 MiB**。
连续出现 4 个不同的未命中分支后，暂停保留新的窗口；最近最多 16 个身份只用于
识别重复编辑，重复后可恢复保留，已有完成分支仍可命中。构建中窗口另有 32 MiB
上限，native 单次事务仍使用原有窗口预算。这个预算不是整个进程 RSS 上限；
输出数组、求解工作区和只读文件映射页另计。过大结果正常计算但不进入完成缓存。

物理默认仍是 native REBOUND/IAS15、`ias15-accepted-trajectory-v1`、
`linear-v1` 和 `single-v1`。保持 `-fno-fast-math -ffp-contract=off`；reference、
Python 兼容、`exact-output-stops` 和实验分组保留原计算路径。本轮仅执行 H1 的
最小可验证实现；H5 查询界、H8 系数交付及一般 ODE 增量更新仍未实现。

### 配对方法与最终性能

运行入口为 [orbital_h1.py](../tools/benchmarks/orbital_h1.py)。每场景每版本
8 个独立进程块，AB/BA 平衡，每块 25 个 warm 周期，合计 200 个周期、800 个请求。
每个周期为 A/B/A/密度变更四次请求：交互 32/64 点，完整输出 8192/4096 点；
后段 B 的 delta-v 比 A 增加 1 m/s。交互预测从第 3 次点火开始覆盖 120 s，完整
预测覆盖 3600 s。未命中场景每次请求改变参数。冷周期、逐请求样本、全部块分布、
2,000 次按块 bootstrap 和诊断均独立保存。计时中不做结果哈希或开启 native 诊断。

机器：Intel Core Ultra 7 255H，WSL2 Linux 6.18.33.2，Python 3.11.15，Windows
高性能电源方案。没有绑到单核，两个版本 affinity 都为 CPU 0–15，未额外设置
OMP/OpenBLAS 线程环境变量。测量期间未并行执行构建或测试；这些是本机结果。

下表单位 **ms / 四请求 warm 周期**，不是单次请求耗时。前四项要求 median 和
p95 各改善至少 20%，后四项使用冻结的不退化护栏；绝对 p95 上限沿用首轮报告，
没有用第二轮更慢的基线重新放宽。最终全部通过。

| 测量边界与场景 | P6 median | H1 median | P6 p95 | H1 p95 | median 变化 |
| --- | ---: | ---: | ---: | ---: | ---: |
| calculate：Earth 交互 | 3.080 | 0.554 | 3.778 | 0.729 | −82.0% |
| calculate：Rail32 交互 | 3.815 | 0.647 | 4.212 | 0.976 | −83.0% |
| calculate：Earth 8192/4096 点 | 10.216 | 4.705 | 11.191 | 5.107 | −53.9% |
| calculate：Rail7 8192/4096 点 | 16.719 | 8.688 | 18.677 | 9.626 | −48.0% |
| calculate：Earth 连续未命中 | 3.064 | 3.091 | 3.370 | 3.431 | +0.9% |
| calculate：Rail32 连续未命中 | 3.816 | 3.817 | 4.135 | 4.176 | +0.01% |
| service：Earth 交互 | 9.842 | 7.694 | 11.651 | 8.315 | −21.8% |
| service：Rail7 8192/4096 点 | 598.601 | 593.713 | 645.898 | 643.634 | −0.8% |

四个复用目标的 median 比值按块 bootstrap 95% 区间依次为
`[0.176, 0.185]`、`[0.164, 0.176]`、`[0.457, 0.464]`、`[0.507, 0.532]`。
完整 Rail service 的区间是 `[0.982, 1.009]`，跨过 1，只能报告通过护栏，
没有显著改善证据。service 包含真实 worker、交付、轮询、结果缓存和列表对象化，
不等于纯 IPC，也未包含 Dashboard 网络和渲染；不能用两个表项相减推算 IPC。

service 的逐请求 warm 样本各 800 个，Earth 首结果/完整结果 median、p95 从
`2.184 / 3.226 ms` 到 `1.914 / 2.164 ms`；Rail 完整场景从
`161.429 / 196.894 ms` 到 `160.988 / 196.528 ms`。本夹具的首结果就是完整结果，
这些值也不是浏览器首可见时间。

冷周期单列如下（每版本每场景仅 8 个空缓存起始周期，单位 ms / 四请求周期）。
它没有混入 warm 分布，也不支持强尾延迟结论。初始周期的 A/B 通常需要计算，
其后的 A/密度变更已可命中；service 冷周期还包含 worker 启动。

| 场景 | P6 冷 median | H1 冷 median |
| --- | ---: | ---: |
| Earth 交互 | 4.144 | 4.355 |
| Rail32 交互 | 5.081 | 5.012 |
| Earth 8192/4096 点 | 12.102 | 10.588 |
| Rail7 8192/4096 点 | 21.665 | 18.827 |
| Earth 未命中 | 4.255 | 5.425 |
| Rail32 未命中 | 5.219 | 6.488 |
| service Earth | 148.134 | 144.802 |
| service Rail7 8192/4096 点 | 592.740 | 595.564 |

### 保留的首轮失败与修正

首轮候选 `868688f240ceed193e9951f57ca654e0221c494d8ed438e4b3534d22e53114c0`
虽然逐位正确，但整轮 **未通过**。Earth 8192 点周期 median 从 9.405 到 9.002 ms，
p95 从 10.418 到 9.657 ms，未达 20% 改善目标；Rail32 连续未命中 p95 从
4.537 到 6.139 ms，超过 5.537 ms 护栏。首轮报告和日志完整保留。

据此做了三项局部调整：按有序窗口对输出网格批量切片，减少逐点 Python 查找；
复用已经生成的身份和规范化计划，消除重复处理；对连续不同参数的编辑暂停新增
窗口保留。改变的是复用成本，原有物理计算和验收阈值未改变。第二轮使用新的
完整配对数据，原始报告的 SHA-256 被写入最终报告，绝对 p95 上限仍来自首轮。

### 正确性、结构成本与内存

6 个数值场景的全部配对结果逐位相同，包括冷周期和未命中回放，共 4,992 对
单次请求结果（6 场景 × 8 块 × 26 周期 × 4 请求）。指纹涵盖位置/速度的 FP64 字节、采样种类、时刻、
事件两侧、节点、最终状态与燃料。service 不虚构逐位指纹，其行为由完整验收覆盖。

独立诊断中四个复用场景的 warm 请求全部命中，`advances=0`，
`recomputed_intervals=[]`；交互保留 5 个窗口，完整场景保留 15 个窗口。
[H1 单元测试](../tests/unit/test_orbital_h1.py)另以禁止调用 `restore` 验证完成
分支和密度变更均无需恢复求解器；真正的后段编辑仍只恢复一次前缀。
测试覆盖燃料、其他物体、IAS15 步长、单位、计划/revision、有效时刻、required
bodies、策略失效，以及 Rail 替换、预算、驱逐、部分结果、异常、调用方修改、
无求解器的原生窗口生命周期、乱序读取、worker 连续任务和重启后的冷缓存。

最终独立压力进程在 30.005 s 内完成 34,993 次 Rail32 预览，轮换 16 个分支。
从第 500 到 34,500 次请求每 500 次记录一次，69 个 RSS 样本均为 **43,824 KiB**；
缓存计费 295,676 bytes、4 个分支、20 个原生窗口句柄保持稳定。关闭后句柄为 0。
首轮压力记录也保留（34,616 次，RSS 44,004 KiB，关闭后句柄 0）。这支持本夹具
在所测时段内有界且释放正常，不是任意工作负载和任意运行时长的内存证明。

### 浏览器可见行为

[相机 A/B/A 测试](../tests/frontend/orbital-h1.spec.ts)验证原轨迹未改变、视角 B
投影改变、返回 A 复用原投影对象；三点夹具耗时 0.400 ms，仅作功能观测。
复用的是已经存在的投影缓存，不把它算作新增加速。

完整 Playwright 中的真实 Dashboard 拖动与确认记录如下。每个后端是一次验收
运行，测试并发和操作时长不同，没有配对浏览器基线，因此不能报告浏览器加速比。
完整原始附件已保存，包含不利的尾延迟。

| 浏览器观测 | REBOUND | Rail |
| --- | ---: | ---: |
| 拖动时长 / s | 24.955 | 19.184 |
| 可见路径版本数 / 本地预览帧数 | 59 / 49 | 51 / 60 |
| 交互请求数 | 60 | 57 |
| 请求到首结果 median / p95，ms | 101.819 / 162.820 | 103.541 / 572.495 |
| 输入到本地渲染 median / p95，ms | 95.900 / 118.300 | 76.300 / 107.500 |
| 预测输入到渲染 median / p95，ms | 234.400 / 437.400 | 195.300 / 730.300 |
| 释放拖动到完整结果，ms | 211.918 | 207.506 |

### 工程出口与证据索引

Windows 根公共 gate 均通过：

- `doctor`：30 passed、0 warnings、0 failures。
- `build -Config Release`：Python、Vue/TypeScript、frontend、Jolt、严格浮点
  flight core 和不可变安装全部成功；保留已有 Vite 大 chunk 提示。
- `test -Config Release`：31 个 pytest 文件共 **443 passed，0 skipped**；
  **76 个 Playwright passed**；独立真实 Jolt TCP **3 passed，0 failed**。
  其中机动集成 20 项含 REBOUND/Rail TCP、preview/live、revision、燃料、预测
  崩溃隔离及 100 次预览/提交/执行；H1 新增单元测试 18 项包含在 443 项内。

首轮完整 gate 曾因旧 P1 用同一请求断言“恢复一次”而失败。测试已改成真正的
后段参数编辑，保持“一次恢复且后段重新验证”的原合同；H1 另验证相同完成分支
零恢复。原失败日志保留。没有改动运行编排；源码编辑和 Git 均在 Windows 主根，
Python/Node/CMake/测试均经托管 WSL 路径执行。

最终候选安装：
`b1c04a856638adaaaaf38b428aed713fcc4e22e9b90c0d148e22f328b650199c`。
runtime input digest：
`e4c23a4bfb7fc18ef6b0bfff5af3413876000b2ab78a9bf55c74d8f84d2b0e44`。
基线与候选安装逐文件验证，manifest SHA-256 分别为
`191c7cefce1af8c969bf6da4967148893c6b3b9e4058a3a914ac95d15360c9ab`、
`79c7c053b968b1cad7f0a7e1961f184835dbd7939c2e0a4ddb0431219bf50d2c`。
基准脚本 SHA-256 为
`acd533e6bb6a08001b536f57fd32ae92f45b0e14859951664b959b1926e5154a`，
共用夹具 `maneuver_preview.py` 为
`d31b0dceed10156b03c7e2abd16c94f2b7c8ae96022876bcce5a740af38e5947`。
基准时的 source manifest 为
`ec62a64f6c55fd4ff63059e081c76a0ec9b7f84ceb04a40b7fa92bc21b0a07e1`；
本报告和导航文档在 gate 后补齐，不改变运行输入。

本机持久证据位于 `D:\Code\cde2_runtime\temp\reports\`，属于生成报告，不进入源码。

| 文件 | SHA-256 |
| --- | --- |
| `orbital-h1-performance-first.json`（首轮失败） | `2c11c09800bda22b7c99d037b5a556cbf7ac88f9c22fbbefe94c77cb3a116634` |
| `orbital-h1-performance-final.json`（最终通过） | `c07581552a61bcbbf7cde5ed04aeafaa27413294d2f3b27fbf00535b0b7c0242` |
| `orbital-h1-doctor.log` | `167aebc5153f530343e5595cc2c7292a75af3365156319fe89f30d75570abe90` |
| `orbital-h1-build-5.log` | `84ffa04f2271eb849629b56e62a83b1e9c84902a61662718405d0932b1d7f6ca` |
| `orbital-h1-test-final.log` | `99df2333430c1c16b90438a6db8db78bd1e96ab152fdeb241f92b2df7adbf8d3` |
| `orbital-h1-browser-rebound.json` | `90f5a63f18b1f7d824ccbb455b4d2faacebd7806ff9b8a7b38b05d490e991adf` |
| `orbital-h1-browser-rails.json` | `23001fcd36be17793ee38116a0e7c1c89f6dc687e38302dd8ccc7c96643e382f` |
| `orbital-h1-browser-camera.json` | `2c79b60affa694ee2479646cc76ec0f68b8f14405fd75461871e06485960a12c` |

`orbital-h1-performance.log`、`orbital-h1-performance-final.log` 保存两次完整基准日志；
`orbital-h1-test.log` 保留旧断言失败的完整 gate；`orbital-h1-targeted.log` 保留开发期
测试夹具错误。`orbital-h1-before.json` 是开始时已有工作区文件的哈希记录。

复验先使用公共 `doctor/build/test` gate；下面是额外基准诊断，不是另一条公共
构建入口。安装参数应来自所选安装记录中的 `wsl.payloadRoot`，不要用可变 shadow
冒充不可变安装。输出必须是 managed `temp/reports` 下的新文件；第二轮及以后通过
`--frozen-report` 指向保存的首轮报告，脚本验证基线身份并沿用绝对上限。

```powershell
$h1Baseline = '<已验证的基线 Linux 不可变安装路径>'
$h1Candidate = '<已验证的候选 Linux 不可变安装路径>'
$h1FrozenReport = '<WSL 可读的首轮报告路径>'
.\tools\wsl\run.ps1 -WorkspaceRoot $PWD.Path -DevArguments @(
    'exec', '--', 'env', 'PYTHONPATH=src:.', 'python',
    'tools/benchmarks/orbital_h1.py',
    '--baseline-installation', $h1Baseline,
    '--candidate-installation', $h1Candidate,
    '--frozen-report', $h1FrozenReport,
    '--output', 'temp/reports/orbital-h1-replay.json'
)
```
