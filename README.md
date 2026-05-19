# CDE2 项目文档 - REBOUND → JoltPhysics 二进制桥接

## 项目概述

将 REBOUND (N体引力积分器) 的粒子轨迹通过紧凑二进制协议流式传输到 JoltPhysics (刚体物理引擎)，
驱动运动学刚体实现跨引擎碰撞检测与物理仿真。

```
REBOUND (Python)    ──Binary TCP──→   JoltConsumer (C++)    ──MoveKinematic──→   JoltPhysics
    N体引力积分                         协议解析/刚体创建                          碰撞检测/物理
```

## 目录结构

```
CDE2/
├── rebound-main/                    # REBOUND v4.6.0 源码 (C + Python)
├── reboundx-main/                   # REBOUNDx v4.6.1 扩展力场
├── JoltPhysics-master/              # JoltPhysics (C++17)
│   ├── Build/                       # CMake 构建配置 + CMakeLists.txt
│   └── JoltConsumer/                # ★ C++ TCP 消费者程序
│       ├── JoltConsumer.cpp
│       └── JoltConsumer.cmake
├── build/                           # CMake 构建输出 (VS 2026)
│   └── Debug/JoltConsumer.exe       # ★ 编译产物
│
├── rebound_to_jolt.py               # 原版 JSONL 流输出器 (参考)
├── rebound_binary_stream.py         # ★ 二进制协议流输出器
├── rebound_ephemeris.py             # ★ REBOUND 大质量体轨道预计算/碰撞预警缓存
├── test_collision.py                # ★ 碰撞测试脚本 (支持 JSONL + 二进制)
├── test_binary_protocol.py          # ★ 二进制协议验证 (673项测试)
├── test_e2e_tcp.py                  # ★ 端到端 TCP 集成测试
├── rebound_unreal_bridge.py         # ★ UE/UnrealJolt 双向闭环 JSONL 服务端
├── test_rebound_unreal_bridge.py    # ★ 双向桥协议测试
├── test_rebound_unreal_bridge_tcp.py # ★ 双向桥 TCP 模拟 UE 测试
└── .conda/                          # conda Python 3.11 环境
```

## 二进制协议: rebound.jolt.kinematic.binary.v1

### 帧类型

| 帧类型 | Magic (LE) | 触发时机 | 内容 |
|---|---|---|---|
| `create_bodies` | `0x4A4F4C42` | 初始一次 | 刚体声明: 名称, 半径, 质量 |
| `snapshot` | `0x4A4F4C53` | 每时间步 | 运动状态: 位置(xyz), 速度(vxvyvz) |
| `end` | `0x4A4F4C45` | 结束时 | 仿真结束标记 |

### 帧结构

```
create_bodies:
  [u32 magic] [u32 n_bodies]
  ×n [u16 name_len] [f32 radius] [f32 mass] [utf8_name...]
  帧头 8B + Σ(10B + name_len)

snapshot:
  [u32 magic] [f64 time] [u32 n_bodies]
  ×n [u32 body_index] [f32 x,y,z] [f32 vx,vy,vz]
  帧头 16B + n×28B

end:
  [u32 magic] [f64 time]
  总计 12B
```

- 所有整型/浮点均为 **little-endian** (x86/ARM 原生字节序)
- body_index 指 create_bodies 中的创建顺序，C++ 端据此查表映射到 BodyID

### 与 JSONL 的性能对比

| 指标 | JSONL (原版) | Binary (新版) |
|---|---|---|
| 1000粒子帧大小 | ~300 KB | ~28 KB |
| 序列化方式 | `json.dumps` 嵌套 dict | `struct.pack` 连续内存 |
| C++ 解析 | 需要 JSON 库 | `reinterpret_cast` 零拷贝 |
| 内存分配 | 每帧大量临时对象 | 几乎零分配 |

## 安装与构建

### Python 环境

```powershell
# REBOUND (必须先装)
cd rebound-main; pip install -e .

# REBOUNDx 扩展 (可选)
cd reboundx-main; pip install -e .
```

### C++ JoltConsumer (CMake + MSVC)

```powershell
# 配置 (Visual Studio 2026 BuildTools)
cmake -S JoltPhysics-master\Build -B temp\build\jolt-consumer -G "Visual Studio 18 2026"
# 或 VS 2022:
cmake -S JoltPhysics-master\Build -B temp\build\jolt-consumer -G "Visual Studio 17 2022" -A x64

# 编译 JoltConsumer
.\scripts\build_jolt_consumer.ps1 -Config Debug
# 或 Release:
.\scripts\build_jolt_consumer.ps1 -Config Release
```

## 使用方式

### 方式 1: TCP 实时流

```powershell
# 终端1 - 启动 C++ 消费者 (TCP 服务器)
.\temp\build\jolt-consumer\Debug\JoltConsumer.exe --port 7777

# 终端2 - Python 发送二进制流
python rebound_binary_stream.py --mode tcp --t-end 20 --dt-out 0.0167
```

### 方式 2: 文件输出

