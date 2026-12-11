# `sim_core` 万级多体引力并行仿真内核架构与分阶段实施计划

> **适用对象**：本计划供后续具体实现（包括交由 GPT 逐阶段补全）严格执行。  
> **当前最高优先级（三大主线，先把底座打牢）**：
> 1. **轨道计算**：C++20 全核并行多体引力积分（支撑 **10,000+ 机动目标**、真实变质量推力、Rail / 动态大天体引力、对标 REBOUND IAS15 精度）。
> 2. **碰撞计算**：进程内并行宽相（LBVH）+ FP64 连续扫掠窄相（实体-实体、实体-行星、防 10 km/s+ 高速穿模），不依赖外部物理子进程同步管道。
> 3. **进程通信**：保持 **Web Dashboard 兼容**（`create_bodies` + `CDE2KIN1` 二进制帧 + 显示名册上限/LOD），消除高频文本 JSONL 全量广播与多进程来回 pickle/管道阻塞；**Godot 暂不启用，不要改动 `src/frontend/godot/`**。
>
> **后续战斗扩展方向（已定型、暂不提前开发，预留接口即可）**：
> - **弹幕块**：作为**无动力几何体**（纯引力弹道、不改变自身轨道，如随时间线性膨胀的球体或沿弹道轴向伸展的胶囊体），先计算几何体整体与目标是否相交，相交后再在内核外部按空间密度与概率公式结算命中发数。
> - **飞船子系统、武器、装甲与毁伤模块**：完全与 `sim_core` 解耦，仅通过只读 SoA 快照、边界命令缓冲（`CommandBuffer`）和确定性事件流（`EventStream`）交互。

---

## 1. 已搭建完成并实测通过的骨架与性能基线

以下文件已经落地并完成编译与验证（零侵入原有 `flight_core`、`JoltConsumer`、Web 前端与测试）：

### 1.1 C++20 内核骨架（`src/native/sim_core/`）

| 文件 | 职责 |
|---|---|
| `src/native/sim_core/CMakeLists.txt` | 独立 CMake 构建目标 `cde2_sim_core`（共享库，`-fno-fast-math -ffp-contract=off` 严格 IEEE-754）与 `cde2_sim_core_bench` |
| `src/native/sim_core/include/cde2_sim/types.h` | 代际 64 位 `EntityId`（`index + generation`）、`Vec3d`/`Quatd`、`SimConfig`、`StepStats`、`IntegratorKind`、`SimError` |
| `src/native/sim_core/include/cde2_sim/thread_pool.h` / `src/thread_pool.cpp` | 实例独占的全核心原子任务窃取线程池（无全局单例、无 4 线程硬上限、无 `fork` UB、单线程/嵌套调用严格按 `chunk` 切片） |
| `src/native/sim_core/include/cde2_sim/entity_table.h` / `src/entity_table.cpp` | Sparse-Set + 64B 对齐 SoA 实体表；`O(1)` spawn / swap-and-pop despawn（绝不重置存活实体步长 `dt_s`）；含只读帧初快照 `prev_x/y/z/vx/vy/vz/ax/ay/az` |
| `src/native/sim_core/include/cde2_sim/gravity_field.h` / `src/gravity_field.cpp` | 只读无锁引力场抽象：`AnalyticGravityField`、`RailAsset`（RAII `mmap` 只读映射）与 `RailGravityField`；L1 驻留 `GravitySourcesSoA` 与 SIMD 友好 `compute_gravity_soa` |
| `src/native/sim_core/include/cde2_sim/controller.h` / `src/controller.cpp` | POD 控制器池 `ControllerStore`（`Coast` / `ExternalThrust` / `OpenLoopPlan` / `ClosedLoopGuidance` 含 3D ProNav、APN、Pursuit、Brake）与无锁只读 `TargetSnapshotView` |
| `src/native/sim_core/include/cde2_sim/commands.h` | 帧边界双缓冲 `CommandBuffer` 与确定性排序 `EventStream` |
| `src/native/sim_core/include/cde2_sim/integrator.h` / `src/integrator.cpp` | `ParallelIntegrator`：64 实体向量化 DOPRI5(4) 同步快路径（全 tick 共享 6 个引力场采样）+ 个体自适应多子步回退 + `propagate_single_trajectory` |
| `src/native/sim_core/include/cde2_sim/spatial_query.h` / `src/spatial_query.cpp` | FP64 解析扫掠球最近距离 `swept_sphere_cpa_fp64`、`SpatialIndex` 并行实体接触 / 行星撞击 / 扫掠包络查询 |
| `src/native/sim_core/include/cde2_sim/world.h` / `src/world.cpp` | `SimWorld` 5 阶段确定性单步（命令应用 -> 帧初快照与引力端点 -> 并行多速率积分 -> 事件确定性排序 -> 空间索引重建）+ 并行 `predict_batch` |
| `src/native/sim_core/include/cde2_sim/abi.h` / `src/abi.cpp` | 版本化纯 C ABI v1（不透明句柄、零拷贝只读 `Cde2SoAView`、`cde2_sim_pack_kinematics`、`cde2_sim_query_salvos`） |
| `src/native/sim_core/tests/sim_core_bench.cpp` | Kepler 整圈精度测试、Spawn/Despawn + ProNav + 扫掠 CPA + `predict_batch` 测试、C ABI 冒烟测试、10,000 机动目标 × 32 引力源多线程基准 |

### 1.2 薄 Python 绑定与 Web 兼容桥（`src/cde2/sim_core/`）

| 文件 | 职责 |
|---|---|
| `src/cde2/sim_core/__init__.py` | 导出公共绑定符号 |
| `src/cde2/sim_core/bindings.py` | `SimCoreWorld`、`view_soa()`（零拷贝只读 NumPy 视图）、`pack_kinematics()`、`query_salvos()` |
| `src/cde2/sim_core/web_bridge.py` | `WebDisplayBridge`：从 10,000+ 仿真体中抽取有上限的显示名册，输出既有 Web `create_bodies` + `CDE2KIN1` 二进制帧 |

### 1.3 已实测基线（本工作站 16 逻辑核，GCC 14.2.0）

后续每个 Phase 完成后，**绝不允许在同等场景下出现显著回退**：

