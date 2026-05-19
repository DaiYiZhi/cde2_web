# CDE2 构建、测试与多线程指南

本文档说明如何在当前 Windows 工作区正确编译和验证 CDE2。CDE2 的主线不是单个库，而是一个 REBOUND 到 JoltPhysics 的桥接系统:

```text
REBOUND Python N-body 仿真
  -> JSONL / binary trajectory stream
  -> JoltConsumer.exe 或 UE5 插件
  -> Jolt kinematic bodies + collision / physics update
```

---

## 1. 环境要求

### 1.1 最低组件

| 组件 | 要求 | 用途 |
|---|---|---|
| Windows | Windows 10/11 x64 | 当前工作区按 Windows 路径和 `.pyd` 扩展配置 |
| Python | 3.11+，推荐 Anaconda/Miniconda | 运行 REBOUND、桥接脚本和测试 |
| pip/setuptools/wheel | 较新版本 | 构建 Python C 扩展 |
| numpy | 运行 REBOUND/REBOUNDx 测试需要 | 数值测试依赖 |
| pytest | 8.x 可用 | Python 测试 |
| CMake | 3.20+，当前为 4.2.3 | 构建 JoltPhysics/JoltConsumer |
| Visual Studio BuildTools | 2019+，当前为 VS 18 BuildTools | MSVC、MSBuild、Windows C++ 工具链 |
| Windows SDK | 10.0.22621+，当前使用 10.0.26100.0 | C/C++ 头文件和系统库 |
| Intel oneAPI DPC++/C++ Compiler | 2025+，当前使用 2026.0 | Windows 上可靠构建 REBOUND OpenMP 版 |
| Git | 任意新版本 | 获取 git hash、源码管理 |

### 1.2 当前已验证环境

| 项目 | 当前值 |
|---|---|
| OS | Windows 11, `Windows-11-10.0.26200-SP0` |
| Python | `C:\ProgramData\anaconda3\python.exe` |
| Python 版本 | `3.13.9`, Anaconda, MSC v.1929 64-bit |
| Python 扩展后缀 | `.cp313-win_amd64.pyd` |
| Python include | `C:\ProgramData\anaconda3\Include` |
| Python site-packages | `C:\ProgramData\anaconda3\Lib\site-packages` |
| pip | 25.3 |
| setuptools / wheel | 80.9.0 / 0.45.1 |
| numpy / pytest | 2.3.5 / 8.4.2 |
| REBOUND | 本地 `rebound-main`, `librebound.cp313-win_amd64.pyd` |
| REBOUND OpenMP | 已启用，运行时打印 `Using OpenMP with 16 threads per node.` |
| CMake | `C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe`, 4.2.3-msvc3 |
| Visual Studio BuildTools | `C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools` |
| MSBuild | `C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools\MSBuild\Current\Bin\MSBuild.exe`, 18.5.4 |
| MSVC toolsets | `D:\VisualStudio\VC\Tools\MSVC\14.50.35717` 和 `14.44.35207` |
| Windows SDK | `C:\Program Files (x86)\Windows Kits\10\include\10.0.26100.0` |
| Intel oneAPI icx | `C:\Program Files (x86)\Intel\oneAPI\compiler\2026.0\bin\icx.exe`, 2026.0.0 |
| Git | `C:\Program Files\Git\cmd\git.exe`, 2.53.0.windows.1 |

### 1.3 环境检查命令

从工作区根目录运行:

```powershell
python --version
python -c "import sys,sysconfig,platform; print(sys.executable); print(sys.version); print(platform.platform()); print(sysconfig.get_config_var('EXT_SUFFIX')); print(sysconfig.get_path('include'))"
python -m pip --version
python -m pip show setuptools wheel numpy pytest

cmake --version
git --version

Test-Path "C:\Program Files (x86)\Intel\oneAPI\compiler\2026.0\bin\icx.exe"
& "C:\Program Files (x86)\Intel\oneAPI\compiler\2026.0\bin\icx.exe" --version

Test-Path "C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools\MSBuild\Current\Bin\MSBuild.exe"
& "C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools\MSBuild\Current\Bin\MSBuild.exe" -version

Test-Path "D:\VisualStudio\VC\Tools\MSVC\14.50.35717\include"
Test-Path "C:\Program Files (x86)\Windows Kits\10\include\10.0.26100.0"
```

### 1.4 Python 环境准备

当前机器使用系统 Anaconda base 环境。如果新机器没有环境，可以用 conda 创建:

```powershell
conda create -n cde2 python=3.13 numpy pytest setuptools wheel
conda activate cde2
python -m pip install --upgrade pip
```

