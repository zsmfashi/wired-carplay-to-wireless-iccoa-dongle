# 安装与回退

适用于专用的 Raspberry Pi 5 和 Raspberry Pi OS Lite 64 位（Trixie）。先完成[硬件检查](hardware.md)。以下步骤只在自己的台架树莓派上操作。准备好以太网 SSH 和可恢复的启动盘，USB-C 使用独立台架电源，断开车机数据线。

> 本文中的配置会占用板载蓝牙、`wlan0` 和 USB-C 控制器，运行时限制非以太网 SSH。已有蓝牙业务、依赖无线管理、用 USB 网络启动或正在运行其他 Gadget 的机器请勿直接套用。不要在旧原型系统上叠装。全程无需写入车机、修改系统账户或提供手机密钥。

## 1. 构建与预检

普通用户在仓库根目录操作。先在 `sudo raspi-config` 设置实际所在地的 WLAN 国家，确认 `iw reg get` 和 `rfkill list` 正常。参见[树莓派官方无线设置](https://www.raspberrypi.com/documentation/computers/configuration.html)。在 `eth0` 上另开一次 SSH 确认管理通道可用，记录下面各项的原始状态，回退时使用。

```bash
uname -m
cat /proc/device-tree/model
findmnt /boot/firmware
systemctl is-enabled bluetooth.service hostapd.service dnsmasq.service
systemctl is-active bluetooth.service hostapd.service dnsmasq.service
nmcli device status
sudo apt update
sudo apt install --no-install-recommends git ca-certificates build-essential pkg-config \
  device-tree-compiler python3 python3-av python3-cryptography python3-numpy python3-pil \
  fonts-wqy-microhei fonts-dejavu-core ffmpeg
```

使用 [rustup 官方安装指南](https://rustup.rs/)安装稳定版 Rust，核实 `cargo -V`、`rustc -V`。本项目使用 Rust 2024 edition，验证版本见[测试记录](testing.md)。1 GB 板建议在散热良好的环境下单任务编译，内存不足可改用下方的交叉编译流程。

```bash
python3 tools/prepare_sender.py --fetch
bash tools/verify.sh quick
python3 tools/package.py
dpkg-deb -I build/picarlink_0.1.0~alpha1-1_arm64.deb
dpkg-deb -c build/picarlink_0.1.0~alpha1-1_arm64.deb
```

网络受限时，先在其他机器准备[固定的上游归档](https://codeload.github.com/sbuysse/orangecar/tar.gz/31a4625c6e6e8d7de2cc5a53d4ec28b437dfcbdd)，用 `python3 tools/prepare_sender.py --source /path/to/orangecar.tar.gz` 替代 `--fetch`。也可传相同提交的源码目录。Cargo 仍需要 crates.io 或已下载的缓存。准备后的目录只放生成源码，Cargo 产物位于 `build/target`。所有构建脚本都从仓库根目录运行。

### 可选的 x86-64 主机交叉编译

在 Debian 13 的普通用户环境安装上面的构建依赖，准备上游，先在本机执行 `bash tools/verify.sh quick`。然后运行以下命令。ARM64 的 Rust 单测会在 QEMU 用户模式下执行。把生成的 `.deb`、`hardware/` 和 `build/picarlink-otg.dtbo` 通过自己的已验证 SSH 通道带到树莓派上，保留目录结构。跨机器复制后比较 `sha256sum`。

```bash
sudo apt install --no-install-recommends gcc-aarch64-linux-gnu libc6-dev-arm64-cross qemu-user
rustup target add aarch64-unknown-linux-gnu
bash tools/build_arm64.sh
```

## 2. 安装文件

回到树莓派。包管理器会安装运行依赖，包括 hostapd、dnsmasq-base、nftables、NetworkManager 和 Avahi。先看 APT 的变更清单，确认没有代替现有管理网络的变动。包内没有自动启动服务的维护脚本。`vcgencmd` 由 Raspberry Pi OS 提供。

```bash
sudo apt install --no-install-recommends ./build/picarlink_0.1.0~alpha1-1_arm64.deb
sudo systemctl daemon-reload
command -v vcgencmd
```

## 3. 首次准备专用板

仅在第一次启用时执行。先确认下列新增文件名没有被其他应用占用，当前配置没有为这台 Pi 5 强制 `dr_mode=host`、`peripheral` 或启用其他 Gadget。非 Pi 5 段的设置可保留。将现有 `config.txt` 备份到仅 root 可读的位置，并用实际固件设备树离线检查 overlay。验证不通过时先停止，保留原启动配置。

```bash
set -e
fw=/boot/firmware
sudo test ! -e /root/config.txt.before-picarlink
sudo test ! -e "$fw/overlays/picarlink-otg.dtbo"
sudo test ! -e /etc/modules-load.d/picarlink.conf
sudo test ! -e /etc/NetworkManager/conf.d/70-picarlink.conf
sudo install -m 600 "$fw/config.txt" /root/config.txt.before-picarlink
sudo apt install --no-install-recommends device-tree-compiler
dtc -@ -I dts -O dtb -o build/picarlink-otg.dtbo hardware/pi5-otg.dts
fdtoverlay -i "$fw/bcm2712-rpi-5-b.dtb" -o build/check-board.dtb \
  "$fw/overlays/dwc2.dtbo" build/picarlink-otg.dtbo
test "$(fdtget build/check-board.dtb /axi/usb@480000 dr_mode)" = otg
test "$(fdtget build/check-board.dtb /axi/usb@480000 role-switch-default-mode)" = peripheral
sudo install -m 644 build/picarlink-otg.dtbo "$fw/overlays/picarlink-otg.dtbo"
sudo tee -a "$fw/config.txt" >/dev/null <<'EOF'

[pi5]
dtoverlay=dwc2,dr_mode=otg
dtoverlay=picarlink-otg
[all]
EOF
printf 'dwc2\nlibcomposite\n' | sudo tee /etc/modules-load.d/picarlink.conf >/dev/null
```

在专用板上把 `wlan0` 与 USB NCM 网卡交给程序，保留 `eth0` 用于管理。原型依赖板载 HCI 设备，用户态服务直接处理 ATT。`bluetooth.service` 与它不能共用同一适配器。系统级 hostapd 和 dnsmasq 服务若已用于其他网络，应改用另一块板。只停用确认不再需要的服务。勿禁用初始化板载蓝牙 UART 的系统组件。

```bash
sudo install -m 644 hardware/70-picarlink.conf.example /etc/NetworkManager/conf.d/70-picarlink.conf
sudo nmcli radio wifi on
sudo rfkill unblock wifi
sudo rfkill unblock bluetooth
sudo systemctl mask --now bluetooth.service
sudo systemctl enable --now avahi-daemon.service
sudo reboot
```

## 4. 启用

重启后在以太网重新登录。首次检查要求 USB 控制器处于 device 且未连接、运行时设备树 overlay 可用、Wi-Fi 无其他管理者。服务启动前再次核实 `192.168.77.0/24` 和 `192.168.0.0/24` 不与管理网冲突。前者供手机接入，后者用于车机 NCM。

```bash
sudo picarlink-configure --check
read -r -p '当前所在地的两位 WLAN 国家代码，使用大写字母 ' country
sudo picarlink-configure --write --country "$country" --channel 6 --profile peugeot-ivi
sudo systemctl enable --now picarlink.target
systemctl is-active picarlink-log picarlink-ap picarlink-radio picarlink-car
sudo picarlink-status --list
```

其他车机先把 `peugeot-ivi` 改为 `generic`。确有像素坐标证据时使用 `pixels-1280x480` 等配置，详见[适配流程](../contribute.md)。`--write` 只写 `/etc/picarlink/settings`，改变配置前请在空闲台架执行 `sudo systemctl stop picarlink.target`，变更后再启动。不要公开设置文件。

四项服务都应为 `active`。检查 `sudo picarlink-status` 中的 `usb_bound` 和 `ap_ready`。未接车机且未运行预览时蓝牙可能不广播。请先看[台架和停车验证](testing.md)，确认运行稳定后再考虑车内测试。

## 5. 升级、回退与卸载

升级前关掉预览、断开车机数据、保持独立供电。保存上一版 `.deb` 和当前配置的受保护备份。停止 `picarlink.target` 后安装新包，运行 `sudo systemctl daemon-reload`、`sudo picarlink-configure --check` 和 `sudo systemctl start picarlink.target`。回退时将安装命令替换为 `sudo apt install --allow-downgrades ./previous.deb`，其中 `previous.deb` 是本机已留存的旧版本。升级和降级都应检查四项服务和 USB 状态。

完全停用程序时执行以下命令。它们保留配对资料，不会主动重置设备身份。

```bash
sudo systemctl disable --now picarlink.target
sudo apt remove picarlink
sudo systemctl daemon-reload
```

恢复通用树莓派用途时，核对本次新增文件及 `config.txt` 的差异。仅移除上面新增的 PiCarLink 配置段、`picarlink-otg.dtbo`、`/etc/modules-load.d/picarlink.conf` 和 `/etc/NetworkManager/conf.d/70-picarlink.conf`。如有其他启动更改，请逐行合并原备份。按原记录恢复蓝牙、网络、Avahi 等服务状态，确认能通过网线管理后重启。如果之前蓝牙已启用，使用 `sudo systemctl unmask bluetooth.service` 和 `sudo systemctl enable --now bluetooth.service`。转让设备前还要处理[本机的身份、配对和历史文件](../SECURITY.md)。
