# P3：积分推进与显示采样解耦

状态：P3 已实施；结构、精度、性能、完整 Release 门禁及前台生命周期验收通过。
日期：2026-09-28。基线 HEAD：`6e27099fb013cd3112e80ce18b3e45e1c76f6630`。
本次起始工作树干净，P2 与其后的 LiquidGlass 均保留。

## 数值合同

采用 vendored IAS15 接受步多项式读取，没有新增积分器，也没有调整 epsilon、
自适应公式、端点浮点累加顺序或 REBOUND 存档布局。窄 C observer 通过线程局部
simulation 身份绑定，在接受判定后、端点累加之前复制起点、补偿量与有效系数，
在下一步系数预测覆盖前保存精确端点。拒步不进入轨迹缓存。
算法背景见 [IAS15 官方说明](https://rebound.hanno-rein.de/integrators/ias15/)，
适配依据是仓库内 `integrator_ias15.c`。

`FlightDynamics.advance_to_boundary` 只接受物理边界；
`NativeSampler.sample_trajectory` 从已封存覆盖查询位置/速度，不修改 simulation
或 Rail 引力 scratch。`with_kinds=True` 额外返回采样性质。
事件前后状态单独记录；脉冲、燃烧启停、曲线关键点、耗尽、revision 和最终时刻
仍精确到达。正式 reference 查询继续使用隔离会话的精确推进。

每次原生推进事务建立一次完整 REBOUND/IAS15 检查点。积分或系数保存失败恢复入口，
暂存轨迹不发布。封存后的独立查询失败保持输出未写、历史及燃料不撤回。
单个封存/暂存窗口分别最多 16 MiB（含 vector 容量余量），合计最多 32 MiB；
每事务最多 4096 接受步，达到边界后在接受状态续算。替换缓存不依赖查询次数或 FPS。
缓存外查询明确失败，正式 reference 从隔离快照精确重算。

## 推进与发布

两个 JSONL streamer 使用固定仿真时间窗口：实时
`min(30, 0.05 × time_scale)` 秒，非实时最多 300 秒。事件提前截断单次事务，
不移动原控制窗口末端。显示发布在已覆盖区间按 FPS 单独排程。
50 ms 是对应墙钟跨度，不是积分耗时上限。单独修改 FPS 不重新设置物理网格或
pacer 的墙钟锚点；seek 与暂停仍可中断等待，并在权威边界处理。

正式 preview/future 采用最多 300 秒窗口，interactive 最多 30 秒并保留协作预算。
正常显示网格保持请求点数；不可表示的重复 interactive 时间合并。强制事件左右状态
在网格之外计入点数及字节预算，无法容纳时失败。future 先保留动态目标、方向参考体、
显式优先实体，再分配其他显示体；引力源不因显示预算减少。

Dashboard/Operator 的 FPS 命令附 `output_scope: display`。二进制物理 producer
忽略这种作用域的 FPS，保留 time scale、暂停、seek 与直接物理控制；响应标注
`output_role: physical`，不会覆盖 Dashboard 的显示 FPS。
可靠二进制传输、Jolt 接触/碰撞权威没有改变。

## 载荷与前端

P2 的 generation/sequence/coverage/final 校验和 `CDE2BIN1`、`CDE2FT1` 数值布局
保持兼容；JSON 元数据增补：

- `sampling_kind: ias15-accepted-trajectory-v1`；旧精确输出终点兼容策略标记
  `exact-output-stops`，不作为 P3 解耦验收依据。
- `trajectory_id`：完整快照身份、物理计划、时域及数值策略的摘要。
- `sample_kinds`：每个网格时间的性质，0 为权威接受状态，1 为显示多项式查询，
  2 为精确事件，3 为隔离精确/reference 或兼容路径。
- `trajectory_events`：有序时间、左右位置/速度、`continuous` 标记。
- `authoritative_time_s`：权威提交时间；显示帧的 `time/t` 仍为展示采样时刻。

实时事件帧带独立左右状态，TCP 和 WebSocket 均将其视为可靠顺序边界，不能作为
普通显示帧合并；历史轨迹保留事件点并分段，历史压缩不丢弃仍在保留范围内的事件点。
实时 `trajectory_id` 由 stream instance、context revision 和接受步序列标识块，
`sample_kind` 区分单帧性质。预测身份仍使用完整物理快照摘要。

前端逐块校验并深度封存，只有公共副本/兼容读取才惰性构造完整数组。
投影缓存按块身份与相机、参考系复用，新增块不重投影旧块；绘制在 animation frame
合并。事件左右同一时刻拆成独立线段，绘图和拾取不跨界。
机动新鲜度使用权威时间，部分 progress 不获得 token；`ManeuverEditorPort`、
公共副本隔离、稳定节点 ID 和 LiquidGlass 保持。

## 验证与报告

改动前 `version` 核验 Release 安装：
`fa5bf546a40938e72d0f17bcb409029fc88babf4d0cb183b103cabeea720096d`。
预先冻结全部 16 个 P0 v2 工作负载，各 20 次暖运行和独立冷运行，报告位于 managed
`temp/reports/orbital-p3-baseline.json`，SHA-256：
`92f045e59a1b97318b4b3496597e46fdf35bab2f9327720de41fa5ad5f424bbd`。
不复用 P2 文档的历史安装或耗时。

`tools/benchmarks/orbital_p3.py` 核验两个 immutable Release 安装及冻结基线摘要，
按相反顺序执行两轮对照，保留全部暖样本、冷启动、数值误差、归因、RSS；
`--service` 追加实际 worker IPC 测量。所有运行通过 Windows 根入口/managed WSL。

定向检查已覆盖：64/256/1024/8192 点的完整接受步区间一致，10/30/60 FPS 的窗口与
终态一致，查询顺序不修改存档，圆轨道/e=0.7/高 epoch、Rail 事件与旧精确路径比较，
首/中/末推进失败恢复、4096 步有界续算及缓存淘汰，事件传输和预算失败。
P1/P2 所有权及 IPC 测试已在编辑循环重跑。

新增 P3 测试共 34 项：原生 9 项、Python 单元 23 项、浏览器 2 项。随机非显示网格
与倒序读取覆盖圆轨道、e=0.7、1e8 秒 epoch、脉冲、有限燃烧、曲线关键点、耗尽与
revision；与隔离精确查询比较，同时验证后续完整积分器状态、燃料和执行状态不变。
原生首/中/末步失败与查询失败分别验证事务恢复和已提交历史保留。

## 安装身份与测量方法

最终验证安装：

- runtime digest：`da2037d629e19d63d20e6c6eb5760e4145a10c05ee6fef244d536da5311930e5`。
- runtime input digest：`5949c08f8245938f8a64c5a5fb04f30377de129b548ceb1772691d21f161a6d5`。
- 完整门禁 source digest：`2c47d7fdae7e2a591c7de22448484195d450d133f123f4424679a589c8ed470c`。
- Windows binding digest：`8bcc2ec3633e264a6cae4000f9d8edb2543845b345bf14076c94999f660a0d3f`。
- runtime manifest SHA-256：`504ff0b3edc1895745af1e332b1fe32ac76550e11a79d7df1ef2cb32300582f8`。
- P0 profile SHA-256：`f3e0483d3bce421d96ec8001d2f0ad122157f173fbb53188a7223d4151921ec4`。

机器为 Intel Core Ultra 7 255H，WSL 6.18.33.2、x86_64/glibc 2.41，Python 3.11.15，
进程 affinity 0–15。对照使用上述同一候选安装与改动前核验的 `fa5bf546…096d` 安装；
每个场景反转旧新顺序跑两轮，每轮 40 次暖运行，合计每版本 80 次；冷运行每轮单列。
全部 16 个 P0 v2 场景通过原冻结误差预算和绝对 p95 上限。没有减少输出、引力源、
一小时时域，或放宽 epsilon。旧新步序允许不同，同构建的点数/FPS 结构检查要求一致。

完整对照仍有短任务噪声标记，按 P0 规则扩大 Earth-64/Rail 单飞船复测：每轮 500 次，
每版本每场景合计 1000 次，仍反转两轮顺序，原报告与冻结上限均不覆盖。轻场景通过
10% 回归上限。Earth 候选的 p95/median 仍为 1.39，且 max 5.683 ms 高于旧版的
2.409 ms；保留该噪声结果，验收依据是冻结 median/p95 门槛，不宣称最大延迟改善。

| 隔离数值预测场景 | 每版暖运行次数 | 旧版 median / p95（ms） | P3 median / p95（ms） | median 降低 |
| --- | ---: | ---: | ---: | ---: |
| Earth-64，扩展复测 | 1000 | 0.795 / 0.894 | 0.593 / 0.826 | 25.3% |
| Earth-256 | 80 | 2.625 / 4.199 | 0.852 / 1.450 | 67.6% |
| Earth-1024 | 80 | 8.731 / 11.983 | 0.985 / 2.656 | 88.7% |
| Earth-8192，P3 高输出目标 | 80 | 72.989 / 82.048 | 3.619 / 11.038 | 95.0% |
| Rail 单飞船，扩展复测 | 1000 | 2.570 / 2.769 | 0.818 / 0.913 | 68.2% |
| Rail 128 艘 | 80 | 122.417 / 129.489 | 14.995 / 22.730 | 87.8% |
| Rail 32 源 | 80 | 7.746 / 12.307 | 1.792 / 5.809 | 76.9% |

P3 高输出目标超过 median 改善 20% 的出口，p95 未退化。诊断归因中，Earth-8192
接受步从 16386 降为 33，力回调从 360457 降为 1076，检查点从 1024 降为 12；
新路径 64 点与 8192 点均为 33 接受步和 12 检查点。归因运行的原生检查点耗时
10.823 → 0.159 ms、原生积分 47.179 → 0.152 ms；新路径 Python 采样 0.836 ms。
这些是开启诊断的单次归因，不替代上表关闭诊断的暖分布。Earth-8192 进程峰值 RSS
61256 → 61880 KiB；Earth-64 为 57692 KiB，Rail 单飞船为 64260 KiB（两版相同）。

真实 worker IPC 对照也反转两轮，每版本每场景 80 次暖运行。7 源/8192 点首结果
median 61.293 → 19.888 ms，完整结果 282.478 → 256.048 ms，完整结果 p95
308.601 → 273.866 ms。该链路完整结果只改善 9.4%，不能把数值路径的 95% 说成
端到端收益；完整结果仍受封包、IPC 和编码影响。此场景 IPC 字节 3263821 → 3328282，
wire 中位字节 2951182 → 3033881，事件与采样元数据带来少量增加；RSS 中位数
188641280 → 182099968 字节。其他两个 IPC 场景（0 源/256 点、7 源/1024 点）
的首结果及完整结果 median/p95 也均下降，原始冷/暖值留在报告中。

## 精度、浏览器与完整门禁

四类 P0 预算分别核验，未将显示误差当作物理误差：

- 轨道积分：候选高 epoch 最大位置误差 0.000127722 m，最大速度误差
  1.37685e-7 m/s；p95 为 0.000118803 m、1.28070e-7 m/s。圆轨道与 e=0.7
  最大位置误差分别约 1.253e-8 m、7.680e-9 m。
- 精确物理参考查询：最大位置/速度误差 1.062e-8 m / 1.108e-11 m/s。
- 显示弦中点：64/256/1024/8192 点最大位置误差分别
  3320.024 / 202.663 / 12.5923 / 0.196419 m，分别通过 5000/300/20/0.3 m 预算。
- 合成 Moon Rail 线性插值：最大位置/速度误差 1.225503 m / 3.261919e-6 m/s；
  这不代表真实 SPICE Rail 精度，也没有切换 Rail 物理插值策略。

16 个场景旧新输出的最大位置/速度差为 0.001692954 m / 1.825017e-6 m/s，
小于一小时 preview/live 的 0.1 m / 1e-4 m/s 门槛。真实 TCP preview/live、燃料、
revision 与 100 次 preview/commit/execution 继续由完整门禁验收。

浏览器 8192 点、8 块、20 次暖运行测量保存在独立报告。最终完整门禁同时使用
8 个 Playwright worker，以下为整个分块序列的累计耗时，不是单帧延迟或独占浏览器基准：

| 浏览器阶段 | median / p95（ms） |
| --- | ---: |
| JSON 解码 | 1.10 / 6.30 |
| 数组复制及逐块封存组装 | 3.40 / 19.00 |
| 轨迹投影 | 11.00 / 23.30 |
| SVG 路径几何生成 | 8.05 / 15.90 |
| 公共隔离副本 | 14.65 / 28.30 |

结构断言同时验证：旧块及已投影点身份复用、深度冻结、公共副本不串改、强制事件
左右完整、历史压缩保留事件、绘图与拾取不跨事件。相机只使对应投影失效。

从 Windows 根目录依次执行 `doctor`、`build -Config Release`、`test -Config Release`，
最终全部退出 0：

- doctor：Windows 检查通过，WSL 30 passed、0 warnings、0 failures。
- build：Python 编译、Vue/TypeScript strict、production frontend、Release Jolt、
  Release flight core 及 immutable payload 检查通过；复用上述同一 runtime。
- test：75 项 Playwright、25 个 Python 测试文件共 311 项、3 项真实 Jolt TCP
  验收通过，0 skipped；P1/P2 所有权、缺块/乱序/旧代/重连/结果找回、机动崩溃隔离均在内。

首次最终门禁的两个浏览器时序断言失败保留在旧日志：节流检查误用 Node 收包时刻，
改为浏览器实际发送时刻，保留原阈值；拖动测试改为在输入持续期间检查局部预览，
保留 250 ms 空闲正式预览及松手前禁止确认合同。修复后定向 11 项通过，再重跑上述
完整门禁通过。一个 REBOUND 存档恢复函数指针警告和既有 Vite 大块体积提示仍可见；
它们不涉及跳过验收。

## 实际前台生命周期

执行根入口 `start -NoBrowser`，完整演示 ready 后，通过前台 PowerShell PTY 实际发送
Ctrl+C。run `cbdf108d750444f3b71f204fa8a28e55` 的 Operator 与 Dashboard、JSONL
streamer、Jolt、binary producer 均已 ready；Ctrl+C 后认证停止该 run，5 个已记录 PID
均不存在，ownership sidecar 已移除，7777/7778/7779/7780/8787/8788 全部关闭。
随后两次根入口 `stop` 均退出 0，返回 already stopped。没有按端口强杀进程。

PowerShell 被 Ctrl+C 中断的外层退出码是 1，`finally` 完成认证清理并保留诊断日志；
它与非中断命令的失败区分记录。此项补齐 P2 未完成的实际 Ctrl+C 验收。

## 报告与复现

WSL managed workspace 的 `temp/reports/` 保存：

| 报告 | SHA-256 |
| --- | --- |
| orbital-p3-baseline.json | `92f045e59a1b97318b4b3496597e46fdf35bab2f9327720de41fa5ad5f424bbd` |
| orbital-p3-comparison.json | `54c3f3679170249a18c136c7f357cc901b4ef0a8b5ab7b54415a4ae525848b71` |
| orbital-p3-light.json | `fd216573c9903e1f9682004df78b07e9655bc66fb35de4d34203a02b78bf389f` |
| orbital-p3-browser-1790552003310.json | `203202fd05a1cfc12c20d372a38c00b18ea789aaf4aa35529ee16b5d65e0c0ea` |

`orbital-p3-final.json` 保留了初次诊断漏设 PYTHONPATH 导致汇总失败的原始 20 次数据，
不作为最终性能出口；后续完整对照显式设置 `PYTHONPATH=src:.`，未覆盖失败报告。

Windows `<InstallRoot>/temp/reports/` 保存 `orbital-p3-gate.json`、
`orbital-p3-doctor-gate-v2.log`、`orbital-p3-test-gate-v2.log`、
`orbital-p3-lifecycle.json`、中断前后进程/端口记录、脱敏 console 及两次 stop 日志。
build 控制台输出未被 Tee-Object 捕获为文件；gate JSON 引用实际 Windows/WSL build
manifest 和摘要，保留验证安装身份。测试前的失败日志也保留，没有伪造通过日志。

复现 benchmark 使用 [managed WSL 诊断入口](build-test.md)：

```powershell
.\tools\wsl\run.ps1 -DevArguments @(
  'exec','--','env','PYTHONPATH=src:.','python','tools/benchmarks/orbital_p3.py',
  '--baseline-installation','<已核验旧版 WSL immutable installation>',
  '--candidate-installation','<已核验 P3 WSL immutable installation>',
  '--baseline-report','temp/reports/orbital-p3-baseline.json',
  '--baseline-sha256','92f045e59a1b97318b4b3496597e46fdf35bab2f9327720de41fa5ad5f424bbd',
  '--output','temp/reports/<新的报告名>.json','--repeats','40','--service'
)
```

轻场景扩展复测去掉 `--service`，使用 `--case earth-64 --case rail-1-ships --repeats 500`。
报告参数不成为公共工具的机器路径默认值。最终文档回填不改变运行输入；上面 source
digest 记录实际通过门禁的源码快照。Rail 物理插值、依赖分组与并行调度继续属于 P4/P5，
兼容精确输出路径不计入 P3 的结构与性能验收。
