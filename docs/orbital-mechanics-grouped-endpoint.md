# 分组共同终点合同修复

日期：2026-10-12（Asia/Shanghai）。本轮是独立正确性修复，处理
[H1–H3 复核](orbital-mechanics-h1-h3-review.md)登记的一个 ULP 终点冲突。
**实现、20 项定向回归及本轮 Release 完整根 gate 已通过，独立终点正确性事项
完成。H3 默认性能护栏继续未决。** 验收结果、构建身份和证据边界见第 5 节；
本轮未测性能，也未启动下一项研究。

## 1. 问题与范围

已有双版本复现在 H1+H2 C 的 a7f349… 与 H3 关闭的 f8b22… 安装均出现：
`t=48*.1, dt=100, target=60.1`。普通 REBOUND `integrate` 可以在离目标
`−7.105427357601002e−15 s` 的时间返回成功；分组事务随后要求
`sim->t == target`，返回 code 13，并将所有子积分器正确回滚。
这项冲突早于 H3，原始失败证据保留在 [H3 报告](orbital-mechanics-h3.md)。

修复范围是已有的 `reb_simulation_integrate_independent` 适配入口及其分组调用。
它只接受隔离的 Rail、IAS15、无内部引力/碰撞/变分/ODE 的会话；分组 API 仍只
向未来共同边界推进。普通 `reb_simulation_integrate` 保留原有终止语义，
`single-v1` 默认和 P5 分组实验状态不因此改变。

本轮不更换积分器、不调整 IAS15 算法或 epsilon，不改 Rail 插值、力求值顺序、
物理误差预算或 H3 开关；不开展新的力回调、交付或浏览器性能实验。

## 2. 成功、状态与事件合同

| 边界 | 成功合同 | 失败合同 |
| --- | --- | --- |
| 原生分组事务 | 所有子模拟器实际接受到同一个有限 `target`，逐个满足 `sim->t == target` | 任一组失败，全部子积分器恢复事务前检查点；旧 sealed 轨迹不被部分新窗口替换 |
| 物理状态 | 位置、速度及 IAS15 工作区来自到该时间的真实积分；父镜像只在原生成功后复制 | 不只改写 `sim.t`，不以容差掩盖不同时间状态，不提交部分父镜像或外层燃料/历史 |
| 事件左右侧 | 子组先接受事件时间的左侧状态；外层唯一事件所有者再应用冲量、燃料和 revision 边界，形成父镜像右侧 | 失败推进不提前应用事件，不消耗燃料，不写入执行历史 |
| 轨迹与封存 | 最后接受步真正覆盖到目标；边界命中读取已保存端点，范围外查询继续拒绝 | `target` 前的 USER/资源停止不能伪装成共同边界成功 |
| 快照与恢复 | 保存真实共同 epoch、完整子积分器工作区和既有 burn 身份；恢复后可继续相同事件/积分序列 | 时间不符、组缺失或父子状态不符仍拒绝；不新增近似时间解释 |

分组展示查询仍检查所有组的覆盖，即使只展示一个 Rail/reference。
当前事件时间的右侧由父镜像读取；查询不把父镜像的冲量结果反写进子求解器。
已封存步与展示缓存仍不属于积分器序列化内容，恢复不能把缺少轨迹覆盖解释为
已存在完整显示结果。

成功后的父镜像赋值 `flight.sim.t = target` 是在所有子模拟器精确到达后记录共同
epoch；它不是把一个尚未到达的求解器时间强制改成目标。失败诊断计数可继续
记录尝试工作和回滚次数，不能用诊断计数是否恢复判断物理事务是否原子。

## 3. 终止策略的窄改动

在 vendored `rebound.c` 的私有 `reb_thread_info` 增加 `strict_endpoint`。
只有既有 independent 入口设置该标志；普通入口默认为关闭。此标志不进入
`reb_simulation` 的结构布局或快照格式，继续使用同一个 IAS15 积分循环。

