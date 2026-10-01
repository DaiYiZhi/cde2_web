# P4：Rail 物理插值、计算身份与安全采用

实施始于 2026-09-29，基于 Windows 完整工作树，包括尚未提交的 P3 改动。
HEAD `6e27099fb013cd3112e80ce18b3e45e1c76f6630` 只用于来源定位，不代表完整基线。
前置不可变安装是
`da2037d629e19d63d20e6c6eb5760e4145a10c05ee6fef244d536da5311930e5`。

## 已实施合同

- 默认保持 `linear-v1`。旧 magic 与历史缺省/模糊策略均保留旧线性解释；
  `hermite-v1` 只能显式生成 `CDE2TRK2`，旧入口拒绝新文件。
- Python 共用解析、验证和参考求值；flight core/Jolt 共用 C++ 求值和新格式校验。
  三次 Hermite 使用局部时间、位置差以及同一位置多项式的导数速度，精确 knot
  返回保存状态，保证 C1，不声称 C2。支持短末段、高 epoch 和非单调查询。
- 每个 simulation 独占当前区间系数及力缓存；显示/参考查询只取所需 ID，
  不改写力回调缓存。保持原生只读 mmap 和 P3 接受步轨迹合同。
- 内容 SHA-256、格式、策略、覆盖、时间基准和单位/参考系封入不可变描述。
  解析、哈希和映射使用同一打开句柄；worker 核对预期描述。路径只作访问用途。
- Operator 增加显式插值选择；采用动作与相关启动串行。目标 Rail 仍在被消费时
  要求先停止。候选先在 DataRoot 暂存并验证，再共同提交 Rail 和配置；
  journal、旧配置和校验过的旧文件备份支持失败、取消以及中断恢复。
- 未更改 IAS15 epsilon、积分算法、引力源集合、燃料权威或显式机动确认合同。
  未自动采用候选，未覆盖用户正式 Rail，未修改原始 kernel manifest。

