# temp/ — 构建和测试产物

此目录包含所有构建输出和测试临时文件。
目录结构由各构建脚本和测试脚本自动管理。

## 目录结构

```
temp/
├── build/                  # CMake 构建树
│   ├── jolt-consumer/      # JoltConsumer.exe 构建
│   ├── rebound-icx/        # REBOUND icx 构建对象文件
│   └── jolt-ue5/           # UE5 Jolt 库构建
├── streams/                # 二进制流文件输出
├── test-output/            # 测试数据输出 (JSONL + Binary)
├── binary-protocol/        # test_binary_protocol.py 临时文件
├── native-link-artifacts/  # 链接产生的 .lib/.exp
├── logs/                   # 构建日志
├── ue-build-plugin/        # UE5 插件编译包
└── ue-adapter-host/        # UE5 适配器临时项目
```

## 清理

此目录中除 `.gitignore` 和 `README.md` 外的所有内容均被 Git 忽略。
要完全清理：
```powershell
Get-ChildItem temp -Exclude .gitignore,README.md | Remove-Item -Recurse -Force
```
