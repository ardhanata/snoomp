"""
PDF report generation.

Documents are drawn here rather than printed from the browser. Print-to-PDF
inherited the app's dark canvas, the browser's page scaling and its scroll
containers; none of that is under our control and all of it showed up in the
output. Generating the file server-side means the artifact is identical for
every stakeholder regardless of their browser, and can later be attached to a
scheduled email without anyone opening the tool.

Design notes
------------
Ink on white, no surfaces. A printed page has no elevation, and background
fills are the first thing a printer drops.

Status colour separates by *luminance*, not hue, so a report still parses in
greyscale and for a reader with a red-green deficiency — for an availability
document that is not a marginal audience. A word always stands next to it.

Space and size separate the parts of a page. There are no boxes, no lines
between rows and no labels in capitals.

The signature element is the uptime ribbon: one continuous band across the
page where every time bucket is a vertical stripe coloured by availability.
It is the print translation of the heartbeat strip in the UI, and it answers
"when did this break" at a glance in a way a bar chart of daily averages
cannot. Everything else on the page is deliberately quiet so the ribbon is
the thing the reader's eye lands on.
"""

from __future__ import annotations

import copy
import datetime
from io import BytesIO
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    BaseDocTemplate, CondPageBreak, Flowable, Frame, PageTemplate,
    Paragraph, Spacer, Table, TableStyle,
)

from app.models.target import system_of
from app.reports.brand import brand_accent_color, brand_logo_flowable, brand_name_of

WIB = datetime.timedelta(hours=7)

# Color palette constants
INK = colors.HexColor("#111418")
MUTED = colors.HexColor("#57606a")
RULE = colors.HexColor("#d8dee4")
GREEN = colors.HexColor("#1a7f37")
AMBER = colors.HexColor("#9a6700")
RED = colors.HexColor("#cf222e")
NODATA = colors.HexColor("#eceff2")

# For bars, stripes and dots: from light to dark as the state gets worse, so they also differ in grey.
FILL = colors.HexColor("#c9d1d9")
FILL_UP = colors.HexColor("#7cc495")
FILL_WARN = colors.HexColor("#c27803")
FILL_DOWN = colors.HexColor("#a40e26")

FONT = "Helvetica"
FONT_B = "Helvetica-Bold"

PAGE_W, PAGE_H = A4
MARGIN_X = 15 * mm
MARGIN_TOP = 16 * mm
MARGIN_BOT = 16 * mm
CONTENT_W = PAGE_W - 2 * MARGIN_X


def _style(name: str, size: float, leading: float, colour=INK, font=FONT,
           space_after: float = 0, align=TA_LEFT) -> ParagraphStyle:
    return ParagraphStyle(
        name, fontName=font, fontSize=size, leading=leading, textColor=colour,
        spaceAfter=space_after, alignment=align,
    )


S_TITLE = _style("title", 21, 25, INK, FONT_B)
S_SUB = _style("sub", 9, 12.5, MUTED)
S_SECTION = _style("section", 11, 14, INK, FONT_B)
S_BODY = _style("body", 9, 13, INK)
S_SMALL = _style("small", 8, 11, MUTED)
S_RIGHT = _style("right", 8, 11, MUTED, align=TA_RIGHT)


def status_colour(pct: Optional[float], target: float):
    """Verdict colour for an aggregate figure, judged against the SLA target."""
    if pct is None:
        return MUTED
    if pct >= target:
        return GREEN
    if pct >= target - 1:
        return AMBER
    return RED


def interval_colour(pct: Optional[float]):
    """
    Colour for a single interval in the ribbon.

    Deliberately *not* judged against the SLA target. An hourly bucket at
    99.4% is one missed check in sixty — ordinary noise — but against a 99.9%
    target it grades as "at risk", which painted the entire ribbon amber and
    buried the real outages. Fixed bands instead, so a healthy period reads as
    a continuous light green field and an actual outage is the thing that stands out.
    """
    if pct is None:
        return NODATA
    if pct >= 99.5:
        return FILL_UP
    if pct >= 90.0:
        return FILL_WARN
    return FILL_DOWN


