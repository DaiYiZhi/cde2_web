# Windows Source 与 WSL Native Runtime

本文解释 CDE2 hybrid workspace 的职责边界、路径模型、managed sync 和恢复
原则。机器安装步骤只在 [windows-wsl-install.md](windows-wsl-install.md)，
日常命令只在 [QUICKSTART_zh-CN.md](../QUICKSTART_zh-CN.md)。

## 一个 source authority，两个 native execution domains

```text
任意本地 Windows Git clone
  唯一可编辑源码 + 唯一 Git authority
  ignored upstream ephemeris raw + source-tool cache（不属于 Git source）
                    |
                    | managed one-way sync
                    | lock + manifest + race/tamper/symlink checks
                    v
WSL native per-checkout shadow
  Linux Python / Node / CMake / Ninja / tests / scratch builds
                    |
                    | verified immutable assembly
                    v
WSL XDG data installation
  content-addressed runnable Python/frontend/Jolt payload
```

Windows 还负责浏览器和独立的 GMAT worker。WSL 从不加载 `gmatpy` 或运行
Windows GMAT executable；它通过 authenticated loopback bridge 调用 GMAT。

公共工具支持任意本地 Windows 盘符，以及包含空格或 Unicode 的路径。当前
维护工作站使用 `D:\Code\cde2_web`，这不是 runner 的硬编码要求。

## 禁止的共享方式

不要：

- 编辑 WSL shadow 或 immutable payload；
- 用 Linux Git 操作 Windows mount、shadow 或旧 `/home/...` checkout；
- 把 shadow 当作第二个 Git checkout；
- 复用旧 OneDrive checkout 或仓库内 `.conda`；
- 在 Windows/WSL 间共享 Conda env、`node_modules`、Playwright browser、
  CMake tree 或 native binary；
- 把 generated frontend、logs、普通 test output 或 runtime state 复制回
  tracked source；ephemeris 工具唯一允许的 source-local 派生位置是 ignored
  `temp/ephemeris/`；
- 在 source 中创建 `static/`、`dist/` 或 runtime installation。

managed sync 是严格单向的。所有 source changes 都在 Windows 编辑后由下一条
高层命令同步。

## Per-checkout WSL state

默认根为：

```text
${XDG_STATE_HOME:-$HOME/.local/state}/cde2_web/<source-path-hash>
```

hash 根据规范化 Windows source path 计算，使不同 clone 不会争用 shadow，
同一个 clone 则保留缓存与用户配置。可用 `-StateRoot` 或
`CDE2_WSL_STATE_ROOT` 覆盖；目标必须是绝对 native WSL path，不能位于
`/mnt/<drive>`，也不能与 source 互为父子目录。

主要内容：

```text
<state-root>/
  workspace/                         managed source shadow
    src/ third_party/ tests/ ...
    temp/artifacts/<Config>/<id>/    scratch frontend/Jolt + WSL build manifest
    temp/build/                      CMake/Ninja cache
  source-manifest.json               source identity and per-file metadata
  sync.lock                          cross-process synchronization lock
  playwright/                        pinned Chromium cache
  installed-runtime/
    operator/config-v3.wsl.json      mutable Operator configuration
    runs/ logs/                      process ownership and bounded logs
```

旧 v1/v2 Operator config 是只读 migration input。首次采用新 per-checkout state
时，若旧 state 的 source identity 匹配，runner 最多复制一次用户配置种子；不
移动、不覆写、不删除旧 shadow/state。v3 persistence 完成后，legacy 文件仍
保留。

## Immutable WSL installation

成功 build 把可运行 payload 安装到：

```text
${XDG_DATA_HOME:-$HOME/.local/share}/cde2/installations/
  <Config>/<runtime-digest>/
```

`CDE2_WSL_INSTALL_ROOT` 只用于显式隔离（例如 unpacked release verification）。
每个目录由 `runtime-manifest.json` 覆盖完整文件集合及 SHA-256。目标已存在时
只验证并复用；不会就地修改。payload 包含：

- first-party `cde2` Python package；
- 独立安装的 vendored REBOUND 和 REBOUNDx Python layer；
- production frontend；
- native `bin/JoltConsumer`；
- tracked examples/resources 与 runtime launcher；
- third-party licenses。

