# 适配另一台车机

从可以工作的最短链路开始。把一台陌生车机暂称“车机 A”，把问题缩到一个层次，再改配置或代码。准备条件见[硬件](docs/hardware.md)与[安装](docs/install.md)。提交格式见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 1. 不改代码，先拿到基线

用同一车机 USB 口和一根已确认能传数据的线做有线 CarPlay 基线。记录车机能否自动进入、是否弹选择框、是否每次都如此。停车后用盒子复测，区分以下几组现象。

| 看到的现象 | 最小的下一步 |
| --- | --- |
| iPhone 也无法使用 | 核实有线 CarPlay 支持、数据端口、车机设置与线材 |
| 盒子从未被识别 | 查 `usb_bound`、枚举、`role_read`、`usb_switch`、`role_ack`，先别调整画面 |
| 已切换，车机很快退回菜单 | 查 `usb_host` 到 `usb_bulk`，再对照 iAP2、NCM 与 `car_display`。要区分 USB 设备消失和会话超时 |
| 能看见六位码，手机搜不到 | 查蓝牙广播、Wi-Fi 国家和信道、AP 是否可用、手机是否支持无线 ICCOA |
| 有画面但屏幕不合适 | 记录车机给出的 `car_display`、盒子协商的 `display_request`、手机实际输出的 `first_video`。三者可以不同 |
| 触控点偏或只有按键失效 | 先查 `input_report`、`input_ack`、`uibc_up`、`input_drop`。分清收到报告、写入手机和手机产生动作 |

只记相对耗时和枚举值。不要提交真实 USB 描述符、输入轨迹、车机或手机型号详情、配对文件、SSID、地址或原始数据。见[诊断事件表](docs/troubleshooting.md)。

## 2. 选择现有配置

配置名称与车机协商的有效视口相关。请使用 CarPlay 实际可用区域，物理面板的像素数可能把空调栏或侧栏也算进去了。

| 配置 | 触控 | 画面 |
| --- | --- | --- |
| `generic` | 优先按 HID 描述符解释逻辑坐标 | 保留比例，居中，拒绝黑边内的首次落点 |
| `peugeot-ivi` | 仅在 1920×640 视口尝试像素推断；一次手势内锁定解释方式 | 优先原生宽屏，必要时拉伸兼容画面 |
| `pixels-WxH` | 在指定视口尝试像素推断，其他尺寸保持常规映射 | 保留比例。例 `pixels-1280x480` |

`pixels-WxH` 不会强制输出该分辨率。当前配置要求宽高为偶数，宽 640 到 1920，高 360 到 1080。像素推断适用于五字节绝对触控报告，或带报告 ID 的对应格式。若报告使用旋钮、相对坐标、多点输入或其他比特布局，需要单独建立可复现测试。

在设备空闲、使用独立电源和以太网管理时切配置。首次选择 `generic`。每次切换前记住旧的配置名与信道，恢复时用旧值重做同一组步骤。

```bash
sudo systemctl stop picarlink.target
read -r -p '当前所在地的 WLAN 国家代码 ' country
sudo picarlink-configure --write --country "$country" --channel 6 --profile generic
sudo systemctl start picarlink.target
systemctl is-active picarlink-{log,ap,radio,car}
```

## 3. 在电脑上模拟一台 1280×480 的车机

在 Debian 13 普通用户环境完成 `bash tools/verify.sh quick` 后，下面命令只使用本机回环地址和合成素材。

```bash
work=$(mktemp -d)
sh tests/clip.sh 30 "$work/sample.ts" 15 1280x480
PI_BOX_PROFILE=pixels-1280x480 python3 tests/loopback.py \
  --binary build/target/release/rascar-carplay --clip "$work/sample.ts" \
  --width 1280 --height 480 --seconds 9 --pixel-hid --tap-grid
rm -f "$work/sample.ts"
rmdir "$work"
```

检查 `ok=true`、`config_size` 和 `rtsp_size` 均为 `[1280,480]`，`input_frames`、`output_frames` 与 `phone` 三项一致，`grid_contacts=37`，`audio_seq_errors=0`。`queue_drops` 和 `queue_empty` 需单独报告。测试覆盖角点、拖动、抬起、按键、重新配对和断开释放。

改测其他像素视口时同步修改测试素材、宽高参数和配置后缀。测试逻辑坐标时改用 `PI_BOX_PROFILE=generic`，去掉 `--pixel-hid --tap-grid`。先跑同尺寸，再用 1280×720 素材测留边和反向映射。一个合成用例不能证明物理车机使用同一报告格式。