如果需要完全复现当前路径，Python 应安装在 `C:\ProgramData\anaconda3`，否则需要同步修改 `build_with_icx.bat` 中的 `PYTHON_INC` 和 `PYTHON_LIB`。

### 1.5 PATH 注意事项

普通 PowerShell 中 `icx` 和 `msbuild` 可能不在 PATH，这不影响当前脚本:

- `build_with_icx.bat` 使用 `icx.exe` 绝对路径。
- `.\scripts\build_jolt_consumer.ps1 -Config Debug` 会把 CMake build tree 放到 `temp\build\jolt-consumer`。

如果要从零配置 CMake，建议使用 Visual Studio Developer PowerShell，或者确保 VS BuildTools 和 Windows SDK 已正确安装。

---

## 2. 构建顺序

推荐从工作区根目录 `C:\Users\29863\OneDrive\Desktop\CDE2` 执行命令。

正确顺序是:

1. 构建/安装 REBOUND。
2. 可选: 构建/安装 REBOUNDx。
3. 构建 JoltConsumer。
4. 运行桥接协议、TCP、碰撞和多线程测试。

快速确认 Python 环境:

```powershell
python --version
python -c "import sys,sysconfig; print(sys.executable); print(sysconfig.get_config_var('EXT_SUFFIX'))"
```

当前应输出 Python 3.13 和 `.cp313-win_amd64.pyd` 后缀。

---

## 3. REBOUND 构建

### 3.1 标准单线程构建

标准构建适合跑上游 REBOUND 全量回归测试，因为上游许多高精度测试是按非 OpenMP 数值路径写的。

```powershell
Set-Location -LiteralPath "rebound-main"
pip install -e .
Set-Location -LiteralPath ".."
```

验证:

```powershell
python -c "import rebound; print(rebound.__version__); print(rebound.__file__)"
```

### 3.2 OpenMP 多线程构建

桥接项目和大规模 N-body 场景推荐使用 OpenMP 版本。当前 Windows/MSVC 的 OpenMP 2.0 不适合 REBOUND 的 C99 源码，可靠路径是使用 Intel oneAPI `icx`。

一键构建:

```powershell
.\build_with_icx.bat
```

该脚本做的事:

- 用 `icx -O3 -std=c99 -Qiopenmp -DOPENMP` 编译 `rebound-main/src/*.c`。
- 链接为 `rebound-main/librebound.cp313-win_amd64.pyd`。这是源码模式下 `rebound/__init__.py` 实际加载的位置。
- 链接过程产生的 `.lib` 和 `.exp` 会移动到 `temp\native-link-artifacts\rebound`，避免散落在源码目录。
- 使用当前机器上的 Anaconda、VS、Windows SDK、Intel oneAPI 固定路径。

如果换机器，先检查脚本里的路径:

```powershell
Test-Path "C:\Program Files (x86)\Intel\oneAPI\compiler\2026.0\bin\icx.exe"
Test-Path "C:\ProgramData\anaconda3\include"
Test-Path "D:\VisualStudio\VC\Tools\MSVC\14.50.35717\include"
Test-Path "C:\Program Files (x86)\Windows Kits\10\include\10.0.26100.0"
```

验证 OpenMP:

```powershell
python -c "import rebound; s=rebound.Simulation(); s.add(m=1); s.integrate(0.1)"
python test_rebound_threads.py --max-n 50 --gravity-n 30 --n-workers 2 --worker-n 30 --worker-t-end 0.2
```

预期:

- Python import 或第一次 integrate 时打印 `Using OpenMP with 16 threads per node.`。
- `test_rebound_threads.py` 中 `OpenMP compiled: True`，`OMP function: True`。

### 3.3 多线程使用策略

REBOUND 这里有两种并行方式:

| 层级 | 机制 | 适合场景 |
|---|---|---|
| C 层 | OpenMP，重力/碰撞部分并行 | 单个大规模仿真 |
| Python 层 | `multiprocessing` 多进程 | 多个独立仿真批处理 |

不要盲目把二者都开满，否则会过度订阅 CPU。经验规则:

```powershell
# 单个大仿真: 用尽 OpenMP 线程
$env:OMP_NUM_THREADS = "16"
python rebound_binary_stream.py --mode file --output temp\streams\trajectory.bin --t-end 20

# 多个 Python worker: 限制每个进程的 OpenMP 线程
$env:OMP_NUM_THREADS = "1"
python test_rebound_threads.py --n-workers 8 --worker-n 1000 --worker-t-end 10
```

如果要在 Python 内动态设置线程数，可通过 `ctypes` 调用 `reb_omp_set_num_threads`；`test_rebound_threads.py` 已用该符号检测 OpenMP 是否编译进扩展。

---