def fmt_duration(total_sec: float) -> str:
    total_sec = int(max(0, total_sec))
    d, rem = divmod(total_sec, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


def fmt_num(v: Optional[float], suffix: str = "", dp: int = 0) -> str:
    if v is None:
        return "—"
    return f"{v:,.{dp}f}{suffix}"


def _now() -> datetime.datetime:
    return datetime.datetime.utcnow() + WIB


def _parse(ts: Optional[str]) -> Optional[datetime.datetime]:
    """A UTC time of the API as the time in Jakarta, which all reports show."""
    if not ts:
        return None
    try:
        return datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")).replace(tzinfo=None) + WIB
    except ValueError:
        return None


# Custom ReportLab flowables
class Rule(Flowable):
    """Full-width hairline."""

    def __init__(self, width: float, thickness: float = 0.6, colour=RULE, space: float = 0):
        super().__init__()
        self.width, self.thickness, self.colour, self.space = width, thickness, colour, space
        self.height = thickness + space

    def draw(self):
        self.canv.setStrokeColor(self.colour)
        self.canv.setLineWidth(self.thickness)
        self.canv.line(0, self.space, self.width, self.space)


class UptimeRibbon(Flowable):
    """
    The signature element.

    Every bucket in the reporting window is one vertical stripe, coloured by
    that bucket's availability. Reading left to right is reading the period in
    order, so an outage is a visible dark band at the point in time it
    happened — the shape of the incident, not just its total.

    Buckets with no checks render in a pale neutral rather than being skipped,
    so a monitoring gap is visible as a gap instead of silently closing up.
    """

    def __init__(self, buckets: Sequence[Dict[str, Any]], width: float,
                 height: float = 13 * mm, target: float = 99.9):
        super().__init__()
        self.buckets = list(buckets)
        self.width = width
        self.height = height
        self.target = target

    def draw(self):
        c = self.canv
        n = max(1, len(self.buckets))
        w = self.width / n

        for i, b in enumerate(self.buckets):
            pct = b.get("uptime_pct")
            c.setFillColor(interval_colour(pct))
            # +0.35 overlap: at ~0.6pt per stripe, exact widths leave hairline
            # white seams that read as false gaps in the data.
            c.rect(i * w, 0, w + 0.35, self.height, stroke=0, fill=1)

        c.setStrokeColor(RULE)
        c.setLineWidth(0.6)
        c.rect(0, 0, self.width, self.height, stroke=1, fill=0)

    def wrap(self, *_):
        return self.width, self.height


class RibbonAxis(Flowable):
    """Start / midpoint / end labels beneath the ribbon."""

    def __init__(self, buckets: Sequence[Dict[str, Any]], width: float, span_hours: int):
        super().__init__()
        self.buckets = list(buckets)
        self.width = width
        self.height = 4.5 * mm
        self.span_hours = span_hours

    def draw(self):
        if not self.buckets:
            return
        c = self.canv
        c.setFont(FONT, 8)
        c.setFillColor(MUTED)

        fmt = "%d %b" if self.span_hours > 48 else "%H:%M"
        picks = [0, len(self.buckets) // 2, len(self.buckets) - 1]
        aligns = ["start", "middle", "end"]

        for idx, align in zip(picks, aligns):
            ts = _parse(self.buckets[idx].get("start"))
            if not ts:
                continue
            label = ts.strftime(fmt)
            x = (idx / max(1, len(self.buckets) - 1)) * self.width
            if align == "start":
                c.drawString(0, 0, label)
            elif align == "end":
                c.drawRightString(self.width, 0, label)
            else:
                c.drawCentredString(x, 0, label)

    def wrap(self, *_):
        return self.width, self.height


class Sparkline(Flowable):
    """Response-time trend. Area under a thin line; no axis furniture."""

    def __init__(self, values: Sequence[Optional[float]], width: float, height: float = 16 * mm):
        super().__init__()
        self.values = list(values)
        self.width = width
        self.height = height

    def draw(self):
        pts = [(i, v) for i, v in enumerate(self.values) if v is not None]
        if len(pts) < 2:
            c = self.canv
            c.setFont(FONT, 8)
            c.setFillColor(MUTED)
            c.drawString(0, self.height / 2, "Not enough latency samples in this window.")
            return

        c = self.canv
        n = max(1, len(self.values) - 1)
        hi = max(v for _, v in pts)
        ceiling = hi * 1.15 if hi > 0 else 1.0

        def X(i): return (i / n) * self.width
        def Y(v): return (v / ceiling) * (self.height - 2)

        path = c.beginPath()
        path.moveTo(X(pts[0][0]), 0)
        for i, v in pts:
            path.lineTo(X(i), Y(v))
        path.lineTo(X(pts[-1][0]), 0)
        path.close()
        c.setFillColor(colors.HexColor("#e8ebee"))
        c.drawPath(path, stroke=0, fill=1)

        c.setStrokeColor(MUTED)
        c.setLineWidth(0.9)
        line = c.beginPath()
        line.moveTo(X(pts[0][0]), Y(pts[0][1]))
        for i, v in pts[1:]:
            line.lineTo(X(i), Y(v))
        c.drawPath(line, stroke=1, fill=0)

    def wrap(self, *_):
        return self.width, self.height


class VerdictBand(Flowable):
    """
    The hero. One finding, its verdict, and what it is judged against.

    A stakeholder who reads nothing else reads this, so it carries the whole
    finding: the figure, whether it passes, and what it was measured over.
    """

    def __init__(self, headline: str, verdict: str, fill, detail: str, width: float):
        super().__init__()
        self.headline, self.verdict, self.fill, self.detail, self.width = headline, verdict, fill, detail, width
        self.height = 17 * mm

    def draw(self):
        c = self.canv
        c.setFillColor(INK)
        c.setFont(FONT_B, 30)
        c.drawString(0, self.height - 9 * mm, self.headline)

        x = 0.0
        if self.verdict:
            c.setFillColor(self.fill)
            c.circle(3, 2.9, 3, stroke=0, fill=1)
            c.setFillColor(INK)
            c.setFont(FONT_B, 10)
            c.drawString(10, 0, self.verdict)
            x = 10 + c.stringWidth(self.verdict, FONT_B, 10) + 10
        c.setFont(FONT, 9)
        c.setFillColor(MUTED)
        c.drawString(x, 0, self.detail)

    def wrap(self, *_):
        return self.width, self.height


def _availability_verdict(pct: float, target: float, period: str) -> VerdictBand:
    if pct >= target:
        verdict, fill = "Meets the SLA", FILL_UP
    elif pct >= target - 1:
        verdict, fill = "At risk", FILL_WARN
    else:
        verdict, fill = "SLA missed", FILL_DOWN
    return VerdictBand(f"{pct:.2f}%", verdict, fill, f"Availability, {period}. The target is {target:g}%.", CONTENT_W)


class DistBar(Flowable):
    """Proportional band for labelled counts."""

    def __init__(self, segments: Sequence[tuple], width: float, height: float = 4 * mm):
        super().__init__()
        self.segments = [s for s in segments if s[0] > 0]
        self.width, self.height = width, height

    def draw(self):
        total = max(1, sum(s[0] for s in self.segments))
        x = 0.0
        for n, col in self.segments:
            w = (n / total) * self.width
            self.canv.setFillColor(col)
            self.canv.rect(x, 0, w + 0.3, self.height, stroke=0, fill=1)
            x += w

    def wrap(self, *_):
        return self.width, self.height


class ResourceTrendChart(Flowable):
    """The average and the peak of each interval, on a fixed scale from 0 to 100%, with the warning limit."""

    def __init__(self, avg_values: Sequence[Optional[float]], width: float, label: str,
                 max_values: Optional[Sequence[Optional[float]]] = None,
                 height: float = 24 * mm, threshold_pct: Optional[float] = 80.0):
        super().__init__()
        self.avg_values = list(avg_values)
        self.max_values = list(max_values) if max_values else [None] * len(self.avg_values)
        self.width = width
        self.height = height
        self.label = label
        self.threshold_pct = threshold_pct

    def draw(self):
        c = self.canv
        pts_avg = [(i, v) for i, v in enumerate(self.avg_values) if v is not None]
        gutter = 11 * mm

        c.setFont(FONT_B, 9)
        c.setFillColor(INK)
        c.drawString(0, self.height - 3 * mm, self.label)
        if len(pts_avg) < 2:
            c.setFont(FONT, 8)
            c.setFillColor(MUTED)
            c.drawString(0, self.height / 2, "Not enough samples in this period.")
            return

        plot_bot = 1 * mm
        plot_h = self.height - 7 * mm
        plot_w = self.width - gutter
        n = max(1, len(self.avg_values) - 1)

        def X(i): return (i / n) * plot_w
        def Y(v): return plot_bot + (min(100.0, max(0.0, v)) / 100.0) * plot_h

        area = c.beginPath()
        area.moveTo(X(pts_avg[0][0]), plot_bot)
        for i, v in pts_avg:
            area.lineTo(X(i), Y(v))
        area.lineTo(X(pts_avg[-1][0]), plot_bot)
        area.close()
        c.setFillColor(colors.HexColor("#e8ebee"))
        c.drawPath(area, stroke=0, fill=1)

        limit = self.threshold_pct
        for val in (0.0, 50.0, 100.0, limit):
            # The limit takes the place of a label that it would cover.
            if val is None or (val == 100.0 and limit is not None and limit > 84):
                continue
            is_limit = val == limit
            c.setStrokeColor(FILL_WARN if is_limit else RULE)
            c.setLineWidth(0.8 if is_limit else 0.5)
            c.setDash(*((3, 2) if is_limit else ()))
            c.line(0, Y(val), plot_w, Y(val))
            c.setFont(FONT, 8)
            c.setFillColor(AMBER if is_limit else MUTED)
            c.drawRightString(self.width, Y(val) - 2.8, f"{val:.0f}%")
        c.setDash()

        for values, colour, weight in ((self.max_values, colors.HexColor("#9aa5b1"), 0.6), (self.avg_values, INK, 1.0)):
            points = [(i, v) for i, v in enumerate(values) if v is not None]
            if len(points) < 2:
                continue
            c.setStrokeColor(colour)
            c.setLineWidth(weight)
            line = c.beginPath()
            line.moveTo(X(points[0][0]), Y(points[0][1]))
            for i, v in points[1:]:
                line.lineTo(X(i), Y(v))
            c.drawPath(line, stroke=1, fill=0)

    def wrap(self, *_):
        return self.width, self.height


# Document template shell
class _Doc(BaseDocTemplate):
    """Adds the running masthead and 'Page n of m' footer."""

    def __init__(self, buf, kind: str, title: str, brand: Optional[dict] = None, **kw):
        self.brand_name = brand_name_of(brand)
        title = _clip_text(title, 120)
        super().__init__(buf, pagesize=A4,
                         leftMargin=MARGIN_X, rightMargin=MARGIN_X,
                         topMargin=MARGIN_TOP, bottomMargin=MARGIN_BOT,
                         title=title, author=self.brand_name, subject=kind, **kw)
        self.kind = kind
        self.doc_title = title
        frame = Frame(MARGIN_X, MARGIN_BOT, CONTENT_W,
                      PAGE_H - MARGIN_TOP - MARGIN_BOT, id="body",
                      leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
        self.addPageTemplates([PageTemplate(id="std", frames=[frame], onPage=self._furniture)])

    def _furniture(self, canv, doc):
        canv.saveState()
        # Running head appears from page 2 — page 1 has the full masthead.
        canv.setFont(FONT, 8)
        canv.setFillColor(MUTED)
        if doc.page > 1:
            canv.drawString(MARGIN_X, PAGE_H - MARGIN_TOP + 5 * mm, self.doc_title)
            canv.drawRightString(PAGE_W - MARGIN_X, PAGE_H - MARGIN_TOP + 5 * mm, self.kind)
        canv.drawString(MARGIN_X, MARGIN_BOT - 9 * mm, self.brand_name)
        canv.drawRightString(PAGE_W - MARGIN_X, MARGIN_BOT - 9 * mm,
                             f"Page {doc.page} of {getattr(doc, '_total_pages', doc.page)}")
        canv.restoreState()


def _render(story: List, kind: str, title: str, brand: Optional[dict] = None) -> bytes:
    """Two passes so the footer can say 'of N'."""
    try:
        story_pass1 = copy.deepcopy(story)
        story_pass2 = copy.deepcopy(story)
    except Exception:
        story_pass1 = list(story)
        story_pass2 = list(story)

    probe = BytesIO()
    d1 = _Doc(probe, kind, title, brand=brand)
    d1.build(story_pass1)
    total = d1.page

    # Ensure no flowables retain leftover internal pagination flags from pass 1
    for f in story_pass2:
        if hasattr(f, "_postponed"):
            try:
                delattr(f, "_postponed")
            except AttributeError:
                pass

    out = BytesIO()
    d2 = _Doc(out, kind, title, brand=brand)
    d2._total_pages = total
    d2.build(story_pass2)
    return out.getvalue()


MAX_PARTITION_ROWS = 50


# A port after an IPv4 address, an IPv6 address in brackets, a full host name, and a host name of one word.
# The last one leaves the groups of an IPv6 address alone.
_ADDRESS_PORT = re.compile(
    r"((?<![\d.])\d{1,3}(?:\.\d{1,3}){3}|\[[0-9A-Fa-f:.%\w]+\]|(?<![\w.-])(?:[\w-]+\.)+[^\W\d][\w-]*):\d{1,5}(?!\d)"
    r"|((?<![\w:.\[-])[^\W\d][\w-]*):\d{1,5}(?!\w|:\w)")
# "('10.0.0.1', 5432)", "at host, port 5432", "on port 5432", "port 5432 is closed".
_PORT_IN_TUPLE = re.compile(r"(\(\s*(['\"])[^'\"()]+\2)(?:\s*,\s*\d{1,5})+\s*\)")
_PORT_ASIDE = re.compile(r"(?:\s*,|\s+(?:on|at))\s+port\s*[=:]?\s*\d{1,5}\b", re.IGNORECASE)
_PORT_NUMBER = re.compile(r"\b(ports?)\s*[=:]?\s*\d{1,5}\b", re.IGNORECASE)


def without_port(text: str) -> str:
    """Addresses without their port. Reports go to people outside the team, who do not need it."""
    return _ADDRESS_PORT.sub(lambda m: m[1] or m[2], text)


def _without_port_numbers(text: str) -> str:
    """An error text without any port, also one in words."""
    text = _PORT_IN_TUPLE.sub(r"\1)", without_port(" ".join(text.split())))
    return _PORT_NUMBER.sub(r"\1", _PORT_ASIDE.sub("", text))


def _clip_text(text: Any, limit: int) -> str:
    """Text for a report. All names, addresses and errors come through here, so none shows a port."""
    s = "" if text is None else without_port(str(text))
    return s if len(s) <= limit else s[:limit - 1] + "..."


def _masthead(kind: str, title: str, subtitle: str, right: List[str], brand: Optional[dict] = None) -> List:
    """`right` may contain inline markup, so callers escape names in it. The rest is plain text."""
    left = [
        brand_logo_flowable(brand, 80),
        Spacer(1, 12),
        Paragraph(escape(_clip_text(title, 120)), S_TITLE),
        Spacer(1, 2),
        Paragraph(escape(kind), S_SUB),
    ]
    if subtitle:
        left.append(Paragraph(escape(_clip_text(subtitle, 160)), S_SUB))

    right_flow = [Paragraph(line, S_RIGHT) for line in right]
    t = Table([[left, right_flow]], colWidths=[CONTENT_W * 0.62, CONTENT_W * 0.38])
    t.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    return [t, Spacer(1, 6), Rule(CONTENT_W, 1.2, brand_accent_color(brand, INK)), Spacer(1, 14)]


def _section(label: str, note: str = "", room: float = 24 * mm) -> List:
    """A heading. It starts a new page if less than `room` is left, so it never stands alone at the bottom."""
    row = Table(
        [[Paragraph(escape(label), S_SECTION), Paragraph(escape(note), S_RIGHT)]],
        colWidths=[CONTENT_W * 0.6, CONTENT_W * 0.4],
    )
    row.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    return [CondPageBreak(room), row, Spacer(1, 5)]


def _dot(text: str, fill) -> str:
    """A word with its colour in front. hexval() gives '0xrrggbb', the markup needs '#rrggbb'."""
    return f"<font name='ZapfDingbats' size='7' color='#{fill.hexval()[2:]}'>\u25cf</font> {escape(text)}"


def _kpis(items: List[tuple]) -> Table:
    """items: (label, value, sub, colour of the value|None, dot|None), in one row."""
    cells = []
    for label, value, sub, col, *dot in items:
        label = _clip_text(label, 40)
        cells.append([
            Paragraph(_dot(label, dot[0]) if dot and dot[0] else escape(label), _style("k", 8, 11, MUTED)),
            Spacer(1, 1),
            Paragraph(escape(_clip_text(str(value), 48)), _style("v", 15, 18, col or INK, FONT_B)),
            Paragraph(escape(_clip_text(str(sub or ""), 80)), S_SMALL),
        ])
    w = CONTENT_W / max(4, len(cells))
    t = Table([cells], colWidths=[w] * len(cells), hAlign="LEFT")
    t.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    return t


def _states(items: List[tuple]) -> List:
    """items: (label, count, fill). The counts are also the key of the bar below them."""
    return [
        _kpis([(label, fmt_num(count), "", None, fill) for label, count, fill in items]),
        Spacer(1, 5),
        DistBar([(count, fill) for _, count, fill in items], CONTENT_W),
    ]


def _table(header: List[str], rows: List[List], widths: List[float],
           aligns: Optional[Dict[int, str]] = None) -> Table:
    aligns = aligns or {}
    data = [[Paragraph(h, _style("th", 8, 11, MUTED)) for h in header]]
    data += rows
    for row in data:
        for col, a in aligns.items():
            # ALIGN does not move the text inside a paragraph.
            if a == "RIGHT" and isinstance(row[col], Paragraph):
                row[col].style.alignment = TA_RIGHT
    t = Table(data, colWidths=widths, repeatRows=1, splitInRow=1)
    style = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, 0), 0.6, RULE),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-2, -1), 12), ("RIGHTPADDING", (-1, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
    ]
    for col, a in aligns.items():
        style.append(("ALIGN", (col, 0), (col, -1), a))
    t.setStyle(TableStyle(style))
    return t


def _cell(text: str, size: float = 8, colour=INK, bold: bool = False, markup: bool = False,
          max_chars: int = 200) -> Paragraph:
    """Table cell. Text is shown literally unless `markup` is set, so names and errors cannot break the report."""
    rendered = text if markup else escape(_clip_text(text, max_chars))
    return Paragraph(rendered, _style("c", size, 11.5, colour, FONT_B if bold else FONT))


#: The monitor answers, but a limit is crossed. Not an outage.
_LIMIT = ("warning", "warn", "degraded", "critical")
_STATE_WORDS = {"warn": "Warning", "ok": "OK"}


def _state_fill(status: str):
    if status in ("up", "ok", "normal"):
        return FILL_UP
    if status in ("warning", "warn", "degraded"):
        return FILL_WARN
    return FILL_DOWN if status in ("down", "critical") else FILL


def _state_cell(status: Any) -> Paragraph:
    """A dot in the colour of the state, then the word."""
    s = str(status or "unknown").lower()
    return _cell(_dot(_clip_text(_STATE_WORDS.get(s, s.capitalize()), 32), _state_fill(s)), markup=True)


def _cause(problem: Dict[str, Any]) -> str:
    """The recorded cause, else what Snoomp found."""
    finding = problem.get("finding") or {}
    if problem.get("cause"):
        return _without_port_numbers(str(problem["cause"]))
    likely = f"Probably {finding['cause'].lower()}. " if finding.get("cause") else ""
    return _without_port_numbers(likely + finding.get("text", "")) or "—"


def _fmt_storage(val_gb: Optional[float], is_size: bool = False) -> str:
    """Format storage capacity or usage in GB/MB/TB for PDF report tables."""
    if val_gb is None:
        return "—"
    try:
        val = float(val_gb)
    except (ValueError, TypeError):
        return "—"
    if val < 0:
        return "0.0 GB"
    if val >= 1024.0:
        return f"{val / 1024.0:.1f} TB"
    if val >= 1.0:
        return f"{val:.1f} GB"
    if val > 0.0:
        mb = val * 1024.0
        if mb >= 1.0:
            return f"{mb:.0f} MB"
        return f"{mb:.1f} MB"
    return "< 100 MB" if is_size else "0.0 GB"


# Report document builders
def build_monitor_report(target: Any, report: Dict[str, Any], sla_target: float = 99.9,
                         brand: Optional[dict] = None) -> bytes:
    hours = report.get("range_hours", 168)
    period = "last 24 hours" if hours <= 24 else f"last {round(hours / 24)} days"
    uptime = report.get("uptime_pct")
    timeline = report.get("timeline") or []
    outages = report.get("outages") or []

    story: List = []
    story += _masthead(
        "Availability report",
        getattr(target, "name", "Monitor"),
        f"{getattr(target, 'host', '')}, {str(getattr(target, 'type', '')).upper()}",
        [period.capitalize(), f"Generated {_now():%d %b %Y, %H:%M} WIB"],
        brand=brand,
    )

    if uptime is None:
        story += [Paragraph(
            "No qualifying checks in this period: Snoomp did not check this monitor, or it was in planned maintenance.", S_BODY)]
        return _render(story, "Availability report", getattr(target, "name", "Monitor"), brand=brand)
    since = _parse(report.get("data_since"))
    if since:
        period = f"{since:%d %b %Y} to {_now():%d %b %Y}"

    story += [_availability_verdict(uptime, sla_target, period), Spacer(1, 16)]

    story += [_kpis([
        ("Total downtime", fmt_duration(report.get("total_downtime_sec") or 0),
         f"{report.get('downtime_pct', 0):.2f}% of the period", None),
        ("Outages", fmt_num(report.get("failures")),
         f"{fmt_num(report.get('total_checks'))} checks", RED if report.get("failures") else None),
        ("Mean outage", fmt_duration(report["mttr_min"] * 60) if report.get("mttr_min") is not None else "—",
         "Time to recover (MTTR)", None),
        ("Between outages", fmt_num(report.get("mtbf_hours"), " h"), "On average (MTBF)", None),
        ("Response", f"{fmt_num(report.get('avg_response_ms'), ' ms')}",
         f"95% within {fmt_num(report.get('p95_response_ms'), ' ms')}", None),
    ]), Spacer(1, 17)]

    if timeline:
        story += _section("Availability over time", room=34 * mm)
        story += [
            UptimeRibbon(timeline, CONTENT_W, 13 * mm, sla_target),
            Spacer(1, 1),
            RibbonAxis(timeline, CONTENT_W, hours),
            Spacer(1, 4),
            Paragraph(
                " &nbsp; ".join(_dot(word, fill) for word, fill in (
                    ("Up", FILL_UP), ("Some checks failed", FILL_WARN), ("Down", FILL_DOWN), ("No data or maintenance", FILL)))
                + (f" &nbsp; {report['maintenance_checks']} checks in planned maintenance do not count."
                   if report.get("maintenance_checks") else ""),
                S_SMALL),
            Spacer(1, 17),
        ]

        lat = [b.get("avg_latency") for b in timeline]
        if any(v is not None for v in lat):
            story += _section("Response time", f"highest {max(v for v in lat if v is not None):,.0f} ms", room=28 * mm)
            story += [Sparkline(lat, CONTENT_W), Spacer(1, 17)]

    total = report.get("failures") or 0
    story += _section("Outages", f"the newest {len(outages)} of {total}" if total > len(outages) else str(total) if total else "")
    if not outages:
        story += [Paragraph(
            "Some checks failed, but not enough in a row to be an outage." if report.get("total_downtime_sec")
            else "No outages in this period.", S_BODY)]
    else:
        rows = []
        for o in outages:
            start = _parse(o.get("started"))
            end = _parse(o.get("ended"))
            dur = (end - start).total_seconds() if (start and end) else None
            rows.append([
                _cell(start.strftime("%d %b %Y, %H:%M:%S") if start else "—"),
                _cell(end.strftime("%d %b %Y, %H:%M:%S") if end else "Ongoing", colour=INK if end else RED,
                      bold=not end),
                _cell(fmt_duration(dur) if dur is not None else "—"),
                _cell(_cause(o)),
            ])
        story += [_table(
            ["Started", "Recovered", "Duration", "Cause"],
            rows,
            [CONTENT_W * 0.20, CONTENT_W * 0.20, CONTENT_W * 0.12, CONTENT_W * 0.48],
            {2: "RIGHT"},
        )]

    return _render(story, "Availability report", getattr(target, "name", "Monitor"), brand=brand)


def build_utilization_report(target: Any, report: Dict[str, Any],
                             brand: Optional[dict] = None) -> bytes:
    """Metric utilization report for one monitor."""
    hours = report.get("range_hours", 168)
    period = "last 24 hours" if hours <= 24 else f"last {round(hours / 24)} days"
    has_metrics = report.get("has_metrics", False)
    cpu = report.get("cpu") or {}
    mem = report.get("memory") or {}
    disk = report.get("disk") or {}
    host_info = report.get("host_info") or {}
    partitions = report.get("partitions") or []
    database = report.get("database")
    spikes = report.get("spikes") or []
    timeline = report.get("timeline") or []
    verdict = report.get("verdict", "Optimal Headroom")
    verdict_level = report.get("verdict_level", "optimal")
    limits = {**{"cpu_warn": 80.0, "cpu_crit": 95.0, "mem_warn": 85.0, "mem_crit": 95.0, "disk_warn": 85.0, "disk_crit": 95.0},
              **(report.get("limits") or {})}

    def _level(key: str, value: Optional[float]) -> str:
        """The same limits as the alerts of this monitor."""
        warn, crit = limits[f"{key}_warn"], limits[f"{key}_crit"]
        if value is None:
            return "No data"
        if crit is not None and value >= crit:
            return "Critical"
        if warn is not None and value >= warn:
            return "Warning"
        return "Normal"

    def _tile_colour(key: str, value: Optional[float]):
        return {"Critical": RED, "Warning": AMBER}.get(_level(key, value))

    target_name = getattr(target, "name", None) or report.get("target_name") or "Monitor"
    target_host = getattr(target, "host", None) or report.get("target_host") or ""
    target_type = str(getattr(target, "type", None) or report.get("target_type") or "").upper()

    host_label = f"{target_host}, {target_type}"

    story: List = []
    story += _masthead(
        "Utilization report",
        target_name,
        host_label,
        [period.capitalize(), f"Generated {_now():%d %b %Y, %H:%M} WIB"],
        brand=brand,
    )

    if not has_metrics:
        story += [
            Spacer(1, 10),
            Paragraph("Snoomp has no CPU, memory or disk figures for this monitor.", S_BODY),
            Spacer(1, 4),
            Paragraph(
                escape(_without_port_numbers(str(
                    report.get("message") or
                    "This report needs a monitor of the type SSH, SNMP, push or database."
                ))),
                S_SMALL,
            ),
        ]
        return _render(story, "Utilization report", target_name, brand=brand)

    # Verdict Band
    story += [
        VerdictBand(
            verdict, "", None,
            f"Connections, cache and operations, {period}" if verdict_level == "database" else f"CPU, memory and disk, {period}",
            CONTENT_W,
        ),
        Spacer(1, 16),
    ]

    # Key figures
    def _peak(label: str, key: str, stats: Dict[str, Any]) -> tuple:
        if not stats:
            return label, "—", "no data", None
        return label, f"{stats.get('max', 0):.1f}%", f"average {stats.get('avg', 0):.1f}%", _tile_colour(key, stats.get("max"))

    spike_cnt = (report.get("saturation") or {}).get("total_spikes", 0)

    kpi_items = [
        _peak("Highest CPU", "cpu", cpu),
        _peak("Highest memory", "mem", mem),
        _peak("Highest disk", "disk", disk),
        ("Above a limit", str(spike_cnt), "time" if spike_cnt == 1 else "times", None),
        ("Host uptime", str(host_info.get("uptime") or "—"), ", ".join(filter(None, (
            f"{host_info['cpu_cores']} cores" if host_info.get("cpu_cores") else "", str(host_info.get("os_type") or "")))) or " ", None),
    ]
    is_database = verdict_level == "database"
    if is_database:
        kpi_items = [
            (label, f"{stats['avg']:,.0f}{unit}" if stats else "—", f"peak {stats['max']:,.0f}{unit}" if stats else "no data", None)
            for label, stats, unit in (
                ("Average connections", (database or {}).get("connections"), ""), ("Average cache hit", (database or {}).get("cache_hit_ratio"), "%"),
                ("Average operations", (database or {}).get("ops_per_sec"), "/s"))]
    story += [_kpis(kpi_items), Spacer(1, 17)]

    # Resource trends
    if timeline and not is_database:
        story += _section("Over time", "average in black, peak in grey, warning limit dashed", room=40 * mm)
        cpu_series = [b.get("avg_cpu") for b in timeline]
        cpu_peaks = [b.get("max_cpu") for b in timeline]
        mem_series = [b.get("avg_mem") for b in timeline]
        mem_peaks = [b.get("max_mem") for b in timeline]
        disk_series = [b.get("avg_disk") for b in timeline]
        disk_peaks = [b.get("max_disk") for b in timeline]

        if any(v is not None for v in cpu_series):
            story += [
                ResourceTrendChart(
                    cpu_series, CONTENT_W, "CPU",
                    max_values=cpu_peaks, height=22 * mm, threshold_pct=limits["cpu_warn"],
                ),
                Spacer(1, 6),
            ]
        if any(v is not None for v in mem_series):
            story += [
                ResourceTrendChart(
                    mem_series, CONTENT_W, "Memory",
                    max_values=mem_peaks, height=22 * mm, threshold_pct=limits["mem_warn"],
                ),
                Spacer(1, 6),
            ]
        if any(v is not None for v in disk_series):
            story += [
                ResourceTrendChart(
                    disk_series, CONTENT_W, "Disk",
                    max_values=disk_peaks, height=22 * mm, threshold_pct=limits["disk_warn"],
                ),
                Spacer(1, 6),
            ]

        story += [
            RibbonAxis(timeline, CONTENT_W - 11 * mm, hours),
            Spacer(1, 17),
        ]

    # Metrics statistical breakdown table
    table_rows = []

    if cpu:
        s_text = _level("cpu", cpu.get("max"))
        table_rows.append([
            _cell("CPU", bold=True),
            _cell(f"{cpu.get('current', 0):.1f}%"),
            _cell(f"{cpu.get('avg', 0):.1f}%"),
            _cell(f"{cpu.get('p95', 0):.1f}%"),
            _cell(f"{cpu.get('max', 0):.1f}%", bold=True),
            _state_cell(s_text),
        ])

    if mem:
        s_text = _level("mem", mem.get("max"))
        table_rows.append([
            _cell("Memory", bold=True),
            _cell(f"{mem.get('current', 0):.1f}%"),
            _cell(f"{mem.get('avg', 0):.1f}%"),
            _cell(f"{mem.get('p95', 0):.1f}%"),
            _cell(f"{mem.get('max', 0):.1f}%", bold=True),
            _state_cell(s_text),
        ])

    if disk:
        s_text = _level("disk", disk.get("max"))
        table_rows.append([
            _cell("Fullest disk", bold=True),
            _cell(f"{disk.get('current', 0):.1f}%"),
            _cell(f"{disk.get('avg', 0):.1f}%"),
            _cell(f"{disk.get('p95', 0):.1f}%"),
            _cell(f"{disk.get('max', 0):.1f}%", bold=True),
            _state_cell(s_text),
        ])

    if host_info.get("load_percent") is not None:
        table_rows.append([
            _cell("Load per core", bold=True),
            _cell(f"{host_info.get('load_percent', 0):.1f}%"),
            _cell("—"),
            _cell("—"),
            _cell(f"{host_info.get('load_1min', 0):.2f} in 1 min"),
            _cell(f"{host_info['cpu_cores']} cores" if host_info.get("cpu_cores") else "—"),
        ])

    if database:
        db_conns = database.get("connections")
        if db_conns:
            table_rows.append([
                _cell("Connections", bold=True),
                _cell(str(int(db_conns.get("current", 0)))),
                _cell(f"{db_conns.get('avg', 0):.1f}"),
                _cell(f"{db_conns.get('p95', 0):.1f}"),
                _cell(str(int(db_conns.get("max", 0))), bold=True),
                _cell(""),
            ])
        db_cache = database.get("cache_hit_ratio")
        if db_cache:
            c_min = db_cache.get("min", 100)
            table_rows.append([
                _cell("Cache hits", bold=True),
                _cell(f"{db_cache.get('current', 0):.2f}%"),
                _cell(f"{db_cache.get('avg', 0):.2f}%"),
                _cell(f"{db_cache.get('p95', 0):.2f}%"),
                _cell(f"lowest {c_min:.2f}%", bold=True),
                _state_cell("normal" if c_min >= 95 else "warning" if c_min >= 90 else "critical"),
            ])

    if table_rows:
        story += _section("Figures")
        story += [_table(
            ["Resource", "Now", "Average", "95% below", "Peak", "State"],
            table_rows,
            [CONTENT_W * 0.28, CONTENT_W * 0.14, CONTENT_W * 0.14, CONTENT_W * 0.14, CONTENT_W * 0.17, CONTENT_W * 0.13],
            {1: "RIGHT", 2: "RIGHT", 3: "RIGHT", 4: "RIGHT"},
        ), Spacer(1, 17)]

    # Storage volumes breakdown
    if partitions:
        story += _section("Disks")
        p_rows = []
        for p in partitions[:MAX_PARTITION_ROWS]:
            pct = float(p.get("use_pct") or 0.0)
            col = _tile_colour("disk", pct) or INK
            sz_str = _fmt_storage(p.get("size_gb"), is_size=True)
            used_str = _fmt_storage(p.get("used_gb"), is_size=False)
            p_rows.append([
                _cell(str(p.get("mount") or "/"), bold=True),
                _cell(str(p.get("fstype") or "local")),
                _cell(sz_str),
                _cell(used_str),
                _cell(f"{pct:.1f}%", bold=True, colour=col),
            ])
        if len(partitions) > MAX_PARTITION_ROWS:
            p_rows.append([
                _cell(f"and {len(partitions) - MAX_PARTITION_ROWS} more", 7.5, MUTED),
                _cell(""), _cell(""), _cell(""), _cell(""),
            ])
        story += [_table(
            ["Mount point", "Type", "Size", "Used", "Full"],
            p_rows,
            [CONTENT_W * 0.30, CONTENT_W * 0.18, CONTENT_W * 0.18, CONTENT_W * 0.18, CONTENT_W * 0.16],
            {2: "RIGHT", 3: "RIGHT", 4: "RIGHT"},
        ), Spacer(1, 17)]

    if is_database:
        return _render(story, "Utilization report", target_name, brand=brand)

    # Saturation / Spikes Log
    story += _section("Times above a limit", f"the newest {min(15, len(spikes))} of {spike_cnt}" if spike_cnt > 15 else str(spike_cnt) if spike_cnt else "")
    if not spikes:
        story += [Paragraph("No figure was above a limit in this period.", S_BODY)]
    else:
        s_rows = []
        for sp in spikes[:15]:
            ts = _parse(sp.get("timestamp"))
            until = _parse(sp.get("until"))
            ts_str = ts.strftime("%d %b %Y, %H:%M") if ts else "—"
            s_rows.append([
                _cell(ts_str),
                _cell(str(sp.get("metric")), bold=True),
                _cell(f"{sp.get('value'):.1f}%", bold=True),
                _cell(f"{sp.get('threshold'):.0f}%"),
                _state_cell(sp.get("severity") or "warning"),
                _cell(fmt_duration((until - ts).total_seconds()) if ts and until and until > ts else "one check"),
            ])
        story += [_table(
            ["Began", "Resource", "Peak", "Limit", "Level", "Duration"],
            s_rows,
            [CONTENT_W * 0.22, CONTENT_W * 0.14, CONTENT_W * 0.14, CONTENT_W * 0.12, CONTENT_W * 0.14, CONTENT_W * 0.24],
            {2: "RIGHT", 3: "RIGHT"},
        )]

    return _render(story, "Utilization report", target_name, brand=brand)


def _status_counts(mons: List[Dict[str, Any]]) -> Tuple[int, int, int, int]:
    """Monitors that are up, above a limit, down, and paused or without data."""
    states = [(m.get("status") or "").lower() if m.get("enabled") is not False else "off" for m in mons]
    up, down = states.count("up"), states.count("down")
    warn = sum(1 for s in states if s in _LIMIT)
    return up, warn, down, len(mons) - up - warn - down


def _mean_availability(mons: List[Dict[str, Any]]) -> Optional[float]:
    known = [m["availability"] for m in mons if m.get("availability") is not None]
    return sum(known) / len(known) if known else None


def _hcp_section(hcp: Optional[List[Dict[str, Any]]]) -> List:
    """Problems of the HCP storage. Nothing if Snoomp does not watch any HCP."""
    if not hcp:
        return []
    problems = [p for endpoint in hcp for p in endpoint["problems"]]
    story = _section("HCP storage", f"{len(problems)} problems" if problems else "")
    if not problems:
        return story + [Paragraph("No problems with quotas, nodes or data.", S_BODY), Spacer(1, 17)]
    rows = [[
        _cell(p["name"], bold=True), _state_cell(p["state"]), _cell(_without_port_numbers(p["text"])),
    ] for p in problems[:15]]
    if len(problems) > 15:
        rows.append([_cell(f"and {len(problems) - 15} more"), _cell(""), _cell("")])
    return story + [_table(["Name", "State", "Details"], rows,
                           [CONTENT_W * 0.36, CONTENT_W * 0.14, CONTENT_W * 0.50]), Spacer(1, 17)]


def _monitors_now(up: int, warn: int, down: int, off: int) -> List:
    return _section("Monitors now", room=30 * mm) + _states([
        ("Up", up, FILL_UP), ("Above a limit", warn, FILL_WARN), ("Down", down, FILL_DOWN),
        ("Paused or in maintenance", off, FILL)]) + [Spacer(1, 17)]


def build_fleet_report(monitors: List[Dict[str, Any]], incidents: List[Dict[str, Any]],
                       sla_target: float = 99.9, scope: str = "All monitors",
                       period: str = "the last 24 hours", hcp: Optional[List[Dict[str, Any]]] = None,
                       brand: Optional[dict] = None) -> bytes:
    mons = monitors or []
    up, warn, down, off = _status_counts(mons)

    enabled = [m for m in mons if m.get("enabled") is not False]
    avg_uptime = _mean_availability(enabled)

    lats = [m.get("response_time_ms") for m in mons if (m.get("response_time_ms") or 0) > 0]

    story: List = []
    story += _masthead(
        "Fleet report", "System health", scope,
        [f"{len(mons)} monitors", f"Generated {_now():%d %b %Y, %H:%M} WIB"],
        brand=brand,
    )

    if avg_uptime is not None:
        story += [_availability_verdict(avg_uptime, sla_target, period), Spacer(1, 17)]
    story += _monitors_now(up, warn, down, off)

    breaching = sorted(
        [m for m in enabled if m.get("availability") is not None and m["availability"] < sla_target],
        key=lambda m: m.get("availability") or 0,
    )
    if breaching:
        story += _section("Below the SLA target", f"{len(breaching)} of {len(enabled)} monitors")
        rows = [[
            _cell(m.get("name") or "—", bold=True),
            _cell(m.get("host") or "—", colour=MUTED),
            _cell(f"{(m.get('availability') or 0):.2f}%", bold=True,
                  colour=RED if (m.get("availability") or 0) < sla_target - 1 else AMBER),
            _cell(f"{sla_target - (m.get('availability') or 0):.2f}"),
        ] for m in breaching]
        story += [_table(["Monitor", "Host", "Availability", "Points below"], rows,
                         [CONTENT_W * 0.32, CONTENT_W * 0.38, CONTENT_W * 0.15, CONTENT_W * 0.15],
                         {2: "RIGHT", 3: "RIGHT"}), Spacer(1, 17)]

    def rank(m):
        s = (m.get("status") or "").lower()
        return (0 if s == "down" else 1 if s in _LIMIT
                else 3 if s == "up" else 2, m.get("availability") or 0)

    story += _section("All monitors", f"average response {fmt_num(sum(lats) / len(lats), ' ms')}" if lats else "")
    rows = []
    for m in sorted(mons, key=rank):
        rows.append([
            _cell(m.get("name") or "—", bold=True),
            _cell(m.get("host") or "—", colour=MUTED),
            _cell(str(m.get("type") or "").upper()),
            _state_cell(m.get("status")),
            _cell(f"{m['availability']:.2f}%" if m.get("availability") is not None else "—"),
            _cell(f"{m['response_time_ms']:,.0f} ms" if (m.get("response_time_ms") or 0) > 0 else "—"),
        ])
    story += [_table(
        ["Monitor", "Host", "Type", "State", "Availability", "Response"], rows,
        [CONTENT_W * 0.24, CONTENT_W * 0.25, CONTENT_W * 0.10, CONTENT_W * 0.14,
         CONTENT_W * 0.14, CONTENT_W * 0.13],
        {4: "RIGHT", 5: "RIGHT"},
    ), Spacer(1, 17)]

    story += _hcp_section(hcp)

    story += _section("Recent incidents")
    if not incidents:
        story += [Paragraph("No incidents in this period.", S_BODY)]
    else:
        rows = []
        for inc in incidents:
            ts = _parse(inc.get("started_at"))
            to_s = (inc.get("to_status") or "").lower()
            rows.append([
                _cell(inc.get("target_name") or "—", bold=True),
                _state_cell(inc.get("from_status")),
                _state_cell(inc.get("to_status")),
                _cell(ts.strftime("%d %b %Y, %H:%M") if ts else "—"),
                _cell(_cause(inc) if to_s != "up" else "—"),
            ])
        story += [_table(["Monitor", "From", "To", "When", "Cause"], rows,
                         [CONTENT_W * 0.22, CONTENT_W * 0.12, CONTENT_W * 0.12, CONTENT_W * 0.18, CONTENT_W * 0.36])]

    return _render(story, "Fleet report", "System health", brand=brand)


MONTHS_PER_ROW = 12


def _months_table(months: List[Dict[str, Any]], sla_target: float) -> Table:
    """One column for each month: a coloured strip, then its figures."""
    first = CONTENT_W * 0.18
    w = (CONTENT_W - first) / max(6, len(months))

    def fill(pct: Optional[float]):
        if pct is None:
            return NODATA
        return FILL_UP if pct >= sla_target else FILL_WARN if pct >= sla_target - 1 else FILL_DOWN

    rows: List[List] = [
        [_cell("")] + [_cell(b.get("label") or "—", bold=True) for b in months],
        [""] * (len(months) + 1),
        [_cell("Availability", colour=MUTED)] + [
            _cell(f"{b['uptime_pct']:.2f}%" if b.get("uptime_pct") is not None else "No data",
                  colour=INK if b.get("uptime_pct") is None or b["uptime_pct"] >= sla_target else status_colour(b["uptime_pct"], sla_target),
                  bold=b.get("uptime_pct") is not None) for b in months],
        [_cell("Average response", colour=MUTED)] + [
            _cell(f"{b['avg_response_ms']:,.0f} ms" if b.get("avg_response_ms") else "—") for b in months],
        [_cell("Checks", colour=MUTED)] + [_cell(f"{(b.get('checks') or 0):,}") for b in months],
    ]
    t = Table(rows, colWidths=[first] + [w] * len(months), rowHeights=[None, 4 * mm, None, None, None], hAlign="LEFT")
    t.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        *[("BACKGROUND", (i, 1), (i, 1), fill(b.get("uptime_pct"))) for i, b in enumerate(months, 1)],
        ("LINEAFTER", (1, 1), (-1, 1), 1.5, colors.white),
    ]))
    return t


