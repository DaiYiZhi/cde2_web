# 轨道验证首版实施与验收记录

日期：2026-10-13（Asia/Shanghai）。本轮实现[验证程序](orbital-validation.md)，
不改变生产积分器、epsilon、Rail 默认、H3 采用状态或已有分组终点修复。

已完成代码、操作文档、完整 Release 门禁、冻结 Standard 的 25 个场景，以及
14 个补充实施验收场景。后者采用显式 custom profile，包含 1 万圈和 1024 船，
不是完整 Nightly。两份最终报告都正确保留 `accuracy_certified=false`。

## 实现与判定

- P0 未测精度改为 `budget_passed=null`；旧性能消费者只把显式 False 当作
  精度失败。P4 CSPICE 飞船测试真实使用配置中的时长、采样数、推进窗口与预算。
- 解析问题使用 mpmath 65/90 位十进制参考；运动 Rail 使用独立 heyoka Taylor
  128/192 bit 参考。相同 FP64 初值、原始 Rail 内容和参考收敛分别有证据。
- 多船、多源、输出密度、长周期、事件邻点、非网格点及坐标等价检查使用同一个
  版本化 profile。每项记录 requested/actual、逐体误差、实际终点与原始时序。
- 服务使用开放输入；浏览器使用生产 Dashboard、WebSocket 与编辑器调度。
  首次有效几何与完整可确认几何分别记录，实际 wire、点数、体集合和时间覆盖
  在计时结束后核对。live 另覆盖生产 streamer TCP，未把 Jolt 纳入这些负载数字。
- 父进程限制墙钟与所属进程组 RSS；超时/失败保留日志和部分进度。HTML 内嵌
  SVG，JSON 保存输入、代码摘要、安装身份、依赖和证据摘要。

新场景没有冻结工程预算时仅为 measured。容量/负载没有独立精度 oracle 时为
not_evaluated；完整执行和正确性通过都不能把它们提升为精度认证。

## 运行身份与正式门禁

Windows 源码/Git 根均核实为 `D:\Code\cde2_web`。安装身份如下：

| 项目 | 值 |
| --- | --- |
| 配置 | Release |
| runtime digest | `d7bc921ba4c620fc98e140ef1edd3071a37d9ea4f1dc5dadfbdf10b1b288cf87` |
| runtime input digest | `a5b04ff36a440ac92066b6115fd7491f817d11cbf8522a2188f125122404b15d` |
| 构建 source digest | `0a0197c76a83e881a624080b5494a060f9288a0976ab81dc9097bbb1a3507118` |
| 最终 gate source digest | `0aaf905f97c79a31eec347673826732c405e84474456dc3060f4f846202c9aa9` |
| 冻结 profile SHA-256 | `6fafb77de6b73f24f9d07f17226417bb4feb4c5ec3c0a81c7f08fe97d77b20ac` |
| 测试参考 | heyoka 7.13.2、mpmath 1.4.1，按独立 SHA-256 wheel lock 安装 |

最后一次采样修复只改测试工具和回归测试，因此 runtime 输入保持一致，公开
`test` 已重新校验安装与当前源码。随后仅补本文和操作说明，不重建相同运行输入。

从 Windows 运行的正式命令：

```powershell
.\cde2.ps1 doctor
.\cde2.ps1 build -Config Release
.\cde2.ps1 doctor
.\cde2.ps1 test -Config Release -OrbitalValidation Standard
```

首次 doctor 如实发现旧 build 过期；重新 build 后 Windows/WSL doctor 全部通过，
WSL 为 32 passed、0 warnings、0 failures。最终完整 test 退出码为 0，包含：

| 验收 | 结果 |
| --- | --- |
| 构建/源码/运行合同 | 全部通过 |
| Playwright | 76 passed，无跳过 |
| 第一方 Python pytest | 560 passed；其中本轮验证器 74 项 |
| 真实原生机动运行时 | 20 项通过，含 REBOUND/Rail、预览与执行一致、燃料、崩溃隔离、100 次循环 |
| Jolt TCP 直接不可跳过探针 | 3 passed，含 ContactListener 权威碰撞事件 |
| Standard 扩展 | 25/25 completed，156.50 秒（扩展本身，不含基础 gate） |