它不包含 mutable Operator state、`third_party/ephemeris/kernels/` 中的本机
SPICE raw、`temp/ephemeris/` cache、GMAT、token 或 Git metadata。

## Windows installation and data

根 `build` 同时发布一个轻量 Windows selection/launcher 层。默认是 source
clone 的 sibling `cde2_runtime`；当前工作站为：

```text
D:\Code\cde2_runtime\
  cde2-runtime.ps1
  current.json
  installations\<Config>\<runtime-digest>\<host-binding-digest>\
  temp\ephemeris\
    downloads\ outputs\ rails\ tests\
  data\
    rails\
  packages\
```

Windows installation record 引用 immutable WSL payload 和 Windows GMAT
worker，并记录完整文件 hash。host-binding digest 隔离 distro、用户、Conda、
state root 和 source provenance，避免同 runtime digest 错接旧环境。
`-InstallRoot`/`CDE2_INSTALL_ROOT`、`-DataRoot`/`CDE2_DATA_ROOT` 与
`-TempRoot`/`CDE2_TEMP_ROOT` 可覆盖 Windows install、持久数据和 disposable
cache roots。不要把它们设到 source checkout 内部，也不要使用包含 source
checkout 的父目录。`-EphemerisRoot`/`CDE2_EPHEMERIS_ROOT` 可选择另一个包含
同结构 manifest/kernels 的本地 Windows raw root；默认仍是 source 内的
`third_party/ephemeris/`。`DataRoot` 只表示用户持久数据，不改变另外两类根。

## Ephemeris raw、metadata 与 cache

星历数据按来源和生命周期分为三类：

| 类别 | 逻辑/物理位置 | 所有权与生命周期 |
|---|---|---|
| 上游 raw kernels | `<SourceRoot>\third_party\ephemeris\kernels\` | BSP/TLS 等机器本地只读输入；必须匹配 tracked kernel manifest；ignored，不进入 Git、shadow、payload 或 source ZIP |
| 第一方 metadata | `resources/ephemeris/body_constants.json` | CDE2 维护并受版本控制；随 managed source、payload 和 source ZIP 发布 |
| 派生候选 cache | 逻辑 `temp/ephemeris/{downloads,outputs,rails,tests}` | `.part`、生成的 snapshot、REBOUND output、候选 CDE2TRK1 Rail 与测试数据；可删除并重建，永不提交 |
| 正式采用的 Rail 本体 | 逻辑 `data/rails/` | streamer/Jolt 的持久输入；显式采用动作验证候选后在 DataRoot 内原子提升；不进入源码、payload 或 source ZIP |

在 Windows source 上直接执行维护工具时，cache 的物理根是
`<SourceRoot>\temp\ephemeris`。从 installed runtime 执行同一逻辑动作时，默认
物理根是 `<InstallRoot>\temp\ephemeris`；显式 `TempRoot` 时则是
`<TempRoot>\ephemeris`。转换输出路径不能回退到 `DataRoot`。正式采用 Rail 时，
Operator 必须先验证候选，在 DataRoot 内暂存并原子替换逻辑 `data/rails/` 目标，
成功后才更新组件配置；其他需要长期保存的研究结果由用户显式写入持久数据
目录，小型稳定 fixture 则经审阅后加入 `examples/` 或 `tests/`。

tracked-only managed sync 不复制 ignored raw kernels 或 cache。WSL ephemeris
工具只能通过 runner 提供的已验证、只读 raw 映射和显式 cache 映射访问它们；
不得把 2 GB 级 kernel 混入 source digest 或 immutable payload。派生 cache 的
生成记录应绑定输入 kernel、body constants、转换参数和输出的 SHA-256。

## Source discovery and sync safety

Windows `git.exe` 是受控 source 文件发现与 revision 的唯一 authority。WSL
runner 可以通过 interop 做 read-only `rev-parse`、`status` 和 tracked-file
discovery；`tools/wsl/bin/git` 拒绝 Linux Git。

每个 build/test WSL stage 只准备一次 workspace：

1. 读取 Windows source/release identity 与 content digests；
2. 获取 per-checkout sync lock；
3. 验证 Windows mount、native state 及互不包含关系；
4. 拒绝 shadow root、parent 或 leaf symlink；
5. 比较 source manifest，向临时文件复制并 atomic replace；
6. 删除只属于上一个 manifest 的 stale managed files；
7. 保留 WSL-owned mutable state；
8. 写入新 source manifest；
9. 再取 source identity；执行期间 source 改变则整条命令失败。

后续 build/test 还会验证 shadow 未被篡改。不要手工修复 shadow 或 manifest；
重新运行 root build 让同步器从 Windows source 恢复。

## Runner selection and environment guard

根 `cde2.ps1` 调用 `tools/wsl/run.ps1`。选择优先级是：

```text
命令行参数
  > CDE2_WSL_DISTRO / CDE2_WSL_USER / CDE2_WSL_CONDA_BASE /
    CDE2_WSL_CONDA_PREFIX / CDE2_WSL_STATE_ROOT
  > 自动发现的 WSL 默认发行版、默认用户、Conda 和 XDG state root
