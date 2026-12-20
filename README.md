# PiCarLink

**让原生支持有线 CarPlay 的车机，接入支持无线 ICCOA CarLink 的安卓手机。**

PiCarLink 是一个运行在 Raspberry Pi 5 上的实验性转接盒。车端仍从有线 CarPlay 入口进入，手机通过蓝牙发现盒子，再通过专用 Wi-Fi 传送画面与声音。触屏和部分方向盘按键可以反向控制手机。

**本项目完全由 AI 驱动。** PiCarLink 的程序开发、适配、测试设计、排障和文档整理由 AI 完成。人类提供目标、硬件和实车反馈。上游开源作者的工作单独列在[来源与许可](THIRD_PARTY.md)。

**当前阶段为 0.1.0-alpha.1 源码预览。** 早期原型已在标致 IVI 车机使用，公开版重写了手机接收协议、整理了安装方式，仍待真机复测。项目独立开发，与相关设备厂商无隶属或认证关系。

[硬件怎么选](docs/hardware.md) · [安装与回退](docs/install.md) · [台架与测试](docs/testing.md) · [故障排查](docs/troubleshooting.md) · [适配其他车机](contribute.md) · [AI 工作指南](agent.md)

## 先确认是否适合

| 你已有的条件 | 需要确认的事 |
| --- | --- |
| 车机 | 同一个 USB 数据口能用 iPhone 数据线启动有线 CarPlay。有些车上的其他口只能充电 |
| 安卓手机 | 系统车联设置支持**无线 ICCOA CarLink**。CarLink、CarLife、Android Auto 是不同的接入协议 |
| 树莓派 | Pi 5 Model B，板载蓝牙与 Wi-Fi，64 位 Raspberry Pi OS Lite，独立以太网管理 |
| 线材和电源 | USB-C 需要数据能力。先核对供电余量和散热，禁止把两路 5 V 电源直接并联。[接线边界](docs/hardware.md) |

这里的 `wired-carplay-to-wireless-iccoa-dongle` 描述从车机原有接口到新增无线能力的转换。它不提供无线 iPhone CarPlay、Android Auto、百度 CarLife、手机通话或麦克风回传。不会刷写车机固件。

## 信号怎样走

```text
安卓手机  ── BLE 发现、专用 Wi-Fi、ICCOA ──►  Raspberry Pi 5  ── USB-C 有线 CarPlay ──►  车机
         ◄──────── UIBC 触控与媒体按键 ───────                 ◄──── HID / iAP2 ───────
```

- 手机端由 Python 处理蓝牙引导、配对、屏幕协商、H.264 / AAC 接收和输入回传。每次启动热点生成新口令，无需提供家庭 Wi-Fi 密码。
- 车机端用 Rust 处理 USB 设备枚举、数据角色切换、iAP2、NCM 和媒体会话。服务间走本地 Unix 套接字，投屏过程中不保存画面或录音。
- 第一次连接按车机画面上的六位码配对。断开后保留本机身份和已确认的配对记录。维护时请把这些文件当作私密数据。

## 当前验证范围

| 场景 | 证据与边界 |
| --- | --- |
| 标致 IVI 车机 | 早期原型有 1920×640、目标 30 fps 的持续投屏、媒体音频、触屏和实体按键记录。当前公开版等待整机复验 |
| `peugeot-ivi` | 1920×640 优先。手机不接受原生尺寸时，下次连接尝试一次 1280×720。该配置会把兼容画面横向铺满，比例可能改变 |
| `generic` | 按 HID 描述符解释触控，保留画面比例，黑边区域不接受首次落点。已通过合成台架 |
| `pixels-1280x480` | 针对指定尺寸的像素坐标示例，保留比例。已通过合成台架 37 点测试 |
| 其他车机与手机 | 未经用户实测的组合请标记为待验证。[提交兼容性报告](CONTRIBUTING.md) |

**关于 CarPlay / CarLife 二选一**，盒子只请求车端 CarPlay 路径。原型日志中的 CarLife 能力标记来自车机的识别信息。当前关闭了 USB 切换前的额外附件会话，保留必要的枚举、延迟探测和切换后的输入。弹窗由车机控制，尚无依据承诺每次自动进入。见[停车验证](docs/testing.md)。

## 先用合成数据试跑

推荐 Debian 13 或 Raspberry Pi OS Lite 64 位，使用普通用户。需要稳定版 Rust、Git、Python 3、FFmpeg 和设备树编译器。先按[构建依赖清单](docs/install.md)准备环境。第一次运行会下载固定版本的 OrangeCar 和 Cargo 依赖。

```bash
python3 tools/prepare_sender.py --fetch
bash tools/verify.sh quick
```

以上命令只准备源码、编译并在本机回环接口上模拟手机和车机。无需手机、车辆、蓝牙设备或 root 权限。完整的九场景验证用 `bash tools/verify.sh full`。安装到专用树莓派请接着读[安装手册](docs/install.md)，有离线源码、ARM64 交叉编译、设备树、启用和卸载步骤。

## 开发入口

| 想做的事 | 从这里开始 |
| --- | --- |
| 修改显示比例、触控或实体键 | [适配教程](contribute.md) · [显示策略](box/viewport.py) · [HID 映射](sender/carplay/src/ivi.rs) |
| 理解手机协议、USB 切换和进程边界 | [架构](docs/architecture.md) · [接收端](box/carlink/) · [发送端补丁](sender/patches/) |
| 通过以太网在电脑上预览和导出摘要 | [台架说明](docs/testing.md) · [桌面工具](desktop/) |
| 使用 AI 修改项目 | [AGENTS.md](AGENTS.md) · [agent.md](agent.md) |
| 报告问题或提交改动 | [贡献规范](CONTRIBUTING.md) · [隐私与安全](SECURITY.md) · [变更记录](CHANGELOG.md) |

## 许可

独立原创部分采用 [0BSD](LICENSES/0BSD.txt)。车机发送端基于 [OrangeCar](https://github.com/sbuysse/orangecar/tree/31a4625c6e6e8d7de2cc5a53d4ec28b437dfcbdd)，整个组合工程按 [GPLv3](LICENSE) 分发。发布二进制前请先阅读[完整来源、适用范围与分发义务](THIRD_PARTY.md)。

仅在有权操作的设备上使用。请在停车状态完成配对、调试和操作验证。项目没有经过车规、安全关键用途或官方兼容性认证。
