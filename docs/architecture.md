# 架构和协议边界

## 运行路径

1. `picarlink-log` 准备 `/run/picarlink` 和事件套接字，在 `/var/log/picarlink` 按启动轮换数值记录。`picarlink-ap` 读取本机车联身份或首次生成，建立隔离的单客户端热点和 DHCP，等待 hostapd 就绪。
2. `picarlink-car` 在 Pi 5 的 DWC2 上建立 USB Gadget。车机读取能力、提交角色请求。只有符合 CarPlay 条件的请求触发数据角色切换。发送端等待目标 USB 设备、iAP2、CDC-NCM 和媒体会话，并向接收端报告视口。
3. `picarlink-radio` 发现有效视口后通过板载 BLE 广播，处理 ATT 写入和热点参数回送。手机接入后与盒子完成 UCar 认证，首次连接需要屏幕上的六位 PIN。配对确认成功后才把手机公钥写入本地记录。
4. 盒子只回连刚才已认证的 TCP 对端。CONTROL 和 RTSP 复用同一份尺寸、DPI 和帧率。每两秒一次控制心跳。视频通过 TCP 封装的 RTP / MPEG-TS 送入 PyAV。
5. 手机与车机画面一致时转发 H.264 访问单元，关键帧需要的参数集随流保留。尺寸不一致时解码、缩放、必要时填边，再用低延迟 x264 编码。音频解码并转换到 48 kHz 双声道 PCM。车端的按键和触控由相反方向返回。
6. 控制连接关闭、显式断开、媒体结束或车端长时间离线都会清理会话。播放后的静止画面允许长时间没有视频包。首帧之前的超时单独处理。

## 网络和进程间约定

| 入口 | 方向和用途 |
| --- | --- |
| `wlan0`，`192.168.77.1/24` | 仅供手机，DHCP 地址池末段 20 至 39，无网关和 DNS。`box/wlan.nft` 拦截转发及手机到管理面的访问 |
| TCP 57209 | 手机发起 AUTH。UCar 20 字节大端头按 TCP 流拼包，限制为 1 MiB，头校验使用 CRC-16/ARC |
| TCP 57219、7236、4321 | 盒子回连手机的 CONTROL、RTSP 和 UIBC。可选通道 57229、57239、57249 被拒绝时不应单独判为整场失败 |
| TCP 15550、19000 | 盒子从同一已认证手机接收媒体。兼容能力声明和 SETUP 使用不同的端口，首个合法连接取得媒体流 |
| 车机侧 USB NCM | 有线的设备发现与媒体会话。保留 `192.168.0.0/24` 的兼容地址和 IPv6 链路本地发现。管理网络应避开这两个投屏子网 |
| `eth0` | 使用者自己的管理连接。桌面预览复用已经验证身份的 SSH 连接，不开启额外公网服务 |

接收端只支持当前测试过的无线协商子集。AUTH 使用系统密码库进行 P-256、签名、密钥派生和 AES-GCM 的正常验证。CONTROL 保护正文，头部 CRC 用于报文完整性检测，不能替代身份验证。UIBC 在当前协商下使用 JSON。热点参数会通过近距离 BLE 提供，建议在可控环境配对。请阅读[安全边界](../SECURITY.md)。

本地进程都在专用板上运行，IPC 路径默认位于 `/run/picarlink`。运行测试时会替换为独立临时目录。

| 套接字 | 数据约定 |
| --- | --- |
| `video.sock` | Unix stream。发送端先给出两个大端 u32 表示宽高。接收端回送一帧一个大端 u32 长度以及 H.264 内容 |
| `audio.sock` | Unix datagram。大端有符号 16 位 PCM，单字节零用于清理队列 |
| `input.sock` | Unix datagram。第一字节 1 为触点、2 为按键、3 为关键帧请求。触点跟随动作及两个大端 u16，范围 0 到 32767 |
| `events` | Unix datagram。只接收已知来源、事件名称和允许的整数字段。日志不存原始坐标、画面和声音 |

## 代码归属

- [box/carlink](../box/carlink/) 提供独立的手机协议实现。[iccoa.py](../box/iccoa.py) 管理连接生命周期，[media.py](../box/media.py) 负责转码、画面卡片与输入，[viewport.py](../box/viewport.py) 负责几何策略。
- [sender/carplay](../sender/carplay/) 包含 Pi 5 专用模块，[sender/patches](../sender/patches/) 修改固定版本上游。[prepare_sender.py](../tools/prepare_sender.py) 按文件清单校验后生成临时工作树。
- [bench](../bench/) 和 [tests](../tests/) 分别提供交互台架与合成回归。桌面使用 [desktop](../desktop/) 的标准 OpenSSH 客户端入口。它们不能替代车机实际启动和音响验证。