构建仍有原有 frontend 大 chunk 提示；原生测试中的 REBOUND 函数指针恢复警告
有日志保留，未出现测试失败或跳过。Standard 精度状态为 2 passed、7 measured、
16 not_evaluated；所有场景的正确性检查通过。

## 实际覆盖与数值结果

以下均为有限探针上的最大值，不是连续区间误差上界。容量耗时包含验证开销，
不是纯积分性能或优化加速比。

| 场景 | 实际覆盖 | 结果 |
| --- | --- | --- |
| 圆轨道 1 h | 321 个时间点 | 位置 `1.0528e-8 m`，速度 `1.0096e-11 m/s`；通过原 1 cm / 1e-5 m/s 预算 |
| e=0.7 椭圆 1 h | 321 个时间点 | 位置 `3.4552e-9 m`，速度 `6.0981e-11 m/s`；通过相同预算 |
| 7 个运动 Rail 源 | 1 h、134 个时间点 | 相对独立 Taylor：位置 `0.00181657 m`，速度 `2.60706e-6 m/s`；measured |
| 128 船×32 源 | 1 d、25,216 个状态行 | 全部完成；容量正确性通过，精度未评估 |
| 128 船×8192 显示点 | 12,000 s；含探针共 8271 个时间点、1,058,688 个状态行 | 全量分批读取完成；精度未评估 |
| e=0.99 高偏心 | 1 d | 位置 `5.6611e-8 m`；measured |
| 运动源掠过夹具 | 12 h，掠过区域增加邻点 | 位置 `0.0346653 m`；measured，参数距离不是实测最近距离认证 |
| 100 圈圆轨道 | 582,851.69 s | 位置 `9.12208e-6 m`；measured |
| 10,000 圈圆轨道 | 58,285,168.79 s（约 674.60 d）、2209 点 | 位置 `0.293489 m`，速度 `0.000316383 m/s`；measured |
| 1024 船×32 源 | 1 d、201,728 个状态行 | 全部完成；容量正确性通过，精度未评估 |

10,000 圈二体的最大能量相对偏差为 `1.35434e-14`，角动量为 `6.77171e-15`；
这不替代位置误差。其参考精度差远低于实测误差。

一天的单独坐标变换对照中，平移/旋转/boost/时间基点/单位缩放的最大位置差
分别为 `4.86570e-6 / 0 / 9.69294e-6 / 0.0150239 / 9.11023e-7 m`。时间基点
为 `1e8 s`；该项测量包含可表示查询时刻及浮点推进的差异，不直接归因于单个
内核。组合变换一小时为 `0.000556455 m`。等价检查保留独立基线检查状态。

### 现用 Rail 的独立对照

读取 active Operator 配置选择的 `solar_system_de440.trk`，未生成替代品或更改
采用配置。SHA-256 为
`6d90cbb1f9468d9e2d2f5cf4d5c8206a46a8f65778c59abbe073aa582142ef0f`。
其为 CDE2TRK1 / linear-v1，28 体、8761 帧、3600 s 间隔、365 d；固定
ECLIPJ2000 / SSB / abcorr=NONE 与 2026-05-21 UTC 起点。所有输入 kernel 按
清单重新检查哈希、字节数、结构及装载顺序，使用 CSPICE N0067 对照 4096 个
时间点，合计 114,688 个体状态。

| 天体 | 最大位置误差 | 最大速度误差 |
| --- | ---: | ---: |
| Earth | 9,978.733 m | 0.00215809 m/s |
| Moon | 14,908.942 m | 0.0176958 m/s |
| Mercury | 101,515.620 m | 0.130132 m/s |
| Mimas | 1,859,321.101 m | 149.243967 m/s |

这些是实际采用的小时级线性插值相对同一 kernel 状态的误差，不能归到飞船
IAS15 积分误差，也不是候选 Hermite 的结果。未为这批新测量临时设置合格线，
全部保持 measured。加速度没有等价独立 oracle，明确 not_evaluated。

## 开放输入、浏览器与持续负载

Standard 服务以 2/10/30 Hz 各输入 10 s，实际发送 20/100/300 次请求；允许旧
预览被合并，停止输入后最新请求均完整返回。浏览器 10 Hz、10 s 实际编辑
100 次，9 个体×8192 点、12,000 s 覆盖均与 wire/编辑器一致。最后一次编辑
的首有效几何+rAF 为 476.6 ms，完整几何+rAF 为 811.0 ms。live TCP 组实际为
1 源、2 船、1024 点和非零起始时刻，两个终点均为 716.7 ms。这些是本次最后
请求的观察值，不是 p95，也不能与服务耗时相加或当成 H2 的 A/B 收益。

