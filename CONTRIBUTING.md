# 参与 PiCarLink

项目完全由 AI 驱动，欢迎人类提供兼容性证据、复现条件和实际驾驶环境之外的停车验证。使用 AI 编写的改动也要由提交者审阅并确认来源及授权。

## 适配入口

第一次接另一台车机请按 [contribute.md](contribute.md) 的顺序操作。优先提交一个可复现的合成用例，或一条说明“最后成功到哪一步”的匿名报告。使用 AI 助手时请先读 [agent.md](agent.md)。

| 变更 | 提交前至少提供 |
| --- | --- |
| 兼容性报告 | 匿名车机称呼、屏幕尺寸、使用的配置、最后成功事件、可重复次数、实际表现 |
| Python 协议或显示 | 正常输入、错误输入、边界、断开清理，`python3 -m unittest discover -s tests` |
| 车机端 Rust 或 USB | 可审查的项目源码或补丁、模拟用例、恢复策略、`bash tools/verify.sh full` |
| 桌面工具 | `python3 -m unittest discover -s desktop`，说明是否实际预览或只跑了解析器 |
| 安装和打包 | ARM64 包解包清单、服务检查、升级与卸载影响，标明是否在 Pi 上安装 |
| 文档 | 校对命令和相对链接，运行 `python3 tools/audit.py` |

## 发起修改

1. 基于主分支建短分支。先看 `git status`，每次解决一个可解释的问题。
2. 依据[安装手册](docs/install.md)准备依赖，按[验证手册](docs/testing.md)重现原问题，补测试，再改实现。格式化 Python 用 `ruff format box bench desktop hardware tests tools`，质量检查用 `ruff check box bench desktop hardware tests tools`。修改新增 Rust 模块时仅格式化相应文件，避免整棵上游树的无关变动。
3. 标记合成台架、ARM64 仿真、真实树莓派或真实车辆的验证层级。尚无硬件时写清缺项即可。请在停车状态操作。
4. 执行 `git diff --check`、`git diff --cached --check`、`python3 tools/audit.py`，逐行看待提交内容。确认 Git 作者名、邮箱和分支名符合自己的公开偏好。
5. 在 PR 描述中说明原现象、改动范围、验证证据、已知限制及回退方式。不要上传未经处理的终端截图或压缩诊断包。

## 隐私与许可

请遵守[隐私约定](SECURITY.md)。用模拟数据替换标识符、触控点、日志时间、设备地址和凭据。贡献者应有权按相应文件的许可证提交所提供内容。可分离的原创接收端及工具采用 0BSD，发送端和相关联调代码遵循 GPLv3，组合工程按 GPLv3 分发。参阅[范围和来源](THIRD_PARTY.md)。不得提交来源不明的二进制、未授权代码、认证材料或绕过认证的实现。
