# CDE2 本地源码 Release

CDE2 当前只生成本地、可复现的开发源码 ZIP。它不生成 Docker/OCI、Windows
installer、binary runtime bundle 或 GitHub Release，也不上传远端。

## Release 前置条件

在 Windows source checkout 根目录执行：

```powershell
.\cde2.ps1 package
```

命令只接受同时满足以下条件的 checkout：

- 当前目录是标准 Git checkout；解压后的 source release 不能再次 package；
- Git 可见的 worktree 完全干净，包含非 ignored 的 untracked 文件时也拒绝；
- HEAD 恰好位于一个且仅一个 `vMAJOR.MINOR.PATCH` tag；
- 使用 `Release` configuration；
- exact Linux Conda lock、frontend/Playwright、Jolt、原生机动 与当前 build
  toolchain 均可用。

`package -Config Debug` 或 `Distribution` 会被拒绝。不要为打包临时修改
源码、manifest 或 tag；先完成审阅和提交，再创建唯一 SemVer tag。
按项目规则 ignored 的 `third_party/ephemeris/kernels/` raw 文件和
`temp/ephemeris/` cache 可以留在原位；它们不参与 Git dirty 判定，也不会进入
源码包，无需为 release 删除或移动。

## Package gate

`package` 复用公共实现，依次完成：

1. 记录 tag、commit、source content digest 和 runtime input digest；
2. 执行同一套 Release `build`，生成 immutable WSL runtime 与匹配的 Windows
   launcher；
3. 执行完整 `test`，不允许跳过 Playwright、Jolt TCP e2e 或原生机动验收；
4. 通过 Windows `git.exe archive HEAD` 取得 tag 中的 tracked source；
5. 以稳定顺序和固定 ZIP metadata 生成源码 ZIP；
6. 验证 ZIP 路径安全、逐文件 size/hash、文件集合和 content digest；
7. 解压到名称含空格的新临时 Windows 路径；
8. 从 ZIP 内的 exact linux-64 lock 创建全新临时 WSL Conda prefix，
   在全新 WSL state/install roots 中按 REBOUND → REBOUNDx 顺序 bootstrap；
9. 对解压副本执行 `version`、build、doctor、完整 test，以及
   `start -NoBrowser`/stop smoke；
10. 全部通过后，原子发布 ZIP、外置 manifest 和 checksum。

任何 gate 失败都不会把 staging 内容报告为 release。旧 package 不会被部分
覆盖。

## 输出位置

输出位于当前 Windows install root 的 `packages` 目录。默认 clone 为
`D:\Code\cde2_web` 时：

```text
D:\Code\cde2_runtime\packages\
  CDE2-Source-vX.Y.Z.zip
  CDE2-Source-vX.Y.Z.manifest.json
  CDE2-Source-vX.Y.Z.sha256
```

使用自定义 root：

```powershell
.\cde2.ps1 package -InstallRoot "E:\CDE2 Releases"
```

此时输出为 `E:\CDE2 Releases\packages\...`。package 从不在 source checkout
创建 `dist/`。

ZIP 内只有一个根目录：

```text
cde2_web-vX.Y.Z/
```

## Source payload

正式 packager 读取 `git archive HEAD`，不遍历工作树；因此 ignored、
untracked、下载或机器状态不能混入 ZIP。主要 tracked 内容包括：

- `src/cde2/` first-party Python runtime；
- `src/frontend/` frontend source 与 lockfile；
- `src/native/jolt_consumer/` native integration；
- `third_party/jolt/`、`third_party/rebound/`、`third_party/reboundx/` 的
  vendored source 与 licenses；
- `third_party/ephemeris/` 中受版本控制的 README（含上游 attribution）、
  kernel manifest 与 `kernels/.gitignore` sentinel（不含本机 raw 二进制）；
- `tests/`；
- `examples/inputs/` 与 `examples/replays/`，包括
  `examples/inputs/many_body_100.bin`；
- `resources/` 中的第一方 metadata（包括
  `resources/ephemeris/body_constants.json`）、`config/environments/`、
  `tools/`、文档与 root runner；
- packager 注入的 `CDE2_RELEASE.json`。

源码 ZIP 明确不包含：

- `.git`、ignored/untracked files 或本机配置；
- GMAT runtime、download cache、Windows worker/Conda env 或 token；
- Windows `cde2_runtime` installation/data/packages；
- WSL XDG state、shadow、immutable payload cache 或 Operator 用户配置；
- `third_party/ephemeris/kernels/` 中 ignored、manifest 校验后的本机 SPICE
  raw kernels，以及任何未完成下载；
- 源码工具的 `temp/ephemeris/`、installed runtime 的
  `<InstallRoot>\temp\ephemeris`，以及所有 generated snapshot、REBOUND input、
  candidate Rail 与测试 cache；
