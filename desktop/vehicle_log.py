# SPDX-License-Identifier: 0BSD
"""Summarize real USB attempts separately from the PC preview and Pi role tests."""

from collections import Counter
from itertools import groupby
import json
from pathlib import Path
import sys


def vehicle_report(events):
    result = []
    controls = []
    for boot, rows in groupby(events, key=lambda r: r["boot"]):
        switches = reads = enumerations = other_requests = 0
        profile = []
        before = []
        read_ms = None
        attempt = None
        ack = None
        for row in rows:
            source, evt = row["source"], row["event"]
            if source == "bench" and evt == "preview_start":
                attempt = ack = None
                before = []
                read_ms = None
            if source == "usb":
                if evt == "usb_bound":
                    attempt = ack = None
                    read_ms = None
                    before = []
                    profile = []
                    if "active" in row and "ready" in row:
                        profile.append(
                            f"盒子声明 CarPlay {'开启' if row['ready'] else '关闭'}，"
                            f"切换前 iAP2 附件会话{'开启' if row['active'] else '关闭'}"
                        )
                elif evt == "enumeration" and row.get("type") == 2:
                    enumerations += 1
                    before = []
                    ack = read_ms = None
                elif evt == "iap" and row.get("stage") == 64:
                    before.append("收到车机 iAP2 探测，暂缓识别应答")
                elif evt == "iap" and row.get("stage") == 65:
                    before.append("已排队补发一次识别应答" if row.get("tx") else "补发识别应答入队失败")
                elif evt == "role_read":
                    reads += 1
                    read_ms = row.get("up_ms")
                elif evt == "role_stay":
                    other_requests += 1
                    read_ms = ack = None
                elif evt == "role_ack":
                    ack = row
                elif evt == "usb_switch":
                    switches += 1
                    start = row["up_ms"]
                    attempt = [f"启动 {boot}  ·  第 {switches} 次切换  ·  {start / 1000:.3f} 秒收到车机请求"]
                    attempt.extend(profile + before)
                    if read_ms is not None and start >= read_ms:
                        attempt.append(
                            f"车机上次读取 CarPlay 能力到请求切换间隔 {(start - read_ms) / 1000:.3f} 秒"
                        )
                    before = []
                    read_ms = None
                    result.append(attempt)
                    count = Counter()
                    latest = {}
                    controls.append((attempt, count, latest))
                    if ack is not None:
                        attempt.append(
                            "控制请求应答已提交"
                            if ack.get("ready")
                            else f"控制请求应答失败，错误码 {ack.get('errno', 0)}"
                        )
                    ack = None
            if attempt is None:
                continue
            if source == "bench":
                continue
            note = None
            # Moves are included in bridge.stats, never inferred from the
            # rate-limited touch log. Keep down/up counts per USB attempt.
            if source in ("car", "input") and evt in ("touch", "key"):
                if source == "car" or row.get("tx") == 1:
                    if evt == "touch":
                        count[source, row.get("action")] += 1
                    else:
                        count[source, "key"] += 1
                        if source == "car":
                            count["key_channel", row.get("channel", 0)] += 1
                if source == "car" and row.get("tx") == 0:
                    count["ipc_failed"] += 1
            if source in ("usb", "car") and evt == "input_report" and row.get("type") == 5:
                count["reports", row.get("channel", 0)] += 1
                if row.get("channel") == 1 and row.get("ready") == 0:
                    count["undecoded"] += 1
            if source in ("usb", "car") and evt == "input_layout":
                if row.get("type") == 1:
                    note = f"触控描述符轴上限 {row.get('width', '?')}×{row.get('height', '?')}，报告 ID {'有' if row.get('active') else '无'}"
                elif row.get("type") == 2:
                    path = "iAP2" if row.get("channel") == 1 else "CarPlay"
                    note = f"{path} 已声明媒体控制设备"
            if source in ("car", "input") and evt == "input_drop":
                reason = {
                    1: "通道或画面未就绪",
                    2: "不支持的按键",
                    3: "手势顺序或范围异常",
                    4: "触点落在画面外",
                    5: "车机原生界面占用屏幕",
                }.get(row.get("type"), "未分类")
                note = f"输入被过滤，{reason}"
            if source == "usb":
                if evt == "usb_host":
                    if row.get("ready"):
                        note = f"主机端口就绪，切换耗时 {row.get('ms', 0)} 毫秒"
                        if row.get("active") == 0:
                            note += "，运行电源状态未确认"
                    else:
                        note = "旧版只记录了主机角色请求，硬件状态未核实"
                elif evt == "usb_peer":
                    note = f"已发现 USB 对端，接口数 {row.get('count', '?')}，候选 iAP2 接口 {row.get('ready', '?')}，NCM {row.get('online', '?')}"
                elif evt == "usb_bulk":
                    note = (
                        "已找到 iAP2 双向端点"
                        if row.get("ready")
                        else f"端点检查未通过，代码 {row.get('code', '?')}"
                    )
                elif evt == "usb_wait":
                    note = f"等待 USB 对端超时，发现 {row.get('count', '?')} 个设备，扫描错误 {row.get('errors', '?')} 次"
                elif evt == "usb_bus":
                    note = f"USB 内核事件 {row.get('type', '?')}，错误码 {row.get('errno', '?')}"
                elif evt == "connected" and row.get("stage") == 4:
                    note = "已打开 iAP2 接口"
                elif evt == "iap" and row.get("stage") in (5, 63):
                    note = "iAP2 就绪"
                elif evt == "iap" and row.get("stage") == 66:
                    note = (
                        "车机声明了百度 CarLife 附件协议"
                        if row.get("active")
                        else "本次车机声明中未见百度 CarLife 附件协议"
                    )
                    if row.get("count"):
                        note += f"，车机{'列出' if row.get('ready') else '未列出'} USB 传输标识通知"
                elif evt == "input_mode" and row.get("channel") == 1:
                    note = (
                        f"车机 iAP2 声明，设备描述 {'有' if row.get('ready') else '无'}，"
                        f"按键报告 {'有' if row.get('online') else '无'}"
                    )
                elif evt == "ncm":
                    note = "进入车机网络阶段"
                elif evt == "discovery" and row.get("count", 0) > 0:
                    note = "已获得车机服务地址"
                elif evt == "failure" and not (row.get("stage") == 4 and row.get("role") == 2):
                    elapsed = (row["up_ms"] - start) / 1000
                    note = f"切换请求后 {elapsed:.2f} 秒记录 USB 失败，阶段 {row.get('stage', '?')}"
            elif source == "car":
                if evt == "carplay":
                    count["connected"] += 1
                    note = f"CarPlay 会话已建立，{row.get('width', '?')}×{row.get('height', '?')}"
                elif evt == "video_sent" and row.get("frames", 0) > 0:
                    note = "已向车机写入视频帧"
                elif evt == "input_mode":
                    count["modes"] += row.get("count", 0)
                elif evt == "input_ack":
                    count["acks"] += 1
                    if row.get("code") != 200:
                        note = f"车机输入启用应答码 {row.get('code', '?')}"
                elif evt == "input_report" and row.get("type") in (1, 2, 3):
                    mode = {1: "屏幕像素", 2: "HID 逻辑坐标", 3: "16 位逻辑坐标"}[row["type"]]
                    note = f"触控按{mode}换算，报告长度 {row.get('bytes', '?')} 字节"
                elif evt == "input_unmapped":
                    count["unmapped"] += 1
                elif evt == "failure":
                    note = f"车机会话失败，阶段 {row.get('stage', '?')}"
            elif source == "iccoa":
                if evt == "display_request":
                    note = f"向手机请求 {row.get('width', '?')}×{row.get('height', '?')}，{row.get('dpi', '?')} dpi，{row.get('fps', '?')} 帧/秒"
                elif evt == "first_video":
                    note = f"手机首帧 {row.get('width', '?')}×{row.get('height', '?')}"
                elif evt in ("uibc_up", "uibc_down"):
                    note = "手机输入通道已连接" if evt == "uibc_up" else "手机输入通道已断开"
                elif evt == "retry" and row.get("stage") == 32:
                    note = "本次未获得宽屏首帧，下次连接将尝试 1280×720"
            elif source == "input" and evt == "failure":
                note = f"写入手机连接失败，错误码 {row.get('errno', 0)}"
            elif source == "video" and evt == "video_config":
                mode = {0: "直接转发", 1: "等比缩放", 2: "全宽缩放"}.get(row.get("type"))
                if mode:
                    note = f"车机输出 {row.get('width', '?')}×{row.get('height', '?')}，{mode}"
            elif source == "bridge" and evt in ("pin_screen", "phone_screen"):
                note = "已生成配对码画面" if evt == "pin_screen" else "开始转发手机画面"
            elif source == "bridge" and evt == "stats":
                # Stats are snapshots, reset on each phone reconnect.
                latest.clear()
                latest.update(row)
            if note and note not in attempt:
                attempt.append(note)
                if source == "usb" and evt == "failure" and row.get("stage") == 4:
                    attempt = None
        if not switches and (reads or enumerations or other_requests or before):
            result.append(
                [
                    f"启动 {boot}  ·  USB 配置启用 {enumerations} 次，读取切换能力 {reads} 次",
                    *profile,
                    *before,
                    "本轮没有记录车机请求切换 USB 角色",
                ]
            )
        elif reads > switches:
            result[-1].append(f"本轮共读取切换能力 {reads} 次，收到切换请求 {switches} 次")
        if other_requests:
            result[-1].append(f"车机发出 {other_requests} 次非 CarPlay 模式请求（值 0），盒子未为此切换")
    for lines, c, last in controls:
        if not c["connected"] and not last:
            continue
        if c["modes"] or c["acks"]:
            lines.append(f"车机输入启用请求 {c['modes']} 条，记录应答 {c['acks']} 条")
        lines.append(
            f"触控按下 / 抬起，车机传入 {c['car', 0]} / {c['car', 1]}，写入手机 {c['input', 0]} / {c['input', 1]}"
        )
        lines.append(
            f"按键已映射 {c['car', 'key']} 次（CarPlay {c['key_channel', 0]}，iAP2 {c['key_channel', 1]}），写入手机 {c['input', 'key']} 次"
        )
        if c["reports", 0] or c["reports", 1]:
            lines.append(
                f"按键报告含重复与松开，CarPlay {c['reports', 0]} 条，iAP2 {c['reports', 1]} 条，其中 iAP2 未解析 {c['undecoded']} 条"
            )
        if c["ipc_failed"] or c["unmapped"]:
            lines.append(f"输入转交失败 {c['ipc_failed']} 次，未映射 {c['unmapped']} 次")
        if last:
            text = (
                f"最近一次手机会话的末次统计，视频输入 / 输出 {last.get('input_frames', '?')} / {last.get('output_frames', '?')} 帧，"
                f"已发送触控（含移动）{last.get('touches', '?')} 条，按键 {last.get('keys', '?')} 次"
            )
            if "skipped" in last:
                text += f"，转发时过滤 {last['skipped']} 条"
            lines.append(text)
    title = "有线 CarPlay 记录，按启动顺序排列。计数以盒子日志为准，写入手机连接后界面是否响应需现场确认。"
    return (
        title
        + "\n\n"
        + (
            "\n\n".join("\n  ".join(lines) for lines in result)
            or "没有记录到外部 USB 配置启用或车机角色切换请求。"
        )
        + "\n"
    )


if __name__ == "__main__":
    with Path(sys.argv[1]).open("rb") as source:
        print(vehicle_report(map(json.loads, source)), end="")
