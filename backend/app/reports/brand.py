"""
The Snoomp logo as vector paths for reportlab.

Same drawing as frontend/src/components/SnoompLogo.tsx, in flat colours for print. The origin is
the centre of the infinity, y points down, and only M, L, C and Z are used.
"""

from __future__ import annotations

import base64
from io import BytesIO
import re
from typing import Optional
from xml.sax.saxutils import escape

from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Flowable, Image as RLImage, Paragraph

_LETTERS = (
    "M -484.5 -43.5 L -536.5 -41 C -541 -57 -552 -65.3 -571 -65.3 C -590 -65.3 -603.3 -58 -603.3 -47 C "
    "-603.3 -37 -594 -30 -579 -26.3 C -563 -22.5 -546 -19.5 -530.7 -15.3 C -497 -6 -480 13 -480 42 C -480 "
    "83 -517 110 -572 110 C -626 110 -660 84 -664 41.7 L -610.7 40.3 C -607 57 -591 66.3 -567.3 66.3 C "
    "-547 66.3 -534.7 58 -534.7 45.3 C -534.7 34 -546 28.5 -564 24.7 L -604 16 C -640 8 -658.3 -12 -658.3 "
    "-43 C -658.3 -83 -624 -109.6 -572 -109.6 C -521 -109.6 -488 -84 -484.5 -43.5 Z M -451 -104.5 L "
    "-397.5 -104.5 L -397.5 -79 C -383 -98 -360 -109.6 -334 -109.6 C -285 -109.6 -256.3 -76 -256.3 -24 L "
    "-256.3 105.2 L -312 105.2 L -312 -15 C -312 -43 -325 -58.7 -347.5 -58.7 C -377 -58.7 -395.7 -42 "
    "-395.7 -12 L -395.7 105.2 L -451 105.2 Z M 257 -104.5 L 310.5 -104.5 L 310.5 -79 C 325 -98 346 "
    "-109.6 369 -109.6 C 396 -109.6 419 -96 431 -74.5 C 445 -97 469 -109.6 497 -109.6 C 543 -109.6 572.2 "
    "-80 572.2 -30 L 572.2 105.2 L 516.5 105.2 L 516.5 -17 C 516.5 -45 502 -58.5 479 -58.5 C 456 -58.5 "
    "442.5 -42 442.5 -13 L 442.5 105.2 L 386.7 105.2 L 386.7 -17 C 386.7 -44 373 -58.6 351.5 -58.6 C 328 "
    "-58.6 312.5 -42 312.5 -12 L 312.5 105.2 L 257 105.2 Z M 607.5 -104.5 L 661 -104.5 L 661 -80 C 675 "
    "-98 698 -109.6 726 -109.6 C 782 -109.6 824.3 -64 824.3 0.4 C 824.3 65 782 110 726 110 C 699 110 677 "
    "99 663.2 83 L 663.2 181.4 L 607.5 181.4 Z M 715 -59.8 C 745.1 -59.8 768.7 -33.1 768.7 0.8 C 768.7 "
    "34.7 745.1 61.4 715 61.4 C 684.9 61.4 661.3 34.7 661.3 0.8 C 661.3 -33.1 684.9 -59.8 715 -59.8 Z "
)
_BAND = (
    "M -225 0 C -225 19.7 -219.9 39.1 -210.1 56.2 C -200.4 73.4 -186.4 87.6 -169.6 97.4 C -152.7 107.3 "
    "-133.6 112.5 -114.1 112.5 C -50.4 112.5 -10.8 55.3 17.6 22.3 C 42.8 -7.2 75.4 -57.4 112.9 -57.4 C "
    "123 -57.4 132.9 -54.7 141.6 -49.7 C 150.3 -44.7 157.6 -37.4 162.6 -28.7 C 167.6 -20 170.3 -10.1 "
    "170.3 0 L 225 0 C 225 -19.7 219.9 -39.1 210.1 -56.2 C 200.4 -73.4 186.4 -87.6 169.6 -97.4 C 152.7 "
    "-107.3 133.6 -112.5 114.1 -112.5 C 50.4 -112.5 10.8 -55.3 -17.6 -22.3 C -42.8 7.2 -75.4 57.4 -112.9 "
    "57.4 C -123 57.4 -132.9 54.7 -141.6 49.7 C -150.3 44.7 -157.6 37.4 -162.6 28.7 C -167.6 20 -170.3 "
    "10.1 -170.3 0 Z "
)
_CAPS = (
    "M -11.4 -57 C -29.8 -73.9 -60.5 -112.5 -114.1 -112.5 C -133.6 -112.5 -152.7 -107.3 -169.5 -97.4 C "
    "-186.4 -87.6 -200.4 -73.4 -210.1 -56.3 C -219.9 -39.1 -225 -19.7 -225 0 L -170.3 0 C -170.3 -10.1 "
    "-167.6 -20 -162.6 -28.7 C -157.6 -37.4 -150.3 -44.7 -141.6 -49.7 C -132.9 -54.7 -123 -57.4 -112.9 "
    "-57.4 C -81.7 -57.4 -58.6 -25.7 -46.7 -14.8 Z M 11.4 57 C 29.8 73.9 60.5 112.5 114.1 112.5 C 133.6 "
    "112.5 152.7 107.3 169.5 97.4 C 186.4 87.6 200.4 73.4 210.1 56.3 C 219.9 39.1 225 19.7 225 0 L 170.3 "
    "0 C 170.3 10.1 167.6 20 162.6 28.7 C 157.6 37.4 150.3 44.7 141.6 49.7 C 132.9 54.7 123 57.4 112.9 "
    "57.4 C 81.7 57.4 58.6 25.7 46.7 14.8 Z "
)
_FOLDS = (
    "M -70 -38 C -93 -63 -114 -75 -145 -75 C -161.7 -75 -177.9 -70 -191.4 -60.7 C -204.9 -51.4 -215 -38.2 "
    "-220.1 -23.2 C -225.3 -8.1 -225.3 8.1 -220.1 23.2 C -215 38.2 -204.9 51.4 -191.4 60.7 C -177.9 70 "
    "-161.7 75 -145 75 C -114 75 -93 62 -72 39.2 C -84.8 50 -98.5 57.4 -112.9 57.4 C -125 57.4 -136.8 "
    "53.6 -146.6 46.4 C -156.4 39.3 -163.7 29.3 -167.5 17.7 C -171.2 6.2 -171.2 -6.2 -167.5 -17.7 C "
    "-163.7 -29.3 -156.4 -39.3 -146.6 -46.4 C -136.8 -53.6 -125 -57.4 -112.9 -57.4 C -96.1 -57.4 -81.6 "
    "-48.2 -70 -38 Z M 70 38 C 93 63 114 75 145 75 C 161.7 75 177.9 70 191.4 60.7 C 204.9 51.4 215 38.2 "
    "220.1 23.2 C 225.3 8.1 225.3 -8.1 220.1 -23.2 C 215 -38.2 204.9 -51.4 191.4 -60.7 C 177.9 -70 161.7 "
    "-75 145 -75 C 114 -75 93 -62 72 -39.2 C 84.8 -50 98.5 -57.4 112.9 -57.4 C 125 -57.4 136.8 -53.6 "
    "146.6 -46.4 C 156.4 -39.3 163.7 -29.3 167.5 -17.7 C 171.2 -6.2 171.2 6.2 167.5 17.7 C 163.7 29.3 "
    "156.4 39.3 146.6 46.4 C 136.8 53.6 125 57.4 112.9 57.4 C 96.1 57.4 81.6 48.2 70 38 Z "
)

