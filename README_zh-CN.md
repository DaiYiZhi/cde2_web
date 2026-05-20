# cde2_web — 实时轨道物理 Web 仪表盘

cde2_web 是 CDE2 项目的 Web 端工作区。它包含浏览器仪表盘、用于实时计算轨迹的本地 REBOUND 运行时，以及将轨迹数据流式传输到消费者的 JSONL/二进制桥接工具。

Unreal 相关的插件和桥接代码已拆分至独立仓库。请将 Unreal 工作放在 `cde2_unreal`，仪表盘、REBOUND/Jolt 流式传输、测试和 Web 可视化工作放在本仓库。

---

## 目录

- [项目简介](#项目简介)
- [数据流架构](#数据流架构)
- [目录结构](#目录结构)
- [环境准备](#环境准备)
- [快速开始](#快速开始)
- [使用方式](#使用方式)
  - [启动实时仪表盘](#启动实时仪表盘)
  - [流式传输 REBOUND 数据](#流式传输-rebound-数据)
  - [回放 JSONL 文件](#回放-jsonl-文件)
  - [生成测试输入文件](#生成测试输入文件)
  - [运行测试](#运行测试)
- [协议说明](#协议说明)
- [JoltConsumer 运行时角色](#joltconsumer-运行时角色)
- [事件与碰撞策略](#事件与碰撞策略)
- [Git 规范](#git-规范)
- [分裂工作区说明](#分裂工作区说明)

---

## 项目简介

cde2_web 是一个实时轨道物理 Web 仪表盘。REBOUND N 体模拟通过 TCP 以 JSONL 格式流式传输，aiohttp WebSocket 服务器将帧广播给浏览器，原生 JavaScript 前端渲染天体表格、3D 轨道视图和能量图表。

## 数据流架构

```text
REBOUND 输入文件 (.bin)
  -> rebound_to_jolt.py（转换为 JSONL）
  -> TCP JSONL 流
  -> dashboard.py 监听器
  -> aiohttp WebSocket 广播
  -> static/app.js（前端渲染）
  -> Canvas 3D 轨道视图 + 数据表格 + 能量图表
```

## 目录结构

```text
cde2_web/
  dashboard.py                  Web 仪表盘入口（CLI）
  server.py                     aiohttp 静态文件 + WebSocket 服务器
  data_feed.py                  数据包解析、JSONL 回放、TCP 适配器
  orbital.py                    经典轨道根数计算（无 REBOUND 依赖）
  grouping.py                   天体分组/分类辅助
  rebound_to_jolt.py            REBOUND 到 JSONL 流式转换器
  rebound_binary_stream.py      REBOUND 二进制协议流式转换器（用于 JoltConsumer）
  rebound_ephemeris.py          星历计算
  static/                       浏览器前端（无 TypeScript，无打包工具）
    app.js                      WebSocket 状态机、天体表格、3D 轨道视图、Chart.js 能量图、事件日志
    index.html                  单页面仪表盘外壳
    style.css                   仪表盘样式
    chart.umd.min.js            Chart.js 运行时
  scripts/
    create_many_body_input.py   生成可复用的 REBOUND 输入测试文件
    build_all.ps1               构建脚本
    build_jolt_consumer.ps1     JoltConsumer 构建脚本
    run_tests.ps1               测试运行脚本
    setup_python_env.ps1        Python 环境初始化
    package_source.ps1          源码打包脚本
  temp/
    inputs/many_body_100.bin    已追踪的 100 体演示输入文件
    streams/                    生成的流文件（已 gitignore）
    test-output/                测试输出（已 gitignore）
  rebound-main/                 REBOUND v4.6.0 源码（内嵌）
  reboundx-main/                REBOUNDx v4.6.1 源码（内嵌）
  JoltPhysics-master/           JoltPhysics 源码（内嵌，JoltConsumer 所需）
  .conda/                       本地 Python 运行时（已 gitignore）
  test_binary_protocol.py       二进制协议测试
  test_collision.py             碰撞场景测试
  test_e2e_tcp.py               端到端 TCP 测试
  test_gravity_mixed.py         混合引力测试
  test_rebound_ephemeris.py     星历测试
  test_rebound_threads.py       REBOUND 线程测试
```

## 环境准备

本项目使用仓库内置的 Python 运行时（Windows 环境）。

**1. 安装依赖：**

```powershell
.\.conda\python.exe -m pip install -r requirements.txt
```

`requirements.txt` 中的核心依赖：
- `aiohttp>=3.9` — 异步 HTTP/WebSocket 服务器
- `rebound>=4.0` — N 体模拟（通过内嵌源码安装）

**2. 安装内嵌的 REBOUND（编辑模式）：**

```powershell
.\.conda\python.exe -m pip install -e rebound-main
```

**3. （可选）安装 REBOUNDx：**

```powershell
.\.conda\python.exe -m pip install -e reboundx-main
```

> REBOUNDx 安装为可选项，且需要先安装 REBOUND。

**4. 验证语法：**

```powershell
.\.conda\python.exe -m py_compile dashboard.py data_feed.py orbital.py rebound_to_jolt.py rebound_binary_stream.py
```

---

## 快速开始

打开两个 PowerShell 终端，均进入本目录。

**终端 1** — 启动 Web 仪表盘并监听实时 JSONL 数据：

```powershell
.\.conda\python.exe dashboard.py --listen 127.0.0.1:7777 --port 8766
```

**终端 2** — 实时运行 REBOUND 并流式传输到仪表盘：

```powershell
.\.conda\python.exe rebound_to_jolt.py `
  --input temp\inputs\many_body_100.bin `
  --mode tcp `
  --host 127.0.0.1 `
  --port 7777 `
  --include-static-source `
  --realtime `
  --dt-out 0.1 `
  --t-end 3600
```

然后在浏览器中打开：

```
http://localhost:8766
```

页面应显示 `connected` 状态、100 个天体、实时更新的表格、加速度列、轨道根数，以及可旋转/缩放的 3D 轨道视图。

---

## 使用方式

### 启动实时仪表盘

`dashboard.py` 支持三种数据源模式：

| 参数 | 模式 | 说明 |
|---|---|---|
| `--listen <host:port>` | TCP 监听模式 | 作为 TCP 服务器等待 `rebound_to_jolt.py` 连接 |
| `--connect <host:port>` | TCP 客户端模式 | 主动连接到外部 TCP JSONL 数据源 |
| `--replay <file.jsonl>` | 文件回放模式 | 回放本地 JSONL 文件 |

通用参数：

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--port <number>` | `8765` | Web 服务器监听端口 |
| `--speed <float>` | `1.0` | 回放速度倍率（仅回放模式） |

### 流式传输 REBOUND 数据

`rebound_to_jolt.py` 将 REBOUND 模拟转换为 JSONL 流。

**完整参数说明：**

| 参数 | 说明 |
|---|---|
| `--input <path>` | REBOUND 二进制输入文件（`.bin`） |
| `--mode tcp` | 输出模式，目前支持 `tcp` |
| `--host <addr>` | TCP 目标地址 |
| `--port <number>` | TCP 目标端口 |
| `--include-static-source` | 在帧中包含静态源数据 |
| `--realtime` | 实时模式（按模拟时间间隔发送） |
| `--dt-out <seconds>` | 输出帧间隔（模拟秒） |
| `--t-end <seconds>` | 模拟结束时间 |

**示例 — 发送到远程服务器：**

```powershell
.\.conda\python.exe rebound_to_jolt.py `
  --input temp\inputs\many_body_100.bin `
  --mode tcp `
  --host 192.168.1.100 `
  --port 7777 `
  --realtime `
  --dt-out 0.05 `
  --t-end 600
```

### 回放 JSONL 文件

**第一步：生成测试 JSONL 数据**

```powershell
.\.conda\python.exe test_collision.py `
  --scenario two_groups `
  --n 100 `
  --t-end 20 `
  --dt-out 0.05 `
  --output-prefix temp\test-output\collision_100
```

此命令会生成两个文件：
- `temp\test-output\collision_100_jolt.jsonl` — Jolt 格式，**仪表盘专用**
- `temp\test-output\collision_100_rebound.jsonl` — REBOUND 原始格式，非仪表盘协议

> **重要：** 回放时请使用 `*_jolt.jsonl` 文件，不要使用 `*_rebound.jsonl`。

**第二步：回放**

```powershell
# 1 倍速回放
.\.conda\python.exe dashboard.py `
  --replay temp\test-output\collision_100_jolt.jsonl `
  --speed 1 `
  --port 8766

# 2 倍速回放
.\.conda\python.exe dashboard.py `
  --replay temp\test-output\collision_100_jolt.jsonl `
  --speed 2 `
  --port 8766
```

### 生成测试输入文件

```powershell
.\.conda\python.exe scripts\create_many_body_input.py `
  --output temp\inputs\many_body_100.bin `
  --n-bodies 100 `
  --seed 42
```

生成的文件是 REBOUND 二进制/SimulationArchive 格式，可被 `rebound_to_jolt.py --input` 使用。

### 运行测试

```powershell
# 二进制协议测试
.\.conda\python.exe test_binary_protocol.py

# 碰撞场景测试
.\.conda\python.exe test_collision.py --scenario two_groups --n 10 --t-end 1 --dt-out 0.2

# 或使用脚本
.\.conda\python.exe scripts\run_tests.ps1
```

---

## 协议说明

### JSONL 协议：`rebound.jolt.kinematic.v1`

用于 `rebound_to_jolt.py` 和 Web 仪表盘之间的通信。

帧类型：

| 类型 | 用途 |
|---|---|
| `create_bodies` | 初始天体元数据：名称、源索引、质量、形状半径 |
| `snapshot` | 每帧位置、速度、质量，可选加速度 |
| `end` | 流结束标记 |

### 二进制协议：`rebound.jolt.kinematic.binary.v1`

用于 `rebound_binary_stream.py` 和 C++ `JoltConsumer` 之间的通信。当前仪表盘可以直接连接 JSONL 进行可视化，但计划中的碰撞/事件运行时需要 JoltConsumer 或后续的 Jolt 驱动消费者。

---

## JoltConsumer 运行时角色

JoltConsumer 是项目规划的交会和对接架构的必要组件。它负责接收 REBOUND 轨迹，创建/更新 Jolt 球体或触发体积，并利用 Jolt 碰撞输出来触发接近、交会、碰撞和对接场景事件。

预期流程：

```text
REBOUND 轨迹流
  -> JoltConsumer
  -> Jolt 球体 / 触发体积
  -> 碰撞或接近事件
  -> 仪表盘事件流
  -> 交会/对接场景
```

---

## 事件与碰撞策略

物理接触事件必须由 Jolt 碰撞输出触发。

规则：
- REBOUND 负责计算轨迹，不是碰撞触发事件的生产权威。
- Jolt 是事件触发的权威接触/碰撞检测器。
- 仪表盘事件日志应使用 Jolt 原生或 Jolt 派生的事件数据包。
- 不要从前端距离检查、轨道交叉或表格状态推断生产碰撞事件。
- `test_collision.py` 的碰撞日志是有效的测试装置，不是生产事件权威。

---

## Git 规范

本仓库根目录是一个标准的 git 仓库。

**已追踪的文件：**
- 仪表盘源码和静态资源
- 桥接/运行时脚本
- REBOUND/Jolt 源码树
- `temp/inputs/` 可复用的输入测试文件

**已忽略的文件：**
- `.conda/` — 本地 Python 运行时
- `temp/streams/` — 生成的流文件
- `temp/test-output/` — 测试输出
- 构建产物、Python 缓存、原生二进制和临时日志

---

## 分裂工作区说明

本工作区是 CDE2 分裂工作区的一部分：

| 工作区 | 用途 |
|---|---|
| `cde2_web` | Web 仪表盘、实时 REBOUND 流式传输器、可复用物理测试 |
| `cde2_unreal` | Unreal 引擎插件、桥接代码和 UE 集成工作 |
| `CDE2_SourceBuild` | 源码构建工作区，与本项目分开管理 |

> 请勿在本仓库中添加 Unreal 相关文件。