| 检验项 | 实测结果 |
|---|---|
| LEO 整圈轨道精度（`T = 5828.5 s`，单步 `dt = 2.0 s`） | 位置误差 **`3.22 × 10^-5 m`**（0.032 mm），速度误差 **`3.40 × 10^-8 m/s`** |
| ASan + UBSan（全单测 + 10,000 实体 × 1/4/8/16 线程） | **0 错误**（16 线程 `-O1` 仍仅 6.57 ms/tick） |
| TSan（全单测 + 10,000 ProNav 实体 × 16 线程） | **0 数据竞争** |
| 1 线程 vs 16 线程确定性（512 个 ProNav 机动体 × 5 ticks） | **`np.array_equal` 按位完全一致** |
| Release `-O3 -march=native`：10,000 机动体（60% ProNav + 40% 弹道）× 32 引力源，1 线程 | step P50 = **8.038 ms**，P95 = 8.608 ms，空间重建 = 0.468 ms |
| 同上，4 线程 | step P50 = **2.597 ms**，P95 = 2.988 ms，空间重建 = 0.556 ms |
| 同上，8 线程 | step P50 = **1.778 ms**，P95 = 2.061 ms，空间重建 = 0.576 ms |
| 同上，16 线程 | step P50 = **1.501 ms**（其中单线程空间排序占 **0.601 ms**，纯积分 **0.90 ms**） |
| Python `SimCoreWorld` + `WebDisplayBridge` + `CDE2KIN1` 编解码 | **通过**（984 bytes / 17 显示体） |

> 性能剖析结论：16 线程下 1.501 ms 中有 **0.601 ms（40%）** 花在 `SpatialIndex::rebuild()` 的单线程 `std::sort` 上。Phase 3 升级并行 LBVH / 基数排序后，10,000 机动目标单帧预计可压到 **~1.0 ms**。

---

## 2. 架构红线（执行者绝不可违反）

在后续所有 Phase 中，**只要触发以下任意一条即视为返工**：

1. **禁止全局锁与全局上下文版本失效**：不得引入跨 `SimWorld` 的全局互斥锁、全局线程池单例、或“改一艘船就把全宇宙 `context_revision` 递增并全量取消预览”的机制。每个实体使用独立的 `EntityTable::revision[slot]`。
2. **禁止人为线程上限**：不得把线程数写死或封顶在 4/8 线程；默认 `worker_threads == 0` 必须自动使用 `std::thread::hardware_concurrency()`。
3. **禁止在热循环中引入 AoS、堆分配、虚函数多态或 Python 回调**：积分器、引力计算、制导律、碰撞查询热路径必须保持连续 SoA + POD + 每 worker 复用 scratch，禁止 `std::map`、`std::string`、`std::function` 按实体分配，严禁在 C++ 步进回调里拿 Python GIL。
4. **禁止将网络、JSON 文本拼装、Web 协议、进程管理塞入 `src/native/sim_core/`**：`sim_core` 只做纯数学与物理内核（零 socket、零 `nlohmann/json` 全量帧序列化、零外部子进程管道）。进程通信与 Web 协议封装留在 Python/Runtime 通信层（如 `src/cde2/sim_core/web_bridge.py`、`src/cde2/runtime/`、`src/cde2/streams/`）。
5. **禁止每帧做全量文本 JSONL 或全量仿真二进制序列化**：高频通信一律使用有界二进制帧（如 `CDE2KIN1` / 共享内存 / 增量事件包），且物理实体总数与浏览器显示数彻底解耦。
6. **禁止用 Jolt 子进程或刚体去模拟万级高速碰撞或未来海量弹丸**：战斗级碰撞/接近检测全部在 `sim_core` 进程内用 FP64 连续扫掠完成（避免 float32 精度坍塌和跨进程管道往返）。
7. **禁止提前把飞船子系统、武器、弹幕概率结算、装甲毁伤塞进 Phase 1–4 或耦合进 `sim_core`**：先把轨道计算、碰撞计算、进程通信三条主线做透。
8. **禁止改动或启用 Godot 代码**：不要修改 `src/frontend/godot/` 或任何 Godot 启动路径。
9. **禁止在热路径上启用 `-ffast-math`**：必须保持 `-fno-fast-math -ffp-contract=off`，保证 NaN/Inf 检查可靠与跨线程按位确定性。
10. **禁止在仓库内遗留构建产物与临时缓存**：手动调试构建输出放到外部目录；正式构建走 `cde2.ps1 build -Config Release`。
11. **关于既有 `AGENTS.md` 单积分器约束的显式演进**：大质量天体（行星/卫星/恒星）的星历与高精度 Rail 仍由既有 SPICE / REBOUND IAS15 体系生成和验证；`sim_core` 作为万级测试粒子机动目标的并行传播内核，必须通过与 REBOUND IAS15 Oracle 对标测试验证轨道精度，并保留既有 `flight_core` 与全部原有回归测试不破坏。

---

## 3. 分阶段详细实施计划（按当前优先级排序）

---

### Phase 1：轨道底座补齐（Rail 严格解析、动态大天体窗口、内存池回收与 CTest）

**主线归属**：轨道计算基础设施  
**目标**：让 `sim_core` 完整接通项目已有的 `CDE2TRK1`/`CDE2TRK2` 星历 Rail 和实时大质量天体窗口，消除控制器池只增不减的隐患，并建立独立 CTest 单元测试集。

#### 1.1 任务清单

1. **完善 `RailAsset` 元数据校验与 Hermite 插值**
   - 文件：`src/native/sim_core/include/cde2_sim/gravity_field.h`、`src/native/sim_core/src/gravity_field.cpp`
   - 参考既有格式：`src/native/jolt_consumer/rail_metadata.h` 与 `src/native/jolt_consumer/flight_core/rail.h`
   - 要求：
     - 用严格、无回溯的轻量 JSON 头部解析替换当前骨架中的 `find()` 占位提取（校验 `CDE2TRK1` / `CDE2TRK2` 魔数、头部字节长度、文件总字节数 `offset + frames * bodies * 48`、`frames >= 2`、有限 `dt > 0`、`start_s`/`end_s` 一致性）。
     - 保持 `RailAsset` **完全不可变、无任何可写缓存字段**（多线程只读 `mmap` 零锁共享）；`RailGravityField::sample_sources(t, GravitySourcesSoA& out)` 仅写入调用方提供的栈/scratch 结构。
     - 暴露 C ABI：`cde2_sim_set_rail_gravity(...)` 与 Python 绑定 `SimCoreWorld.set_rail_gravity(...)`。

2. **新增 `DynamicMassiveGravityField`（兼容实时 REBOUND IAS15 大天体步进）**
   - 文件：`src/native/sim_core/include/cde2_sim/gravity_field.h`、`src/native/sim_core/src/gravity_field.cpp`
   - 设计：当场景不使用预烘培 Rail、而是需要大质量天体实时相互吸引时，由外部（REBOUND IAS15）推进大质量天体一个窗口 `[t0, t1]`，将每个大质量天体的起止 `(pos, vel, acc)` 拟合为 5 次 Hermite 多项式，一次性注入 `DynamicMassiveGravityField`；该对象在 `[t0, t1]` 内**完全不可变**，供 10,000 机动目标并行读取，彻底消除测试粒子与大天体之间的锁竞争。