_LEFT, _TOP, _WIDTH, _HEIGHT = -664, -113, 1489, 295

INK = colors.HexColor("#08101d")
SKY = colors.HexColor("#0a8fe8")
BLUE = colors.HexColor("#2563eb")
DEEP = colors.HexColor("#1b3baf")


def _fill(canv, path: str, color) -> None:
    shape = canv.beginPath()
    tokens = iter(path.split())
    for command in tokens:
        if command == "M":
            shape.moveTo(float(next(tokens)), float(next(tokens)))
        elif command == "L":
            shape.lineTo(float(next(tokens)), float(next(tokens)))
        elif command == "C":
            shape.curveTo(*(float(next(tokens)) for _ in range(6)))
        else:
            shape.close()
    canv.setFillColor(color)
    canv.drawPath(shape, stroke=0, fill=1, fillMode=0)  # even-odd, for the hole in the p


class Logo(Flowable):
    """The wordmark at a given width in points."""

    def __init__(self, width: float = 72):
        super().__init__()
        self.width = width
        self.height = width * _HEIGHT / _WIDTH
        self.hAlign = "LEFT"

    def wrap(self, *_):
        return self.width, self.height

    def draw(self):
        canv = self.canv
        scale = self.width / _WIDTH
        canv.saveState()
        canv.scale(scale, -scale)
        canv.translate(-_LEFT, -_TOP - _HEIGHT)
        _fill(canv, _LETTERS, INK)
        _fill(canv, _BAND, SKY)
        _fill(canv, _CAPS, BLUE)
        _fill(canv, _FOLDS, DEEP)
        canv.restoreState()


