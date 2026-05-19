# CDE2 使用指南

REBOUND N 体引力积分器 → JoltPhysics 刚体物理引擎的实时桥接系统。

```
REBOUND (Python)   ──轨迹流──→   JoltConsumer (C++) / UE5 插件   ──MoveKinematic──→   JoltPhysics
   引力轨道计算                       二进制协议解析 / 刚体驱动                         碰撞检测 / 物理
```

典型用途：太空游戏中星球按真实引力轨道运动，同时飞船和碎片能与之碰撞。

---

## 1. 环境

| 依赖 | 版本 | 说明 |
|---|---|---|
| Python | 3.11+ (conda) | 位于 `.conda/python.exe` |
| REBOUND | 4.6.0 | 从 `rebound-main/` editable install |
| CMake | 4.2.3+ | 构建 JoltConsumer |
| Visual Studio | 2019+ BuildTools | MSVC C++17 编译器 |

验证：

```powershell
.python\.conda\python.exe -c "import rebound; print(rebound.__version__)"
cmake --version
```

---

## 2. 构建

从工作区根目录执行，顺序不可颠倒。

### 2.1 REBOUND

```powershell
.conda\python.exe -m pip install -e rebound-main
```

验证：

```powershell
.conda\python.exe -c "import rebound; print(rebound.__version__, rebound.__file__)"
# 4.6.0 ...rebound-main\rebound\__init__.py
```

### 2.2 JoltConsumer

```powershell
# 配置（首次）
cmake -S JoltPhysics-master\Build -B out\build\jolt-consumer -G "Visual Studio 18 2026" -A x64 ^
  -DJPH_USE_DX12=OFF -DJPH_USE_VK=OFF -DJPH_USE_CPU_COMPUTE=OFF ^
  -DTARGET_UNIT_TESTS=OFF -DTARGET_HELLO_WORLD=OFF -DTARGET_PERFORMANCE_TEST=OFF ^
  -DTARGET_JOLT_CONSUMER=ON -DTARGET_SAMPLES=OFF -DTARGET_VIEWER=OFF

# 编译
cmake --build out\build\jolt-consumer --target JoltConsumer --config Debug --parallel
```

产物位于 `out\build\jolt-consumer\Debug\JoltConsumer.exe`。

VS 2022 用户将 generator 改为 `"Visual Studio 17 2022"`。

也可用封装脚本（会构建到 `temp\build\jolt-consumer\`）：

```powershell
.\scripts\build_jolt_consumer.ps1 -Config Debug
```

---

## 3. 三条数据管道

### 3.1 二进制 TCP 流（主力管道）

最高性能路线。Python 以紧凑二进制协议发送粒子轨迹，C++ 端零拷贝解析。

```
rebound_binary_stream.py  ──TCP──→  JoltConsumer.exe  ──MoveKinematic──→  JoltPhysics
```

**运行：**

```powershell
# 终端 1 — 启动 C++ 消费者
out\build\jolt-consumer\Debug\JoltConsumer.exe --port 7777

# 终端 2 — Python 发送轨迹
.conda\python.exe rebound_binary_stream.py --mode tcp --host 127.0.0.1 --port 7777 --t-end 20
```

**文件输出模式：**

```powershell
.conda\python.exe rebound_binary_stream.py --mode file --output out\test\trajectory.bin --t-end 50
```

**参数速查：**

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--t-end` | 20.0 | 仿真结束时间 |
| `--dt-out` | 1/60 | 输出步长（60 FPS） |
| `--position-scale` | 1.0 | REBOUND 坐标到 Jolt 坐标的缩放 |
| `--radius-scale` | 1.0 | 粒子半径缩放 |
| `--default-radius` | 0.02 | 粒子无半径时的默认值 |
| `--realtime` | off | 实时模式（sleep 同步墙钟） |
| `--time-scale` | 1.0 | 实时模式下每秒墙钟 = N 秒仿真 |
| `--mode` | tcp | 输出模式：tcp / file |
| `--input` | — | 加载 REBOUND SimulationArchive 文件 |
| `--integrator` | ias15 | 覆盖积分器（ias15/whfast/leapfrog） |

### 3.2 JSONL 流（参考实现）

文本格式，方便调试和日志。

```
rebound_to_jolt.py  ──stdout/file/TCP/UDP──→  外部消费者
```

```powershell
# 标准输出
.conda\python.exe rebound_to_jolt.py --mode stdout --t-end 10

# 写文件
.conda\python.exe rebound_to_jolt.py --mode file --output out\test\stream.jsonl

# TCP
.conda\python.exe rebound_to_jolt.py --mode tcp --host 127.0.0.1 --port 7777

# UDP
.conda\python.exe rebound_to_jolt.py --mode udp --host 127.0.0.1 --port 7777
```