补充 custom profile 共 14 项，448.95 s 全部完成，10 measured、4 not_evaluated。
其中 300 s 压力为 30 Hz、2 船、7 个运动源、8192 点、12,000 s 预测时域：

- 实际发送 **9000/9000** 次编辑，运行 **300.070 s**。完成 3653 个请求，
  5337 个旧请求被 superseded，另有 10 个受上下文失效影响的 stale 请求；
  不能把允许淘汰的旧预览都算作丢失。
- 实际注入 5 次取消、5 次缓存/上下文失效、5 次所属 worker 终止、4 次慢
  消费者扰动。最终 correctness passed、errors 为空；最后请求首有效服务
  结果 57.335 ms、完整服务结果 98.850 ms（从计划发送时刻计算）。
- 自然 GC，61 个资源采样点。父进程 RSS 约 46.64–148.08 MiB，末次约
  148.08 MiB；缓存最大约 31.26 MiB，队列深度最大 2，父进程 FD 最大 11。
  整个所属进程组 RSS 峰值 224100 KiB。保留启动到稳态的增长，不声称零增长
  或仅凭五分钟证明无泄漏。

浏览器/live 组另外实际执行 WebSocket 重连；上述服务 soak 没有浏览器或 TCP
重连，也不覆盖长期 Jolt 生命周期。

## 保留的失败与修复

1. 最早定向测试为 59 passed / 4 failed：旧 P4 清理接口调用不存在、可选
   相位 None 被当成数值、缓存 tuple/JSON list 身份不一致。修复后短诊断
   66 passed；最终所有新增 74 项进入完整门禁。
2. 真实旧版 Rail 省略 `units.time`。验证器现在只对 CDE2TRK1 使用已存在的
   `sample_dt_seconds/duration_seconds` 合同推定秒，并记录来源；显式错误
   单位或新版缺单位仍拒绝。没有修改实际采用数据。
3. 首轮公开 Standard 为 24 completed / 1 failed：128 船密集输出超过一次
   C ABI 采样允许的 262144 个体×时间行。仅修测试驱动，按体数分块读取同一
   sealed window；不减少样本、不改变传播、不扩大原生限制。新增跨上限实测
   回归，最终完整门禁与 25 项 Standard 复跑通过。第一份失败报告没有覆盖。

## 证据位置与下一步边界

本机证据根为：

```text
D:\Code\cde2_runtime\temp\reports\orbital-validation-implementation-20261013-042200
```

该目录包含 `validation-first.log`、`validation-second.log`、`smoke-first/`、
`doctor.log`、`doctor-after-build.log`、`build.log`、`full-standard.log`、
`full-standard-final.log`、`extended-profile.json`、`extended-first.log`、
`extended-first/report.html`、`extended-first/report.json` 及原始分项证据。
`preserved-work-hashes.json` 记录已有 groups/native/flight core/REBOUND/H3
代码与测试的摘要，与本轮开始时一致。

冻结 Standard 的失败与最终报告分别位于同一外部 reports 根下：

```text
orbital-validation-standard-20261013T071331Z-aefcccb9/report.html
orbital-validation-standard-20261013T072425Z-ed818c98/report.html
```

每份报告同目录的 JSON、分项 request/result、原始 JSONL 和日志可审计。
最终 Standard HTML 的 8 个内嵌 SVG 已解析检查，确认不依赖外部脚本，且显式
显示完整执行与 `All-case accuracy certified: False`。

**尚未执行完整 Nightly、2 小时 soak，以及 30/365 天运动源飞船的独立 Taylor
对照。** 365 天现用 Rail 的 CSPICE 查值和 674.6 天静态二体传播不能替代它们。
也没有进行优化 A/B 性能采用测试、加速度精度认证或 Jolt 长时压力认证。

下一轮应先定义不同天体/用途的误差预算，围绕现用小时级 linear Rail 的节点
密度和插值策略设计受控候选，保留本轮实际采用数据作基线；其次完成 Nightly
资源与长期运动源误差画像，再用分层数据选择 Dashboard 或原生引力优化。
这些是后续研究顺序，不表示本轮已更换默认 Rail、积分器或启用 H3。