3. **修复 `ControllerStore` 槽位回收（防长局内存泄漏）**
   - 文件：`src/native/sim_core/include/cde2_sim/controller.h`、`src/native/sim_core/src/controller.cpp`、`src/native/sim_core/src/world.cpp`
   - 要求：
     - 为 `external_`、`guidance_`、`plans_` 各自增加 `free_slots_` 空闲链表，在 `SimWorld::despawn_entity()` 与控制器切换命令中释放旧槽位。
     - 对 `plan_segments_` 采用紧凑块复用或按需压缩，确保 100,000 次 spawn/switch/despawn 后常驻内存平稳不增长。

4. **补齐常用 C ABI（状态变更、事件导出、碰撞导出、批量预测）**
   - 文件：`src/native/sim_core/include/cde2_sim/abi.h`、`src/native/sim_core/src/abi.cpp`、`src/cde2/sim_core/bindings.py`
   - 新增导出：
     - `cde2_sim_apply_impulse(...)`
     - `cde2_sim_set_mass(...)`、`cde2_sim_set_propulsion_limits(...)`、`cde2_sim_set_coast(...)`、`cde2_sim_set_flags(...)`
     - `cde2_sim_get_events(...)`（导出本帧确定性 `EventStream`）
     - `cde2_sim_query_proximity(...)`（导出实体-实体与实体-行星连续扫掠碰撞结果）
     - `cde2_sim_predict_batch(...)`（并行多船轨迹预测/机动预览，无全局取消锁）

5. **建立独立 CTest 单元测试集**
   - 文件：`src/native/sim_core/tests/test_sim_core.cpp`（加入 `CMakeLists.txt` 的 `enable_testing()` / `add_test()`）
   - 覆盖：`RailAsset` 正常与畸形文件校验、`ControllerStore` 100,000 次复用无泄漏、`EntityId` 代际回绕、1/4/16 线程按位确定性、ASan+UBSan 与 TSan 零告警。

#### 1.2 Phase 1 验收标准
- `ctest` 在 Release、ASan+UBSan、TSan 下全部 0 错误通过。
- 100,000 次 spawn -> 制导切换 -> despawn 后 `ControllerStore` 容量收敛不再增长。
- 10,000 实体基准不低于第 1.3 节基线（16 线程 step P50 <= 1.7 ms）。

#### Phase 1 接口与复验

`SimCoreWorld.set_rail_gravity(path, sources)` 接收按文件索引指定的 `RailGravitySource`。引力参数与半径用 SI；位置和速度按文件单位转换，缺少单位的旧轨道须显式传 `meters_per_unit`。TRK1 沿用均匀采样间距的线性插值与端点钳制，TRK2 按实际末段长度做 Hermite 插值并检查覆盖范围。

`set_dynamic_massive_gravity(t0, t1, bodies)` 接收外部 IAS15 给出的两端位置、速度、加速度。`step` 越过窗口时在应用命令前返回错误；宿主可注入下一个窗口后重试。`predict_batch` 按请求顺序返回各船的状态码、六分量轨迹和燃料。`get_events` 读取最近完成的 tick；`query_proximity` 使用该 tick 的扫掠区间，直接增删实体后在下一次步进完成时恢复可用。

从 Windows 源根通过受管 WSL 运行独立 CTest、ctypes 集成测试和内核基准。无参数的基准保留骨架原有负载；`--mixed-coast` 运行第 1.3 节的 60% 机动、40% 滑行负载。