## 4. 需要改哪些代码

### 显示与触控

- 在 [box/viewport.py](box/viewport.py) 的 `negotiate` 中集中决定请求尺寸、DPI、帧率。在 [box/iccoa.py](box/iccoa.py) 建立会话时冻结同一组参数供 UCar 与 RTSP 使用。只在下一次连接切换回退尺寸。优先保留原生 30 fps。
- `fit` 给出 `(left, top, width, height)`，编码和 [box/media.py](box/media.py) 的反向触控共享这一个矩形。先扣除偏移，再按 `(源尺寸 - 1) / (有效显示尺寸 - 1)` 映射两个端点。落在黑边中的按下事件应忽略，抬起事件应使用最后有效位置。
- 在 [ivi.rs](sender/carplay/src/ivi.rs) 中，`pixel_viewport` 限定配置适用范围，`TouchSpace::position` 决定按像素或逻辑单位解析。标准化范围是 0 到 32767。新增命名配置要同步更新 [configure.py](hardware/configure.py)、Python 显示策略、Rust 选择逻辑和测试。
- 如果新车机只在特定布局上有问题，使用明确的配置名和报告特征作为门槛。不要将已有机型的像素推断变成全局规则。

### 实体按键

音视频事件通道和有线 iAP2 都可能给出按键。先判定是哪一条，再分别看 `WiredKeys::receive`、`sender/patches/airplay-carplay_session.rs.patch` 的 usage 映射、`box/media.py` 的 `ALLOWED_KEYS` 与 `box/carlink/transport.py` 的 JSON。新增之前先写按下、重复、松开和设备移除测试。播放暂停键会结合最近声音和上一次指令翻译为明确的播放或暂停，快速连续按两次也要验证。保持电话、语音等未经授权的功能关闭。

### USB 与车机识别

[pre_switch.rs](sender/carplay/src/usb/pre_switch.rs) 处理切换前探测。[pre_switch_events.rs](sender/carplay/src/usb/pre_switch_events.rs) 模拟控制事件。不要把 USB 配置数当成投屏入口数。核对能力查询、角色请求、应答提交、Host 枚举这四个阶段。需要做单变量对照时，可在独立测试分支把 [服务单元](units/picarlink-car.service) 中 `PI_BOX_DETECT_FALLBACK` 设为 `0`，保留其他参数。记录两组启动结果后再决定是否为特定车机保留差异。

更换开发板需要独立适配 [role_switch.rs](sender/carplay/src/host/role_switch.rs)、[启动 overlay](hardware/pi5-otg.dts)、[运行时 overlay](sender/carplay/pi5-car-host.dts)、配置检查、USB 日志和台架脚本。必须证明未绑定时可进入 Host、指定根端口真正可用，并在正常或中断退出时恢复 device。不能只改一个 sysfs 路径就宣称支持。

## 5. 把 Rust 改动保存到仓库

`sender/carplay/` 下是直接维护的文件。改这些文件后运行 `python3 tools/prepare_sender.py --fetch --refresh`。`sender/patches/` 是对上游同名模块的改动。需要修改补丁对应模块时先准备干净源码，再一次编辑一个文件。以下以主程序为例。

```bash
python3 tools/prepare_sender.py --fetch
python3 tools/prepare_sender.py --check
# 在编辑器里只改 build/orangecar/carplay/src/main.rs，保存为 UTF-8、LF
python3 tools/prepare_sender.py --fetch --record carplay/src/main.rs
git diff -- sender/patches/main.rs.patch
python3 tools/prepare_sender.py --check
bash tools/verify.sh full
```

离线可用 `--source /path/to/orangecar.tar.gz` 代替 `--fetch`。`--record` 会从固定上游重建差异，并在临时目录验证应用结果与编辑稿逐字节一致。若存在其他改动，先保存到工作区外再处理。首次修改某个上游文件时保留来源声明、GPL 标识和改动日期。不要提交 `build/`。

## 6. 验收

- 合成测试覆盖标准 720p、标致 IVI、通用留边、新机型、两种回退和暂停恢复。
- 停车验证记录冷启动、断开重接、自动连接、音视频、四角与中心、连续按键、手机锁屏后恢复。只做了部分验证就逐项标注待测。
- 以基线配置做回归对照。一旦新配置造成其他机型退化，缩小生效条件或回退该改动。贡献检查见 [CONTRIBUTING.md](CONTRIBUTING.md)。