严格终止先计算真实剩余时间 `boundary_dt = target - sim->t`。若 FP64
舍入使 `sim->t + boundary_dt` 越过目标，则用
`nextafter(boundary_dt, 0)` 将这次步长缩向零，使接受步留在边界之前。
若这次接受结果仍少一个 ULP，循环将该正的剩余时间作为另一段 IAS15 区间
实际积分，直到接受 epoch 与目标精确相等。最后完整步长的恢复仍使用原有
`last_full_dt` 机制。

反方向舍入的定向例是 `t=41*.1, dt=100, target=12.4`：相减得到 `8.3`，
原 FP64 加法落在 `12.400000000000002`。严格路径先将步长缩向零并真实接受，
然后再积分剩余区间；不得先越过事件边界再倒退时间字段。

严格入口拒绝非有限起始时间/目标/步长、零步长及不满足适配入口限制的会话。
当前严格路径中的时间/步长若非有限，或正步长小于当前 epoch 的可表示分辨率，
返回错误，避免 `epsilon=0` 等诊断设置下停留在同一时间。边界步计算若非有限、
没有可表示的向前进展或仍会越界，返回失败，由现有分组
事务回滚。已有 `sim->t != target` 的最后检查保留；USER、力错误和资源停止
继续遵守原有错误与事务处理，不能因“已经很接近目标”绕过检查。

普通 REBOUND 曾接受的目标附近状态与新严格分组终点未必逐位相同，因为后者
实际多积分了剩余区间。验收同时检查精确 epoch、实际积分证据、数值预算和
事件/覆盖/恢复语义，不能把时间相等一项当成整个物理合同已经通过。

## 4. 定向回归与必要工程验证

新定向回归入口为
[test_grouped_endpoint.py](../tests/native/test_grouped_endpoint.py)，本轮 20 项通过。
新增回归与既有分组/机动测试共同覆盖：

- 保存的 `48*.1 → 60.1` 确定性复现，并区分普通与 independent 入口；
- 舍入少一步和越过边界两类情形，核对实际接受区间、物理状态及完整轨迹覆盖；
- 单 worker 与多 worker 的共同时间和确定性，含快照/恢复后的继续推进；
- 事件边界左右侧、燃料、future revision、封存边界读数及范围外拒绝；
- 无效时间/步长、无进展及 target 前资源/USER 停止下的原子回滚。

新增回归另检查有限起点和目标相减溢出的输入：拒绝推进，接受步数与力调用数
均为零，原状态完整恢复。普通入口旧终止行为及 H3 开关两侧均有定向覆盖；
future revision、资源停止等完整合同继续由既有分组与机动验收检查。

定向测试是诊断。本轮改变代码与测试，完成条件仍是从 Windows 源码根运行：

```powershell
.\cde2.ps1 doctor
.\cde2.ps1 build -Config Release
.\cde2.ps1 test -Config Release
```

完整 `test` 必须覆盖 Playwright、真实 Jolt TCP 和原生机动验收，包括
REBOUND/Rail preview/live、确认/revision、燃料、预测崩溃隔离及 100 次循环。
缺失或跳过不能记为通过。本轮不修改 runtime orchestration，因此没有新增
`start`/`Ctrl+C`/`stop` 的验收要求。

## 5. 验收证据与保留事项

| 检查 | 实际结果 |
| --- | --- |
| Windows 源码与 Git 根 | 已确认 `D:\Code\cde2_web`；保留开始时已有 H3 代码、测试与文档改动 |
| 旧版本确定性复现 | 核验不可变 f8b22… 安装后，8 个舍入用例均返回原 code 13，表现为预期的旧版本失败；记录保留 |
| 新安装定向终点回归 | 验证新安装 manifest 和实际 `rebound` 加载路径后，20 项通过（0.33 s） |
| doctor | 最后一次 Windows 根命令通过全部检查；WSL 30 passed、0 warnings、0 failures |
| Release build | 最后一次根构建成功；新 immutable 安装身份见下文，不引用 H3 旧构建作为本轮证据 |
| 完整 Release test | 退出码 0；34 个 pytest 文件累计 486 项通过（含新增 20 项），76 项 Playwright、3 项真实 Jolt TCP 全部通过 |
| H3 历史内容保留 | 本轮前后 7 个既有 H3 代码/测试/基准/报告文件的 SHA-256 未变；默认关闭及原性能未决记录保留 |
| 性能采用 | 本轮未设新性能采用出口、未测性能；P5/H3 历史失败保持原样 |

