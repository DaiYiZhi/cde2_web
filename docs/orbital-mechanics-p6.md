# P6：收敛、采用默认与回退

实施与验证：2026-10-03 至 2026-10-04（Asia/Shanghai）。接续 [改进计划](orbital-mechanics-improvement-plan.md) 和
[P5](orbital-mechanics-p5.md)，保留本次开始时尚未提交的 P5 工作树。
P6 已完成采用路径的收敛、兼容/回退验证、完整工程门禁和性能出口。
P4/P5 的冻结性能出口仍未通过，原计划的全部阶段总验收仍未通过。

本轮 P0–P6 的最终交付与未达到目标统一见 [优化收尾报告](orbital-mechanics-optimization-report.md)。

## 采用决策

| 层 | P6 默认 | 保留的显式兼容面 |
| --- | --- | --- |
| 机动/预测推进 | native REBOUND/IAS15、物理事件和控制窗口事务 | Python 力参考后端仅供诊断；原生失败不自动改用它 |
| preview/future 显示采样 | `ias15-accepted-trajectory-v1` | 内部 `_sampling_policy=exact-output-stops`；正式 reference 始终隔离精确推进 |
| Rail | 旧 `CDE2TRK1`、`linear-v1` | `CDE2TRK2/hermite-v1` 仅显式生成并在停止消费者后明确采用 |
| Rail 动态体分组 | `single-v1` | `rail-dependencies-v1` 和 1/2/4 lane 仅显式诊断；预测进程仍限制一个 lane |
| 预测交付 | 有界增量 IPC、校验终结清单、TCP future 二进制 | 旧客户端完整 JSON 终态、文件/stdout JSON、既有二进制布局 |
| 展示 TCP | Operator 的单写者有界 `display` 通道 | 直接 TCP 的 `reliable` 语义与 Jolt 物理链保持各自合同 |

P4/P5 的正确性与工程门禁通过，但冻结性能出口失败。P6 汇总采用的 P1–P3 路径，
不将 Hermite 或分组切入默认，不把 P4/P5 的失败改记为通过。采用新 Rail 仍需要
产品内明确操作；本次开发没有采用候选或迁移用户计划、燃料及历史。

## 收敛范围

- `streams/rail_gravity.py` 统一 Rail 源/单位、Python 引力参考和已有 RK4 调试路径
  使用的加速度函数。删除 streamer 和 preview 内重复的引力循环；native 恢复不再
  创建随后丢弃的 Python callback 闭包，也不为获取 RailTable 导入整个 streamer。
- `runtime/future_wire.py` 的连续数组结果通过已有数组编码器构建帧头/offset，删除
  重复封包路径；保持 Float64、实体次序、事件左右状态与 JSON 兼容边界。
- 一次 `calculate` 复用同一快照摘要；前缀缓存包含请求采样策略和执行后端。未知
  策略显式拒绝，显式接受步请求在 Python 后端失败；不会静默改为精确兼容输出。
  Python 快照正确标记精确策略，后端变化使数值上下文身份变化。
- 保留仍有明确调用方的 reference 精确推进、Python 参考、Rail-only/无量纲 future、
  `rk4/constant` 调试模式、旧数据读取及 JSON 协议。它们不是被证明无调用的死代码。
  保留 C ABI v1 及既有轨迹/分组扩展，不为清理改写积分器。

## 验证口径

冻结的 P0/P4 profile 不变。收敛前通过 managed WSL 封存当前 P5 默认安装
`a55089202678c44681568465a71a387cc4bcc11c93d882ef0ab9d044982bbfb5` 的全部
16 个 P0 场景。`orbital-p6-pre-convergence.json` 摘要为
`0c099809f292d55010029be361942d1706eeda74e05ac24c5709e1a33ebfd19c`。

复用 `orbital_p3.py` 的两轮反转顺序、独立进程、cold/warm 分开测量：

- `--acceptance convergence`：对封存的收敛前安装检查全部物理输出逐位一致，
  median/p95 回归最多 10%，同时满足封存绝对上限。
