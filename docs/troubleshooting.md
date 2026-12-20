# 按最后一个成功事件排查

先确认台架使用独立合规供电，车辆停稳。记录同一次启动内的顺序，分清桌面预览和车机连接。不要把两次上电的相对时间拼在一起。

```bash
sudo picarlink-status --list
sudo picarlink-status
sudo picarlink-status -b -1
```

`-b -1` 表示上一次，`-b -2` 表示再上一次。也可用[桌面工具](testing.md)导出本地摘要。`up_ms` 是开机以来的毫秒数。没有 shutdown 标记可能意味着突然断电，也可能是末尾记录尚未同步。先查看欠压、温度、服务重启与 USB 事件之间的先后关系。

## 排查顺序

| 现象或事件 | 含义和检查 |
| --- | --- |
| 四项服务未全部启动 | 空闲台架停止 `picarlink.target` 后运行 `sudo picarlink-configure --check`。检查硬件配置、以太网、无线国家、接口占用及启动 overlay |
| `power`、`throttled`、`mv`、`usb_overcurrent` | 结合供电情况检查。`budget_ma` 和 USB `ma` 是声明或预算，不能当作实时电流。持续欠压应先停止车试 |
| 有 `usb_bound`，无 `enumeration` | UDC 已绑定。查 USB 口、线材数据能力、支持有线 CarPlay 的设置与设备模式 |
| `enumeration type=2` | FunctionFS 配置已启用。`code` 表示配置编号，多种 USB 配置不能证明有多种投屏协议 |
| `role_read`、`role_stay`、`role_ack` | 分别表示读能力、车机发出值为 0 的非切换请求、切换应答结果。`ready=1` 只说明应答已提交给内核 |
| `usb_switch` 到 `usb_host` | 车机要求角色切换。若未进入 Host，查供电、DWC2、运行时 overlay 和根端口状态 |
| `usb_peer`、`usb_bulk`、`usb_wait` | 检查是否看到目标 USB 外设和双向端点。`usb_bulk ready=0` 时，`code=1` 是未匹配，`2` 是检查失败 |
| `iap stage=60/61/62/63` | 链路协商、识别、认证、就绪。停在哪一段就从哪一段取证，不关闭认证 |
| `ncm`、`discovery`、`car_display` | 核对网络接口归属、Avahi、设备宣告与车机提供的有效视口。管理网地址不要与投屏网重叠 |
| 有配对画面，手机无发现 | 查 `ap_ready`、`ble_adv`、`ble_connected`、`ble_info`、`wifi_client`。预览和真实车机都关闭时不广播是正常的 |
| `failure stage=30` | 手机认证未完成。核对屏幕码、时间窗以及是否换过接收端实现。新装系统需要重新配对，先保留旧设备资料 |
| `authenticated`、`display_request`、`control`、`rtsp_play` | 协商顺序因手机而异。核对实际声明的宽高和 DPI。手机拒绝原生尺寸或首次等不到视频时，下次连接可能先用 720p |
| `first_video`、`video_config`、`phone_screen` | 依次代表拿到有效视频、选定输出路径、开始转发。`type=0/1/2` 为直接、等比、铺满。画面静止期间没有新视频可以正常 |
| `first_audio`、`audio_setup`、`audio_sent` | 核实收到音轨、申请格式和发送情况。`nonzero` 增长仅说明有非静音样本。队列裁剪和欠载要结合断开时刻、突发和手机暂停解释 |
| `input_mode`、`input_ack`、`input_report`、`uibc_up` | 区分车端已启用输入、车端产生事件和手机控制连接已就绪。`input_drop type=4` 常见于点击留边 |
| `disconnected stage=34` | `type=1` 主动结束，`2` 必需通道关闭，`3` 媒体关闭，`4` 建链或通道异常，`5` 解复用线程结束，`6` 车端画面离线，`7` 首帧超时。`code` 对应相关端口或 0 |

## 为什么车机还会提示 CarPlay / CarLife

iPhone 有线直连可以自动进入，但部分转接设备会触发车机的投屏选择。原型观察到车机在 iAP2 识别信息里声明了百度 CarLife 附件协议。它不能证明盒子也在提供 CarLife 服务。车机可能在更早的 USB 识别阶段就已经作出界面决定。

当前程序保留成功连接所需的 USB 配置，默认关闭切换前附加会话。收到特定 Detect 报告后最多等 1.5 秒，仅在尚未读取能力或选择模式时回送一次 Detect。`iap stage=64` 表示开始等待，`65` 表示尝试回送，`66 active=1` 表示**车机**声明了对应附件协议。被动判断只留下数值。角色切换后的 iAP2 输入仍保留。

停车后用相同端口和接线，分别记录首次、选择一次 CarPlay 后的下一次连接、一次完全冷启动。若仍有弹窗，提交匿名的先后顺序和计数。不要反复随机更换设备身份、批量清空车机配对或删除 USB 描述符。