二进制布局、C ABI 扩展、时间和恢复合同见
[运行协议 P4](runtime-protocol.md#versioned-rail-ephemeris-p4)。

## 冻结与独立工具

[P0 profile](../tools/benchmarks/orbital_p0.json) 保持原样；新增
[P4 profile](../tools/benchmarks/orbital_p4.json) 在候选测量前冻结。
实施前基线由 [orbital_p4_baseline.py](../tools/benchmarks/orbital_p4_baseline.py)
对旧安装的 17 个 P0/真实采用场景各测 20 次暖运行，全部通过原绝对误差预算。

冻结报告 `temp/reports/orbital-p4-baseline.json` 的 SHA-256：
`89dd5a36ae8085697b553999541a8059d76a5867c4f4594aaccfbb91ea367c52`。

[独立 CSPICE 工具](../tools/benchmarks/orbital_p4_spice.py) 校验 manifest、原 Rail
声明的 kernel 字节数/摘要、SPK/LSK 结构及实际加载顺序；逐天体、逐窗口报告
max/p95。原始查询时刻与误差保存为带摘要的压缩数组。参考使用直接 CSPICE
查询，飞船参考是隔离的直接 CSPICE 力回调 + vendored IAS15，生产仍用原生 Rail。
按冻结阶梯选择同时通过星历和一小时飞船预算的最粗间隔；抽样结果不构成连续时域证明。

[性能工具](../tools/benchmarks/orbital_p4.py) 分开报告旧线性兼容场景、相同 knot
下新旧策略，以及精度合格后不同间隔的成本。两轮反转顺序，每轮至少 20 次暖运行，
有噪声时成对复测。冷恢复、诊断、RSS、Rail 文件/加载成本、接受/拒绝步、力调用
和 knot 附近步长单列。恒定源 `rail-near-periapsis` 是回归控制，不能作为插值收益证据；
额外包含移动 Moon 和近月飞船场景。

## 已发现并修正的问题

初测 120 秒间隔的短末段速度预算失败。声明的 44.4 秒与绝对 ET 相加后
CSPICE 实际接收的时间差相差约 22 纳秒，产生约 `1.5e-5 m/s` 的虚假斜率。
生成器现记录实际可表示的 ET 间隔和结束时间，并保留请求值。未修正参考状态、
未放宽误差预算、未调整 IAS15。线性生成的旧时间行为保持不变。

初测报告 `orbital-p4-spice-initial.json` 摘要：
`5ec2e5802a1c73890e4fd269b68f43de659d70b58451fc2a9e461cb9f8c8e18c`。
修正前的全阶梯诊断主动中断，保留 `orbital-p4-spice-ladder.json` 及原始数组，
摘要 `49d42e74fb1adce6f58c1b016169e83f2449845061264596adb4e9d6f8147c5d`，
不计作完整验收。

## 最终状态（2026-10-02）

实现、自动化测试、独立精度/性能测量和实际前台生命周期验证已完成。
**正确性与兼容性通过，完整工程门禁通过，性能出口未通过，因此 P4 总验收未通过。**
默认策略仍为线性；精度合格候选仅保留在 managed temp，没有采用或替换正式 Rail。

本轮使用完整工作树，未清除未提交的 P3 修改。最终门禁身份如下；最后的文档回填
不改变 runnable inputs，也不把 Git HEAD 当成完整来源身份。

| 身份 | SHA-256 / digest |
| --- | --- |
| 最终门禁源码内容 | `1e7f746ac5dde4d7bd060132000898173f790f53387a867efc468299347ad4f6` |
| 运行输入 | `e19445cd628eb6ee1501022fc4aa4f302dd3d63eb93a78157b2ec25ac9a86d1a` |
| P4 不可变安装 | `c6bc945ba1b67f06ced01ccd19357f8cff7193d531dba7c2f2e2f572d550e9a5` |
| Windows binding | `db9b8774cd0739049e4bb2a877208331759700100d3f0c0d76ea6bc11cefa51f` |
| P4 profile | `54c116a35f02eed92031a54f0ac6e88c0eb2fe17243d88a24e371a6fbb1c7d10` |
| 未修改的 P0 profile | `f3e0483d3bce421d96ec8001d2f0ad122157f173fbb53188a7223d4151921ec4` |
| kernel manifest | `45b6259c5e3e27af61e8e658ae697d5973d2aa41cc81dfc07456b5381c864c67` |
| 未修改的正式线性 Rail | `6d90cbb1f9468d9e2d2f5cf4d5c8206a46a8f65778c59abbe073aa582142ef0f` |
| 120 s Hermite 候选 | `85fa07c3db465051e1501f5257376c7dc199260fee909ff351037c16fcfc042f` |

## 独立精度结果

使用 CSPICE N0067，实际已采用 Rail 的 28 天体，2026-05-21 起 365 天，
ECLIPJ2000 / SSB / NONE。每个 kernel 的字节数、SHA-256、SPK 对象或 LSK
结构以及实际加载顺序均记录在报告中，并与 manifest、原 Rail 来源声明核对。

3600、1800、900、300 s 均失败；**120 s 是冻结阶梯中同时通过星历和三个飞船
场景的最粗间隔**，因此无需继续测试 60/30 s。300 s 的 Phobos 位置 p95 为
0.60165 m、速度 max 为 0.006289 m/s；Mimas 速度 max 为 0.002965 m/s，均不达标。
120 s 对每个天体查询 279,188 个时刻，包含所有区间中点、全年分层非对称点、
knot 两侧、Mercury 近日点及各快速卫星窗口、首尾和短末段。每个天体的每个窗口
独立验收；以下 p95 取各窗口 p95 的最大值，不混合不同天体。

| 天体 | 位置 max / 最差窗口 p95（m） | 速度 max / 最差窗口 p95（m/s） |
| --- | --- | --- |
| Earth | 0.001293 / 0.001260 | 1.178e-6 / 4.439e-7 |
| Moon | 0.001332 / 0.001307 | 1.082e-6 / 4.440e-7 |
| Phobos | 0.016816 / 0.015413 | 4.222e-4 / 4.140e-4 |
| Mimas | 0.012127 / 0.004215 | 3.544e-4 / 8.449e-5 |

其余 24 个天体各自全部窗口通过；完整逐天体逐窗口数据和原始查询/误差数组见报告。
同一 120 s knot 数据下，线性 Earth/Moon 的位置误差仍远超厘米预算，说明精度
验收依赖 Hermite 的物理语义。这里报告的是记录时刻上的抽样误差，不是连续时域证明。

隔离 IAS15 参考在力回调中直接查询 CSPICE；生产候选仍使用原生 Rail，保持相同
物理输入和 IAS15 精度策略。一小时场景使用 257 个记录时刻：

| 飞船场景 | 最大位置误差（m） | 最大速度误差（m/s） | 结果 |
| --- | --- | --- | --- |
| 地球 7000 km 圆轨道 | 0.002968 | 2.794e-6 | 通过 |
| 相同近地点、e=0.7 | 0.001288 | 5.408e-7 | 通过 |
| 月面上方 100 km 掠过、v∞=1000 m/s | 0.0006625 | 2.370e-7 | 通过 |

参考及候选六维轨迹数组均保存并附 SHA-256。全年候选为 353,212,322 bytes，
原 3600 s Rail 为 11,782,522 bytes，约增加至 29.98 倍。候选位于逻辑
`temp/ephemeris/tests/orbital-p4/year-hermite-120.trk`，没有写入正式 DataRoot。

另对该全年文件执行实际三方探针：首尾、精确 knot、123.45 s、倒序和重复查询的
28 天体状态在 Python、flight core、Jolt 间逐位一致。旧 P3 安装中的 Python 和
Jolt 均以 `Unsupported rail cache magic` 拒绝新文件。GCC 14.4 下，禁止浮点融合
仅作用于共享 Rail 数学；Jolt 历史线性表达式保留原编译设置。

## 性能结果：未通过

旧/新安装在同一环境交替执行两轮，每轮至少 20 次暖运行；有噪声的场景再成对
执行两轮，合计每版本 40 或 80 次。P0 兼容控制保留原路径；新旧策略配对则放在
同一 Linux-native 文件系统。原始每次耗时、冷恢复、诊断、力调用、接受/拒绝步、
knot 附近步长、Rail 查询、文件大小与加载时间均保存。

冻结目标使用原无缓存恢复路径，在相同 knot 数据上比较策略，单位 ms：

| 目标场景 | 旧 median / p95 / max | 新 median / p95 / max | 结果 |
| --- | --- | --- | --- |
| rail-near-periapsis（恒定源） | 0.828 / 0.934 / 1.066 | 0.984 / 1.135 / 1.195 | median +18.8%，未通过 |
| adopted-earth（3600 s） | 1.672 / 6.344 / 7.371 | 10.504 / 15.024 / 17.578 | median 为旧版 6.28 倍，未通过 |

adopted-earth 新 p95 也超出冻结绝对上限 14.896 ms。旧线性控制的 17 个场景
物理输出摘要全部逐位相同；轻场景 earth-64、rail-1-ships 的 median 回归分别为
4.0%、7.6%，通过 10% 上限。部分慢场景仍未满足实施前冻结 median 上限。
原路径的 adopted-earth 无缓存控制 median 从 7.451 ms 升至 118.545 ms，完整
内容验证和缺少封存描述的旧快照身份回退在该路径有明显成本，不能省略此失败。

携带封存描述并复用 worker Rail 的缓存场景另列，不替代冻结目标：

| 缓存场景 | 旧 median / p95 / max（ms） | 新 median / p95 / max（ms） |
| --- | --- | --- |
| 移动 Moon，同 60 s knots | 0.830 / 1.100 / 1.453 | 0.864 / 1.066 / 1.478 |
| 近月掠过，同 60 s knots | 0.864 / 1.011 / 1.286 | 0.860 / 1.029 / 1.552 |
| adopted-earth，同 3600 s knots | 1.647 / 6.250 / 7.209 | 1.744 / 6.190 / 7.719 |
| adopted-earth，旧 3600 s → 合格 120 s | 1.567 / 6.111 / 7.235 | 1.775 / 6.342 / 7.401 |

合格 120 s 文件的 Python 完整加载/校验 median 119.4 ms，首次预测 median
121.5 ms；同 knots 的新 3600 s 文件分别约 6.287、7.807 ms。冷记录指该进程的
首次加载/预测，没有清空 OS 文件页缓存。实际 Jolt 进程另一次完整读取全年文件
并完成 7 次查询耗时 140.2 ms；它是单次诊断，不能当作 p95。

合格 Rail 的代表性一小时 Earth 运行接受 33 步、拒绝 0 步，力调用 859 次，旧
线性为 845 次；相同 3600 s knots 的 Hermite 为 852 次。移动 Moon 为
1104 → 1097 次，近月掠过均为 1081 次。完整步区间和 knot 穿越记录见 JSON。
原生 Rail 随机查询（包含 ctypes 边界）合格候选平均约 0.600 μs，旧版约
0.538 μs。缓存子进程报告的 `ru_maxrss` 为 92,100 KiB；这是进程生命期高水位，
不能据其相同数值推断不同文件大小没有内存成本。

这些结果没有证明 20% 的目标收益。没有为追求通过而改变 profile、IAS15、误差
预算、引力源或算法，也没有把恒定源控制解释成插值收益。

## 完整门禁与实际生命周期

2026-10-02 从 Windows 源码根依次执行 `doctor`、`build -Config Release`、
`test -Config Release`，最终全部退出 0：

- doctor：30 passed、0 warnings、0 failures。
- Release build：通过，产生上述不可变安装；仅有既有 Vite 大块体积提示。
- 完整 test：367 项 Python（27 个测试文件）、75 项 Playwright、3 项真实 Jolt
  TCP/ContactListener 端到端检查通过，没有跳过。14 项机动 TCP 集成测试包含
  REBOUND、旧 Rail、Hermite 的执行/revision/fuel/交互隔离，以及 Hermite 100 次
  preview/commit/execution 循环。P4 单元与原生测试共 51 项。
- 保留既有 REBOUND 存档恢复的函数指针警告；它不表示跳过测试。

最终工具修订后再次运行完整门禁通过，日志为 `orbital-p4-*-final3.log`；此前
`orbital-p4-test-final2.log` 也完整通过。初始测试的 3 项 Hermite fixture 失败、
一次严格编译的 misleading-indentation 失败均已修复并保留日志。
`orbital-p4-test-gate.log` 在会话中断时停在 Playwright，不能计作通过。
额外全年读取探针首次漏设 `sim.G=0` 被 native 保护拒绝，修正探针后通过；未改生产代码。

实际执行根入口 `start -NoBrowser`，run `3d5ba49501244121ace7d1e5bb690c4c`
的 Operator、Dashboard、JSONL streamer、Jolt 和 binary producer 全部 ready。
通过 PowerShell 前台 PTY（session 52616）发送真实 Ctrl+C 后，5 个记录 PID
（458、518、523、498、500）均不存在，ownership sidecar 已移除，
7777/7778/7779/7780/8787/8788 全部关闭。外层 PowerShell 因中断退出 1，
清理结果独立验证通过；随后两次根入口 `stop` 均退出 0，返回 already stopped。

## 报告位置与复现

WSL managed workspace 的 `temp/reports/` 保存报告及 `*-raw/` 数组；Windows
`<InstallRoot>/temp/reports/` 保存完整门禁、脱敏生命周期控制台、前后进程/端口
记录、stop 日志及 `orbital-p4-verification.json` 汇总。报告内包含实际绝对路径、
机器、安装、脚本、source manifest、kernel 和 Rail 身份。生成数据不进入源代码。

| WSL 报告 | SHA-256 |
| --- | --- |
| orbital-p4-baseline.json | `89dd5a36ae8085697b553999541a8059d76a5867c4f4594aaccfbb91ea367c52` |
| orbital-p4-spice-final.json | `5a58881e7d37a18d8d6ab394621a891d9be6c80dc6c5f61b84cd72f2ee7005a7` |
| orbital-p4-performance-final.json | `aa49b6ee113c03dd674692694d34d664980339f9582cd8f82ed4eaf4e99a28d9` |
| orbital-p4-real-consumers.json | `d7b5ca23a408277a82049e12ff4c2b5e60e3af9e6bb69670b22f550d5c4955fb` |

通过 [managed WSL 诊断入口](build-test.md) 执行独立工具，指定已核验的安装和
实际文件位置；输出必须使用新的 managed `temp/reports/` 文件名：

```powershell
.\tools\wsl\run.ps1 -DevArguments @(
  'exec','--','env','PYTHONPATH=src:.','python','tools/benchmarks/orbital_p4_spice.py',
  '--installation','<P4 WSL immutable installation>',
  '--rail','<已采用基准 Rail 的 WSL 路径>',
  '--ephemeris-root','<manifest/kernels 所在的 WSL 目录>',
  '--output','temp/reports/<新的精度报告名>.json'
)
.\tools\wsl\run.ps1 -DevArguments @(
  'exec','--','env','PYTHONPATH=src:.','python','tools/benchmarks/orbital_p4.py',
  '--baseline-installation','<P3 WSL immutable installation>',
  '--candidate-installation','<P4 WSL immutable installation>',
  '--baseline-report','temp/reports/orbital-p4-baseline.json',
  '--baseline-sha256','89dd5a36ae8085697b553999541a8059d76a5867c4f4594aaccfbb91ea367c52',
  '--accuracy-report','temp/reports/<已完成的精度报告名>.json',
  '--output','temp/reports/<新的性能报告名>.json','--repeats','20'
)
```

采用仍须由用户显式发起，且相关消费者停止。P5/P6、并行调度和 Chebyshev 未实施。