```

`run.ps1` 使用所选发行版自己的 `wslpath` 转换 Windows source，并以 UTF-8
Base64 数组转发每个参数，保留空格、Unicode 和空字符串。
`tools/wsl/dev.sh` 激活 exact-lock 环境后，将 PATH 限制为 active Linux Conda
和 Linux system tools，仅恢复 read-only Windows `git.exe` interop。这样
Python、Node、CMake 和 Ninja 不会意外回退到 Windows 版本。

同一层统一 `TMPDIR`、`PYTHONNOUSERSITE`、pycache、Playwright cache 和
loopback proxy bypass。`doctor` 与 source-digest 基础探测可使用发行版 system
Python，因此即使 `cde2-wsl` 尚不存在也能输出完整诊断；其他动作必须激活
exact-lock project environment。

## Loopback and process ownership

Operator、Dashboard、JSONL/binary control、Jolt 和 GMAT bridge 都只能绑定
`127.0.0.1`：

| Port | Owner |
|---:|---|
| 7777 | Dashboard JSONL listener |
| 7778 | JSONL REBOUND control |
| 7779 | binary REBOUND control |
| 7780 | JoltConsumer binary listener |
| 8787 | Operator HTTP/API |
| 8788 | Dashboard HTTP/WebSocket |
| 8791 | authenticated Windows GMAT bridge |

未知进程占用端口时，runner 报告具体 owner 并失败；不会切换到 `0.0.0.0`、
自动换端口或强杀进程。`stop` 依据 runtime digest、run ID、PID/start time 和
state records 只停止 owned components。兼容的外部 GMAT bridge 可以复用，
但 CDE2 不取得其生命周期所有权。

## GMAT token boundary

Windows token 位于 `%LOCALAPPDATA%\CDE2\config\gmat-bridge.token`，ACL 只允许
当前用户。worker driver 通过 stdin 同步到所选 WSL 用户的
`~/.config/cde2/gmat-bridge.token` 并设置 `0600`。

token 绝不进入 argv、URL、logs、build/release manifest、source package 或
test fixture。不要为排错打印 token。

GMAT runtime、Conda prefix 和 workers 保持在 `%LOCALAPPDATA%\CDE2`；worker
按 runtime digest 内容寻址。runtime inputs 改变后必须重新 build，旧 worker
不会被 mutable source 直接执行。

## Recovery principles

- 先运行 root `doctor`，使用它打印的精确修复命令。
- stale build 只通过 root `build` 修复，不从其他 clone 复制 artifact。
- Operator 卡住先运行 root `stop`；它不会伤害 unknown port owner。
- source race 后等待编辑完成再重试，不关闭 race/tamper checks。
- 旧 state、旧 immutable payload、旧 GMAT runtime/worker 和旧 checkout
  保留一个迁移周期，不自动删除。
- 如确需清理，先 stop，并精确解析该 clone 的绝对 state path；绝不对
  `$HOME`、WSL root、Windows drive root 或未解析变量执行 recursive delete。

## Invariant product boundaries

- Jolt 是 physical contact/collision event authority；Dashboard 不推断生产碰撞。
- 当前 Jolt binary chain 与 Dashboard JSONL chain 并行；Jolt events 只进日志，尚未回流 Dashboard。
- 大型 SPICE/rail bodies 保持 kinematic；dynamic overlays 由 REBOUND/Jolt/flight dynamics 驱动。
- 高频 `time`/`t` 保持相对秒；绝对时间只使用 `time_basis`。
- Unreal source、plugins 和 bridge 始终留在 `cde2_unreal`。