## 4. REBOUNDx 状态

REBOUNDx 是可选扩展，桥接主线测试不依赖它。

普通安装命令是:

```powershell
Set-Location -LiteralPath "reboundx-main"
pip install -e .
Set-Location -LiteralPath ".."
```

当前 Windows/MSVC 实测失败，原因是 `reboundx-main/src/gr_full.c` 使用 C99 动态数组，MSVC 报:

```text
error C2057: expected constant expression
error C2466: cannot allocate an array of constant size 0
error C2133: unknown size
```

所以当前工作区不要把 REBOUNDx pytest 当作桥接项目验收条件。若必须启用 REBOUNDx，需要走 C99 兼容编译器路径，例如 icx/GCC/Clang，并相应修正 `reboundx-main/setup.py` 的 Windows 编译/链接参数。

---

## 5. JoltConsumer 构建

`JoltConsumer.exe` 是 C++ TCP 消费端，接收二进制轨迹帧并驱动 Jolt kinematic bodies。

如需重新配置 CMake，当前机器优先使用 VS 18 BuildTools:

```powershell
cmake -S JoltPhysics-master\Build -B temp\build\jolt-consumer -G "Visual Studio 18 2026" -A x64
```

如果机器只有 VS 2022:

```powershell
cmake -S JoltPhysics-master\Build -B temp\build\jolt-consumer -G "Visual Studio 17 2022" -A x64
```

推荐使用封装脚本构建，它会把 CMake build tree 放在 `temp\build\jolt-consumer`:

```powershell
.\scripts\build_jolt_consumer.ps1 -Config Debug
.\scripts\build_jolt_consumer.ps1 -Config Release
```

已验证 Debug 构建输出:

```text
Jolt.vcxproj -> temp\build\jolt-consumer\Debug\Jolt.lib
JoltConsumer.vcxproj -> temp\build\jolt-consumer\Debug\JoltConsumer.exe
```

手动运行:

```powershell
.\temp\build\jolt-consumer\Debug\JoltConsumer.exe --port 7777
```

预期输出:

```text
[JoltConsumer] Waiting for stream on port 7777 ...
```

---

## 6. 桥接测试

这些是 CDE2 当前最重要的验收测试。它们验证二进制协议、TCP 消费端、碰撞场景和混合引力输出。

### 6.1 二进制协议

```powershell
python test_binary_protocol.py
```

当前实测:

```text
Results: 673 passed, 0 failed, 673 total
```

### 6.2 TCP 端到端

需要先存在 `temp\build\jolt-consumer\Debug\JoltConsumer.exe`。

```powershell
python test_e2e_tcp.py
```

当前实测:

```text
Results: 2 passed, 0 failed
```

该测试覆盖:

- 手写二进制帧 -> `JoltConsumer.exe`。
- `rebound_binary_stream.py --mode tcp` -> `JoltConsumer.exe`。

### 6.3 碰撞 smoke test

建议把输出写到临时目录，避免覆盖根目录样例文件。

```powershell
$p = "temp\test-output\cde2_collision_smoke"
python test_collision.py --scenario two_groups --n 8 --t-end 0.5 --dt-out 0.25 --binary --output-prefix $p
```

当前实测:

```text
Done: 3 timesteps, 48 collisions detected
```

### 6.4 混合引力 + CR3BP smoke test

```powershell
$p = "temp\test-output\cde2_gravity_smoke"
python test_gravity_mixed.py --t-end 0.5 --dt-out 0.25 --n-test-particles 2 --binary --output-prefix $p
```

当前实测: 正常输出 REBOUND JSONL、Jolt JSONL、Jolt binary 文件，并打印 OpenMP 16 线程。

### 6.5 多线程/并行基准

快速功能验证:

```powershell
python test_rebound_threads.py --max-n 50 --gravity-n 30 --n-workers 2 --worker-n 30 --worker-t-end 0.2
```

有意义的性能测试应放大任务，否则 Python 进程启动开销会盖过仿真时间:

```powershell
$env:OMP_NUM_THREADS = "1"
python test_rebound_threads.py --max-n 2000 --gravity-n 1000 --n-workers 8 --worker-n 1000 --worker-t-end 10
```

---

## 7. 上游库全量测试

### 7.1 REBOUND pytest

命令:

```powershell
Set-Location -LiteralPath "rebound-main"
python -m pytest rebound\tests\ -q
```

当前 OpenMP 构建实测结果:

```text
823 passed, 72 failed, 4 errors
```

失败主要分三类:

- WHFast/SABA/TRACE 等高精度能量误差断言与 OpenMP 数值路径不一致。
- `test_server.py` 依赖本地 web/server 行为，容易受环境影响。
- 少量动态生成 helper 方法被 pytest 当作顶层测试收集，报 `fixture 'self' not found`。

