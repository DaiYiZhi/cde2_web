# P5：Rail 依赖分组、独立 IAS15 与共同事务

状态：2026-10-03 实现、正确性验证、完整工程门禁与实际生命周期验证完成。
**冻结性能出口未通过，P5 总验收未通过。** 默认保持 `single-v1`，不能据结构完成宣称提速。
本文接续 [改进计划 §6](orbital-mechanics-improvement-plan.md#6-按依赖分组步长再引入有界并行)
和 [P4 结果](orbital-mechanics-p4.md)。P6 不在本次范围内。

## 数值与生命周期

- `maneuvers/groups.py` 以稳定 ID 建立保守连通分量，包含在执行计划和待生效
  revision 的动态方向/参考依赖。公共 Rail 源不连边；未知依赖回到同组。
  成对最小距离退出条件也需要同组。普通 REBOUND 耦合多体保持原路径。
- 每组拥有完整 IAS15 工作区、原生外力上下文、燃烧程序映射和 Rail 求值缓存。
  各组只共享只读 mmap 文件页；父 simulation 是外层已接受状态镜像，不再积分。
  分组不改变 IAS15 算法、epsilon、源集合、物理质量或引力质量语义。
- 原生 `cde2_fc_group_advance` 在开始推进前建立所有完整检查点，按既有控制或
  事件边界推进。全部成功后才发布轨迹并更新父镜像，外层随后唯一提交燃料/事件。
  任一组故障恢复全部工作区，保留已封存覆盖；不会提交不同 epoch 的部分结果。
- 显示请求只读所有组共同覆盖，输出点数不选择积分终点。即使只查询一个 Rail
  参考体，也检查所有组的覆盖。脉冲时刻使用父镜像已提交的右侧状态，不修改子求解器。
- 新增、删除和依赖变化在共同已接受边界重建。未变组保留完整状态，改变组从
  已接受状态重新建立积分器；稳定 ID 映射、外层燃料与历史保持。未知相互引力
  配置明确拒绝分组，不能静默按独立方程继续。快照含策略、每组完整 REBOUND
  字节、ID 映射和燃烧身份；策略加入 preview 上下文身份，使旧确认失效。

## 线程审计与资源范围

先测单 worker。可显式选择 2/4 worker 的原生固定池复用最多三个后台线程，调用者
为第零 lane；每次按稳定组序分配，不共享可写 simulation/context。数值工作期间
不调用 Python。IAS15 系数为只读常量，工作数组在 simulation 内；既有诊断与接受步
observer 为线程局部变量。原 `reb_simulation_integrate` 会写进程级 SIGINT 状态，
因此新增窄 `reb_simulation_integrate_independent` 适配器：仅允许隔离 Rail IAS15，
使用相同积分循环而不操作进程级信号；普通入口保留原行为。含 heartbeat、额外
回调、碰撞、ODE/变分、存档、显示/服务器等未审计组合明确拒绝。

pool 由进程拥有、析构 join；池调用串行，组内状态独占。现有交互预测和 future
仍各一个受监督进程、强制一个数值 lane，实时最多四个，合计最多六个数值 lane。
这是单 runtime 的固定预留，并非跨多实例全局限额、CPU affinity 或 OS 优先级。
分组模式默认一个 worker；未证明顺序净收益前不把并行计时当作阶段收益。

最多 256 组，超过时保守合并，最多 4096 粒子。每组接受步最多 4096，暂存轨迹
按粒子数分配总计 16 MiB 配额，连同旧封存窗口不超过 32 MiB；完整积分器/事务
检查点另计，随有界粒子/组数增长。缓存提前耗尽使整个共同事务失败，不能用不同
组的部分终点绕过预算。显示输出沿用 262144 body states 上限；sampler 只缓存
当前视图，不按每个相机/实体组合永久累计。预测取消和崩溃继续由现有进程监督处理。

维护者诊断使用 `--rail-grouping rail-dependencies-v1 --rail-group-workers 1`；
WSL 进程可用 `CDE2_RAIL_GROUPING`/`CDE2_RAIL_GROUP_WORKERS`，2/4 仅用于显式
验证。Windows shell 变量不自动穿透 WSL。详见 [运行合同](runtime-protocol.md#independent-rail-groups-p5-opt-in)。
单飞船走原路径；没有新增公共 bootstrap、改变已采用 Rail 或切换插值默认。

## 验证与性能

定向回归首先 55 项通过；最后加入 4 个回调准入用例，在完整门禁中合计覆盖
59 项：4 项分组图单元测试、35 项原生测试与 20 项真实机动 TCP 测试，0 skip。
覆盖独立解析 Kepler 参考、单/双/四 worker 逐位一致、各位置组
失败回滚、输出数独立、动态依赖、增删/remap、完整中途燃烧快照、资源耗尽、
确认失效和预测崩溃。线性/Hermite 各覆盖脉冲、燃烧、曲线、耗尽、revision；
TCP 包括两种分组 Rail 各 100 次 preview/commit/execution 循环。
解析 Kepler 测试要求各飞船一小时内位置误差 < 0.01 m、速度误差 < 1e-5 m/s。
另做全部 16 个冻结工作负载、两轮新旧版本比较，最大位置差
`2.124e-8 m`、最大速度差 `9.095e-13 m/s`，完整终态、燃料、revision 和输出量
通过既有预算检查。该新旧差异不代替独立解析参考的绝对误差检查。

冻结前置安装为 `c6bc945ba1b67f06ced01ccd19357f8cff7193d531dba7c2f2e2f572d550e9a5`。
`orbital-p5-baseline.json` 覆盖 P0 全部 16 项，SHA-256 为
`68fb72302f3ba1215a6cbe1a7e213253f90dbef5e40e42ba86b5e0383fd84726`。
它在运行代码修改前封存机器、安装、profile、数值预算及绝对延迟上限。
对照工具逐项交换新旧运行顺序，执行两轮，每轮至少 20 次 warm，另列 cold、
分层诊断、RSS 和原始状态。P5 三项仍要求 median ≤ 0.8 倍、p95 不退化并满足
冻结绝对上限；轻场景仍限制 10% 回归。没有修改冻结 profile 或放宽误差。

首次顺序分组对照失败：16 艘 median 2.480 → 10.448 ms、128 艘 15.980 →
90.076 ms、混合场景 2.631 → 10.283 ms。分组初始化反复复制全体粒子、重复创建
sampler/单点 Rail 查询存在可避免成本，已改为一次空数值模板和当前视图的批量
原生查询。优化后 128 艘的 warm median 降至约 72.235 ms，但每组完整事务
检查点、单独外力和跨 Python/C 边界成本仍然超过分组节省的计算量。
初始报告为 `orbital-p5-performance-initial.json`，SHA-256
`d1a982816f96f78fdc678a405f80dd8315383d4a6c688e573e7fd4cd2d3cc0fc`。

最终顺序分组对照，每个版本/场景合计 40 次 warm；单位为 ms，范围是预测计算
调用，未把这些值解释为浏览器、网络或用户交互的端到端延迟：

| P5 冻结场景 | 旧 median / p95 | 分组 median / p95 | median 倍数 | 结果 |
| --- | --- | --- | --- | --- |
| rail-16-ships | 2.520 / 3.213 | 9.677 / 13.901 | 3.841 | 失败 |
| rail-128-ships | 16.252 / 24.009 | 72.235 / 76.929 | 4.445 | 失败 |
| rail-mixed | 2.653 / 3.525 | 10.156 / 14.997 | 3.829 | 失败 |

三项的冻结绝对 p95 上限分别为 8.919、29.635、8.053 ms，也均未通过。
16 项总对照中的 earth-64 p95 为 1.492 → 2.557 ms，存在较大噪声且未通过
轻场景阈值；此失败原样保留。随后只对两项轻场景增加为两轮各 500 次 warm，
每个版本/场景共 1000 次，结果如下：

| 轻场景复测 | 旧 median / p95 | 新 median / p95 | median / p95 回归 | 结果 |
| --- | --- | --- | --- | --- |
| earth-64 | 0.596 / 0.729 | 0.610 / 0.765 | 2.31% / 4.93% | 通过 |
| rail-1-ships | 0.873 / 1.036 | 0.890 / 1.082 | 1.98% / 4.52% | 通过 |

补充复测不替换总对照，也不能让三项 P5 目标变成通过。顺序净收益未成立，
因此没有继续把 2/4 worker 并行计时作为阶段收益，相关覆盖限于正确性、确定性、
故障回滚及真实 TCP 执行。默认分组和 Rail 插值均未切换，没有采用新 Rail。

第二轮单次带计数器诊断显示：混合场景的等效粒子力计算从 `1305 × 16 = 20880`
降为 17690（约少 15.3%），但 Rail 求值从 1305 升为 17694，完整检查点从
12 份升为 192 份。128 艘的检查点为 1536 份、约 16.781 ms，原生积分约
16.371 ms；外层记录的恢复约 5.069 ms、推进约 51.602 ms、采样约 14.538 ms。
这些是单次归因值，不是 warm median，也不是互不重叠的可相加层级。
候选进程报告的 RSS 高水位为 50328–82084 KiB，不能据高水位相同推断没有内存
成本。cold 为新进程内首次预测，未主动清空 OS 页缓存。逐次计时、计数、cold、
异常率、脚本/机器/安装/profile 身份保留在报告中。

## 完整门禁与实际生命周期

最终不可变安装：`a55089202678c44681568465a71a387cc4bcc11c93d882ef0ab9d044982bbfb5`。
运行输入摘要：`097f44e60f95de0b41bc1b4e7c47333bbc2b719b6a585be891a76016355f5642`。
最终门禁源码摘要：`a7f6970ee205eba5bb20aeb7390ec7180a27951a198c49166480e1aafcbae543`。
结果补录只修改文档，不改变已验证运行输入。

Windows 根入口 `doctor`、`build -Config Release`、`test -Config Release` 均通过。
最后补强回调准入后重新构建，再次执行 doctor 和完整 test，日志为
`orbital-p5-*-final2.log`：doctor 30 passed、0 warnings、0 failures；
412 项 Python（29 个文件）、75 项 Playwright、3 项真实 Jolt TCP 端到端检查
全部通过，无 skip。保留既有 Vite 大块体积提示及 REBOUND 存档函数指针警告。
前一轮完整门禁日志 `orbital-p5-*-gate.log` 也通过（当时 408 项 Python）。

实际根 `start -NoBrowser` 启动 run `d1f7a335a2364374be0f4c1d5b8aa6c1`。
Operator、Dashboard、JSONL streamer、Jolt 与 binary producer 全部 ready。
前台 PTY session 69454 发送真实 Ctrl+C，5 个记录 PID（446、506、511、486、488）
均退出，ownership sidecar 消失，7777/7778/7779/7780/8787/8788 全部关闭。
外层 shell 因中断退出 1，清理结果独立检查通过。随后两次根 `stop` 均退出 0，
返回 already stopped。Windows `orbital-p5-verification.json` 汇总这些检查与报告摘要。

| WSL 报告 | SHA-256 |
| --- | --- |
| orbital-p5-baseline.json | `68fb72302f3ba1215a6cbe1a7e213253f90dbef5e40e42ba86b5e0383fd84726` |
| orbital-p5-performance-final.json | `3b722067719e6b6838517a39a5a311e9d1b2fce5a1d49c041083fc73b2d01a03` |
| orbital-p5-light-repeat.json | `3d041497f44eecdf741aac94366645196d76b1a818f9fefa83c3457ffc44d290` |

## 复现

先执行根门禁；独立诊断通过受管理 WSL 入口，不替代门禁：

```powershell
.\cde2.ps1 doctor
.\cde2.ps1 build -Config Release
.\cde2.ps1 test -Config Release

.\tools\wsl\run.ps1 -DevArguments @(
  'exec','--','env','PYTHONPATH=src:.','python','tools/benchmarks/orbital_p5.py',
  '--baseline-installation','<已核验的前置 WSL installation>',
  '--candidate-installation','<已核验的 P5 WSL installation>',
  '--baseline-report','temp/reports/orbital-p5-baseline.json',
  '--baseline-sha256','68fb72302f3ba1215a6cbe1a7e213253f90dbef5e40e42ba86b5e0383fd84726',
  '--output','temp/reports/<新的性能报告名>.json','--repeats','20','--workers','1'
)
```

`orbital_p5_baseline.py` 用于将来的新阶段前置封存，不应覆盖本次冻结基线。
报告留在 managed WSL `temp/reports/`，Windows 门禁日志在
`<InstallRoot>/temp/reports/`；不将生成数据或 raw kernels 纳入源码。
