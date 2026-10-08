# CDE2 Web

CDE2 Web 是 CDE2 浏览器 Dashboard 与本地轨道/物理运行时的 Windows +
WSL2 开发工作区。项目包含 Vue 3/Three.js 可视化界面、REBOUND 轨道传播、
Jolt 原生碰撞链，以及基于 vendored REBOUND IAS15 的原生机动规划与执行。

## 运行模型

- Windows checkout 和 Git for Windows 是源码权威；WSL 负责 Linux 依赖、
  原生构建、测试和可变 Linux 状态。
- 根级 [`cde2.ps1`](cde2.ps1) 是唯一面向协作者的 Windows 入口。机器环境
  仍按文档手工安装，不提供顶层 `setup` 或 `install` 命令。
- 构建成功后，会把内容寻址的不可变可运行版本发布到 checkout 之外。默认
  安装根是同级 `cde2_runtime`；对当前 checkout 即
  `D:\Code\cde2_runtime`。
- `start` 运行已安装的不可变版本，不直接运行可变源码。构建产物、缓存、
  日志、下载的 runtime 和 secret 都不属于源码树。
- 前端 production assets 随不可变安装发布；项目不再维护 tracked
  `static/` 构建输出，也不存在 `build -UpdateStatic` 流程。

## 公共工作流

在仓库根目录使用 Windows PowerShell 执行：

```powershell
.\cde2.ps1 doctor
.\cde2.ps1 build
.\cde2.ps1 test
.\cde2.ps1 start
.\cde2.ps1 stop
.\cde2.ps1 package
```

| 命令 | 合同 |
|---|---|
| `doctor` | 检查并报告 Windows、WSL、Conda、依赖、安装记录和端口状态；即使项目环境尚未创建也能运行。 |
| `build` | 检查并编译第一方代码，构建 Release JoltConsumer 和原生机动运行时，再安装不可变可运行版本；不运行测试，也不修改 tracked source。 |
| `test` | 要求存在与当前源码匹配的 build，并执行完整 release gate；`test -Quick` 仅用于编辑循环中的快速检查。 |
| `start` | 启动已安装的 Operator、Dashboard、REBOUND JSONL 链和独立 Jolt binary 演示链，等待全部就绪，并保持前台以清理本次拥有的进程。 |
| `stop` | 幂等停止能够证明属于当前 checkout/run 的进程；不会强杀未知端口占用者。 |
| `package` | 仅在干净且精确位于一个 SemVer tag 的 checkout 上重新构建、测试，并生成确定性的本地源码 release；不会上传远端。 |

原生机动支持多段脉冲、连续推力与方向曲线、未来时刻修改和方案保存，
并提供可接入 KSP 式轨道手柄的节点编辑接口。地球轨道示例与操作说明见
[原生机动](docs/native-maneuvers.md)。

日常操作请阅读[快速开始](QUICKSTART_zh-CN.md)，机器和依赖准备请阅读
[Windows + WSL2 手工安装](docs/windows-wsl-install.md)。

## 目录导航

| 路径 | 归属 |
|---|---|
| `src/cde2/` | 第一方 Python Dashboard、Operator、数据流、运行时辅助代码和 原生机动 |
| `src/frontend/` | 第一方 Vue 3、TypeScript、Pinia 和 Three.js 前端 |
| `src/native/` | 第一方原生集成代码，包括 JoltConsumer |
| `third_party/` | vendored REBOUND、REBOUNDx 和 Jolt 源码，上游星历 authority |
| `tests/` | 单元、集成、合同、原生、Windows 和前端测试 |
| `examples/` | 受版本控制、可复用的输入与回放 fixture |
| `resources/` | 受版本控制的第一方参考数据和元数据 |
| `config/` | 可复现的环境规格与精确平台 lock |
| `tools/` | 构建、WSL、运行时、发布、星历和场景工具 |
| `temp/` | ignored、可丢弃的下载、生成数据、日志和缓存 |
| `docs/` | 详细安装、构建测试、运行、发布和架构文档 |

第一方实现统一放在 `src/`，外部组件放在 `third_party/`，验证代码放在
`tests/`。不得在仓库根目录重新引入第一方模块、测试、生成的前端资源或
原生构建树。

## 星历数据合同

| 类别 | 位置 | 源码与发布状态 |
|---|---|---|
| 上游原始 kernel | `third_party/ephemeris/kernels/` | 本机文件、ignored、只读，并按 tracked kernel manifest 校验；不得提交或打包 |
| Kernel manifest 与上游归属信息 | `third_party/ephemeris/` | 受版本控制的源码元数据 |
| 第一方天体常量与参考元数据 | `resources/ephemeris/` | 受版本控制的源码数据 |
| 下载缓存、生成的 JSON/REBOUND、候选 Rail 与测试缓存 | `temp/ephemeris/` | ignored 且可重建 |
| 正式采用的 Rail 输入 | 逻辑 `data/rails/`（物理 `<DataRoot>/rails/`） | streamer/Jolt 的持久用户/机器数据；不得提交或打包 |

在已安装版本中，逻辑 `temp/ephemeris/` 默认映射到
`<InstallRoot>\temp\ephemeris\`；用户持久数据继续独立保存在
`<InstallRoot>\data\`。转换动作只生成可重建候选；显式采用动作先验证候选，
再原子提升到 `data/rails/`，成功后才更新 streamer/Jolt 配置。

## 文档

- [日常快速开始](QUICKSTART_zh-CN.md)
- [Windows + WSL2 手工安装](docs/windows-wsl-install.md)
- [构建与测试合同](docs/build-test.md)
- [运行时与协议](docs/runtime-protocol.md)
- [轨道力学优化 P0–P6 收尾报告](docs/orbital-mechanics-optimization-report.md)
- [星历 raw、metadata 与 cache 合同](third_party/ephemeris/README.md)
- [本地源码发布](docs/source-release.md)
- [Windows/WSL 开发边界](docs/wsl_development.md)
- [English README](README.md)