- `node_modules`、Playwright browser、Python bytecode；
- CMake/Ninja build tree、native executable、logs 或 test reports；
- generated frontend `static/`（该目录不属于当前 source layout）。

## Deterministic ZIP contract

文件按 repo-relative UTF-8 path 的字节顺序稳定排列。每个 ZIP entry 使用 tag
commit 的 UTC 时间（按 ZIP 两秒精度）、固定 Unix mode metadata、固定
DEFLATE level 9 和固定 JSON 序列化。相同 tag、commit 与工具实现连续打包的
ZIP SHA-256 必须一致。

`.sha256` 使用通用格式：

```text
<64 lowercase hex>  CDE2-Source-vX.Y.Z.zip
```

外置 `CDE2-Source-vX.Y.Z.manifest.json` 记录 archive name、size、SHA-256、
tag、commit、content digest，并内嵌完整 release manifest 副本。

## `CDE2_RELEASE.json`

ZIP 内置 manifest 的 schema 是 `cde2.source-release.v1`，记录：

- version、tag、40-character commit 和 tag commit UTC time；
- source content digest；
- 每个 payload 文件的 relative path、size、mode 和 SHA-256；
- 用户机动方案、ephemeris raw/cache 排除和 Jolt event-routing 限制。

manifest 不递归列出自身。解压目录没有 `.git` 时，runner 以该 manifest 作为
只读 release identity，并重新计算本地内容状态：

```powershell
.\cde2.ps1 version
```

输出会区分 `pristine` 与 `modified`。解压后的 source 可以执行
`doctor/build/test/start/stop`；修改 runtime input 会产生新的 runtime digest，
仅修改文档或测试则只更新本地 source provenance，并可复用相同 payload。任何
本地修改都不会篡改内置 tag/commit，解压副本也不能再次执行 `package`。

源码 ZIP 具备星历目录合同和 kernel manifest，但不携带上游 raw 二进制。若
需要从解压副本重新生成 snapshot/rail，应先按
[安装指南](windows-wsl-install.md#7-可选准备-spice-原始星历内核)把所需 kernel
下载并校验到该副本 ignored 的 `third_party/ephemeris/kernels/`；生成结果仍写入
其 `temp/ephemeris/` 或所选 installed `TempRoot`，不能写入 `resources/`。

## 手工验证 release

检查 ZIP checksum：

```powershell
$PackageRoot = "D:\Code\cde2_runtime\packages"
Get-FileHash "$PackageRoot\CDE2-Source-v1.2.3.zip" -Algorithm SHA256
Get-Content "$PackageRoot\CDE2-Source-v1.2.3.sha256"
```

完整 ZIP manifest 验证由 `package` 自动执行，检查安全路径、唯一根、
manifest schema、文件集合、逐文件 hash 和 aggregate content digest。
维护者单独检查已有 ZIP 时，也必须通过受管 WSL driver 使用锁定环境
（将参数中的路径替换为该 ZIP 的实际 WSL 挂载路径）：

```powershell
.\tools\wsl\run.ps1 -DevArguments @(
  'exec', '--', 'python', 'tools/release/package_source.py',
  '--verify', '/mnt/d/Code/cde2_runtime/packages/CDE2-Source-v1.2.3.zip'
)
```

此只读诊断不替代完整 package gate。归档源始终由 Windows Git 创建，
WSL packager 先复制并验证其 SHA-256，再检查 HEAD 未变化后读取。

## 常见拒绝原因

### Worktree dirty 或有 untracked 文件

使用 Windows Git 审阅并提交/移走相关文件。不要用 broad clean/reset 命令
删除不属于本次 release 的工作。

### Tag 不合法

HEAD 必须恰好有一个形如 `v1.2.3` 的 tag。无 tag、多个 tag、非 SemVer tag
或 tag 不在 HEAD 均会在 build/package 写入前失败。

### Runtime/build stale

package 会重新运行 Release build；若 runtime inputs、toolchain 或 Windows launcher
无法形成 matching manifests，则失败。按错误修复安装，不要复制其他 clone
的 artifact。

### 原生机动、Jolt 或前端 gate 失败

缺少/跳过 Jolt、原生机动或 Playwright 都是 release failure。`test -Quick` 的
成功不能替代完整 gate。

### Unpacked verification 失败

这通常暴露 package 缺失 required file、安装文档与 exact locks 不一致、路径
含空格处理错误、secret/runtime 污染，或 source release 对 `.git` 的错误依赖。
修复 source 和测试后创建新 commit/tag；不要修改已生成 ZIP。

## 分发边界

本流程只验证技术可复现性，不扩大分发授权，也不改变项目第一方许可证。
源码包保留 tag 中的第三方 LICENSE/NOTICE。未来若公开发布正式 release、组合
binary runtime，必须单独确认第一方许可证和所有组合分发
义务。