### 3.3 UE5 双向闭环（最复杂）

与 Unreal Engine 5 + UnrealJolt 插件双向通信。Python 端运行 TCP 服务端，
UE5 每帧发送碰撞后刚体状态，Python 用 REBOUND 积分后返回引力加速度。

```
UE5 Actor / UnrealJolt  ──post_jolt_state──→  rebound_unreal_bridge.py
                                                       ↓ REBOUND 积分
                                                    返回加速度 + 轨道状态
                                                       ↓
UE5 Actor  ←──accelerations──←                    Python 回写
```

**启动桥服务端：**

```powershell
# REBOUND 持久积分模式
.conda\python.exe rebound_unreal_bridge.py --host 127.0.0.1 --port 7788 --engine rebound

# 瞬时引力调试模式（不启动 REBOUND）
.conda\python.exe rebound_unreal_bridge.py --host 127.0.0.1 --port 7788 --engine direct
```

**参数速查：**

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--engine` | rebound | 轨道引擎：rebound / direct / ephemeris |
| `--ephemeris-cache` | — | ephemeris 模式的预计算缓存路径 |
| `--integrator` | ias15 | REBOUND 积分器 |
| `--gravity-constant` | 6.67430e-5 | cm³ kg⁻¹ s⁻² 单位的 G |
| `--gravity-scale` | 1.0 | 引力倍率（游戏尺度调整） |
| `--softening-cm` | 1.0 | Plummer 软化距离 |
| `--massless-mode` | auto | 零质量物体处理：rebound / source-only / auto |
| `--response-state` | auto | 响应中返回哪些物体的状态 |

**质量语义：**

- `ReboundMassKg > 0`：星球/恒星，产生引力
- `ReboundMassKg = 0`：飞船/碎片，只受引力不产生引力

UE5 侧需要在 Actor 上挂载 `UReboundOrbitalBodyComponent`，设置质量和引力质量。

---

## 4. 星历预计算

`rebound_ephemeris.py` 将少量大质量天体的 REBOUND 轨道预积分为二进制缓存，
运行时由 `rebound_unreal_bridge.py --engine ephemeris` 查表使用，避免实时积分。

**预计算：**

```powershell
# 准备输入 JSON（包含大质量天体的初始状态）
.conda\python.exe rebound_ephemeris.py ^
  --input temp\ephemeris\initial_massive_bodies.json ^
  --output temp\ephemeris\solar_500y.eph ^
  --duration-years 500 ^
  --sample-dt-days 1 ^
  --integrator ias15 ^
  --softening-cm 1000
```

**运行时使用：**

```powershell
.conda\python.exe rebound_unreal_bridge.py --engine ephemeris --ephemeris-cache temp\ephemeris\solar_500y.eph
```

缓存包含碰撞预警：如果预计算范围内两个大质量体可能碰撞，脚本会打印 WARNING。

**参数速查：**

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--input` | 必填 | 初始状态 JSON（只缓存 `mass_kg > 0` 的天体） |
| `--output` | temp/ephemeris/... | 输出缓存路径 |
| `--duration-years` | 500 | 预测时长（Julian 年） |
| `--sample-dt-days` | 1 | 采样间隔（天） |
| `--softening-cm` | 1.0 | 引力软化距离 |
| `--collision-margin-cm` | 0 | 碰撞预警额外边界 |

---

## 5. 二进制协议

协议名：`rebound.jolt.kinematic.binary.v1`，所有字段 little-endian。

### 帧类型

| 帧 | Magic | 内容 |
|---|---|---|
| `create_bodies` | `0x4A4F4C42` | 刚体声明：名称、半径、质量 |
| `snapshot` | `0x4A4F4C53` | 每帧状态：位置 xyz、速度 xyz |
| `end` | `0x4A4F4C45` | 仿真结束 |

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
  12B
```

C++ 端 `JoltConsumer.cpp` 用 `reinterpret_cast` 零拷贝读取 snapshot 的 28 字节粒子数据。

### 性能对比

| 指标 | JSONL | Binary |
|---|---|---|
| 1000 粒子帧大小 | ~300 KB | ~28 KB |
| C++ 解析 | JSON 库 | 零拷贝 |
| 内存分配 | 每帧大量临时对象 | 几乎为零 |

---

## 6. UE5 插件

位于 `UE5Plugin/` 下有两个插件：

- **`CDE2ReboundUnrealJolt/`** — CDE2 轨道桥接插件
  - `UReboundOrbitalBodyComponent`：挂载到 Actor，配置质量/引力质量
  - `UReboundOrbitalWorldSubsystem`：全局管理
  - `FReboundLoopClient`：后台 TCP 线程

- **`REBOUNDJoltBridge/`** — JoltPhysics 集成插件

使用前需先构建 Jolt 库：

```powershell
.\scripts\prepare_ue_jolt.ps1
```

然后复制插件到 UE5 项目的 `Plugins/` 目录。

---

## 7. 测试

全部测试使用 `.conda\python.exe` 运行。

### 快速验收

```powershell
$py = ".conda\python.exe"

