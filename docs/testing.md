# 从无硬件验证到停车复测

## 可以独立重现的测试

按[安装手册](install.md)准备依赖和上游源码。在 Linux 普通用户环境运行。合成测试占用本机回环接口若干端口，不要并行启动两套。运行中不读取真实配对数据、不操作 USB、不需要手机。

| 命令 | 覆盖范围 |
| --- | --- |
| `bash tools/verify.sh unit` | 生成源码一致性、Python 接收与桌面测试、设备树编译、Rust 构建与测试 |
| `bash tools/verify.sh quick` | 上述项目及 720p、标致 IVI 原生宽屏两次本地端到端验证 |
| `bash tools/verify.sh full` | 总计 9 场，增加 80 ms 突发、静止 22 秒、音视频同停 18 秒、兼容画面、拒绝协商、首帧超时、通用模式与自定义视口 |
| `bash tools/build_arm64.sh` | ARM64 发布构建、目标架构单测和本地 Debian 包校验。x86-64 环境需交叉工具链和 QEMU |
| `python3 -m unittest discover -s desktop` | 日志分析和 SSH 参数测试，可在 Windows 单独执行 |
| `python3 tools/audit.py` | 发布路径、文件类型、常见明文敏感信息和文档内链检查 |

`tests/clip.sh` 用 FFmpeg 合成中心和边缘标记、双声道不同频率的信号。`tests/loopback.py` 扮演手机，`bench/vehicle.py` 和锁定的上游模拟器扮演车机，实际运行项目接收端和 Rust 发送端。验证项包括配对卡片、媒体协商、实际解码、触控回传、播放暂停、断开和下一次连接。不会记录真实屏幕。

### 首轮验证记录

本轮开发验证环境为 Debian 13 x86-64、Python 3.13、PyAV 14.2、FFmpeg 7.1、Rust 1.100.1。ARM64 用 QEMU 用户模式复核 Rust 测试。桌面解析另在 Windows Python 3.12 验证。

- Rust 测试 297 项，Python 接收端、部署与发布检查 36 项，桌面测试 10 项。完整测试以本机实时输出为准。
- 一轮 9 场合成测试中共输入、转发和解码各 2,529 帧，音频序号错误 0 次。突发、暂停和超时场景累计观察到 4 次队列裁剪、2 次欠载。这个快照不能代替真实听感与长时间稳定性验证。
- 原型有标致 IVI 车机实车记录。公开版更换了手机协议实现、设备标识和安装路径。当前缺少这版的物理 USB 切换、真实蓝牙发现、手机快速重连、实际显示与音响复验。

看每行 JSON 的 `ok`，然后对照 `input_frames`、`output_frames`、`phone` 和 `drops`。`phone` 是模拟车机成功解码并识别为手机画面的帧数。`queue_drops`、`queue_empty` 为最近一次音频统计快照，不能推断损失了多少可听时间。收到成功应答也不能证明每个按键都触发了预期动作。

## 桌面预览及匿名摘要

仅在空闲台架使用。先在电脑上完成正常 OpenSSH 主机密钥核实，使用自己的 SSH 配置别名。下面的 `carlink-bench` 是占位名称。桌面工具要求免交互认证，关闭代理转发，拒绝未知主机密钥。不要把 SSH 配置或密钥放入仓库。

桌面窗口需要 Python、Tk、[预览依赖](../desktop/requirements.txt)，可选 FFmpeg 的 `ffplay`。Linux 上 Tk 通常由 `python3-tk` 提供。Windows 可用 `py -3` 代替 `python3`。`--check` 只需要 PyAV，导出摘要只用标准库。

```bash
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r desktop/requirements.txt
python3 desktop/preview.py --host carlink-bench --wide --check
python3 desktop/preview.py --host carlink-bench --wide
python3 desktop/export.py --host carlink-bench
```

- 远端使用 `sudo -n /usr/sbin/picarlink-preview` 和 `sudo -n /usr/sbin/picarlink-status`。安装包不改 sudoers。若本机策略禁止无交互运行，可在树莓派终端用 `sudo picarlink-status` 查看，或由设备管理员按需限制到预览的无参数 / `--wide` 两种调用与状态命令的 `--list` / `--all --raw` 两种调用。不要放行任意 Python 或 shell 命令。
- `--wide` 模拟 1920×640，省略时模拟 1280×720。`--check` 检查解码与控制响应。主窗口默认静音，点按钮才启用音频。鼠标和按钮可以操作已连接手机，关闭窗口再连接车辆。
- 导出结果在本地 `reports/`，其中 `vehicle.txt` 区分台架和车辆会话。该目录不进 Git。只转述已匿名化的关键计数，禁止直接作为公开附件。
- 台架预览通过以太网和回环接口接通媒体，不经过物理 USB、车机扬声器和车辆按键。

## 可选的 USB 角色测试

只有专用 Pi 5、独立电源、稳定有线管理、启动盘独立于 USB、无车机或其他数据主机连接、无预览与配对时才能进行。`sudo bash bench/check_pi5_roles.sh --idle-bench` 会短暂停止发送端，切换并复位同一 DWC2 控制器，分别检查正常退出和中断清理。先阅读脚本，准备本地恢复终端。常规构建和 CI 均不执行该操作。

## 停车复测清单

1. 关机后改变接线。确认供电、散热和线材符合[硬件说明](hardware.md)。只在停稳、允许安全操作时测试。
2. 车机完全启动后连接盒子，先记录是否弹窗。弹窗出现时选一次 CarPlay，完成连接。下一次正常上电用同一端口重测，区分首次确认和每次询问。
3. 手机启用蓝牙和 Wi-Fi，进入系统车联，选择 `PiCarLink` 或 `Pi CarLink`，按提示输入屏幕六位码。检查画面边缘、四角、中心、拖动、返回、暂停、恢复、上一首和下一首。
4. 静置并暂停音频，再恢复。比较媒体队列与是否真的有爆音、卡顿。测试一次正常关机后的重连，记录是否再次要配对。
5. 每种接线只改一个变量。若出现欠压、异常温升、重启或 USB 反复枚举，停止测试并返回台架。发布结论时写清验证次数和未测项目。