- `--acceptance P6`：对 P3 前冻结安装与报告检查采用默认组合的收益；三项 P0 慢
  目标全部要求 median 至少改善 20%、p95 不退化、冻结绝对上限通过，轻场景最多
  10% 回归。这不是要求纯清理再获得一次 20% 加速，也不是 P4/P5 的实验收益。
- 每轮至少 20 次 warm；噪声按 P0 规则成对扩大复测，不覆盖失败报告、不改预算。
  物理积分、Rail 插值、物理 reference 与显示弦精度分别检查。

新增 `tests/unit/test_orbital_p6.py` 验证未知策略、失败不静默切换、前缀缓存隔离、
Python 参考的同时间状态变化/倒序查询、二进制与列表逐字节兼容、默认线性/单组，
以及燃烧期间在共同边界退回单组后保留燃料/未来 revision 并使旧上下文失效。

## 实测结果

### 采用默认组合的性能出口

比较基线是 P3 前、已包含 P1/P2 的不可变安装
`fa5bf546a40938e72d0f17bcb409029fc88babf4d0cb183b103cabeea720096d`，
使用原 `orbital-p3-baseline.json`（SHA-256
`92f045e59a1b97318b4b3496597e46fdf35bab2f9327720de41fa5ad5f424bbd`）。
候选为下文 P6 安装。全部 16 个冻结场景通过，各版本每场景两轮共 80 次 warm，
cold 独立记录。以下是数值 `calculate` 完整结果的耗时，单位 ms。

| 场景 | 基线 median / p95 | P6 median / p95 | median 降低 |
| --- | ---: | ---: | ---: |
| Earth，8192 点 | 72.616 / 81.025 | 3.871 / 11.921 | 94.67% |
| Rail，128 艘 | 126.289 / 134.480 | 16.030 / 24.061 | 87.31% |
| Rail，32 源 | 7.955 / 12.333 | 1.845 / 6.244 | 76.80% |
| Earth，64 点 | 0.830 / 1.490 | 0.796 / 1.107 | 4.08% |
| Rail，1 艘 | 2.588 / 2.895 | 0.906 / 1.450 | 64.99% |

三项慢目标均满足 median 至少改善 20%、p95 不退化及原绝对上限；轻场景满足
最多 10% 回归。这里衡量采用 P1–P3 后保留的组合相对 P3 前的收益，不能将这些
百分比归因于 P6 清理本身，也不是从 P0 开始所有阶段的累计加速。

独立 Kepler、合成 Moon Rail、物理 reference 和显示弦的冻结预算全部通过。
例如 64 点 Earth 的积分位置最大误差约 `1.07e-8 m`，合成 Moon 线性插值位置
最大误差 `1.226 m`、速度最大误差 `3.262e-6 m/s`；8192 点显示弦位置最大误差
`0.1965 m`。这些合成 Rail 结果不构成已采用 SPICE Rail 的精度声明。
新旧版本输出最大差异约 `0.001693 m` / `1.826e-6 m/s`，与独立真值误差分开记录。

### 纯收敛前后对照与噪声

相对收敛前 P5 默认安装，16 个场景的物理输出（含燃料、事件和终态）逐位一致。
首次两轮共 80 次 warm 有多项时间门槛失败，原报告保留 `passed: false`。
按 P0 噪声规则，将全部场景扩大到各版本 1000 次 warm（每轮 500），15 项通过；
仅 Earth 1024 的 p95 比值 `1.1919` 超限，其 median 比值为 `1.0161`。
该场景两轮的慢侧相反，因此用不变安装、profile 和阈值再做两轮共 4000 次 warm：
median `0.966974 → 0.975014 ms`（+0.83%），p95 `1.214801 → 1.226580 ms`
（+0.97%），物理输出仍逐位一致，最终满足收敛出口。

最终收敛判断由 1000 次报告的其余 15 项及 4000 次报告的 Earth 1024 构成。
没有覆盖失败报告，也没有将 1000 次报告整体改记为通过。代表场景的变化为：
Earth 64 median +1.04% / p95 +3.35%，Rail 1 艘 +0.25% / +7.59%，
Earth 8192 +1.79% / +1.29%。本次收敛不声称额外显著提速。