# 二进制协议 (673 tests)
& $py test_binary_protocol.py

# 桥协议
& $py test_rebound_unreal_bridge.py

# 桥 TCP
& $py test_rebound_unreal_bridge_tcp.py

# 星历
& $py test_rebound_ephemeris.py

# 端到端 TCP (需要 JoltConsumer.exe)
$env:CDE2_JOLT_CONSUMER = "out\build\jolt-consumer\Debug\JoltConsumer.exe"
& $py test_e2e_tcp.py
```

### 场景测试（输出到 out/test/）

```powershell
$py = ".conda\python.exe"

# 碰撞
& $py test_collision.py --scenario two_groups --n 10 --t-end 5 --binary --output-prefix out\test\collision

# 混合引力 + CR3BP
& $py test_gravity_mixed.py --t-end 5 --binary --output-prefix out\test\gravity_mixed

# 多线程/并行
& $py test_rebound_threads.py --max-n 200 --gravity-n 100 --n-workers 4
```

### 上游 REBOUND 测试

```powershell
.conda\python.exe -m pytest rebound-main\rebound\tests\ -q
```

注意：OpenMP 构建下部分高精度能量误差测试会失败，这是 REBOUND 已知行为。
CDE2 桥接验收以本节"快速验收"为准。

---

## 8. 辅助脚本

位于 `scripts/`：

| 脚本 | 用途 |
|---|---|
| `build_jolt_consumer.ps1` | 构建 JoltConsumer（到 `temp\build\`） |
| `build_all.ps1` | 一键构建 + 测试 + 打包 |
| `setup_python_env.ps1` | 创建 .venv 并安装 REBOUND |
| `run_tests.ps1` | 运行全部测试 |
| `prepare_ue_jolt.ps1` | 为 UE5 插件预编译 Jolt 库 |
| `test_cde2_unrealjolt_adapter.ps1` | 构建 UE5 临时项目验证插件编译 |
| `test_ue_plugin.ps1` | 打包验证 UE5 插件 |
| `package_source.ps1` | 打包源码分发包到 `dist/` |

---

## 9. 目录结构

```
CDE2/
├── .conda/                          conda Python 3.11 环境
├── rebound-main/                    REBOUND v4.6.0 源码
├── reboundx-main/                   REBOUNDx v4.6.1（可选）
├── JoltPhysics-master/              JoltPhysics C++ 库 + JoltConsumer
│   └── JoltConsumer/                C++ TCP 消费者源码
├── UE5Plugin/                       UE5 插件
│   ├── CDE2ReboundUnrealJolt/       CDE2 轨道桥接插件
│   └── REBOUNDJoltBridge/           JoltPhysics 集成插件
├── UnrealJolt/                      UnrealJolt 上游插件
├── scripts/                         构建/测试/打包脚本
├── out/                             编译与测试产物（gitignore）
│   ├── build/                       CMake 构建输出
│   └── test/                        测试输出
├── temp/                            运行时临时文件（gitignore）
│
├── rebound_binary_stream.py         二进制轨迹流输出器（主力）
├── rebound_to_jolt.py               JSONL 轨迹流输出器（参考）
├── rebound_unreal_bridge.py         UE5 双向桥服务端
├── rebound_ephemeris.py             星历预计算工具
│
├── test_binary_protocol.py          二进制协议验证 (673 tests)
├── test_e2e_tcp.py                  TCP 端到端集成测试
├── test_rebound_unreal_bridge.py    桥协议测试
├── test_rebound_unreal_bridge_tcp.py 桥 TCP 测试
├── test_rebound_ephemeris.py        星历测试
├── test_collision.py                碰撞场景测试
├── test_gravity_mixed.py            混合引力 + CR3BP 测试
├── test_rebound_threads.py          多线程/并行测试
└── build_with_icx.bat               Intel icx OpenMP 构建（已废弃，保留参考）
```

---

## 10. 已有文档索引

| 文件 | 内容 |
|---|---|
| `README.md` | 项目概述 + 二进制协议规范 + 原始 CLI 参考 |
| `BUILD_GUIDE.md` | 详细构建环境、OpenMP 构建与上游测试分析 |
| `SOURCE_BUILD_README.md` | 源码分发包的快速构建指南 |
