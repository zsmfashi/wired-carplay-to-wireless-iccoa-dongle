# SPDX-License-Identifier: 0BSD
"""Keep display negotiation, fit and the inverse input transform consistent."""

import os
import re


def wireless():
    country = os.environ["PI_BOX_COUNTRY"]
    channel = int(os.environ["PI_BOX_CHANNEL"])
    if not re.fullmatch("[A-Z]{2}", country) or channel not in (1, 6, 11):
        raise ValueError("Specify the local two-letter country and a supported 2.4 GHz channel")
    return country, channel


def negotiate(screen, retry):
    width, height = screen or (1280, 720)
    if screen == retry or not 640 <= width <= 1920 or not 360 <= height <= 1080 or width % 2 or height % 2:
        width, height = 1280, 720
    dpi = max(160, min(400, round(height * 320 / 720 / 20) * 20))
    return dict(width=width, height=height, dpi=dpi, fps=30)


def fit(source, target):
    w, h = source
    tw, th = target
    # Only the Peugeot IVI profile expands a 16:9 fallback across the 3:1 viewport.
    if os.getenv("PI_BOX_PROFILE", "peugeot-ivi") == "peugeot-ivi" and target == (1920, 640):
        return 0, 0, tw, th
    if w * th > tw * h:
        ow, oh = tw, max(2, (h * tw // w) & ~1)
    else:
        ow, oh = max(2, (w * th // h) & ~1), th
    return ((tw - ow) // 2 & ~1, (th - oh) // 2 & ~1, ow, oh)