部分短场景仍有 `p95/median > 1.25` 的噪声标记；报告保留全部分布及 max。
不能把单次最大值当成稳定时延承诺，也不能用这次采样保证所有机器上的收益。

### 实际 worker IPC

同一 P3 前基线与 P6 安装，三个场景各版本两轮共 80 次 warm。这里从 service
请求到实际 worker 首次/完整返回，包含 IPC，但不包含浏览器绘制及外部网络。

| Rail 源 / 显示点 | 首次结果 median：基线 → P6（ms） | 完整结果 median：基线 → P6（ms） | 完整结果 p95：基线 → P6（ms） |
| --- | ---: | ---: | ---: |
| 0 / 256 | 6.905 → 5.946 | 6.970 → 6.023 | 7.460 → 7.225 |
| 7 / 1024 | 30.580 → 19.580 | 32.400 → 21.840 | 57.525 → 47.623 |
| 7 / 8192 | 62.002 → 20.560 | 291.834 → 269.250 | 323.307 → 288.966 |

该测量单独报告，不把数值内核的加速等同于端到端加速。8192 点完整返回仍主要
受交付/组装成本影响；P6 对应 IPC 字节为 `3328282`，高于旧版约 `3260676–3266547`，
不声称这次改动降低了 IPC 体积。父进程加 worker 的观测峰值约 `171.51 MiB`，
旧版约 `181.55 MiB`；这是本场景观测值，不是长期内存不增长的证明。

## 工程门禁与运行生命周期

从 Windows 源码根执行：

```powershell
.\cde2.ps1 doctor
.\cde2.ps1 build -Config Release
.\cde2.ps1 doctor
.\cde2.ps1 test -Config Release
.\cde2.ps1 start -NoBrowser
# 完整就绪后，在同一前台发送真实 Ctrl+C。
.\cde2.ps1 stop
.\cde2.ps1 stop
```

初次 doctor 仅因工作树变更使旧 build 过期而失败；Release build 后 doctor 通过，
30 项环境检查通过、零警告/失败。Release 完整 test 的 30 个 Python 测试文件
合计 **425 项通过**，**75 项 Playwright 通过**，**3 项真实 Jolt TCP 通过**，无跳过。
覆盖机动 REBOUND/Rail TCP、preview/live、revision、燃料、预测崩溃隔离及 100 次
循环验收。新增 P6 测试的 13 项均包含在完整门禁内。保留已有 REBOUND 指针恢复
告警及 Vite chunk 大小提示；未因此跳过测试。

`start -NoBrowser` 经不可变安装验证达到完整就绪，Operator 与 Dashboard、streamer、
Jolt、binary streamer 均有本次 run/PID 归属证据。真实 Ctrl+C 触发清理后，
5 个归属 PID 全部消失，7777/7778/7779/7780/8787/8788 均不再监听，实例 sidecar
清除。外层被中断的 PowerShell 返回 1；清理成功由退出记录、PID、端口和 sidecar
交叉确认。随后两次根 `stop` 返回 0，均报告 already stopped。

本次门禁身份：

| 身份 | SHA-256 |
| --- | --- |
| Release runtime | `b81d93cd5f2d1dced7b704c14d1693bb7cdea8b3daab44a54172a3dd75cba394` |
| runtime input | `5d83280f25be534f311135eff5a43afcdfb41c8fa040aaab5f8edde371c8ecfd` |
| gate source | `6da33930cecdb7a596df1afe70e02b20eaf2584140601eb8514992bc173c886b` |
| Windows binding | `b56625558d93f44138d870747b4936f1c79f8d6be9f635340b43280ed848ce06` |

机器为 Linux WSL x86_64、Python 3.11.15、16 个逻辑 CPU、affinity 0–15，详细环境
和安装清单摘要在报告内。以上 source 是执行门禁时的快照；随后仅补录文档结果，
运行输入与不可变安装不变。最终文档另做 diff、链接和说明一致性检查。