```powershell
# 生成二进制文件
python rebound_binary_stream.py --mode file --output temp\streams\sim.bin --t-end 50

# 事后消费
# (将 sim.bin 通过 TCP 发送到 JoltConsumer)
python -c "
import socket; s=socket.create_connection(('127.0.0.1',7777))
s.sendall(open('temp/streams/sim.bin','rb').read()); s.close()
"
```

### 方式 3: 碰撞测试

```powershell
# 同时输出 JSONL + 二进制
python test_collision.py --scenario two_groups --n 20 --t-end 10 --binary

# 输出:
#   temp/test-output/collision_test_rebound.jsonl  - REBOUND 原生帧
#   temp/test-output/collision_test_jolt.jsonl     - Jolt JSONL 流
#   temp/test-output/collision_test_jolt.bin       - Jolt 二进制流
```

### 方式 4: UE5 / UnrealJolt 双向闭环

```powershell
# 终端1 - 启动 CDE2/REBOUND 侧闭环服务
python rebound_unreal_bridge.py --host 127.0.0.1 --port 7788 --engine rebound --integrator ias15

# 终端2 - 启动 UE 项目，启用 UnrealJolt + CDE2ReboundUnrealJolt 插件
# 给需要接管的 Actor 添加 UReboundOrbitalBodyComponent。
```

### 方式 5: 预计算大质量体轨道缓存

当场景是少量 `ReboundMassKg > 0` 的星球/恒星影响大量 `ReboundMassKg = 0` 的游戏物体时，可以先用 REBOUND 预积分星球轨道，再让运行时 bridge 直接查表。

输入文件使用与 UE bridge 相同的 `post_jolt_state` JSON 结构；只有 `mass_kg > 0` 的 body 会进入缓存。建议给大质量体提供 `radius_cm` 或 `collision_radius_cm`，用于预测窗口内的碰撞预警。

```powershell
# 预计算 500 年，每 1 天采样一次
python rebound_ephemeris.py `
  --input temp\ephemeris\initial_massive_bodies.json `
  --output temp\ephemeris\solar_500y.eph `
  --duration-years 500 `
  --sample-dt-days 1 `
  --integrator ias15 `
  --softening-cm 1000

# 运行时从缓存采样星球轨道
python rebound_unreal_bridge.py `
  --engine ephemeris `
  --ephemeris-cache temp\ephemeris\solar_500y.eph `
  --softening-cm 1000
```

如果预计算范围内任意两个大质量体的距离小于 `radius_cm` 之和，脚本会打印 `WARNING`，并把事件写入缓存元数据；bridge 加载该缓存时也会再次提示。预警表示这段预测轨迹在该时间点之后不再适合作为“无碰撞星体轨道表”直接使用，应修正初始条件、改变碰撞/合并策略，或从碰撞后状态重新生成缓存。

闭环数据流:

```text
UE Actor / UnrealJolt dynamic body
  -> post-Jolt state JSONL
  -> rebound_unreal_bridge.py
  -> persistent REBOUND Simulation sync + integrate
  -> REBOUND-authored position / velocity / acceleration
  -> UE corrects Jolt body state and applies orbital acceleration
  -> UnrealJolt collision / transform write-back
```

这条路线用于让 UnrealJolt/Jolt 接管目标实体的刚体物理，并让 REBOUND 侧根据碰撞扰动后的状态继续进行长期轨道积分；它不是全引擎级替换 Chaos。

质量语义:

- `MassKg`: Jolt 惯性质量，用于创建动态刚体和 `F = m*a`。
- `ReboundMassKg`: REBOUND 引力源质量，作为 JSON `mass_kg` 发给 Python。
- 太空游戏中，星球/恒星设置正的 `ReboundMassKg`；飞船、弹体、碎片等大量物体设置 `ReboundMassKg = 0` 且保留非零 `MassKg`，这样它们受星球引力但不产生引力。
- 大规模混合场景默认使用 `--massless-mode auto`：当 `ReboundMassKg = 0` 的普通物体数量达到阈值时，REBOUND 只权威积分有引力质量的星球/轨道源，普通物体只接收这些 REBOUND 权威源产生的加速度，避免把 10000+ 个物体全部放进 REBOUND test-particle 积分。
- 少数需要长期轨道精确回写的无质量对象（如关键飞船/探针）可在 UE 组件中启用 `bReboundAuthoritativeWhenMassless`；Python 端会把它们作为 REBOUND test particles 精确积分并返回位置/速度。

## CLI 参数参考

### rebound_binary_stream.py

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--input` | — | REBOUND SimulationArchive/bin 输入文件 |
| `--t-end` | 20.0 | 仿真结束时间 |
| `--dt-out` | 1/60 | 输出步长 (60 FPS) |
| `--position-scale` | 1.0 | REBOUND→Jolt 坐标缩放 |
| `--radius-scale` | 1.0 | 粒子半径缩放 |
| `--default-radius` | 0.02 | 粒子 r=0 时的默认半径 |
| `--realtime` | off | 实时模式 (sleep 同步) |
| `--mode` | tcp | 输出模式: tcp / file |
| `--host` | 127.0.0.1 | TCP 目标主机 |
| `--port` | 7777 | TCP 目标端口 |
| `--output` | temp/streams/trajectory.bin | file 模式输出路径 |