完整 pytest 日志保留 3 条预期的 REBOUND 函数指针恢复警告（flight core 1 条、
P5 2 条）；没有失败或 skipped 汇总。此处的 doctor 零警告仅描述 doctor，
不将 pytest 警告隐藏或混算成 doctor 的结果。

本轮 Release runtime digest：
`2aa9058667513ef7e675e30d73369a5a947142803144ae2faf83e0b07cdd2468`。
runtime input digest：
`a133bb590efe281b1ddf4e60d11b1b9dc5656570dad10d9f0a7a8598cc909cfe`。

因为修改了 vendored `rebound.c`，按
[安装文档第 4 节](windows-wsl-install.md#4-顺序安装-vendored-rebound-与-reboundx)
从 Windows 调用 managed WSL 的 `bootstrap-python`，依次重建安装 vendored
REBOUND 和 REBOUNDx，再完成根 gate。初次 doctor 检出了旧 build 已过时；
完成文档规定的构建后，最终 doctor/build/test 全部成功。中间日志保留，没有
把初次失败重写为成功，也没有源码同步竞态。

原始证据保存在本机外部目录
`D:\Code\cde2_runtime\temp\reports\grouped-endpoint-20261012-105633`，
结构化索引为
[evidence.json](D:/Code/cde2_runtime/temp/reports/grouped-endpoint-20261012-105633/evidence.json)。
下列 7 个记录文件的实际 SHA-256 已再次逐个核对，与索引一致。路径是本机证据
位置，不是公共工具默认值。
`evidence.json` 自身的 SHA-256 是
`69e6f17d47e854619596b1c0d62a7d174b73ca4a9d98764c8b7e8f6f31b31749`。

| 证据文件 | SHA-256 |
| --- | --- |
| `baseline-rounding.log` | `76e00239c5b2dfb8c5ab408e0fbd30936c0b908f6d3f3bf0a3f00e91adc9a1a3` |
| `candidate-endpoint.log` | `00832f5714222f8f97edb65b28b9b2a6578762ac0603bc57692de3fd72bc1d7e` |
| `bootstrap-python-closeout.log` | `8e93d4d6bb6783646db6522303094fc1dc3f8db03376ced39280f78f67650916` |
| `doctor-closeout.log` | `b79461c2f454a4f921b0ff389133011813edec0e810626c8cd9cdcde3aea7e9a` |
| `build-manifest.json` | `7df65dacada411d588d701463fc257f4f116bc2f6a039267e4c0417ab3c7a1e5` |
| `installation-record.json` | `09a8e89da7c0b40c9e83319a8a69c0158db482ecc420c5dea176639373a1e1f4` |
| `test.log` | `7fc5c2b14df1cabb4e2204033bc0544c9ef5d7b4cb4d8118498e22e374a5f6c9` |

日志捕获的限制：根 `build` 通过 host 输出，`Tee-Object` 没有捕获独立 build
stdout 文件，因此此处没有声称存在 `build.log`。构建完成由本轮 Codex 命令
输出确认，复制的 build manifest 与 installation record 提供安装身份。
`doctor-closeout.log` 捕获 WSL 的 30 项检查；Windows 的全部检查成功由本轮
命令输出确认。完整 `test.log` 与新安装定向日志均已保存。

H3 仍默认关闭，默认路径 `default_guard_passed=false` 未决记录保留。
Earth coast median 超冻结上限约 0.00197 ms、Rail7 RTN p95 超上限约
0.55516 ms，以及旧 A 本批 Rail p95 也越上限的证据不改写。
本次终点修复或工程 gate 通过都不能关闭这项性能问题，也不能用新安装自动
替换最后通过性能采用出口的 H1+H2 C 对照 a7f349…。未来确有代码变化或明确
测量问题假设时，再冻结范围并做有界复验；原始门槛和不利批次继续保存。

本轮已结束；后续独立任务仍按[下一轮计划](orbital-mechanics-next-round-plan.md)
选择，本次不自动启动。终点正确性、H3 默认性能护栏、Dashboard 交付/调度
分别记账。