## 证据与复现

下列原始报告在 managed WSL `temp/reports/`，不进入源码或发行包：

| 报告 | SHA-256 |
| --- | --- |
| `orbital-p6-pre-convergence.json` | `0c099809f292d55010029be361942d1706eeda74e05ac24c5709e1a33ebfd19c` |
| `orbital-p6-convergence.json`（保留的首测失败） | `637ff74865c07202a910fde42f284a19005c928c2ad4ef24efbc5e9742e81add` |
| `orbital-p6-convergence-repeat.json`（15/16，通过项用于最终判断） | `3d980c411ba4d44358f76b37463bfbf15ef4d02a2def09dd6e00b0804029b552` |
| `orbital-p6-convergence-earth1024.json`（噪声项扩大复测通过） | `6bd76daa443d475718a7521e6c27148bbe2ce0fe1ffa310d558045549e3d8bb0` |
| `orbital-p6-adopted.json`（16/16 通过，含 service 原始数据） | `533ac3a0fa289531400c506b7c3ca63493f4579d8a49166d1a4d0c5f2dcc48b0` |

Windows `<TempRoot>/reports/orbital-p6-verification.json` 汇总安装身份、门禁计数、
逐场景最终证据来源、未覆盖的失败报告、service 分布、生命周期和各日志 SHA-256。
留存的根命令日志为 `orbital-p6-doctor-final.log`、`orbital-p6-test.log`，运行记录为
`orbital-p6-start-sanitized.log`、`orbital-p6-lifecycle-{before,after}.json`、
`orbital-p6-stop-{first,second}.log`。启动证据已去除 Operator token。
收尾核对未找到独立的 `orbital-p6-build.log`，因此更正原索引；构建产物身份与
完整性见安装记录及后续 test/start 的验证日志，不将它们称为独立构建控制台日志。

性能复现仍使用现有 managed 入口，先从安装记录取得保留的 Linux 不可变安装绝对
路径；以下 `$task*Installation` 是操作者显式填入的路径，不是工具硬编码默认：

```powershell
.\tools\wsl\run.ps1 -DevArguments @(
  'exec', '--', 'env', 'PYTHONPATH=src:.', 'python',
  'tools/benchmarks/orbital_p3.py', '--acceptance', 'P6',
  '--baseline-installation', $taskPreP3Installation,
  '--candidate-installation', $taskP6Installation,
  '--baseline-report', 'temp/reports/orbital-p3-baseline.json',
  '--baseline-sha256', '92f045e59a1b97318b4b3496597e46fdf35bab2f9327720de41fa5ad5f424bbd',
  '--repeats', '40', '--service',
  '--output', 'temp/reports/orbital-p6-adopted-new.json'
)
```

收敛复现改用 `--acceptance convergence`、收敛前 P5 安装、封存的
`orbital-p6-pre-convergence.json` 和上表对应摘要，`--repeats 500`，输出新文件。
Earth 1024 扩大复测另加 `--case earth-1024 --repeats 2000`。报告拒绝覆盖、拒绝
旧安装或冻结报告身份不匹配；这些诊断不替代根门禁。源码须在同步/测量期间稳定。

## 兼容和回退边界

接受步显示采样与精确兼容采样的缓存已隔离；明确使用 Python 诊断后端时只能采用
精确路径，要求原生接受步却不可用会报错。旧快照缺省策略按既有兼容处理，显式
未知策略拒绝。JSON 完整终态、列表与数组二进制、旧 Rail 和 C ABI 均保留。

从实验分组退回 `single-v1` 必须处于共同已接受边界；此次回归测试覆盖正在燃烧、
已消耗燃料和待生效 revision，确保账本/历史不重写、未来 revision 保留、旧预览
上下文失效。Rail 策略/数据切换仍须停止消费者、校验完整候选并明确采用；不将
内部采样或分组选项扩展为无确认的实时切换入口。重新执行仍须新预览与明确确认。