```powershell
$phase1 = @'
set -eu
out=$(mktemp -d)
for config in release address-undefined thread
do
    if [ "$config" = release ]; then
        cmake -S src/native/sim_core -B "$out/$config" -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_FLAGS=-march=native
    else
        cmake -S src/native/sim_core -B "$out/$config" -G Ninja -DCMAKE_BUILD_TYPE=Debug "-DCDE2_SIM_SANITIZER=$config"
    fi
    cmake --build "$out/$config" --parallel
    ctest --test-dir "$out/$config" --output-on-failure
done
env PYTHONPATH=src CDE2_SIM_CORE="$out/release/libcde2_sim_core.so" python -m pytest -q tests/sim_core/test_bindings.py
"$out/release/cde2_sim_core_bench"
"$out/release/cde2_sim_core_bench" --mixed-coast
'@
.\tools\wsl\run.ps1 -DevArguments @('exec', '--', 'bash', '-c', ($phase1 -replace "`r", ''))
```

2026-12-10 在受管 WSL、GCC 14.4.0 上完成验收。Release、ASan+UBSan、TSan 各通过 6 组 CTest。WSL 上的 GCC TSan 测试由 CTest 用 `setarch -R` 启动，以避开随机地址与 TSan 影子内存的冲突。4 项 Python 实库集成测试通过，包含连续两个 IAS15 窗口、批量预览隔离以及两版 Rail 的 SI 单位与天体索引。100,000 次控制器切换与销毁后，外推力、闭环、计划三类池的容量分别稳定在 2、2、4 个槽，计划段容量稳定在 28。1、4、16 线程的状态和事件按位一致。

下表为 10,000 个实体、32 个引力源、16 线程的内核 step P50，单位为 ms。新旧二进制交替运行三轮，每轮预热一个 tick 并测量 20 个 tick，表中取三轮 P50 的中位数。前两列数值采用相同的直接编译参数 `-O3 -march=native -fno-fast-math -ffp-contract=off`，最后一列取独立 CMake Release 构建。

| 场景 | 改动前 | 改动后（同参数） | 改动后（CMake Release） |
|---|---:|---:|---:|
| 计划的 60% 机动、40% 滑行 | 1.448 | 1.498 | 1.424 |
| 骨架原有负载 | 1.444 | 1.431 | 1.474 |

---

### Phase 2：高精度轨道计算（DOP853 + 完整 Web 机动计划 + REBOUND IAS15 对标）

**主线归属**：轨道计算精度与机动兼容性  
**目标**：让 `sim_core` 的轨道积分精度直接对标 REBOUND IAS15，并 100% 兼容既有 Web 端 `cde2.maneuver-plan.v1` 机动计划（含推力曲线、SLERP 方向曲线、RTN/VNB/目标点坐标系、瞬时脉冲、燃料精确结算、未来修订边界）。

#### 2.1 任务清单

1. **实现 `DOP853`（Hairer-Nørsett-Wanner 8(5,3) 自适应高阶龙格库塔）**
   - 文件：`src/native/sim_core/include/cde2_sim/integrator.h`、`src/native/sim_core/src/integrator.cpp`
   - 要求：
     - 完整实现 12 阶段 Dormand-Prince 8(5,3) 系数表、5 阶+3 阶联合误差范数，以及 7 阶稠密输出（Dense Output）插值（用于轨迹密集采样与未来修订边界精确截断）。
     - `SimConfig::integrator == IntegratorKind::Dop853` 时启用；保留 `Dopri54` 作为高吞吐模式，支持按场景切换或混合精度。
     - 同样采用“64 实体同步快路径（全 tick 共享 12 个阶段引力采样）+ 个体自适应多子步回退”架构，保持无锁与 SIMD 友好。

2. **实现完整的 `OpenLoopPlan` 编译器与评估器**
   - 文件：`src/native/sim_core/include/cde2_sim/controller.h`、`src/native/sim_core/src/controller.cpp`、`src/native/sim_core/src/integrator.cpp`
   - 参考语义：`src/native/jolt_consumer/flight_core/plan.h` 与 `docs/native-maneuvers.md`
   - 要求完整支持 `cde2.maneuver-plan.v1`：
     - **推力曲线**（分段线性 `ThrustKey(t, thrust_n)`）+ 预计算梯形积分表（精确燃料消耗，燃料耗尽精确截断并触发 `FuelDepleted`）。
     - **方向模式**：`0` 固定向量、`1` SI 目标点指向（零向量报错拒绝）、`2` 球面单位向量 SLERP 关键帧（反平行 `dot < -1 + 1e-10` 报错拒绝）。
     - **参考坐标系**：`0` 惯性系、`1` RTN、`2` VNB（支持相对于 `GravityField` 任意参考天体 `reference_body`）。
     - **瞬时脉冲段**（`is_impulse == 1`）：在精确时间点 `epoch + start_s` 强制截断步进，按齐奥尔科夫斯基公式扣油并仅触发一次。
     - **未来修订边界（Revision Boundary）**：支持提交在未来时刻 `t_commit > t_now` 生效的新计划，已执行历史与已消耗燃料不可变；到达 `t_commit` 原子切换并递增该实体独立 `revision[slot]`。
   - 顺带补齐 `ClosedLoopGuidance` 中的 `ZeroEffortMiss`（ZEM 最优轨道拦截）与 `BrakeToTarget` 相对引力补偿项。

3. **Python 编译桥与 REBOUND IAS15 精度对标测试**
   - 文件：`src/cde2/sim_core/maneuver_compiler.py`（新建）、`tests/sim_core/test_sim_core_vs_rebound.py`（新建）
   - 将 `examples/maneuvers/earth_transfer.json` 等计划编译为 `sim_core` C ABI 结构体。
   - **REBOUND IAS15 Oracle 交叉验证**：同一初值 + Earth/Moon 多体引力 + 有限推力曲线（RTN + 变质量）+ 脉冲组合，跑 3600 s 与 1 完整轨道周期，**强制精度红线**：
     - 1 小时轨道位置差 **`< 0.1 m`**
     - 速度差 **`< 1e-4 m/s`**
     - 剩余燃料差 **`< 1e-6 kg`**
     - 通过预览/实跑一致、未来修订边界、燃料耗尽截断、100 次连续预览/提交/执行循环零漂移测试。

#### 2.2 Phase 2 验收标准
- `test_sim_core_vs_rebound.py` 与全部 C++ 单测通过。
- DOP853 10,000 实体 × 32 引力源在 16 线程下 step P50 <= 3.5 ms；DOPRI54 保持 <= 1.7 ms。

#### Phase 2 轨道接口与复验（2026-12-11）

`SimConfig(integrator_kind=1)` 为滑行、给定外推力和开环计划启用 DOP853。64 实体批次共享 12 个引力场时刻，单体误差超限时独立缩步。预览在有内部采样点的已接受步上计算七阶稠密输出，脉冲、曲线关键帧、燃料耗尽和修订生效时刻均落在实际步边界。默认值 `0` 使用 DOPRI54。闭环制导（ProNav / APN / ZEM 轨道拦截 / BrakeToTarget 相对引力梯度补偿）沿用高吞吐 DOPRI54 路径，并已补充 `sim_core.guidance` 单元测试。

Python 宿主用 `compile_plan(document, reference_bodies)` 解析 Web v1 计划。映射值是当前引力场的天体索引，Rail 使用文件内索引。飞船的 `max_thrust_n` 是物理推力上限。以下调用假设宿主已创建 `world`、注册参考天体并取得飞船句柄。

```python
from cde2.sim_core import compile_plan

plan = compile_plan(document, {"earth": earth_index})
epoch = world.time_s + 10.0
preview = world.preview_plan(ship_id, plan, [epoch, epoch + plan.plan.duration_s],
                             effective_time_s=epoch)