结论: **OpenMP 构建下不要用 REBOUND 全量 pytest 作为 CDE2 桥接验收标准**。如果要验证上游 REBOUND 本身，请重新用标准非 OpenMP 构建，然后再跑全量 pytest。

### 7.2 REBOUNDx pytest

当前 REBOUNDx 未成功构建 `libreboundx.cp313-win_amd64.pyd`，所以:

```powershell
Set-Location -LiteralPath "reboundx-main"
python -m pytest reboundx\test\ -q
```

会在收集阶段失败:

```text
FileNotFoundError: ... reboundx-main\libreboundx.cp313-win_amd64.pyd
```

只有在 REBOUNDx 扩展成功编译后，才运行这组测试。

---

## 8. 推荐验收矩阵

日常开发建议跑这一组:

```powershell
python test_binary_protocol.py
.\scripts\build_jolt_consumer.ps1 -Config Debug
python test_e2e_tcp.py
python test_rebound_threads.py --max-n 50 --gravity-n 30 --n-workers 2 --worker-n 30 --worker-t-end 0.2

$p = "temp\test-output\cde2_collision_smoke"
python test_collision.py --scenario two_groups --n 8 --t-end 0.5 --dt-out 0.25 --binary --output-prefix $p

$p = "temp\test-output\cde2_gravity_smoke"
python test_gravity_mixed.py --t-end 0.5 --dt-out 0.25 --n-test-particles 2 --binary --output-prefix $p
```

发布前或改协议/C++ consumer 后，增加:

```powershell
.\scripts\build_jolt_consumer.ps1 -Config Release
python test_e2e_tcp.py
python rebound_binary_stream.py --mode file --output "temp\streams\trajectory.bin" --t-end 3 --dt-out 0.05
```

如果改了 REBOUND 数值核心:

- 先跑 CDE2 验收矩阵。
- 再用非 OpenMP 标准构建跑 REBOUND 全量 pytest。
- 最后切回 OpenMP 构建跑 `test_rebound_threads.py` 和桥接 smoke tests。

---

## 9. 常见问题

### 没有看到 `Using OpenMP with ... threads`

当前 Python 加载的不是 OpenMP 版 `librebound`。重新执行:

```powershell
.\build_with_icx.bat
python -c "import rebound; s=rebound.Simulation(); s.add(m=1); s.integrate(0.1)"
```

### `where icx` 找不到

这不一定是问题。当前 `build_with_icx.bat` 使用绝对路径调用 `icx.exe`。确认:

```powershell
Test-Path "C:\Program Files (x86)\Intel\oneAPI\compiler\2026.0\bin\icx.exe"
```

### `JoltConsumer.exe` 找不到

重新构建:

```powershell
.\scripts\build_jolt_consumer.ps1 -Config Debug
```

### multiprocessing 没有加速

任务太小或 OpenMP 与多进程过度订阅。增大任务并限制 OpenMP:

```powershell
$env:OMP_NUM_THREADS = "1"
python test_rebound_threads.py --n-workers 8 --worker-n 1000 --worker-t-end 10
```

### REBOUNDx 编译失败

当前 MSVC 路径不兼容 REBOUNDx 的 C99 动态数组。桥接主线可以先跳过 REBOUNDx；需要 REBOUNDx 时再单独修正 icx/GCC/Clang 构建路径。

---

## 10. 文件索引

| 文件 | 用途 |
|---|---|
| `build_with_icx.bat` | 当前 Windows 机器的 REBOUND + icx + OpenMP 构建脚本 |
| `rebound-main/setup.py` | REBOUND Python 扩展构建入口，已加入 `OPENMP` 环境变量分支 |
| `rebound_binary_stream.py` | 主二进制协议 streamer，支持 TCP/file |
| `rebound_to_jolt.py` | JSONL streamer，作为参考实现 |
| `JoltPhysics-master/JoltConsumer/JoltConsumer.cpp` | C++ TCP consumer，驱动 Jolt kinematic bodies |
| `test_binary_protocol.py` | 二进制协议解析/尺寸/一致性测试 |
| `test_e2e_tcp.py` | Python streamer 到 JoltConsumer 的 TCP 集成测试 |
| `test_collision.py` | 随机碰撞场景，输出 REBOUND/Jolt JSONL 和 binary |
| `test_gravity_mixed.py` | 混合 N-body + CR3BP 场景 |
| `test_rebound_threads.py` | OpenMP 检测与 multiprocessing 基准 |
| `UE5Plugin/REBOUNDJoltBridge/` | UE5 插件版 TCP/Jolt 桥接 |