_CTRL_AND_TAGS = re.compile(r"[\x00-\x1f\x7f<>]+")
_HEX_COLOR_RE = re.compile(r"\A#[0-9a-fA-F]{6}\Z")
_ALLOWED_LOGO_PREFIXES = ("data:image/png;base64,", "data:image/webp;base64,")
_MAX_LOGO_BYTES = 65536
_MAX_LOGO_B64_CHARS = ((_MAX_LOGO_BYTES + 2) // 3) * 4
_MAX_LOGO_PIXELS = 4_000_000
_WORDMARK_STYLE = ParagraphStyle(
    "brand_wordmark",
    fontName="Helvetica-Bold",
    fontSize=14,
    leading=17,
    textColor=INK,
    alignment=TA_LEFT,
)


def brand_name_of(brand: Optional[dict]) -> str:
    if not isinstance(brand, dict):
        return "Snoomp"
    raw = brand.get("brand_name")
    if not isinstance(raw, str):
        return "Snoomp"
    cleaned = _CTRL_AND_TAGS.sub("", raw).strip()[:40].strip()
    return cleaned or "Snoomp"


def brand_accent_color(brand: Optional[dict], fallback=INK):
    if not isinstance(brand, dict):
        return fallback
    raw = brand.get("accent_color")
    if not isinstance(raw, str):
        return fallback
    val = raw.strip()
    if not _HEX_COLOR_RE.match(val):
        return fallback
    try:
        return colors.HexColor(val)
    except Exception:
        return fallback


def brand_logo_flowable(brand: Optional[dict], width: float = 80) -> Flowable:
    if isinstance(brand, dict):
        raw_uri = brand.get("brand_logo")
        if isinstance(raw_uri, str) and raw_uri.startswith(_ALLOWED_LOGO_PREFIXES):
            try:
                _, payload = raw_uri.split(",", 1)
                payload = payload.strip()
                if 0 < len(payload) <= _MAX_LOGO_B64_CHARS:
                    raw = base64.b64decode(payload, validate=True)
                    if 0 < len(raw) <= _MAX_LOGO_BYTES:
                        with PILImage.open(BytesIO(raw)) as img:
                            w, h = img.size
                            if w > 0 and h > 0 and w * h <= _MAX_LOGO_PIXELS:
                                mode = "RGBA" if img.mode in ("RGBA", "LA", "PA") or (
                                    img.mode == "P" and "transparency" in img.info
                                ) else "RGB"
                                png_buf = BytesIO()
                                img.convert(mode).save(png_buf, format="PNG")
                                png_buf.seek(0)
                                scale = min(float(width) / w, 24.0 / h)
                                flowable = RLImage(png_buf, width=w * scale, height=h * scale)
                                flowable.hAlign = "LEFT"
                                return flowable
            except Exception:
                pass

    name = brand_name_of(brand)
    if name.lower() != "snoomp":
        return Paragraph(escape(name), _WORDMARK_STYLE)
    return Logo(width)
