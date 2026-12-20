# SPDX-License-Identifier: 0BSD
import unittest

from vehicle_log import vehicle_report


class VehicleReportTest(unittest.TestCase):
    def test_carplay_only_probe_and_ivi_declaration(self):
        sample = [
            (3171, "usb_bound", dict(active=0, ready=1, ms=1500)),
            (5663, "enumeration", dict(type=2, code=2)),
            (5702, "iap", dict(stage=64, ms=1500)),
            (5708, "role_read", dict(code=2)),
            (8489, "usb_switch", {}),
            (10509, "iap", dict(stage=66, active=1, count=4, ready=0, online=0)),
        ]
        text = vehicle_report(dict(boot=1, source="usb", event=e, up_ms=ms, **f) for ms, e, f in sample)
        self.assertIn("切换前 iAP2 附件会话关闭", text)
        self.assertIn("间隔 2.781 秒", text)
        self.assertIn("车机声明了百度 CarLife 附件协议", text)
        self.assertIn("未列出 USB 传输标识通知", text)
        self.assertNotIn("补发一次", text)

    def test_no_carplay_switch_or_timing_inferred_from_another_attempt(self):
        sample = [
            (1, "usb_bound", dict(active=0, ready=1, ms=1500)),
            (1, "iap", dict(stage=64)),
            (1, "iap", dict(stage=65, tx=1)),
            (1, "role_stay", {}),
            (2, "role_read", {}),
            (2, "usb_bound", {}),
            (2, "usb_switch", {}),
            (2, "iap", dict(stage=66, active=0, count=0)),
        ]
        text = vehicle_report(
            dict(boot=b, source="usb", event=e, up_ms=i, **f) for i, (b, e, f) in enumerate(sample)
        )
        self.assertIn("已排队补发一次识别应答", text)
        self.assertIn("1 次非 CarPlay 模式请求", text)
        self.assertIn("本轮没有记录车机请求切换", text)
        self.assertNotIn("间隔", text)
        self.assertNotIn("未列出 USB 传输标识通知", text)
        self.assertEqual(text.count("第 1 次切换"), 1)

    def test_legacy_snapshots_and_later_hid_timeout(self):
        rows = [
            dict(boot=5, source="usb", up_ms=ms, event=evt, **fields)
            for ms, evt, fields in [
                (5802, "role_read", {}),
                (27136, "usb_switch", {}),
                (27181, "usb_host", {}),
                (27207, "failure", dict(role=2, stage=4)),
                (47195, "failure", dict(role=2, stage=4)),
                (47237, "failure", dict(stage=4)),
                (49477, "usb_bound", {}),
                (49894, "role_read", {}),
                (96415, "failure", dict(stage=60)),
            ]
        ]
        text = vehicle_report(rows)
        self.assertEqual(text.count("USB 失败"), 1)
        self.assertIn("20.10 秒", text)
        self.assertIn("硬件状态未核实", text)
        self.assertIn("收到切换请求 1 次", text)

    def test_ignore_bench_and_power_only_boot(self):
        rows = [
            dict(boot=6, source="usb", event="usb_host", ready=1),
            dict(boot=6, source="bench", event="carplay"),
            dict(boot=6, source="bridge", event="pin_screen"),
            dict(boot=7, source="usb", event="usb_bound"),
        ]
        self.assertIn("没有记录到外部", vehicle_report(rows))

    def test_timeout_then_reconnect(self):
        rows = [
            dict(boot=8, source=s, event=e, up_ms=t * 100, **f)
            for t, (s, e, f) in enumerate(
                [
                    ("usb", "role_ack", dict(ready=1)),
                    ("usb", "usb_switch", {}),
                    ("usb", "usb_host", dict(ready=1, ms=241, active=1)),
                    ("usb", "usb_wait", dict(count=0, errors=0)),
                    ("usb", "usb_bus", dict(type=2, errno=71)),
                    ("usb", "failure", dict(stage=4)),
                    ("usb", "usb_bound", {}),
                    ("usb", "usb_switch", {}),
                    ("usb", "usb_peer", dict(count=3, ready=1, online=1)),
                    ("usb", "usb_bulk", dict(ready=1)),
                    ("usb", "connected", dict(stage=4)),
                    ("car", "carplay", dict(width=1200, height=512)),
                    ("bridge", "pin_screen", {}),
                    ("car", "video_sent", dict(frames=1)),
                    ("car", "video_sent", dict(frames=301)),
                    ("bench", "preview_start", {}),
                    ("bridge", "phone_screen", {}),
                ]
            )
        ]
        text = vehicle_report(rows)
        self.assertIn("切换耗时 241 毫秒", text)
        self.assertIn("错误码 71", text)
        self.assertIn("第 2 次切换", text)
        self.assertIn("1200×512", text)
        self.assertIn("已生成配对码画面", text)
        self.assertEqual(text.count("已向车机写入视频帧"), 1)
        self.assertEqual(text.count("控制请求应答已提交"), 1)
        self.assertNotIn("开始转发手机画面", text)

    def test_car_never_asks_to_switch(self):
        text = vehicle_report([dict(boot=9, source="usb", event="role_read")])
        self.assertIn("本轮没有记录车机请求切换", text)

    def test_wide_legacy_input_gap_and_no_preview_counts(self):
        events = [
            ("usb", "usb_switch", {}),
            ("car", "carplay", dict(width=1920, height=640)),
            ("car", "input_mode", dict(count=2)),
            ("video", "video_config", dict(type=1, width=1920, height=640)),
            ("iccoa", "uibc_up", {}),
            ("iccoa", "first_video", dict(width=1280, height=720)),
        ]
        events += [("car", "touch", dict(action=a, tx=1)) for _ in range(37) for a in (0, 1)]
        events += [
            ("bridge", "stats", dict(input_frames=4005, output_frames=4005, touches=0, keys=0)),
            ("bench", "preview_start", {}),
            ("input", "touch", dict(action=0, tx=1)),
            ("bridge", "stats", dict(input_frames=99, output_frames=99)),
        ]
        text = vehicle_report(
            dict(boot=8, source=s, event=e, up_ms=i, **f) for i, (s, e, f) in enumerate(events)
        )
        self.assertIn("手机首帧 1280×720", text)
        self.assertIn("手机输入通道已连接", text)
        self.assertIn("车机输入启用请求 2 条，记录应答 0 条", text)
        self.assertIn("车机输出 1920×640，等比缩放", text)
        self.assertIn("车机传入 37 / 37，写入手机 0 / 0", text)
        self.assertIn("4005 / 4005 帧", text)
        self.assertNotIn("转发时过滤", text)
        self.assertNotIn("99 / 99 帧", text)

    def test_ivi_channels_and_stats_do_not_mix_attempts(self):
        events = [
            ("usb", "usb_switch", {}),
            ("car", "carplay", dict(width=1920, height=640)),
            ("usb", "input_mode", dict(channel=1, ready=1, online=1)),
            ("usb", "input_layout", dict(type=2, channel=1)),
            ("car", "input_layout", dict(type=1, width=32767, height=32767, active=1)),
            ("iccoa", "display_request", dict(width=1920, height=640, dpi=280, fps=30)),
            ("car", "input_report", dict(type=1, bytes=5)),
            ("usb", "input_report", dict(type=5, channel=1, ready=0)),
            ("usb", "input_report", dict(type=5, channel=1, ready=1)),
            ("car", "input_report", dict(type=5, channel=0)),
            ("car", "key", dict(channel=1, tx=1)),
            ("input", "key", dict(tx=1)),
            ("car", "key", dict(channel=0, tx=0)),
            ("car", "input_unmapped", {}),
            ("car", "touch", dict(action=0, tx=1)),
            ("input", "touch", dict(action=0, tx=1)),
            ("car", "touch", dict(action=1, tx=1)),
            ("input", "touch", dict(action=1, tx=1)),
            ("input", "input_drop", dict(type=4)),
            ("car", "input_drop", dict(type=5)),
            ("bridge", "stats", dict(touches=2, keys=1, skipped=0)),
            ("bridge", "stats", dict(touches=7, keys=1, skipped=1)),
            ("usb", "usb_bound", {}),
            ("usb", "usb_switch", {}),
            ("car", "carplay", {}),
        ]
        text = vehicle_report(
            dict(boot=10, source=s, event=e, up_ms=i, **f) for i, (s, e, f) in enumerate(events)
        )
        self.assertIn("向手机请求 1920×640，280 dpi", text)
        self.assertIn("iAP2 已声明媒体控制设备", text)
        self.assertIn("车机 iAP2 声明，设备描述 有，按键报告 有", text)
        self.assertIn("触控描述符轴上限 32767×32767", text)
        self.assertIn("触控按屏幕像素换算", text)
        self.assertIn("车机传入 1 / 1，写入手机 1 / 1", text)
        self.assertIn("CarPlay 1，iAP2 1），写入手机 1 次", text)
        self.assertIn("iAP2 2 条，其中 iAP2 未解析 1 条", text)
        self.assertIn("输入转交失败 1 次，未映射 1 次", text)
        self.assertIn("车机原生界面占用屏幕", text)
        self.assertIn("触点落在画面外", text)
        self.assertIn("触控（含移动）7 条", text)
        self.assertIn("转发时过滤 1 条", text)
        self.assertEqual(text.count("最近一次手机会话"), 1)
        self.assertIn("车机传入 0 / 0，写入手机 0 / 0", text)
