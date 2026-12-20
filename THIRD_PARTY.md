# 许可范围与第三方来源

PiCarLink 的本地改动和整理工作由 AI 驱动。上游作品保留各自的作者、贡献记录、版权和许可证。仓库不代表厂商，也不授予商标、专利、认证或专有 SDK 的使用权。

## 本仓库

| 范围 | 许可 |
| --- | --- |
| 组合工程，含 OrangeCar 衍生的发送端及其联调代码 | [GPL-3.0-only](LICENSE) |
| `sender/`，`bench/vehicle.py`，`bench/preview.py`，`tests/loopback.py` | GPL-3.0-only，保留被修改上游文件中的声明及下列来源 |
| 可独立复用的原创接收端、桌面工具、其余测试、硬件配置、构建工具、项目文档和贡献模板 | [0BSD](LICENSES/0BSD.txt)，以文件中的 SPDX 和明确的上游声明为准 |
| 原始第三方文件、许可证正文、下载或外部安装的软件和库 | 各自许可，未重新授权 |

0BSD 允许单独复用独立的原创部分，无须额外保留署名。组合分发遵守 GPLv3。发布二进制前，应为接收者提供与该版本匹配的完整对应源码、构建和安装脚本及适用通知，并审查依赖项。仅给出一个上游链接或只提供这个补丁仓库可能无法满足义务。参见 [GPLv3 第 5、6 节](https://www.gnu.org/licenses/gpl-3.0.html) 与 [0BSD 正文](https://opensource.org/license/0bsd)。

## 发送端来源

- 源自 [sbuysse/orangecar](https://github.com/sbuysse/orangecar/tree/31a4625c6e6e8d7de2cc5a53d4ec28b437dfcbdd)，固定版本 `31a4625c6e6e8d7de2cc5a53d4ec28b437dfcbdd`。参见 [上游的来源说明](https://github.com/sbuysse/orangecar/blob/31a4625c6e6e8d7de2cc5a53d4ec28b437dfcbdd/THIRD_PARTY.md)。本仓库根目录保留 GPLv3 全文。准备工具核对并保留上游 `LICENSE` 与 `THIRD_PARTY.md`。
- 上游 iAP2 代码包含 [usenocturne/iap2-rs](https://github.com/usenocturne/iap2-rs) 的 GPLv3 衍生实现。部分媒体和协议代码源自 [omarroth/doubletake](https://github.com/omarroth/doubletake)，上游标注 LGPLv3。这里也保留 [LGPLv3 正文](LICENSES/LGPL-3.0-only.txt)。
- PiCarLink 贡献者在 2026-12-20 整理的改动包含独立 Cargo 工作区、Pi 5 的 USB 角色与恢复、切换前探测、NCM 设备筛选、媒体输入及队列、触控与按键、最小化诊断和台架支持。改动以 `sender/patches/` 和 `sender/carplay/` 提供。未引入上游 Linux 内核补丁。
- `sender/Cargo.lock` 记录 Rust 软件包版本与校验值。外部库仍由 Cargo 和系统软件源提供。打包者可使用 `cargo metadata --locked --format-version 1 --manifest-path build/orangecar/Cargo.toml` 逐项复核。仓库不提供预编译镜像。

## 接收端与外部软件

[Carlink 公开开发说明](https://github.com/xhcoding1998/Carlink/blob/c0fd9f603602a9d4b7852e478c0e9b90c578d90f/OpenCarLinkPC从0到1开发手册.md)提供了无线发现、字段、时序与媒体格式的参考。未找到该项目的明确再分发许可。早期原型用过它的代码，公开仓库不分发该源码、移植脚本、原测试或打包产物。`box/carlink/` 依据协议事实另行实现，并用自造数据比较可观察行为。校验字段的固定测试向量采用 [CRC-16/ARC](https://reveng.sourceforge.io/crc-catalogue/16.htm#crc.cat.crc-16-arc)。

Python、cryptography、PyAV、Pillow、NumPy、FFmpeg、x264、字体、蓝牙和网络工具由使用者从操作系统或各上游安装。其具体构建、版权、编解码许可和适用地区要求需要单独核实。Apple、CarPlay、ICCOA、CarLink、Raspberry Pi、标致和百度等名称仅用于说明互操作目标。
