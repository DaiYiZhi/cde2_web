# H2：分块保留与消费者边界物化

日期：2026-10-08（Asia/Shanghai）。状态：研究、实施、三路径配对与完整工程验收完成。
范围来自[跨领域 H2](orbital-mechanics-cross-domain-research.md#h2-深度学习内核减少中间结果的物化)。

**采用结论：** 默认采用 C（不可变块保留 + 消费者边界物化）用于 preview/reference
服务。六个场景全部通过下列实施前冻结的性能出口，输出逐位对照与完整根 gate
通过。Earth/Rail7 的 8192 点服务完成 median 分别降低 **73.3% / 75.7%**。
数值求解与 IPC payload 没有相应减少；单独保留分块的 B 未测得明确服务收益。
本结论限于服务交付口径，不宣称浏览器端到端获得同样提升。

## 研究与冻结范围

[FlashAttention](https://arxiv.org/abs/2205.14135)的可迁移思想是计算 IO 成本、
分块并消除中间物化，不是移植注意力算法或论文的 GPU 加速比。
[NumPy frombuffer](https://numpy.org/doc/stable/reference/generated/numpy.frombuffer.html)
产生共享底层存储的视图，因此本实现只共享不可变 bytes；只改 writable 标志不足以
证明所有权。[PEP 574](https://peps.python.org/pep-0574/)也说明内嵌 protocol 5
并不自动成为进程间零复制。本轮保持现有 IPC、JSON 和预测进程隔离。

当前 H1 基线 runtime 为
`b1c04a856638adaaaaf38b428aed713fcc4e22e9b90c0d148e22f328b650199c`，
源码 HEAD `4f3685d466ea3bb77d2e4b7dc923fde98f1f4b61`，开始时工作树干净。
采用的 IAS15、接受步采样、linear-v1、single-v1 和 H1 分支复用均保持。

R0 首次定位使用同一 Rail7 / 8192 点 / 12000 s 请求，经真实 worker、service、
JSON 编码与消费端组装，9 次请求（含冷启动）。cProfile 的 service.poll 累计
4.267 s，_remember 3.586 s，trajectory_lists 0.645 s；这些区间存在包含关系，
不能相加。profiler 放大 Python 递归开销，仅作为物化热点筛选，正式配对关闭它。
基准结果哈希在计时结束后执行，不纳入服务完成耗时。

冻结三个实现阶段：A 为 H1 的完整数组/列表路径；B 为接收端保留已封存固定块，
按消费者所需范围生成列表，终态不重新复制拼接；C 在 B 上将缓存保持为不可变块
与封存元数据，只有旧客户端或显式结果查询才物化完整列表。三个阶段使用相同
物理轨迹、实体序、FP64、事件两侧、输出点数、终结清单和确认资格。
H1 已有的积分复用、P2 已有的分块以及前端投影缓存不计作 H2 新收益。

## 实施前冻结验收

- 性能主场景：Earth / Rail7、8192 点、12000 s、confirm、三节点计划、固定快照。
  A/B/C 各用独立进程，8 个平衡顺序块、每块 25 次 warm，冷启动单列。
  C 相对 A 的服务完整返回 median 至少降低 30%、p95 至少降低 20%。
  服务口径包括真实 IPC、poll、JSON 编码和消费端组装，不称作浏览器端到端。
- 护栏：64 点交互、1024 点 reference、8192 点旧 JSON、完整结果重放；
  median 不超过 max(1.10 × A, A + 0.25 ms)，p95 不超过
  max(1.10 × A, A + 5 ms)。计时和诊断分离，原始样本与不利结果保留。
- 三路径最小实验：同一 H1 封存轨迹采样结果的接收、终结、JSON/缓存消费者；
  分别记录首块、完成、分配计数/字节、峰值内存、输出字节与逐位指纹。
  分配及内存诊断独立执行，不与无 profiler 计时混用。
- 正确性：位置/速度的 FP64 字节、时刻、sample kinds、事件左右状态、节点、
  最终状态和燃料相同；覆盖只读所有权、调用者修改、跨块切片、旧请求重放、
  结果查询、预算/驱逐、取消、旧代、缺块、错误终结与 worker 退出。
- 缓存仍同时受 4096 条和 32 MiB 限制；只分享不可变字节，不保留可写求解器。
  连续请求填满缓存后观察 RSS、实际计费和释放；结果查询不重复执行机动。
- Windows 根 doctor、Release build、完整 test；包括 Playwright、真实 Jolt TCP、
  native maneuver 与 100 次循环。未更改运行编排；诊断不能替代公共 gate。

只在达到上述正确性、性能与工程出口后采用 C。若 B 单独没有收益，明确记录；
若 C 未达出口，保留证据并停止默认推广，不调整阈值来迎合结果。

## 实际实现与所有权

[trajectory_blocks.py](../src/cde2/maneuvers/trajectory_blocks.py) 的 `TrajectoryBlocks`
只保存 bytes 和不可变形状信息，按范围创建短期只读数组视图。
[delivery.py](../src/cde2/maneuvers/delivery.py) 在接收每块时校验身份、覆盖、FP64、
有限值和预算并封存一次；终结清单校验后转移块的所有权，服务路径不重新拼接数组。
仍需 ndarray 的直接 worker 调用通过显式兼容物化取得完整只读数组。

[preview.py](../src/cde2/maneuvers/preview.py) 的 `trajectory_lists` 支持按行范围
从块直接生成消费者需要的列表。[service.py](../src/cde2/maneuvers/service.py)
保留既有每次 poll 最多四块与控制交错规则：分块消费者拿尚未发送的行，终态只发
原协议的清单与确认 token。缓存保存 `SealedPrediction`，元数据被序列化为只读
bytes，数值块共享不可变所有权。旧 JSON、相同 request_id 重放及 `maneuver.result`
查询才生成完整、调用方独立的列表；查询结果的修改不能污染随后重放。

缓存继续受 4096 条/32 MiB 双重限制，对数值块、封存元数据和持有对象保守计费。
过大终态会移除该请求的旧 queued 缓存，查询返回 resync_required，避免残留一条
永远显示排队的旧回复。关闭服务会清空结果缓存。此预算不等于整个进程的 RSS 上限。

没有改变 native 数学内核、求值顺序、单位转换、采样时刻、事件左右状态、燃料、
revision、取消身份与确认权限。H1 分支复用继续有效。没有加入共享内存、二进制
preview wire、新的系数协议、GPU 或浏览器算法；本次“融合”针对实测最重的
接收块 → JSON 消费/结果缓存链路，未实施所有可能的原生多项式消费者融合。

## 配对结果与测量边界

[orbital_h2.py](../tools/benchmarks/orbital_h2.py) 对三份不可变安装逐文件验证。
主场景用 A/B/C 与 C/B/A 交替，其他场景用 A/C 与 C/A；每版本每场景 8 个独立
进程块、每块 25 个 warm 加一个 cold。每个进程保持固定快照和相同请求内容，
request_id 每次变化；replay 场景先准备完整结果，再计时同一 request_id 查询。
大场景覆盖 12000 s 三次 impulse；交互场景为 64 点、120 s、30/60/90 s 节点。
reference 保持原 exact-output-stops。中间 B 始终居中，其很小的差异不作为稳定收益。

共保存 2,800 条 warm、112 条 cold 计时输出记录；结果指纹在计时后计算。
2,912 条记录均通过版本间对应对照，包含位置/速度 FP64 字节、实体顺序、时刻、
sample kinds、事件两侧、节点、最终状态与燃料。准备 replay 的计算不算作该场景
的计时查询。原始样本、cold、分层耗时、2,000 次按块 bootstrap 都保存在 JSON 中。

机器为 Intel Core Ultra 7 255H，Windows 高性能电源方案，WSL2 Linux 6.18.33.2、
Python 3.11.15；三个版本 affinity 都为 CPU 0–15，OMP/OpenBLAS 线程变量未设置。
计时期间未并行构建或测试，未开 cProfile/tracemalloc，也未哈希输出。

单位 **ms / 单次请求**。服务完成包含 handle、真实 worker IPC、poll、JSON 编码和
基准消费端组装，排除 socket、Dashboard 网络和浏览器渲染。全部阈值首次即通过，
没有改阈值、删掉冷样本或丢弃不利顺序块。

| 场景 | A median | C median | median 降低 | A p95 | C p95 | p95 降低 | 出口 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Earth / 8192 / 分块 | 99.023 | 26.440 | 73.3% | 114.158 | 36.653 | 67.9% | 主目标通过 |
| Rail7 / 8192 / 分块 | 273.141 | 66.321 | 75.7% | 334.016 | 75.886 | 77.3% | 主目标通过 |
| Earth / 64 / interactive | 2.328 | 1.998 | 14.2% | 2.677 | 2.216 | 17.2% | 护栏通过 |
| Earth / 1024 / reference | 20.353 | 16.649 | 18.2% | 29.601 | 18.412 | 37.8% | 护栏通过 |
| Rail7 / 8192 / 旧 JSON | 214.994 | 63.827 | 70.3% | 262.216 | 71.051 | 72.9% | 护栏通过 |
| Rail7 / 8192 / 结果重放 | 149.606 | 49.423 | 67.0% | 170.033 | 57.642 | 66.1% | 护栏通过 |

两个主场景 C/A median 比率的按块 bootstrap 95% 区间分别为
`[0.2648, 0.2702]`、`[0.2357, 0.2499]`，仅描述本机这些样本。
B 的 Earth median/p95 为 **99.665 / 114.949 ms**，Rail7 为
**272.914 / 326.295 ms**。它没有满足主目标，也没有被包装成独立的性能胜利；
采用组合 C 的理由是消除后续全量物化，B 提供安全的块所有权基础。

### 分层归因

下表都是 warm median，不能将各列的中位数相加当作总时间，也不能把 worker
进程计时直接从父进程时间中扣除。worker 与接收线程和主线程存在重叠；poll
包含 JSON 列表构造与缓存处理，JSON encode 列是消费端对回复编码的独立区间。

| 主场景 / 版本 | worker calculate | poll（包含缓存/列表） | JSON encode | 首个有效块 |
| --- | ---: | ---: | ---: | ---: |
| Earth A | 2.306 | 76.798 | 16.425 | 11.603 |
| Earth C | 2.314 | 3.330 | 16.438 | 10.811 |
| Rail7 A | 4.915 | 218.485 | 33.150 | 11.707 |
| Rail7 C | 4.922 | 23.990 | 26.892 | 10.767 |

大场景的 worker 时间几乎没有变化，首块改善远小于完整完成改善。数值核没有
本轮加速主张；收益来自移除缓存前的第二份列表及递归深复制。Earth 的 IPC
接收 payload median 均为 **897,620 bytes**；Rail7 均为 **3,328,869 bytes**。
计数不含 Connection 帧头、请求快照和网络帧头。JSON 回复大小也基本相同，
不是减少点数、精度或少交付数据获得的收益。

### 同一封存轨迹的三路径分配诊断

独立进程先命中 H1 封存轨迹，生成同样的 Rail7 / 8192 点 FP64 数据，再比较
接收、终结、服务缓存与 JSON 消费。原始帧在分配跟踪前准备；tracemalloc 只
覆盖这段父进程链路，不包含 worker/native/GPU 的峰值。该表不是无诊断性能表。

| 指标 | A 完整物化 | B 保留块 | C 消费者融合 |
| --- | ---: | ---: | ---: |
| 三维向量列表物化次数 | 163,840 | 163,840 | 81,920 |
| deepcopy 列表次数 | 81,946 | 81,946 | 4 |
| 快照时仍保留的分配块数 | 828,925 | 828,913 | 419,130 |
| tracemalloc 峰值 / bytes | 32,755,971 | 32,755,533 | 18,923,536 |
| 该结果缓存计费 / bytes | 15,744,133 | 15,744,133 | 3,246,775 |
| 首块（带诊断）/ ms | 1.891 | 1.891 | 1.920 |
| 完成（带诊断）/ ms | 648.381 | 722.945 | 352.684 |

三路径指纹一致，数值主体均为 3,145,728 bytes、13 块，IPC payload 都是
3,328,421 bytes。物化次数为实际调用计数；分配块数是跟踪快照中的保留分配，
不是进程生命周期所有 malloc 的次数。保留 B 在带诊断完成时间中更慢的观测。

源码中显式数值复制的成本模型：设该多块结果主体为 Q，A 在父进程执行逐块
封存 Q、终态逐块 tobytes Q、join Q，复制写入总计 3Q；B/C 只保留逐块封存 Q。
因此该环节的显式复制写入由 9,437,184 降到 3,145,728 bytes，对应读加写由
18,874,368 降到 6,291,456 bytes。这不含 pickle/JSON/对象分配，也不是 PMU 测得
的内存总流量；B 服务耗时没有明显下降说明这些字节不是主要时间热点。

### 有界性与浏览器观测

独立压力进程在 30.056 s 内完成 363 次 Rail7 / 8192 点请求。第十次起缓存满为
10 条，稳定计费约 32,467,800 bytes，低于 32 MiB；第 100–360 次每十次采样的
父进程 RSS 为 121,901,056–122,363,904 bytes，worker 为
44,146,688–44,199,936 bytes。关闭后缓存计费为 0、索引为空、接收线程已退出。
这是本次有限时段的压力证据，不能解释为整个进程严格受 32 MiB 限制或永不增长。

完整 Playwright 的真实 Dashboard 观测如下。它与服务基准不是同一场景的配对
实验，每个后端仅一次验收运行，不能与 H1 历史数据计算浏览器加速比；不利的
Rail 尾延迟仍保留。浏览器代码没有改变，现有投影缓存也没有计作 H2 新收益。

| 浏览器观测 | REBOUND | Rail |
| --- | ---: | ---: |
| 拖动时长 / s | 24.152 | 18.951 |
| 可见路径版本 / 本地预览帧 | 60 / 51 | 50 / 60 |
| 交互请求数 | 60 | 57 |
| 请求到首结果 median / p95，ms | 94.625 / 127.931 | 97.274 / 541.041 |
| 输入到本地渲染 median / p95，ms | 95.700 / 118.100 | 82.100 / 100.700 |
| 预测输入到渲染 median / p95，ms | 219.100 / 422.700 | 194.400 / 663.900 |
| 释放到完整结果，ms | 205.162 | 219.434 |

原有 P3 的单体 8192 点浏览器夹具也通过：20 次 warm 的 decode、assembly、
projection、path geometry、public copy median 分别为 1.200、2.100、7.850、
6.250、13.400 ms。此夹具独立于 Rail7 服务基准，只作当前显示层观测，不能用于
相减估算网络开销；本轮未完成同请求、旧/新版本的浏览器端到端配对。

## 工程出口与复验

- Windows 根 `doctor`：30 passed、0 warnings、0 failures。
- 中间 B 与最终 C 均由 `build -Config Release` 构建为不可变安装；最终构建通过，
  保留既有 Vite 大 chunk 提示。
- 开发期针对性验证：H2 与 P2 共 40 passed。
- 最终 `test -Config Release`：32 个第一方 pytest 文件共 **460 passed、0 skipped**；
  **76 个 Playwright passed**；独立真实 Jolt TCP **3 passed、0 failed**。
  机动集成 20 项包含 REBOUND/Rail TCP、preview/live、revision、燃料、预测崩溃
  隔离和 100 次预览/提交/执行；新增 H2 单元测试 17 项已计入 460。
- 完整 gate 后只补文档与导航，核对 diff、链接和一致性。未修改运行编排，未另跑
  start/stop；没有提交、打 tag、package 或远程发布。

三份 runtime digest（A/B/C）：

```text
A b1c04a856638adaaaaf38b428aed713fcc4e22e9b90c0d148e22f328b650199c
B c2ddf1f367a630d6fa7eee20c01c0ef343ff25a8025ed0716a42cb2daf54d161
C a7f349c4ef4888607ad96d81994e8448355ba19d0f5570ee96fcfda5c77a99bb
```

最终 runtime input digest：
`829c9507d32fcc49165383893530043173a4b002cdef24bd076148d8f16851d9`。
manifest SHA-256、工具/夹具 SHA-256、基准时 source manifest SHA-256、平台与
线程/affinity 均保存在性能 JSON 中。基准脚本 SHA-256 为
`51a22e18ede52b46620663d5e852e9aa2df36481e530fafdbf9d7e0eda2e3950`。

持久证据在本机 `D:\Code\cde2_runtime\temp\reports\`，不进入源码：

| 文件 | SHA-256 |
| --- | --- |
| `orbital-h2-performance-first.json`（全部原始样本、三路径、压力） | `86ec2b1a59d7a2747e00300b1fb9aa978d2bdbb19f13a5aed174b39ba1848c21` |
| `orbital-h2-r0-profile.txt` | `9935d90f26524006bdd1cb455903d222ca674c062288feaf98550272f620ae41` |
| `orbital-h2-doctor.log` | `ede1e08fd44d7d4086ff87a677dc0d00db899157eecc7791606c370ee1f7f7f9` |
| `orbital-h2-build-blocks.log` | `e65b91bd4365aac7bdcf2d0507d49fad45f4b1708f68cb1dc2ee6f719999f999` |
| `orbital-h2-build-candidate.log` | `fd24c9b04b4fc7c1b267e5f0c8cd63b22f8e307515d3027322015ed0644dd04a` |
| `orbital-h2-test-full.log` | `efecfec14f9e290a4ca83685aa439b31b492ec7c987681a7c5745d2ccd1b36b8` |
| `orbital-h2-browser-rebound.json` | `bf928789308de7f3caef917b64e91d351d2e43250de3680cf142e4042ae0330e` |
| `orbital-h2-browser-rails.json` | `bfafcaad64af66eab39970c82f277514e9abc71a087c6adf9d37eecdf23b179e` |
| `orbital-h2-browser-layers.json` | `7ad92033e057835d50e7438ad77fda3ae5a064302bd2a78e1d0af29e500fdd2f` |

`orbital-h2-performance-first.log`、`orbital-h2-targeted.log` 和 R0 的 samples JSON
也保留。以下是公共 gate 之外的 managed WSL 诊断；安装路径从各安装记录的
`wsl.payloadRoot` 取得，不使用可变 shadow 代替安装。使用新的输出名，后续候选
通过 `--frozen-report` 沿用本次报告的绝对门槛，脚本不会覆盖已有报告。

```powershell
.\tools\wsl\run.ps1 -WorkspaceRoot $PWD.Path -DevArguments @(
  'exec', '--', 'env', 'PYTHONPATH=src:.', 'python', 'tools/benchmarks/orbital_h2.py',
  '--baseline-installation', '<H1 安装的 Linux payloadRoot>',
  '--blocks-installation', '<B 安装的 Linux payloadRoot>',
  '--candidate-installation', '<C 安装的 Linux payloadRoot>',
  '--frozen-report', '<WSL 可读的 orbital-h2-performance-first.json>',
  '--output', 'temp/reports/orbital-h2-replay.json'
)
```