def build_executive_report(monitors: List[Dict[str, Any]], sla_trend: Optional[Dict[str, Any]],
                           sla_target: float = 99.9, period: str = "the last 30 days",
                           outages: Optional[Dict[str, Any]] = None,
                           brand: Optional[dict] = None) -> bytes:
    mons = monitors or []
    up, warn, down, off = _status_counts(mons)
    active = [m for m in mons if m.get("enabled") is not False]
    current = _mean_availability(active)

    domains: Dict[str, List[Dict[str, Any]]] = {}
    for m in active:
        domains.setdefault(system_of(m.get("tags")) or "No system", []).append(m)

    buckets = (sla_trend or {}).get("buckets") or []
    observed = [b for b in buckets if b.get("uptime_pct") is not None]
    period_avg = sum(b["uptime_pct"] for b in observed) / len(observed) if observed else None
    if outages is not None:
        mttr = outages.get("mean_minutes")
        resolved = outages.get("resolved_count")
        total_outages = outages.get("count", 0)
        if resolved is None:
            longest_list = outages.get("longest") or []
            if total_outages == len(longest_list):
                resolved = sum(1 for o in longest_list if not o.get("open"))
        if resolved is not None:
            mttr_sub = f"{resolved} resolved" if resolved else "No resolved outages"
        else:
            mttr_sub = f"{total_outages} outages"
    else:
        trend_mttr = (sla_trend or {}).get("mttr") or {}
        mttr = trend_mttr.get("minutes")
        mttr_sub = f"{trend_mttr.get('sample_size', 0)} incidents"

    story: List = []
    story += _masthead(
        "Executive summary", "Service availability",
        f"{len(mons)} monitors across {len(domains)} systems",
        [
            f"{(sla_trend or {}).get('covered_months', 0)} of {(sla_trend or {}).get('months', 6)} months recorded",
            f"Generated {_now():%d %b %Y, %H:%M} WIB",
        ],
        brand=brand,
    )

    if current is not None:
        story += [_availability_verdict(current, sla_target, f"{period}, without planned maintenance"), Spacer(1, 16)]

    story += [_kpis([
        ("Average of the months", f"{period_avg:.2f}%" if period_avg is not None else "—",
         f"{len(observed)} months with data" if observed else "No history",
         None if period_avg is None or period_avg >= sla_target else AMBER),
        ("Mean time to recovery", f"{fmt_num(mttr)} min" if mttr is not None else "—",
         mttr_sub, None),
    ]), Spacer(1, 17)]

    story += _monitors_now(up, warn, down, off)

    if buckets:
        story += _section("Month by month", room=40 * mm)
        for at in range(0, len(buckets), MONTHS_PER_ROW):
            story += [_months_table(buckets[at:at + MONTHS_PER_ROW], sla_target), Spacer(1, 17)]

    story += _hcp_section((sla_trend or {}).get("hcp"))

    story += _section("Systems", f"lowest availability first, {period}")
    rows = []
    for name, members in sorted(domains.items(), key=lambda kv: (_mean_availability(kv[1]) or 0, kv[0])):
        pct = _mean_availability(members)
        rows.append([
            _cell(name, bold=True),
            _cell(str(sum(1 for m in members if (m.get("status") or "").lower() == "down"))),
            _cell(str(len(members))),
            _cell(f"{pct:.2f}%" if pct is not None else "No data", bold=pct is not None,
                  colour=INK if pct is not None and pct >= sla_target else status_colour(pct, sla_target)),
        ])
    story += [_table(["System", "Down now", "Monitors", "Availability"], rows,
                     [CONTENT_W * 0.40, CONTENT_W * 0.18, CONTENT_W * 0.18, CONTENT_W * 0.24],
                     {1: "RIGHT", 2: "RIGHT", 3: "RIGHT"})]

    longest = (outages or {}).get("longest") or []
    if longest:
        story += [Spacer(1, 17)] + _section("Longest outages", f"{len(longest)} of {outages['count']}, {period}", room=30 * mm)
        story += [_table(["Monitor", "Began", "Duration", "Cause"], [[
            _cell(o["name"], bold=True),
            _cell(_parse(o["started_at"]).strftime("%d %b %Y, %H:%M")),
            _cell(fmt_duration(o["minutes"] * 60) + (", still open" if o["open"] else "")),
            _cell(_cause(o)),
        ] for o in longest], [CONTENT_W * 0.24, CONTENT_W * 0.19, CONTENT_W * 0.20, CONTENT_W * 0.37])]

    return _render(story, "Executive summary", "Service availability", brand=brand)