# 宿主展示 preview.states 和 preview.fuel_kg，收到用户确认后调用
world.commit_plan(preview)
```

新计划须有足够燃料并完成预览。预览令牌绑定世界、实体及其修订，成功提交一次即失效。实体在生效边界继承旧燃烧的左侧燃料余额，执行新计划在该时刻的脉冲。提交后调整油量导致实跑提前耗尽时，内核精确关机并发出一次 `FuelDepleted`。对带 RTN/VNB 的计划，参考体和飞船的瞬时状态共同决定局部轴。Python/原生 ABI 已可用，Dashboard 正式接线列在 Phase 4。

地月双体采用相同质量参数和重心圆轨道初态。独立的 vendored REBOUND IAS15 同时推进地球、月球和零引力质量飞船，用独立推力回调执行示例的 RTN 脉冲和变质量梯形燃烧。下表取实跑的三维误差范数，轨道周期取初始参考半径的 Kepler 周期。

| 仿真时刻 | 位置差 | 速度差 | 燃料差 |
|---|---:|---:|---:|
| 3,600 s | 3.205 × 10⁻⁸ m | 2.687 × 10⁻¹¹ m/s | 0 kg |
| 5,828.517 s | 5.685 × 10⁻⁸ m | 6.088 × 10⁻¹¹ m/s | 0 kg |

受管 WSL、GCC 14.4.0、CMake Release、`-march=native` 下，同一输入运行三轮，每轮预热一个 tick 后测 20 个 tick。下表是三轮 step P50 的中位数，均为 10,000 实体、32 引力源、16 线程的内核时间。

| 场景 | DOPRI54 | DOP853 |
|---|---:|---:|
| 60% 给定推力、40% 滑行（`--orbital`） | 1.415 ms | 2.474 ms |
| Phase 1 原混合场景（`--mixed-coast`），新旧二进制交替运行 | 改动前 1.542 ms，改动后 1.536 ms | — |

复验沿用 Phase 1 的受管 WSL / CMake 命令。Release、ASan+UBSan、TSan 各通过 8 组 CTest。两组 Python 实库测试合计通过 12 项，其中 8 项 Phase 2 测试也分别在两种 sanitizer 的原生库上通过。覆盖密集预览/实跑、修订与脉冲同刻、混合积分失败后原地重试，以及连续 100 次预览、提交和执行。将以下两行放在 Phase 1 复验脚本的编译循环之后运行。

```bash
env PYTHONPATH=src CDE2_SIM_CORE="$out/release/libcde2_sim_core.so" python -m pytest -qs tests/sim_core/test_sim_core_vs_rebound.py tests/sim_core/test_bindings.py
"$out/release/cde2_sim_core_bench" --orbital
```

---

### Phase 3：高吞吐连续碰撞计算（并行 LBVH 宽相 + FP64 防穿模窄相）

**主线归属**：碰撞计算  
**目标**：彻底解决当前 `SpatialIndex` 单线程排序（占 16 线程单帧 40% 时间）和 1 轴 SAP 在高速对冲舰队下退化为 `O(N^2)` 的问题，建成高精度、零穿模、全核并行的太空碰撞与接近检测引擎。

#### 3.1 任务清单

1. **并行 Morton 编码 + 并行基数排序 + 并行 LBVH 宽相**
   - 文件：`src/native/sim_core/include/cde2_sim/spatial_query.h`、`src/native/sim_core/src/spatial_query.cpp`
   - 要求：
     - 将所有活跃可碰撞实体的扫掠包围盒 `[prev_pos, pos] ± radius` 归一化到全局场景包围盒并计算 64 位 Morton 码（低位或 tie-break 保留 `dense_slot` 保证完全确定性）。
     - 在 `ThreadPool` 上实现**并行 8-bit LSD 基数排序**（每轮线程局部直方图 -> 前缀和 -> 并行散射），完全消灭单线程 `std::sort`。
     - 基于 Karras (2012) 算法在 `ThreadPool` 上**并行构建 LBVH 拓扑**，再通过原子访问计数自底向上并行合并所有内部节点 AABB（每节点仅由第二个到达的子节点合并一次）。
     - **高速长扫掠防膨胀优化**：对于单帧位移远大于自身半径的极端高速目标（如 10–50 km/s 对冲舰队/动能拦截器），支持“相对速度分簇”或“线段-AABB 精确板剪枝（slab test）”，避免长斜线包围盒在树顶层产生大量假阳性重叠。

2. **高精度 FP64 连续碰撞窄相（CCD）与通用几何体相交原语**
   - 文件：`src/native/sim_core/include/cde2_sim/spatial_query.h`、`src/native/sim_core/src/spatial_query.cpp`
   - 要求：
     - **实体-实体连续扫掠球（Swept Sphere vs Swept Sphere）**：现有 `swept_sphere_cpa_fp64` 升级为同时返回精确进入/离开区间 `[u_enter, u_exit] ⊆ [0, 1]`、最近距离 `min_dist`、碰撞法线、碰撞时刻世界坐标与相对速度；对于轨道弯曲明显的长步长，可选支持中点二次曲线（Hermite/中点两段折线）细分校验，防止大步长下曲率漏检。
     - **实体-行星表面连续撞击**：对 `GravitySourcesSoA` 行星/卫星做运动球 vs 运动球精确求根，输出撞击点、法线、相对撞击速度并写入 `EventStream`（`ProximityContact`）。
     - **预留通用扫掠几何体原语（为未来 Phase 5 弹幕块与传感器铺路）**：在 `spatial_query.h` 中沉淀纯数学、零状态的 FP64 解析求交函数：
       - `swept_expanding_sphere_overlap_fp64(...)`（随时间线性膨胀的球体 vs 运动球，输出精确 `[u_enter, u_exit]` 与体内穿越路径长 `path_length_m`）
       - `swept_expanding_capsule_overlap_fp64(...)`（随时间轴向/径向线性膨胀的定向胶囊体 vs 运动球，柱面二次方程 + 轴向区间裁剪 + 两端半球求交合并为精确凸区间 `[u_enter, u_exit]`）
       - `query_radius(...)`（空间球形范围查询，供未来传感器/雷达/视野 LOD 使用）
     - 所有 LBVH 遍历采用固定栈 `uint32_t stack[64]`（零堆分配），并行收集到线程局部 vector 后按 `(t_contact_s, entity_a, entity_b, planet_index)` 确定性排序。

3. **碰撞准确性与极端性能压测**
   - 文件：`src/native/sim_core/tests/test_collision.cpp`（加入 CTest）
   - 必须包含：
     - **暴力 `O(N^2)` Oracle 零漏检验证**：随机 2,000 个含高速穿插（最高 30 km/s）、擦边、初始重叠、同速并行目标的场景，对比并行 LBVH + 扫掠窄相与暴力全对全遍历，要求 **0 漏检、0 误报**，且 1 线程与 16 线程结果完全一致。
     - **防穿模专项测试**：半径 2 m 拦截器以 20 km/s 正面撞击半径 5 m 目标（单帧移动 20 km，远大于半径 2,800 倍），必须精确捕捉 `t_contact_s`（误差 `< 1e-9 s`）。
     - **行星撞击与擦边测试**：低轨衰减撞击地球表面与 10 m 极限掠过测试。

#### 3.2 Phase 3 验收标准
- 16 线程 10,000 实体 `SpatialIndex::rebuild()` 耗时从 `0.601 ms` 降至 **`<= 0.20 ms`**，整帧 step P50 **`<= 1.15 ms`**。
- 极端对抗压测：5,000 vs 5,000 目标以 10 km/s 相对速度对冲，全对碰撞检测 16 线程总耗时 **`<= 2.0 ms`**，且与暴力 Oracle 100% 一致。
- ASan+UBSan 与 TSan 零错误通过。

#### Phase 3 通用碰撞接口与复验（2026-12-11）

`SimCoreWorld.query_proximity()` 对最近一个已完成 tick 的两端位置做直线扫掠。`fraction` 和 `exit_fraction` 是进入、离开时刻在该 tick 中的比例。初始重叠从 0 开始，到帧末仍重叠则以 1 结束，相切可产生零长区间。接触点在实体 B 或行星的表面，单位法线从 B 指向 A，相对速度为两者在进入时刻的端点速度插值之差。实体对按句柄排定 A、B。行星表面接触随 tick 写入 `get_events()`，携带天体索引、接触点、法线和相对速度。重复查询只读已完成的帧。`query_radius(center_m, radius_m)` 按句柄顺序返回帧末与查询球相交的活跃实体，包含仅供显示的实体。原有 C ABI v1 记录长度保持兼容，新字段通过独立入口导出。

首次建树使用以 dense slot 消除平局的 64 位 Morton 键、并行 8-bit LSD 基数排序和并行二叉基数树。每个叶子容纳最多 16 个相邻键。连续帧仍逐体计算实际扫掠 AABB。全部落在已有叶子界内时可复用树，越界时自底向上更新，移动过远或活跃集合变化时重新排序建树。长扫掠用线段与扩张节点 AABB 的 slab 测试剪枝。窄相始终使用当帧的端点和半径。[Karras 2012 的并行建树算法](https://research.nvidia.com/publication/2012-06_maximizing-parallelism-construction-bvhs-octrees-and-k-d-trees)

在受管 WSL、GCC 14.4.0、CMake Release、`-march=native` 下交替运行基线提交 `1dd6e86dd719` 与本次改动的二进制三轮。每轮预热 1 tick 后采样 20 tick。表中为三轮 P50 的中位数，单位为 ms，均为 10,000 实体、32 引力源、16 线程。

| 负载 | 改动前空间更新 | 本次空间更新 | 改动前整步 | 本次整步 |
|---|---:|---:|---:|---:|
| 原混合场景 `--mixed-coast`，DOPRI54 | 0.642 | 0.169 | 1.490 | 1.120 |
| 给定推力 / 滑行 `--orbital`，DOPRI54 | 0.570 | 0.144 | 1.331 | 1.003 |
| 同一给定推力 / 滑行场景，DOP853 | 0.610 | 0.129 | 2.012 | 1.568 |

两组各 5,000 个无推力物体以 10 km/s 相对速度斜向交叉。独立扩展精度算法遍历 49,995,000 对，与索引查询得到相同的 1,250 次接触和进入、离开区间。三轮中位数为查询 P50 **1.273 ms**，含当帧空间更新的 P50 **1.381 ms**、P95 **1.655 ms**。另计首次分配并全量建树 **2.768 ms**。2,000 实体的四帧随机场景分别产生 284、319、288、288 对接触，逐对校验无漏报、误报，1 与 16 线程的有序结果逐字段按位一致。另有距地表 10 m 的掠过、移动行星表面接触、零半径、1,025 个相同 Morton 码及单帧移动 20 km 的穿越用例。

Release、ASan+UBSan、TSan 三种配置各通过 13 组原生 CTest 和 13 项 Python 实库测试，两种 sanitizer 均无告警。Python 宿主的 ASan 运行关闭进程退出时的泄漏扫描，独立原生 CTest 使用默认泄漏检查。复验沿用 Phase 1 的受管 WSL 构建循环。以下命令在同一诊断脚本中运行，输出原生碰撞专项结果及 Python 接口与轨道回归结果。

```bash
ctest --test-dir "$out/release" -V -R 'sim_core[.]collision'
env PYTHONPATH=src CDE2_SIM_CORE="$out/release/libcde2_sim_core.so" python -m pytest -q tests/sim_core/test_bindings.py tests/sim_core/test_sim_core_vs_rebound.py
```

本次实现覆盖固定半径运动球、空间范围查询，以及供 Phase 5+ 弹幕几何体复用的纯数学 FP64 解析求交原语（`swept_expanding_sphere_overlap_fp64` 与 `swept_expanding_capsule_overlap_fp64`，含精确进出区间与体内穿越路径长，已加入 `sim_core.collision.volumes` 验收并通过多帧路径可加性与 20,000 点采样 Oracle 校验）；`query_salvos` 同步切到 LBVH 遍历。轨道曲率明显的长步长仍按端点连线检测。

---

### Phase 4：进程通信重构、Web Dashboard 正式接入与构建门禁集成

**主线归属**：进程通信与系统集成  
**目标**：理顺仿真内核、Python 宿主/Operator、Web Dashboard 以及（必要时保留兼容的）外部进程之间的通信链路，消灭低效的文本广播与进程卡顿，将 `sim_core` 正式接入 `cde2.ps1` 构建与测试门禁。

#### 4.1 通信架构设计（解决现有 IPC 的核心痛点）

现有代码在进程通信上有 4 个典型瓶颈（详见 `global_code_review.md`）：
1. 高频流里夹带逐体文本 JSONL / 每次状态变更全量重发拓扑；
2. 轨道预测用 `multiprocessing.spawn` 单槽子进程 + `pickle` 来回拷贝整份 `SimState`；
3. Jolt 物理同步走跨进程 TCP/管道往返（主循环被外部消费端背压拖慢）；
4. 10,000 实体若全量发给浏览器，WebSocket 和 Three.js 会瞬间卡死。

Phase 4 的通信改造遵循**“进程内直连计算 + 跨进程纯二进制定长帧 + 控制面/显示面分离 + 绝不反压物理主循环”**原则：

1. **仿真 <-> 预测/碰撞：彻底零 IPC（全在进程内 `SimCoreWorld` 完成）**
   - 轨迹预览、批量预测、碰撞/接近查询全部在 C++ `SimCoreWorld` 进程内通过 `ThreadPool` 并行执行，Python 通过零拷贝 `view_soa()` 与 C ABI 直接读取，彻底消灭 `PredictionWorker` 子进程与 `pickle` 往返（旧 `PredictionWorker` 仅保留给尚未下线的旧 REBOUND 回归用例，不再作为新链路依赖）。

2. **仿真 <-> Web Dashboard（显示面与控制面分离）**
   - 文件：`src/cde2/sim_core/web_bridge.py`、`src/cde2/streams/sim_core_streamer.py`（新建）、`src/cde2/runtime/ipc_channel.py`（新建，如需要独立进程隔离）
   - **显示面（单向、可丢旧保新、零背压）**：
     - 升级 `WebDisplayBridge` 实现**有界显示名册 + LOD 选择器**（默认上限 512–1024 实体）：① 玩家选中/聚焦的实体与旗舰；② 当前相机视锥/兴趣半径内的目标（调用 Phase 3 的 `query_radius`）；③ 各阵营编队代表。
     - 名册不变时，每帧**只发紧凑二进制 `CDE2KIN1` 帧**（直接由 C++ `cde2_sim_pack_kinematics` 一次打平为连续 `[K, 6]` FP64，Python 零逐体循环），头部携带 `total_sim_entities` / `displayed_entities` 统计；仅在名册变动时发一条轻量 `create_bodies`（递增 `metadata_revision`）。
     - **最新帧覆盖策略（Drop-old / Conflate）**：若 Web 端或下游 TCP 消费端读取变慢，发送队列只保留最新一帧状态，**绝不阻塞或拖慢 `sim_core` 物理主循环**；事件流（碰撞/燃料耗尽/脉冲触发）单独走有序轻量事件包，不丢关键事件。
   - **控制面（双向、带 `command_id` 回执与实体级 `revision`）**：
     - 玩家/UI 下发的机动计划、聚焦切换、暂停/倍速、推力/制导指令通过独立异步控制通道投递到 `CommandBuffer`，在下一 tick 边界原子生效，并返回轻量 JSON ACK（`command_id` + 目标 `entity_id` + 新的单实体 `revision`，**不再触发全局失效**）。

3. **跨进程大数据通道（面向未来多进程解耦：如独立渲染端 / 独立 AI 进程 / 独立战局回放器）**
   - 文件：`src/cde2/runtime/shm_ring.py`（或 C++ 轻量头 `shm_snapshot` 视需求定）
   - 若部署架构需要将“仿真进程”与“Web 网关 / AI / 观察者进程”拆成两个 OS 进程：
     - **高吞吐状态同步**：采用 **POSIX 共享内存双缓冲/三缓冲（Double/Triple-Buffered Shared Memory Snapshot）+ 序列锁（SeqLock / 原子版本号）** 或本机 Unix Domain Socket / `127.0.0.1` 定长二进制帧（带帧头 magic、schema version、payload length、序列号），读端无锁拷走最新完整快照，写端永远不被慢读端阻塞。
     - **控制指令回传**：定长二进制/轻量消息帧单向队列 + 严格背压上限与超时熔断（沿用 `127.0.0.1` 绑定、run ID / PID 归属校验与优雅关闭规范）。
     - 明确所有 IPC 协议带**版本号、长度上限校验、非有限浮点拒绝、对端断开自动清理**，不允许半包粘包崩溃或僵尸监听端口。

4. **构建与不可变安装管线接线**
   - `tools/build/source_digest.py`：将 `"src/native/sim_core/"` 加入 `RUNTIME_INCLUDED_PREFIXES`（第 36-49 行）。
   - `tools/build/dev.py`：在原生构建阶段用 CMake/Ninja 编译 `src/native/sim_core`（匹配 `Release`/`Debug`），生成 `libcde2_sim_core.so`，并在 `test` 阶段自动执行 `sim_core` 的 CTest（不许跳过）。
   - `tools/runtime/install_payload.py`：
     - 将 `libcde2_sim_core.so` 拷贝到 `python/cde2/sim_core/libcde2_sim_core.so`（紧邻第 248 行 `libcde2_flight_core.so`）。
     - 在 `verify_imports()` 中校验 `from cde2.sim_core import load_sim_core; assert load_sim_core().cde2_sim_abi_version() == 1`。

5. **全量门禁验证（从 Windows PowerShell 执行）**
   - 进程通信专项集成测试：慢消费者背压测试（下游暂停读取 2 秒，仿真帧率零抖动，恢复后立即拿到最新帧）、半包/断连重连测试、控制指令乱序/过期 `revision` 幂等拒绝测试、Web Dashboard 10,000 后台实体 + 512 显示实体实时流畅渲染端到端测试。
   - 按 `AGENTS.md` 执行完整 Release 门禁：
     ```powershell
     .\cde2.ps1 doctor
     .\cde2.ps1 build -Config Release
     .\cde2.ps1 test -Config Release
     ```
   - 涉及运行编排改动时额外验证 `start -NoBrowser`、`Ctrl+C` 与幂等 `stop`。

#### 4.2 Phase 4 验收标准
- 10,000 实体在 `sim_core` 全速运行下，Web Dashboard 保持稳定流畅帧率，慢消费者/断连完全不阻塞仿真线程。
- 进程间二进制协议在粘包、截断、断连、重连、高并发指令下零崩溃、零内存泄漏、零僵尸进程。
- Windows `.\cde2.ps1 doctor / build -Config Release / test -Config Release` 全部通过且旧测试零退化。

#### 4.3 实现与复验入口

Operator 的「实时数据链」可选择 `sim_core 轨道星座`。默认场景包含 10,000 个动力学航天器，显示名册最多 512 行（地球及 511 艘航天器）。生产端、Dashboard 网关和浏览器通过帧序号确认消费进度，每一级都可覆盖待发状态。控制命令在仿真边界取得回执，重要事件按序号从本次运行的临时日志恢复。轨道视图保留全部入选实体，默认绘制编队代表、焦点及手选航天器的历史轨迹。

完整 Release 门禁运行与该版本匹配的 sim_core CTest 和 Python 绑定测试。`tests/sim_core/test_streamer.py` 覆盖真实 TCP 停读、断开期间执行、重连、事件补读、并发修订冲突、截断和 WebSocket 帧确认。浏览器验收使用生产 Dashboard，分别记录二进制收帧、仿真 tick、动画帧间隔和 Three.js 绘制提交，并通过编辑器暂停、预览及确认机动。[通信约定](runtime-protocol.md#sim_core-orbital-constellation) · [构建与测试](build-test.md)

#### 4.4 Release 实测（2026-12-11）

安装版本 `eeab4828f0669ef0b0ebdd25c17ebfc9b75e24f25b30551b08547fd1cbcf2f32` 通过 Windows 公共 build、doctor 和完整 test。Playwright 95 项、sim_core CTest 14 项、第一方 Python 测试 755 项、真实 Jolt TCP 检查 11 项通过。

| 场景 | 观测结果 |
|---|---|
| 10,000 艘航天器、512 个显示体，16 个内核 worker，全速推进，生产 Dashboard，1100 × 720 无头 Chromium 软件渲染 | 4.02 秒内推进 3,127 个 tick，收到 118 个二进制状态帧，名册重发 0 次。浏览器动画回调 35.6 帧/秒，帧间隔 P50/P95 为 33.3/33.4 ms，Three.js 实际绘制提交 29.6 帧/秒。随后在页面完成聚焦、暂停、预览和确认。 |
| 同一万实体规模，4 个内核 worker，真实 TCP 消费端停读 | 正常读取 711.9 tick/s，停读 2.032 秒期间 708.0 tick/s。接收端恢复后取得暂停时的最新 tick 3036。 |
| 安装版进程连续重连 128 次，每次并发重试同一条控制命令 8 次 | 1,024 次回执均为同一实体修订。第 32/64/96/128 次采样的 RSS 分别为 52,896/52,900/52,936/52,908 KiB，文件描述符数为 9/7/10/8，四次采样均无子进程。 |

安装版 Operator 的实时工作流使用隔离配置成功启动并交付 512 行二进制实况。公共 `start -NoBrowser` 完成演示就绪检查，真实 Windows 前台控制台收到 Ctrl+C 后以 0 退出。在首次调用 `stop` 前，Windows 与 WSL 的 7777、7778、7780、8787、8788 端口均已释放。连续两次公共 `stop` 均报告已停止。

---

## 4. 后续远期设计备忘（Phase 5+：暂不开发，先锁定方向）

> **重要**：以下内容属于轨道、碰撞、进程通信全部夯实**之后**的战斗与飞船玩法阶段。**Phase 1–4 期间不要提前写这些模块**，只确保内核数据结构和接口不与下列设计冲突即可。

### 4.1 弹幕块：无动力几何体 + 整体相交 + 密度/概率命中量结算

采用用户确定的物理清晰方案：

1. **内核侧（纯几何、纯引力弹道，零武器/伤害逻辑）**：
   - 每个弹幕块（齐射包 / 破片云 / 电磁炮连射段）在 `sim_core` 中表示为独立的**无动力几何体（`SalvoTable` SoA 池，纯 6-DOF 引力积分，零燃料、零推力、零控制器、绝不改变自身轨道，自动随多体引力弯曲，撞击行星或超时自动销毁）**。
   - 支持两种基础膨胀几何体：
     - **球体（`Sphere`）**：中心位置 + 半径 $R(t) = R_0 + \dot{R}(t - t_0)$（适合破片弹/近炸弹幕云）。
     - **定向胶囊体（`Capsule`）**：沿弹道速度或发射轴向，半长 $H(t) = H_0 + \dot{H}(t - t_0)$，横截半径 $R_\perp(t) = R_{\perp 0} + \dot{R}_\perp(t - t_0)$（适合持续数秒的电磁炮/机炮连射长条弹幕，避免用球体高估体积）。
   - 每帧在并行 LBVH 上调用 Phase 3 预留的 `swept_expanding_sphere_overlap_fp64` / `swept_expanding_capsule_overlap_fp64`，计算弹幕几何体**整体**是否与目标球相交，输出纯几何重叠记录 `SalvoVolumeOverlap`：
     - `t_enter_s`, `t_exit_s`, `t_cpa_s`
     - `path_length_m`（目标在本帧内实际在弹幕几何体**内部**扫过的相对路径长度 $\ell_{\text{path}}$）
     - `min_radial_offset_m`、`axial_offset_m`（相对弹幕中心轴的偏心距，供高斯核密/边缘疏分布使用）
     - `salvo_radius_m`、`salvo_half_length_m`、`salvo_volume_m3`（当前瞬时体积 $V_{\text{salvo}}$）
     - `contact_pos_m`、`rel_vel_m_s`

2. **外部战斗模块侧（完全解耦，如未来的 `src/cde2/combat/salvos.py`）**：
   - 外部维护每个弹幕块的 `remaining_rounds`（剩余弹丸数）、弹种元数据与密度分布类型（均匀 / 二维高斯中心密边缘疏）。
   - 收到 `SalvoVolumeOverlap` 后，按**扫掠体积与空间密度**计算命中期望与概率（天然满足**时间步长无关**：目标跨 3 帧穿过一条 15 km 弹幕时，三帧 $\ell_{\text{path}}$ 之和精确等于总穿越弦长，绝不重复计数）：
     - 均匀密度基线：空间数密度 $\rho = N_{\text{rem}} / V_{\text{salvo}}$，有效截面积取目标圆与弹幕截面的交叠面积 $A_{\text{eff}} \le \min(\pi r_{\text{target}}^2, \pi R_\perp^2)$（避免弹幕比船更细时概率大于 1），单弹命中概率 $p_1 = \min\left(1,\; \frac{A_{\text{eff}} \cdot \ell_{\text{path}}}{V_{\text{salvo}}}\right)$（或高斯径向权重修正后的有效占比）。
     - 基于确定性种子（`salvo_id ^ target_entity_id ^ tick_index`）做二项抽样 $\text{hits} \sim \text{Binomial}(N_{\text{rem}}, p_1)$，扣减 $N_{\text{rem}} \leftarrow N_{\text{rem}} - \text{hits}$。
     - 输出纯数据 `SalvoHitEvent`（目标、时刻、命中发数、相对撞击速度、入射方向、弹种标签）交给未来的装甲与毁伤模块。

### 4.2 飞船子系统与毁伤模块的挂载契约

```text
+-------------------------------------------------------------------+
| 外部上层模块（未来按需逐个添加，与内核彻底解耦）                      |
|  - 飞船子系统（反应堆/散热/推进剂罐/发动机健康度）                   |
|  - 弹幕概率命中与武器火控（消费 SalvoVolumeOverlap -> SalvoHitEvent）|
|  - 装甲与毁伤结算（消费 SalvoHitEvent / ProximityHit）               |
|  - 传感器与 AI 指挥层 / Web Dashboard 观察与操作界面                 |
+----------------------+-------------------------------+------------+
                       | 1. 只读快照 / 空间与碰撞查询    | 2. 边界命令
                       |    view_soa() / events /      |    CommandBuffer:
                       |    query_proximity() /        |    Spawn / Despawn /
                       |    predict_batch()            |    SetMass / SetPropulsionLimits /
                       v                               v    SetGuidance / SetOpenLoopPlan