### test_collision.py

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--scenario` | two_groups | 场景: two_groups / crossing |
| `--n` | 10 | 粒子数量 |
| `--seed` | 42 | 随机种子 |
| `--t-end` | 10.0 | 仿真结束时间 |
| `--dt-out` | 0.2 | 输出步长 |
| `--output-prefix` | temp/test-output/collision_test | 输出文件前缀 |
| `--binary` | off | 额外输出二进制流 |

### JoltConsumer.exe

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--port` | 7777 | TCP 监听端口 |
| `--time-scale` | 1.0 | 仿真时间倍率 |

### rebound_unreal_bridge.py

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--host` | 127.0.0.1 | TCP 监听地址 |
| `--port` | 7788 | TCP 监听端口 |
| `--engine` | rebound | 轨道引擎: `rebound` 持久 Simulation / `direct` 瞬时加速度调试 |
| `--ephemeris-cache` | — | `--engine ephemeris` 使用的预计算轨道缓存 |
| `--integrator` | ias15 | REBOUND 积分器 |
| `--gravity` | basic | REBOUND gravity module |
| `--default-dt` | 1/60 | packet 未提供 fixed_dt 时的步长 |
| `--gravity-constant` | 6.67430e-5 | `cm^3 kg^-1 s^-2` 单位下的引力常数 |
| `--gravity-scale` | 1.0 | 游戏尺度引力倍率 |
| `--softening-cm` | 1.0 | 引力软化距离 |
| `--massless-mode` | auto | `rebound`=所有零引力质量对象都作为 REBOUND test particles；`source-only`=只用 REBOUND 积分有引力质量/显式跟踪对象，其他零质量对象只接收加速度；`auto`=超过阈值自动切换 |
| `--source-only-threshold` | 1000 | `auto` 模式下触发 source-only 的未跟踪零质量对象数量 |
| `--response-state` | auto | 响应中返回哪些对象的 REBOUND 位置/速度：`all` / `tracked` / `massive` / `none` / `auto` |

### rebound_ephemeris.py

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--input` | 必填 | 初始 body JSON；只缓存 `mass_kg > 0` 的大质量体 |
| `--output` | temp/ephemeris/rebound_sources.eph | 输出轨道缓存 |
| `--duration-years` | 500 | 预测时长，单位 Julian year |
| `--sample-dt-days` | 1 | 缓存采样间隔；运行时用 Hermite 插值 |
| `--integrator` | ias15 | 预计算使用的 REBOUND 积分器 |
| `--gravity-constant` | 6.67430e-5 | `cm^3 kg^-1 s^-2` 单位下的引力常数 |
| `--softening-cm` | 1.0 | 引力软化距离 |
| `--default-radius-cm` | 0 | 输入未提供半径时的碰撞预警半径 |
| `--collision-margin-cm` | 0 | 额外碰撞预警安全边界 |

## 测试

```powershell
# 二进制协议验证 (673项测试)
python test_binary_protocol.py

# TCP 端到端集成测试
python test_e2e_tcp.py

# UE/UnrealJolt 双向桥协议测试
python test_rebound_unreal_bridge.py

# 启动 Python 服务端并模拟 UE 客户端，验证双向 TCP 传输
python test_rebound_unreal_bridge_tcp.py

# REBOUND 单元测试
cd rebound-main; python -m pytest rebound\tests\

# REBOUNDx 单元测试
cd reboundx-main; python -m pytest reboundx\test\
```

## 数据流全景

```
test_collision.py  ─┬─→ *_rebound.jsonl  (REBOUND 原生帧 + 碰撞日志)
                    ├─→ *_jolt.jsonl      (Jolt JSONL 流)
                    └─→ *_jolt.bin        (Jolt 二进制流) ─┐
                                                            │
rebound_binary_stream.py  ─→ TCP/file 二进制 ──────────────┤
                                                            ↓
                                                    JoltConsumer.exe
                                                     ├ create_bodies → BodyCreationSettings(kinematic)
                                                     ├ snapshot → MoveKinematic(pos, quat, dt)
                                                     └ end → cleanup

JoltPhysics API:
  BodyCreationSettings(shape, RVec3, Quat, EMotionType::Kinematic, layer)
  BodyInterface::CreateAndAddBody(settings, Activate)
  BodyInterface::MoveKinematic(BodyID, targetPos, Quat::sIdentity(), deltaTime)
```

## 关键设计决策

1. **C++ 端零拷贝解析**: snapshot 帧的 28字节点阵直接 `reinterpret_cast<ParticleState*>` 读取，无需拆解 JSON
2. **body_index 而非字符串 ID**: snapshot 用 u32 索引代替 body_id 字符串，节省每粒子 ~25 字节
3. **Sink 策略模式**: Python 端通过抽象 `BinarySink` 支持 TCP/File 切换，易于扩展
4. **修复浮点累积 bug**: `stream_times` 改用 `range(n_steps)` 避免 `while t < t_end` 的二进制浮点误差导致额外帧
