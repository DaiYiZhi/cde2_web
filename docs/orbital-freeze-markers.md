# 冻结标记有界化：0.3 执行报告

执行日期：2026-10-24 至 25（Asia/Shanghai）。对应
[下一轮计划第 0.3 节](orbital-mechanics-next-round-plan.md#03-2026-10-24冻结标记有界化与游戏运行中的预测响应)。

本轮只试一个冻结证明资源候选。候选通过了定向正确性回归、Release 构建和 5 轮短筛选，
但在第一对正式 25 轮进程中超过原样 JS heap 硬上限，按预登记规则拒绝采用。完整原始记录
和生产恢复证据位于 `D:\Code\cde2_runtime\temp\reports\freeze-markers-20261024`。

## 候选与不变边界

候选修改 `freezeManeuverSnapshot` 的证明所有权：发布者/接收者各自保存当前活动发布边界，
递归访问使用一次性的 `WeakSet`，成功完成整次冻结后才发布证明；`clear()` 在编辑会话结束时
丢弃证明表。预测块构造、轨迹复制、协议、Worker、发送时钟、IAS15、Rail、精度和确认合同
没有修改。候选源文件及测试的副本保存在 evidence 目录的 `candidate-source` 和 patch 文件中。

执行登记冻结了正式默认 runtime `e5074ac6d86a760305fae427ab753d1dfd683ab424c72d883ed9483a0fe52500`、
Hermite Rail SHA-256 `f80351e2f79694e71ad87c4f87a192eb360ba5b3d6bdcfd54fa2e8a79278a020`，有界观测器，
512 MiB JS heap、50,000 DOM、worker 768 MiB/64 FD 和 service 1536 MiB 上限。每个完整配对
后的正确性或资源硬门槛失败立即停止后续块；完整平衡批次原定还需验收相对/绝对时延护栏，
但本次没有进入该判定，不据单个 AB 块宣称响应性能通过。不通过重复测量寻找通过值。

## 定向检查与短筛选

恢复前的定向检查为 5 项 Playwright 和 3 项堆快照读取检查，全部通过，覆盖 FP64/负零、
调用者隔离、浅冻结对象、getter 不求值、循环、共享引用、失败不发布证明和旧块不重复遍历。
候选 Release build 通过；第一次 build 的 TypeScript 泛型推断错误及修复记录保存在
`build-candidate-attempt1.json` 和 `build-candidate-v2.log`。

短筛选为一对 5 轮进程，46 个选定端点。候选与基线的请求身份、物理指纹和投影路径全部
相同。未经 GC 的大输出后资源如下：

| 版本 | JS heap | DOM | worker RSS/PSS/HWM | service drain RSS |
| --- | ---: | ---: | ---: | ---: |
| baseline | 541.11 MiB | 48,958 | 45.71/30.29/66.86 MiB | 167.60 MiB |
| candidate | 463.05 MiB | 39,355 | 45.87/30.35/67.25 MiB | 171.97 MiB |

短筛选的两个进程都正常清理；候选资源硬门槛通过。释放后的堆快照中，基线冻结表为
33,554,452 bytes；候选所有 WeakSet 表合计 304 bytes，保守比值低于 0.1，达到登记的
“已定位所有者下降至少 90%”目标。堆快照触发 GC，只作为归属证据，不替代原样资源护栏。

## 正式第一对与拒绝

第一个正式 AB 块每版 25 轮，全部 226 个端点完整退出。配对检查没有请求、物理指纹或
投影路径差异。原样大输出后的资源如下：

| 版本 | JS heap | DOM | worker RSS/PSS/HWM | FD | service drain RSS |
| --- | ---: | ---: | ---: | ---: | ---: |
| baseline | 681.71 MiB | 62,625 | 46.21/30.75/68.14 MiB | 9 | 211.25 MiB |
| candidate | **555.35 MiB** | 48,327 | 45.87/30.36/67.75 MiB | 9 | 212.59 MiB |

候选仍超过 512 MiB heap 上限，因此正式块失败。基线自身的超限不改变候选合同；候选必须
独立通过自己的资源上限。剩余 7 个正式块和 50 轮对照没有启动，避免丢弃失败证据或重复
运行寻找有利结果。该候选不进入默认安装。

## 恢复与验证

`src/frontend/src/domain/maneuverPredictionSync.ts` 和
`src/frontend/src/stores/maneuverInteraction.ts` 已从执行前快照恢复；候选专用测试/脚本
已移除，已有工作区中的其他修改未动。外部 evidence 保留候选 patch、安装映射、筛选和正式
配对原始 JSONL、堆快照、日志、停止判定及源码哈希。

恢复后已重新完成 Windows 根门禁：

```powershell
.\cde2.ps1 doctor
.\cde2.ps1 build -Config Release
.\cde2.ps1 test -Config Release
```

这些门禁只证明恢复后的工程正确性和安装一致性，不把冻结标记候选重新标记为资源通过。
自动 confirm 合并和 interactive 专用时钟仍未实施。后续继续执行的真实运行 5 min 哨兵
单独记录在[运行哨兵报告](orbital-running-sentinel.md)，不改变本候选的拒绝结论。

本次恢复门禁记录：`.\cde2.ps1 doctor` 通过 32 项且无警告；`.\cde2.ps1 build -Config Release`
成功并回到 runtime `e5074ac6d86a760305fae427ab753d1dfd683ab424c72d883ed9483a0fe52500`；
`.\cde2.ps1 test -Config Release` 通过 596 项 pytest、80 项 Playwright 和 3 项真实 Jolt TCP，
无跳过，原生机动运行验收也通过。对应日志和恢复哈希保存在 evidence 目录的
`doctor-restored-v2.log`、`build-restored.log`、`test-restored.log`、`restored-gate.json`
和 `restoration-hashes.json`。

恢复结果及其时点的默认安装见
[恢复门禁](D:/Code/cde2_runtime/temp/reports/freeze-markers-20261024/restored-gate.json)；
`restoration-hashes.json` 的 `currentRuntime` 是源码恢复后、重新构建前的观测，最终恢复身份
以 `restored-gate.json` 为准。后续哨兵增加默认关闭的 Jolt 计时接口，其安装身份见独立报告。
[停止判定](D:/Code/cde2_runtime/temp/reports/freeze-markers-20261024/disposition.json)和
[证据索引](D:/Code/cde2_runtime/temp/reports/freeze-markers-20261024/evidence-index.json)
保留候选、失败及恢复的完整文件哈希。