+-------------------------------------------------------------------+
| C++20 sim_core（纯物理内核：轨道积分 + 碰撞计算 + 空间查询）          |
|  - EntityTable (Sparse-Set + SoA, 64位代际 EntityId + user_tag)    |
|  - GravityField (Analytic / mmap Rail / DynamicMassiveWindow)      |
|  - ParallelIntegrator (DOPRI54 / DOP853, 全核无锁分块自适应)        |
|  - SpatialIndex (并行 LBVH + FP64 连续扫掠防穿模窄相)               |
+-------------------------------------------------------------------+
```

---

## 5. 给 GPT 的单阶段派单模板（可直接复制使用）

每次只需把一个 Phase 派给 GPT，避免一次塞过多上下文导致跑偏：

> 请严格按照 `docs/sim-core-plan.md` 中的 **Phase N** 执行实现。  
> 先阅读 `docs/sim-core-plan.md` 第 2 节“架构红线”和对应 Phase 的全部条款，以及 `src/native/sim_core/` 现有头文件。  
> 约束：
> 1. 严禁违反第 2 节任何一条红线；不得修改 `src/frontend/godot/`。  
> 2. 当前只聚焦 **Phase N**（轨道计算 / 碰撞计算 / 进程通信对应目标），不要提前开发 Phase 5 的弹幕概率结算、飞船子系统或毁伤模块，也不要重写已验证通过的架构接口。  
> 3. 每项改动必须附带对应的自动化测试，在 ASan+UBSan、TSan 和 Release `-O3` 下验证通过，并输出 `sim_core_bench` 的 10,000 目标性能对比数据，确认无性能回退。
