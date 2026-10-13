# H3：机动窗口的力回调专门化

日期：2026-10-11（Asia/Shanghai）。状态：研究、实现、两批性能实验及工程收尾完成。
最终完整工程 gate 通过；性能出口失败，H3 保持默认关闭，不采用为性能优化基线。
范围来自[跨领域研究 H3](orbital-mechanics-cross-domain-research.md#h3-渲染编译器针对一个机动窗口生成专用力计算器)。

## 研究与实施前冻结

[Dr.Jit（SIGGRAPH 2022）](https://arxiv.org/abs/2202.01284)通过追踪、简化和
专门化生成数据并行程序。这里借用的是按已知场景消除重复工作的方法：窗口开始时
绑定不变量，每次 IAS15 回调仅重新求时变量。采用少量预编译 C++ 路径，不引入 JIT。
论文的渲染性能不能当成 CDE2 的性能证据。
[Dr.Jit 的函数冻结文档](https://drjit.readthedocs.io/en/stable/freeze.html)还指出，
把变化的数组内容误当成常量会留下过期决策；本实现因此只绑定不可变计划参数，
不缓存积分阶段的位置、速度或质量。

本轮开始时 Windows 源码/Git 根为 `D:\Code\cde2_web`，工作树干净，HEAD 为
`5923e4bade0e297d6b70671c4a702cb2a5f89b3f`。H1/H2 基线 Release runtime 为
`a7f349c4ef4888607ad96d81994e8448355ba19d0f5570ee96fcfda5c77a99bb`。
基准会验证不可变安装内容；保持 IAS15、接受步采样、linear-v1、single-v1、严格
浮点编译选项与引力源累加顺序。H1 缓存命中不能计为 H3 的收益。

代码检查发现重复工作包括固定惯性方向的归一化、燃烧结束左侧时刻的 `nextafter`，
以及通用模式分派。质量、推力曲线、目标点方向和 RTN/VNB 局部轴依赖当前时刻
或状态，仍须求值。即使已经知道活动段，也不直接替换 `Plan::remaining` 的查找：
IAS15 试探子步和边界舍入仍须遵守原语义。

- 最小实现：无燃烧、固定惯性向量、通用动态方向三路；将固定方向和燃烧终点
  左极限预绑定到当前 burn，保留错误发生时机和原浮点运算顺序。
- 实验开关默认关闭，按 native context 显式启用；不持久化到用户计划或快照。
- 完整数值请求以 Earth/Rail7 的 coast、固定惯性有限推力、RTN/分段推力为样本；
  禁用预测缓存，纳入恢复、准备、积分和采样。冷请求单列。
- 第一批四个 AB/BA 平衡进程块，每块十二次 warm；保存全部原始数据与失败。
  同时加入候选构建的默认通用路径 G，按 A/G/S 与 S/G/A 交替，以检查保留实验
  代码后的默认路径成本；G 相对 A 也必须满足下述全部护栏。
  只有至少一个燃烧场景完整 `calculate` median 改善 ≥10%、该场景 p95 不退化，
  且全部场景 median/p95 不超过 `max(1.10 × baseline, baseline + 0.25/1 ms)`，
  才考虑默认采用。边缘/不稳定结果不靠反复重跑挑选有利批次。
- 位置、速度、时刻、事件、燃料与终态逐位一致；接受步和力调用次数另外核对。
  诊断分开记录准备、力回调、Rail、burn 耗时，不把包含区间相加，不以插桩计时
  作性能出口。不扩展服务/浏览器大矩阵，不将数值层收益称为端到端收益。
- 针对变质量、方向时变、零推力错误时机、单位和事务回滚补充必要测试；执行一次
  Windows 根 `doctor`、Release `build`、完整 `test`。有实际失败时才增量修复复验。

## 可继续发散但不在本轮实现的方向

1. 把事件窗口当成局部编译单元，缓存“执行配方”而非冻结物理状态。允许以后按
   源数、船数和方向模式选择小内核；配方必须在 revision/源索引/单位变化后重建。
2. 惰性计算 RTN 基向量：稀疏方向可能只消费一个轴，但当前合同还会检查其他轴
   是否退化，直接删掉归一化会改变错误行为。需要先拆清有效性检查与数值求值。
3. 固定源数展开、SoA 和跨船 SIMD 可作为专门化的下一层。如果本轮诊断显示 Rail
   占主要成本，就结束机动分派优化，另行实验引力；不混入 `pow` 替换、FMA 或近似
   倒平方根，以免无法区分收益和数值变化的来源。

## 结果与验证

首批候选 runtime 为 `7e5f196b7d12dde148a24b438ad4e80bd9ca05e49742384f6031147e24b975b8`。
四个块、每块十二次 warm，三条路径共 936 次普通请求（含 72 次 cold）及
72 次独立诊断。以下都是完整 `calculate` 毫秒，不含进程启动/夹具创建/结果哈希，
也不是服务或浏览器耗时。每次请求都使用 `cache=None`，确实发生积分。

| 场景 | A median | G median | S median | A p95 | G p95 | S p95 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Earth，无燃烧 | 1.8843 | 2.0017 | 2.0622 | 3.3648 | 5.3165 | 5.4045 |
| Earth，惯性恒推力 | 3.1103 | 3.0502 | 2.9486 | 4.6907 | 5.0688 | 5.3142 |
| Earth，RTN 分段推力 | 4.1412 | 4.1174 | 4.1509 | 6.0063 | 6.8721 | 5.8654 |
| Rail7，无燃烧 | 2.5602 | 2.8057 | 2.5793 | 4.4843 | 4.6682 | 3.3876 |
| Rail7，惯性恒推力 | 3.5561 | 3.7344 | 3.5578 | 6.9391 | 6.0183 | 5.6572 |
| Rail7，RTN 分段推力 | 5.5090 | 5.3932 | 5.4252 | 7.0612 | 8.4367 | 10.2062 |

全部场景的轨迹、事件、燃料/执行信息、终态和时间合同的 FP64 指纹一致；
接受步、拒绝步、力调用、轨迹 hash 与接受区间也一致。所有 target_win 为 false：
最好的 Earth 惯性 median 只改善 5.20%，p95 反而增加；Rail 惯性未改善。
Earth 无燃烧与 Rail7 RTN 的 G、S p95 超出护栏，其他四场景通过护栏。
首批因此 `physical_gate_passed=true`、`generic_guard_passed=false`、
`performance_gate_passed=false`。保留长尾原始样本，不归咎于已证实的某个系统原因，
也不重跑相同代码挑选有利数据。

独立插桩的 G/S 惯性 burn 区间分别为 Earth 0.14225/0.12665 ms、
Rail7 0.19204/0.16998 ms；两者各约减少 11%。这是带计时器的区间诊断，
不是无插桩回调加速证明。Rail7 的 G 回调中 Rail 区间为 0.53794 ms，
burn 为 0.19204 ms，总回调为 0.92955 ms。区间显示此场景引力部分更重；
总回调包含 Rail/burn/插桩，不能再将这些项相加，也不能跨批次相减得到 IPC。
专用准备耗时不足 0.001 ms，但削减的工作对完整请求影响很小。

**采用决定：不默认启用 H3，也不继续扩展机动分派专门化。** 作为本轮失败后的
必要收尾，将默认无诊断的 callback 和 Burn 布局恢复为基线形式，实验与诊断
使用另一 callback；避免关闭开关后仍在默认热循环里承担新增模式/计时分支。
后续默认路径复验沿用首批绝对护栏，只检查发生失败的两个场景，不改变本轮拒绝
采用的决定。`force_metrics()` 只记录当前 Context，分组实验必须逐组采集。

首批证据：managed WSL `temp/reports/orbital-h3-20261011-paired.json`，
SHA-256 `1abadd70532ed50aafed1c8af533e23c043d911ce3487387db94dc0fa30070af`。
工具为 [orbital_h3.py](../tools/benchmarks/orbital_h3.py)，聚焦验证为
[test_orbital_h3.py](../tests/native/test_orbital_h3.py)。

### 默认路径隔离后的定向复验

隔离版本 runtime 为 `f8b22c846b114ea2bcc46db02b8dbc6abaea63162cd7a65661c4fced8d9a6802`。
保留原始 `forces` 函数体及 Burn 布局，新增字段放在 Context 原字段之后。
callback 在绑定/开关变化时选择，默认每次求力不再检查 H3 开关或新增计时器。
实验缓存准备使用临时 vector 成功后交换，失败不改变旧模式、burns 或 callback。

只复验首批失败的两项，四个 A/G、G/A 平衡块；每版本每场景 48 次 warm。
不再测 S、不重开采用判断，绝对门槛从首批报告加载并校验基线身份。

| 场景 | 本批 A median / p95 | 本批 G median / p95 | 冻结 median / p95 上限 | 结果 |
| --- | ---: | ---: | ---: | --- |
| Earth，无燃烧 | 1.97923 / 3.32960 | 2.13627 / 3.05524 | 2.13430 / 4.36480 | median 超限约 0.00197 ms |
| Rail7，RTN 分段推力 | 5.62315 / 9.31922 | 5.53605 / 8.61638 | 6.05986 / 8.06121 | p95 超限约 0.55516 ms |

两项物理指纹和接受步工作量仍完全一致，但 `default_guard_passed=false`。
本批 G 相对本批 A 都满足相对护栏，并不能抵消冻结绝对出口失败；旧 A 的 Rail
p95 本身也超过原上限。不能据此确定失败是代码回归或系统调度造成，更不能宣称
“默认路径性能已通过”。保持失败结论，不增加第三批来挑选通过结果。
G 每次新建 Context 显式调用一次关闭 setter，开销包括在请求里；它是保守实验
控制路径，正常产品初始化无需该调用。所有测量未固定 CPU affinity，四块小样本
只作本机筛选，不是设备总体或尾延迟稳定性的估计。

Release 反汇编中，旧/新默认 `forces` 都是 417 条指令，均调用 Rail::sample、
pow、nextafter、direction 和既有 after；默认 callback 没有新增时钟调用。
地址归一化后仅一个常量的符号相对标签不同；没有据此声称整个二进制相同。
详细 callback 保留独立计时和专用分支，大小为 767 条指令。原始反汇编和
call-site 清单一起留档。反汇编与源码检查证明热循环隔离，但不代替性能门禁。

定向报告 `temp/reports/orbital-h3-20261011-default.json` 的 SHA-256 为
`19bfa2fdfa802ab6db8514268b1f823f9acae5bad06f59bbe4de46773bc4f46f`。

## 工程验证与复验入口

根 doctor 初次检查仅因运行输入变化报告旧安装 stale；WSL 环境 30 项通过。
两次 Release build 均成功。完整 test 首次执行中，76 项 Playwright、20 项真实
机动集成检查均通过，随后新增 H3 六项测试在整个 Simulation 对象相等断言处失败。
两份独立创建的 REBOUND 对象随机种子不同且包含在该比较中；固定测试夹具的
初始 seed 后，六项定向检查全部通过。完整 Simulation、轨迹/积分历史/燃料比较
均保留，没有放宽数值容差。测试修改不改变 runtime 输入，因此复用当前构建。

第二次完整 test 在既有
`test_running_revision_keeps_old_thrust_until_confirmed_future_boundary[hermite-True]`
失败，其他 19 项机动集成通过。这次 live 路径未开启 H3 专门化或诊断。
错误出现在分组 `record=False` 推进：
[groups.h](../src/native/jolt_consumer/flight_core/groups.h) 要求 `sim->t == target`，
而 [REBOUND](../third_party/rebound/src/rebound.c) 的 LAST_STEP 成功条件允许极小
时间舍入差。code 13 被上层显示为 sealed trajectory coverage 错误，但此处未采样轨迹。

在旧基线和最终候选的各自 immutable Python/native payload 中，均用同一最小场景
复现：无引力匀速单粒子，`t=48*.1`、`dt=100`、`target=60.1`。普通推进返回成功，
终点为 `0x1.e0cccccccccccp+5`，目标为 `0x1.e0ccccccccccdp+5`，相差
`-7.105427357601002e-15` 秒；分组推进均返回 13，且事务回滚后 Simulation 字节
与推进前相同。这证明该契约冲突在 H3 前已存在；本轮不修改积分器或放宽分组语义。
最小证据为 `temp/reports/orbital-h3-20261011-boundary.json`，SHA-256
`bfd6b24adf15e015be010b4db1eff66b9b48e57a23c1498c0f7b29176197a55c`。

为完成前次中断后尚未执行的必需检查，最后一次完整根 gate 重跑成功：

- `doctor`：Windows 与 WSL 全通过，WSL 30 passed、0 warnings、0 failures，
  当前 immutable build 与运行输入匹配。
- `build -Config Release`：最终隔离版本构建成功，runtime 身份见上文。
- `test -Config Release`：76 项 Playwright、466 项 first-party pytest 全通过，
  其中真实机动集成 20 项、H3 六项、native maneuvers 41 项；最后真实 Jolt TCP
  三项全部通过，包括 ContactListener 的权威碰撞事件。没有跳过检查。
- 既有 REBOUND binary-copy callback 恢复 warning 共三条；测试均通过。
- 文档完成后检查 diff、相对链接与指令一致性，不为报告文字重建 runtime。

**最后一次通过不代表既有时间边界问题已修复。** 前两次失败日志、旧基线最小复现
及最后通过日志全部保留；性能失败也不被工程 gate 通过抵消。此问题应作为单独的
分组终点契约修复处理，不能用反复重跑或在 H3 中偷偷改变积分时间来关闭。

Windows 日志位于本轮外部证据目录
`D:\Code\cde2_runtime\temp\reports\orbital-h3-20261011`；这是本机运行记录，不是
工具默认路径。`test.log` 为初次 seed 失败，`test-final.log` 为既有边界失败，
`test-closeout.log` 为最终完整通过。首次边界诊断的候选记录路径解析失败也保留在
`boundary.log`，修正相对 installationRecord 解析后的双版本结果见
`boundary-corrected.log`。主要日志 SHA-256：

| 文件 | SHA-256 |
| --- | --- |
| `build-isolated.log` | `38b9006bb98eb8680f13ea7630993b86d5a6135077311082db83db774cfd9fe8` |
| `doctor-final.log` | `b821dc838451c31a0feb97d430f8e9cc77bc4f36a2eec89df7647719d75e396a` |
| `test-final.log` | `4082444948eb102eb11188d135d757762bd422bd1fd84608fa302e67a5aeb0ec` |
| `test-closeout.log` | `aa8853b809dd9ea3f0c24d17b99483f4f97f9a7d88b691bd63a4be4ac4a7e4c1` |

公共 gate 仍是 Windows 根 `doctor`、`build -Config Release`、`test -Config Release`。
本轮未改变运行编排，不额外重复启动/停止验收；不扩展浏览器性能矩阵。
以下为以后复现时的额外性能诊断示例，本轮不继续重跑：

```powershell
$h3Baseline = '<基线安装记录的 wsl.payloadRoot>'
$h3Candidate = '<候选安装记录的 wsl.payloadRoot>'
.\tools\wsl\run.ps1 -WorkspaceRoot $PWD.Path -DevArguments @(
    'exec', '--', 'env', 'PYTHONPATH=src:.', 'python',
    'tools/benchmarks/orbital_h3.py',
    '--baseline-installation', $h3Baseline,
    '--candidate-installation', $h3Candidate,
    '--output', 'temp/reports/<新的报告名>.json'
)
```

仅复验默认路径时增加 `--generic-only --frozen-report <首批报告>`，并按需指定
`--case earth-coast --case rail7-rtn-segmented`。generic-only 的程序退出码按
`default_guard_passed`，永不设置专门化采用的 `passed=true`；子集不代表全部场景。
报告排他创建，不覆盖旧结果。安装位置由参数指定，没有固化本机路径为工具默认值。
