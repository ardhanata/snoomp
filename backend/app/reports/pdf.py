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
document that is not a marginal audience.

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
from typing import Any, Dict, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    BaseDocTemplate, Flowable, Frame, KeepTogether, PageTemplate,
    Paragraph, Spacer, Table, TableStyle,
)

from app.models.target import system_of
from app.reports.brand import brand_accent_color, brand_logo_flowable, brand_name_of

WIB = datetime.timedelta(hours=7)

# Color palette constants
INK = colors.HexColor("#111418")
MUTED = colors.HexColor("#57606a")
RULE = colors.HexColor("#d8dee4")
ZEBRA = colors.HexColor("#f6f8fa")
GREEN = colors.HexColor("#1a7f37")
AMBER = colors.HexColor("#9a6700")
RED = colors.HexColor("#cf222e")
OFF = colors.HexColor("#8c959f")
NODATA = colors.HexColor("#eceff2")

FONT = "Helvetica"
FONT_B = "Helvetica-Bold"

PAGE_W, PAGE_H = A4
MARGIN_X = 15 * mm
MARGIN_TOP = 16 * mm
MARGIN_BOT = 16 * mm
CONTENT_W = PAGE_W - 2 * MARGIN_X


def _style(name: str, size: float, leading: float, colour=INK, font=FONT,
           space_after: float = 0, align=TA_LEFT, tracking: float = 0) -> ParagraphStyle:
    return ParagraphStyle(
        name, fontName=font, fontSize=size, leading=leading, textColor=colour,
        spaceAfter=space_after, alignment=align, charSpace=tracking,
    )


S_TITLE = _style("title", 21, 24, INK, FONT_B)
S_KICKER = _style("kicker", 7.5, 10, MUTED, FONT_B, tracking=1.1)
S_SUB = _style("sub", 9, 12.5, MUTED)
S_SECTION = _style("section", 8.5, 11, MUTED, FONT_B, tracking=1.0, space_after=3)
S_BODY = _style("body", 9, 13, INK)
S_SMALL = _style("small", 7.5, 10, MUTED)
S_RIGHT = _style("right", 8, 11, MUTED, align=TA_RIGHT)


def status_colour(pct: Optional[float], target: float):
    """Verdict colour for an aggregate figure, judged against the SLA target."""
    if pct is None:
        return NODATA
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
    a continuous green field and an actual outage is the thing that stands out.
    """
    if pct is None:
        return NODATA
    if pct >= 99.5:
        return GREEN
    if pct >= 90.0:
        return AMBER
    return RED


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
        c.setFont(FONT, 6.8)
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
            c.setFont(FONT, 7.5)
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

        c.setStrokeColor(INK)
        c.setLineWidth(0.9)
        line = c.beginPath()
        line.moveTo(X(pts[0][0]), Y(pts[0][1]))
        for i, v in pts[1:]:
            line.lineTo(X(i), Y(v))
        c.drawPath(line, stroke=1, fill=0)

        c.setFont(FONT, 6.8)
        c.setFillColor(MUTED)
        c.drawString(0, self.height - 6, f"peak {hi:,.0f} ms")

    def wrap(self, *_):
        return self.width, self.height


class VerdictBand(Flowable):
    """
    The hero. One number, its verdict, and the target it is judged against.

    A stakeholder who reads nothing else reads this, so it carries the whole
    finding: the figure, whether it passes, and what it was measured over.
    """

    def __init__(self, pct: float, target: float, period: str, width: float):
        super().__init__()
        self.pct, self.target, self.period, self.width = pct, target, period, width
        self.height = 26 * mm

    def draw(self):
        c = self.canv
        meets = self.pct >= self.target
        near = self.pct >= self.target - 1
        col = GREEN if meets else (AMBER if near else RED)
        verdict = "MEETS SLA" if meets else ("AT RISK" if near else "SLA BREACHED")

        c.setFillColor(col)
        c.rect(0, 0, 1.6 * mm, self.height, stroke=0, fill=1)

        c.setFillColor(INK)
        c.setFont(FONT_B, 34)
        c.drawString(6 * mm, self.height - 13 * mm, f"{self.pct:.2f}%")

        c.setFont(FONT, 8)
        c.setFillColor(MUTED)
        c.drawString(6 * mm, self.height - 18 * mm, f"availability over {self.period}")
        c.drawString(6 * mm, self.height - 22.5 * mm, f"measured against a {self.target}% target")

        label_w = c.stringWidth(verdict, FONT_B, 9) + 8 * mm
        x = self.width - label_w
        y = self.height - 11 * mm
        c.setStrokeColor(col)
        c.setLineWidth(1.1)
        c.roundRect(x, y, label_w, 7 * mm, 3.5 * mm, stroke=1, fill=0)
        c.setFillColor(col)
        c.setFont(FONT_B, 9)
        c.drawCentredString(x + label_w / 2, y + 2.4 * mm, verdict)

    def wrap(self, *_):
        return self.width, self.height


class DistBar(Flowable):
    """Proportional band for labelled counts."""

    def __init__(self, segments: Sequence[tuple], width: float, height: float = 6 * mm):
        super().__init__()
        self.segments = [s for s in segments if s[0] > 0]
        self.width, self.height = width, height

    def draw(self):
        total = max(1, sum(s[0] for s in self.segments))
        x = 0.0
        for n, col, _ in self.segments:
            w = (n / total) * self.width
            self.canv.setFillColor(col)
            self.canv.rect(x, 0, w + 0.3, self.height, stroke=0, fill=1)
            x += w
        self.canv.setStrokeColor(RULE)
        self.canv.setLineWidth(0.6)
        self.canv.rect(0, 0, self.width, self.height, stroke=1, fill=0)

    def wrap(self, *_):
        return self.width, self.height


class UtilizationVerdictBand(Flowable):
    """
    The hero band for utilization reports. Displays capacity verdict, peak resource levels,
    and operational headroom.
    """

    def __init__(self, verdict: str, verdict_level: str, period: str, width: float,
                 peak_cpu: Optional[float] = None, peak_mem: Optional[float] = None, peak_disk: Optional[float] = None):
        super().__init__()
        self.verdict = verdict.upper()
        self.verdict_level = verdict_level
        self.period = period
        self.width = width
        self.peak_cpu = peak_cpu
        self.peak_mem = peak_mem
        self.peak_disk = peak_disk
        self.height = 26 * mm

    def draw(self):
        c = self.canv
        if self.verdict_level == "optimal":
            col = GREEN
            tag = "NORMAL"
        elif self.verdict_level == "warning":
            col = AMBER
            tag = "WARNING"
        elif self.verdict_level == "critical":
            col = RED
            tag = "CRITICAL"
        elif self.verdict_level == "database":
            col = OFF
            tag = "DATABASE"
        else:
            col = OFF
            tag = "NO DATA"

        # Accent bar
        c.setFillColor(col)
        c.rect(0, 0, 1.6 * mm, self.height, stroke=0, fill=1)

        c.setFillColor(INK)
        c.setFont(FONT_B, 22)
        c.drawString(6 * mm, self.height - 9.5 * mm, self.verdict)

        c.setFont(FONT, 8)
        c.setFillColor(MUTED)
        peaks = []
        if self.peak_cpu is not None:
            peaks.append(f"CPU peak {self.peak_cpu:.1f}%")
        if self.peak_mem is not None:
            peaks.append(f"RAM peak {self.peak_mem:.1f}%")
        if self.peak_disk is not None:
            peaks.append(f"Disk peak {self.peak_disk:.1f}%")
        peaks_str = " · ".join(peaks)

        c.drawString(6 * mm, self.height - 15.5 * mm, f"CPU, memory and disk, {self.period}" if peaks else f"Connections, cache and operations, {self.period}")
        c.drawString(6 * mm, self.height - 20.5 * mm, peaks_str)

        # Verdict capsule
        label_w = c.stringWidth(tag, FONT_B, 9) + 8 * mm
        x = self.width - label_w
        y = self.height - 11 * mm
        c.setStrokeColor(col)
        c.setLineWidth(1.1)
        c.roundRect(x, y, label_w, 7 * mm, 3.5 * mm, stroke=1, fill=0)
        c.setFillColor(col)
        c.setFont(FONT_B, 9)
        c.drawCentredString(x + label_w / 2, y + 2.4 * mm, tag)

    def wrap(self, *_):
        return self.width, self.height


class ResourceTrendChart(Flowable):
    """
    Resource percentage trend chart with Y-axis scale (0%, 50%, 80%, 100%),
    peak indicator envelope, and clean non-overlapping headers.
    """

    def __init__(self, avg_values: Sequence[Optional[float]], width: float, label: str,
                 max_values: Optional[Sequence[Optional[float]]] = None,
                 height: float = 24 * mm, color=INK, fill_hex="#e8edf5",
                 threshold_pct: Optional[float] = 80.0):
        super().__init__()
        self.avg_values = list(avg_values)
        self.max_values = list(max_values) if max_values else [None] * len(self.avg_values)
        self.width = width
        self.height = height
        self.label = label
        self.color = color
        self.fill_color = colors.HexColor(fill_hex)
        self.threshold_pct = threshold_pct

    def draw(self):
        c = self.canv
        pts_avg = [(i, v) for i, v in enumerate(self.avg_values) if v is not None]
        if len(pts_avg) < 2:
            c.setFont(FONT, 7.5)
            c.setFillColor(MUTED)
            c.drawString(0, self.height / 2, f"Insufficient {self.label} samples in this window.")
            return

        # Layout boundaries
        header_h = 4.5 * mm
        plot_top = self.height - header_h
        plot_h = plot_top - (1.5 * mm)
        plot_bot = 1.5 * mm
        gutter_left = 13 * mm
        plot_w = self.width - gutter_left

        # Header Row (Label on left, Peak & Threshold on right)
        valid_avgs = [v for _, v in pts_avg]
        valid_maxs = [v for v in self.max_values if v is not None]
        overall_peak = max(valid_maxs) if valid_maxs else max(valid_avgs)
        overall_avg = sum(valid_avgs) / len(valid_avgs) if valid_avgs else 0.0

        c.setFont(FONT_B, 7.5)
        c.setFillColor(INK)
        c.drawString(gutter_left, self.height - 3.2 * mm, self.label)

        c.setFont(FONT, 6.8)
        c.setFillColor(MUTED)
        stat_summary = f"Average {overall_avg:.1f}% · Peak {overall_peak:.1f}%"
        if self.threshold_pct is not None:
            stat_summary += f" · warning limit {self.threshold_pct:.0f}%"
        c.drawRightString(self.width, self.height - 3.2 * mm, stat_summary)

        # Coordinate transforms
        n = max(1, len(self.avg_values) - 1)
        def X(i): return gutter_left + (i / n) * plot_w
        def Y(v): return plot_bot + (min(100.0, max(0.0, v)) / 100.0) * plot_h

        # Grid lines and Y-axis scale labels
        ticks = [
            (0.0, "0%", RULE),
            (50.0, "50%", colors.HexColor("#ebeef2")),
            (100.0, "100%", colors.HexColor("#ebeef2")),
        ]
        if self.threshold_pct is not None:
            ticks.append((self.threshold_pct, f"{self.threshold_pct:.0f}%", colors.HexColor("#f3d2d2")))

        for val, label_txt, line_col in ticks:
            y_pos = Y(val)
            c.setFont(FONT, 6.0)
            if val == self.threshold_pct:
                c.setFillColor(colors.HexColor("#b34747"))
                c.setStrokeColor(colors.HexColor("#eec4c4"))
                c.setLineWidth(0.5)
                c.setDash(2, 2)
            else:
                c.setFillColor(MUTED)
                c.setStrokeColor(line_col)
                c.setLineWidth(0.4)
                c.setDash()

            # Axis tick text (right aligned to gutter)
            c.drawRightString(gutter_left - 2 * mm, y_pos - 1.8, label_txt)
            c.line(gutter_left, y_pos, self.width, y_pos)

        c.setDash()

        # Plot fill area for average series
        path = c.beginPath()
        path.moveTo(X(pts_avg[0][0]), plot_bot)
        for i, v in pts_avg:
            path.lineTo(X(i), Y(v))
        path.lineTo(X(pts_avg[-1][0]), plot_bot)
        path.close()
        c.setFillColor(self.fill_color)
        c.drawPath(path, stroke=0, fill=1)

        # Plot Peak trace line (if max_values present)
        pts_max = [(i, v) for i, v in enumerate(self.max_values) if v is not None]
        if len(pts_max) >= 2:
            c.setStrokeColor(colors.HexColor("#a0abb8"))
            c.setLineWidth(0.6)
            c.setDash(1.5, 1.5)
            peak_line = c.beginPath()
            peak_line.moveTo(X(pts_max[0][0]), Y(pts_max[0][1]))
            for i, v in pts_max[1:]:
                peak_line.lineTo(X(i), Y(v))
            c.drawPath(peak_line, stroke=1, fill=0)
            c.setDash()

        # Plot Average utilization line stroke
        c.setStrokeColor(self.color)
        c.setLineWidth(1.0)
        line = c.beginPath()
        line.moveTo(X(pts_avg[0][0]), Y(pts_avg[0][1]))
        for i, v in pts_avg[1:]:
            line.lineTo(X(i), Y(v))
        c.drawPath(line, stroke=1, fill=0)

        # Outer plot border line (baseline)
        c.setStrokeColor(RULE)
        c.setLineWidth(0.5)
        c.line(gutter_left, plot_bot, self.width, plot_bot)

    def wrap(self, *_):
        return self.width, self.height


# Document template shell
class _Doc(BaseDocTemplate):
    """Adds the running masthead and 'Page n of m' footer."""

    def __init__(self, buf, kind: str, title: str, brand: Optional[dict] = None, **kw):
        self.brand_name = brand_name_of(brand)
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
        if doc.page > 1:
            canv.setFont(FONT_B, 7)
            canv.setFillColor(MUTED)
            canv.drawString(MARGIN_X, PAGE_H - MARGIN_TOP + 6 * mm,
                            f"{self.brand_name.upper()} · {self.kind.upper()}")
            canv.setFont(FONT, 7)
            canv.drawRightString(PAGE_W - MARGIN_X, PAGE_H - MARGIN_TOP + 6 * mm, self.doc_title)
            canv.setStrokeColor(RULE)
            canv.setLineWidth(0.6)
            canv.line(MARGIN_X, PAGE_H - MARGIN_TOP + 4 * mm,
                      PAGE_W - MARGIN_X, PAGE_H - MARGIN_TOP + 4 * mm)

        canv.setStrokeColor(RULE)
        canv.setLineWidth(0.6)
        canv.line(MARGIN_X, MARGIN_BOT - 5 * mm, PAGE_W - MARGIN_X, MARGIN_BOT - 5 * mm)
        canv.setFont(FONT, 7)
        canv.setFillColor(MUTED)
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


def _clip_text(text: Any, limit: int) -> str:
    s = "" if text is None else str(text)
    return s if len(s) <= limit else s[:limit - 1] + "..."


def _masthead(kind: str, title: str, subtitle: str, right: List[str], brand: Optional[dict] = None) -> List:
    """`right` may contain inline markup, so callers escape names in it. The rest is plain text."""
    left = [
        brand_logo_flowable(brand, 80),
        Spacer(1, 12),
        Paragraph(kind.upper(), S_KICKER),
        Spacer(1, 2),
        Paragraph(escape(_clip_text(title, 120)), S_TITLE),
    ]
    if subtitle:
        left += [Spacer(1, 2), Paragraph(escape(_clip_text(subtitle, 160)), S_SUB)]

    right_flow = [Paragraph(line, S_RIGHT) for line in right]
    t = Table([[left, right_flow]], colWidths=[CONTENT_W * 0.62, CONTENT_W * 0.38])
    t.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    return [t, Spacer(1, 6), Rule(CONTENT_W, 1.2, brand_accent_color(brand, INK)), Spacer(1, 10)]


def _section(label: str, note: str = "") -> List:
    row = Table(
        [[Paragraph(escape(label.upper()), S_SECTION), Paragraph(escape(note), S_RIGHT)]],
        colWidths=[CONTENT_W * 0.6, CONTENT_W * 0.4],
    )
    row.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    return [row, Rule(CONTENT_W, 0.6), Spacer(1, 5)]


def _kpis(items: List[tuple]) -> Table:
    """items: (label, value, sub, colour|None) — laid out in one row."""
    cells = []
    for label, value, sub, col in items:
        cells.append([
            Paragraph(escape(_clip_text(str(label).upper(), 40)), _style("k", 6.6, 9, MUTED, FONT_B, tracking=0.7)),
            Spacer(1, 3),
            Paragraph(escape(_clip_text(str(value), 48)), _style("v", 15, 17, col or INK, FONT_B)),
            Spacer(1, 1.5),
            Paragraph(escape(_clip_text(str(sub or ""), 80)), S_SMALL),
        ])
    w = CONTENT_W / len(cells)
    t = Table([cells], colWidths=[w] * len(cells))
    t.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOX", (0, 0), (-1, -1), 0.6, RULE),
        ("INNERGRID", (0, 0), (-1, -1), 0.6, RULE),
        ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    return t


def _table(header: List[str], rows: List[List], widths: List[float],
           aligns: Optional[Dict[int, str]] = None) -> Table:
    aligns = aligns or {}
    data = [[Paragraph(h.upper(), _style("th", 6.8, 9, INK, FONT_B, tracking=0.6)) for h in header]]
    data += rows
    t = Table(data, colWidths=widths, repeatRows=1, splitInRow=1)
    style = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, 0), 1.0, INK),
        ("LINEBELOW", (0, 1), (-1, -1), 0.5, RULE),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, ZEBRA]),
    ]
    for col, a in aligns.items():
        style.append(("ALIGN", (col, 0), (col, -1), a))
    t.setStyle(TableStyle(style))
    return t


def _cell(text: str, size: float = 8, colour=INK, bold: bool = False, markup: bool = False,
          max_chars: int = 200) -> Paragraph:
    """Table cell. Text is shown literally unless `markup` is set, so names and errors cannot break the report."""
    rendered = text if markup else escape(_clip_text(text, max_chars))
    return Paragraph(rendered, _style("c", size, size + 3.5, colour, FONT_B if bold else FONT))


def _cause(problem: Dict[str, Any]) -> str:
    """The recorded cause, else what Snoomp found."""
    finding = problem.get("finding") or {}
    if problem.get("cause"):
        return problem["cause"]
    likely = f"Probably {finding['cause'].lower()}. " if finding.get("cause") else ""
    return (likely + finding.get("text", "")) or "—"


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
        "Availability Report",
        getattr(target, "name", "Monitor"),
        f"{getattr(target, 'host', '')}"
        f"{':' + str(target.port) if getattr(target, 'port', None) else ''}"
        f" · {str(getattr(target, 'type', '')).upper()}",
        [f"{period.title()}", f"Generated {_now():%d %b %Y, %H:%M} WIB"],
        brand=brand,
    )

    if uptime is None:
        story += [Paragraph(
            "No qualifying checks in this period: Snoomp did not check this monitor, or it was in planned maintenance.", S_BODY)]
        return _render(story, "Availability Report", getattr(target, "name", "Monitor"), brand=brand)
    since = _parse(report.get("data_since"))
    if since:
        period = f"{since:%d %b %Y} to {_now():%d %b %Y}"

    story += [VerdictBand(uptime, sla_target, period, CONTENT_W), Spacer(1, 12)]

    story += [_kpis([
        ("Total downtime", fmt_duration(report.get("total_downtime_sec") or 0),
         f"{report.get('downtime_pct', 0):.2f}% of period", None),
        ("Outages", fmt_num(report.get("failures")),
         f"{fmt_num(report.get('total_checks'))} checks", RED if report.get("failures") else None),
        ("Mean outage", fmt_duration(report["mttr_min"] * 60) if report.get("mttr_min") is not None else "—",
         "Mean time to recovery (MTTR)", None),
        ("Between outages", fmt_num(report.get("mtbf_hours"), " h"), "Mean time (MTBF)", None),
        ("Response", f"{fmt_num(report.get('avg_response_ms'), ' ms')}",
         f"p95 {fmt_num(report.get('p95_response_ms'), ' ms')}", None),
    ]), Spacer(1, 14)]

    if timeline:
        story += _section("Availability timeline", f"{len(timeline)} intervals · earliest to latest")
        story += [
            UptimeRibbon(timeline, CONTENT_W, 13 * mm, sla_target),
            Spacer(1, 2),
            RibbonAxis(timeline, CONTENT_W, hours),
            Spacer(1, 4),
            Paragraph(
                "Each stripe is one interval, coloured by its availability. "
                "Pale stripes have no qualifying checks: no data, or planned maintenance."
                + (f" {report['maintenance_checks']} checks in planned maintenance do not count."
                   if report.get("maintenance_checks") else ""),
                S_SMALL),
            Spacer(1, 12),
        ]

        lat = [b.get("avg_latency") for b in timeline]
        if any(v is not None for v in lat):
            story += _section("Response time", "average per interval")
            story += [Sparkline(lat, CONTENT_W), Spacer(1, 12)]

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
                _cell(fmt_duration(dur) if dur is not None else "—", bold=True),
                _cell(_cause(o), 7.5, MUTED),
            ])
        story += [_table(
            ["Started", "Recovered", "Duration", "Cause"],
            rows,
            [CONTENT_W * 0.19, CONTENT_W * 0.19, CONTENT_W * 0.10, CONTENT_W * 0.52],
            {2: "RIGHT"},
        )]

    return _render(story, "Availability Report", getattr(target, "name", "Monitor"), brand=brand)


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

    def _level(key: str, value: Optional[float]) -> tuple[str, Any]:
        """The same limits as the alerts of this monitor."""
        warn, crit = limits[f"{key}_warn"], limits[f"{key}_crit"]
        if value is None:
            return "No data", MUTED
        if crit is not None and value >= crit:
            return "Critical", RED
        if warn is not None and value >= warn:
            return "Warning", AMBER
        return "Normal", GREEN

    def _tile_colour(key: str, value: Optional[float]):
        name, colour = _level(key, value)
        return colour if name in ("Critical", "Warning") else None

    target_name = getattr(target, "name", None) or report.get("target_name") or "Monitor"
    target_host = getattr(target, "host", None) or report.get("target_host") or ""
    target_port = getattr(target, "port", None)
    target_type = str(getattr(target, "type", None) or report.get("target_type") or "").upper()

    host_label = f"{target_host}{':' + str(target_port) if target_port else ''} · {target_type}"

    story: List = []
    story += _masthead(
        "Metric Utilization Report",
        target_name,
        host_label,
        [f"{period.title()}", f"Generated {_now():%d %b %Y, %H:%M} WIB"],
        brand=brand,
    )

    if not has_metrics:
        story += [
            Spacer(1, 10),
            Paragraph("Snoomp has not recorded any system resource telemetry for this monitor.", S_BODY),
            Spacer(1, 4),
            Paragraph(
                escape(
                    report.get("message") or
                    "Metric utilization reports require telemetry from SSH, SNMP, Push, or Database monitoring probes."
                ),
                S_SMALL,
            ),
        ]
        return _render(story, "Metric Utilization Report", target_name, brand=brand)

    # Verdict Band
    story += [
        UtilizationVerdictBand(
            verdict, verdict_level, period, CONTENT_W,
            peak_cpu=cpu.get("max"), peak_mem=mem.get("max"), peak_disk=disk.get("max"),
        ),
        Spacer(1, 12),
    ]

    # Executive KPI Tiles
    cpu_peak_str = f"peak {cpu.get('max', 0):.1f}%" if cpu else "no data"
    cpu_col = _tile_colour("cpu", cpu.get("max"))
    mem_peak_str = f"peak {mem.get('max', 0):.1f}%" if mem else "no data"
    mem_col = _tile_colour("mem", mem.get("max"))
    disk_peak_str = f"peak {disk.get('max', 0):.1f}%" if disk else "no data"
    disk_col = _tile_colour("disk", disk.get("max"))
    spike_cnt = (report.get("saturation") or {}).get("total_spikes", 0)

    kpi_items = [
        ("Avg CPU", f"{cpu.get('avg', 0):.1f}%" if cpu else "—", cpu_peak_str, cpu_col),
        ("Avg Memory", f"{mem.get('avg', 0):.1f}%" if mem else "—", mem_peak_str, mem_col),
        ("Avg Disk", f"{disk.get('avg', 0):.1f}%" if disk else "—", disk_peak_str, disk_col),
        ("Above a limit", str(spike_cnt), "times", RED if spike_cnt else None),
        ("Host uptime", str(host_info.get("uptime") or "—"), " · ".join(filter(None, (
            f"{host_info['cpu_cores']} cores" if host_info.get("cpu_cores") else "", str(host_info.get("os_type") or "")))) or " ", None),
    ]
    is_database = verdict_level == "database"
    if is_database:
        kpi_items = [
            (label, f"{stats['avg']:,.0f}{unit}" if stats else "—", f"peak {stats['max']:,.0f}{unit}" if stats else "no data", None)
            for label, stats, unit in (
                ("Avg connections", (database or {}).get("connections"), ""), ("Avg cache hit", (database or {}).get("cache_hit_ratio"), "%"),
                ("Avg operations", (database or {}).get("ops_per_sec"), "/s"))]
    story += [_kpis(kpi_items), Spacer(1, 14)]

    # Resource trends sparklines
    if timeline and not is_database:
        story += _section("Resource trends", f"{len(timeline)} intervals · earliest to latest")
        cpu_series = [b.get("avg_cpu") for b in timeline]
        cpu_peaks = [b.get("max_cpu") for b in timeline]
        mem_series = [b.get("avg_mem") for b in timeline]
        mem_peaks = [b.get("max_mem") for b in timeline]
        disk_series = [b.get("avg_disk") for b in timeline]
        disk_peaks = [b.get("max_disk") for b in timeline]

        if any(v is not None for v in cpu_series):
            story += [
                ResourceTrendChart(
                    cpu_series, CONTENT_W, "CPU Utilization (%)",
                    max_values=cpu_peaks, height=22 * mm,
                    color=INK, fill_hex="#e8edf5", threshold_pct=limits["cpu_warn"],
                ),
                Spacer(1, 6),
            ]
        if any(v is not None for v in mem_series):
            story += [
                ResourceTrendChart(
                    mem_series, CONTENT_W, "Memory Utilization (%)",
                    max_values=mem_peaks, height=22 * mm,
                    color=colors.HexColor("#2f6f44"), fill_hex="#e9f3ec", threshold_pct=limits["mem_warn"],
                ),
                Spacer(1, 6),
            ]
        if any(v is not None for v in disk_series):
            story += [
                ResourceTrendChart(
                    disk_series, CONTENT_W, "Storage Utilization (%)",
                    max_values=disk_peaks, height=22 * mm,
                    color=colors.HexColor("#7a5214"), fill_hex="#f6efe5", threshold_pct=limits["disk_warn"],
                ),
                Spacer(1, 6),
            ]

        story += [
            RibbonAxis(timeline, CONTENT_W, hours),
            Spacer(1, 4),
            Paragraph("Dotted line: peak of each interval. Dashed red line: warning limit.", S_SMALL),
            Spacer(1, 12),
        ]

    # Metrics statistical breakdown table
    table_rows = []

    if cpu:
        s_text, s_col = _level("cpu", cpu.get("max"))
        table_rows.append([
            _cell("CPU Utilization", bold=True),
            _cell(f"{cpu.get('current', 0):.1f}%"),
            _cell(f"{cpu.get('avg', 0):.1f}%"),
            _cell(f"{cpu.get('p95', 0):.1f}%"),
            _cell(f"{cpu.get('max', 0):.1f}%", bold=True, colour=s_col),
            _cell(s_text, bold=True, colour=s_col),
        ])

    if mem:
        s_text, s_col = _level("mem", mem.get("max"))
        table_rows.append([
            _cell("Memory (RAM)", bold=True),
            _cell(f"{mem.get('current', 0):.1f}%"),
            _cell(f"{mem.get('avg', 0):.1f}%"),
            _cell(f"{mem.get('p95', 0):.1f}%"),
            _cell(f"{mem.get('max', 0):.1f}%", bold=True, colour=s_col),
            _cell(s_text, bold=True, colour=s_col),
        ])

    if disk:
        s_text, s_col = _level("disk", disk.get("max"))
        table_rows.append([
            _cell("Storage (Max Volume)", bold=True),
            _cell(f"{disk.get('current', 0):.1f}%"),
            _cell(f"{disk.get('avg', 0):.1f}%"),
            _cell(f"{disk.get('p95', 0):.1f}%"),
            _cell(f"{disk.get('max', 0):.1f}%", bold=True, colour=s_col),
            _cell(s_text, bold=True, colour=s_col),
        ])

    if host_info.get("load_percent") is not None:
        table_rows.append([
            _cell("Normalized Load Avg", bold=True),
            _cell(f"{host_info.get('load_percent', 0):.1f}%"),
            _cell("—"),
            _cell("—"),
            _cell(f"1m: {host_info.get('load_1min', 0):.2f}"),
            _cell(f"{host_info['cpu_cores']} cores" if host_info.get("cpu_cores") else "—", colour=MUTED),
        ])

    if database:
        db_conns = database.get("connections")
        if db_conns:
            table_rows.append([
                _cell("DB Active Connections", bold=True),
                _cell(str(int(db_conns.get("current", 0)))),
                _cell(f"{db_conns.get('avg', 0):.1f}"),
                _cell(f"{db_conns.get('p95', 0):.1f}"),
                _cell(str(int(db_conns.get("max", 0))), bold=True),
                _cell("Active", colour=GREEN),
            ])
        db_cache = database.get("cache_hit_ratio")
        if db_cache:
            c_min = db_cache.get("min", 100)
            c_col = RED if c_min < 90 else (AMBER if c_min < 95 else GREEN)
            table_rows.append([
                _cell("Buffer Cache Hit Ratio", bold=True),
                _cell(f"{db_cache.get('current', 0):.2f}%"),
                _cell(f"{db_cache.get('avg', 0):.2f}%"),
                _cell(f"{db_cache.get('p95', 0):.2f}%"),
                _cell(f"Min: {c_min:.2f}%", colour=c_col),
                _cell("HEALTHY" if c_min >= 95 else "DEGRADED", colour=c_col),
            ])

    if table_rows:
        story += _section("Metrics breakdown", "statistical summary")
        story += [_table(
            ["Resource", "Current", "Average", "p95", "Peak (Max)", "Status"],
            table_rows,
            [CONTENT_W * 0.28, CONTENT_W * 0.14, CONTENT_W * 0.14, CONTENT_W * 0.14, CONTENT_W * 0.16, CONTENT_W * 0.14],
            {1: "RIGHT", 2: "RIGHT", 3: "RIGHT", 4: "RIGHT", 5: "RIGHT"},
        ), Spacer(1, 12)]

    # Storage volumes breakdown
    if partitions:
        story += _section("Storage partitions", f"{len(partitions)} filesystem mounts")
        p_rows = []
        for p in partitions[:MAX_PARTITION_ROWS]:
            pct = float(p.get("use_pct") or 0.0)
            col = _tile_colour("disk", pct) or INK
            sz_str = _fmt_storage(p.get("size_gb"), is_size=True)
            used_str = _fmt_storage(p.get("used_gb"), is_size=False)
            p_rows.append([
                _cell(str(p.get("mount") or "/"), bold=True),
                _cell(str(p.get("fstype") or "local"), 7.5, MUTED),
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
            ["Mount Point", "Type", "Total Size", "Used Space", "Utilization"],
            p_rows,
            [CONTENT_W * 0.30, CONTENT_W * 0.18, CONTENT_W * 0.18, CONTENT_W * 0.18, CONTENT_W * 0.16],
            {2: "RIGHT", 3: "RIGHT", 4: "RIGHT"},
        ), Spacer(1, 12)]

    if is_database:
        return _render(story, "Metric Utilization Report", target_name, brand=brand)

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
            sev = str(sp.get("severity", "warning")).capitalize()
            sev_col = RED if sev == "Critical" else AMBER
            s_rows.append([
                _cell(ts_str),
                _cell(str(sp.get("metric")), bold=True),
                _cell(f"{sp.get('value'):.1f}%", bold=True, colour=sev_col),
                _cell(f"{sp.get('threshold'):.0f}%", 7.5, MUTED),
                _cell(sev, bold=True, colour=sev_col),
                _cell(fmt_duration((until - ts).total_seconds()) if ts and until and until > ts else "one check"),
            ])
        story += [_table(
            ["Began", "Resource", "Peak", "Limit", "Level", "Duration"],
            s_rows,
            [CONTENT_W * 0.22, CONTENT_W * 0.14, CONTENT_W * 0.14, CONTENT_W * 0.12, CONTENT_W * 0.14, CONTENT_W * 0.24],
            {2: "RIGHT", 3: "RIGHT"},
        )]

    return _render(story, "Metric Utilization Report", target_name, brand=brand)


#: The monitor answers, but a limit is crossed. Not an outage.
_LIMIT = ("warning", "warn", "degraded", "critical")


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
        return story + [Paragraph("No problems with quotas, nodes or data.", S_BODY), Spacer(1, 12)]
    rows = [[
        _cell(p["name"], bold=True), _cell(p["state"].upper(), 7.5, RED if p["state"] == "critical" else AMBER, bold=True),
        _cell(p["text"], 7.5, MUTED),
    ] for p in problems[:15]]
    if len(problems) > 15:
        rows.append([_cell(f"and {len(problems) - 15} more"), _cell(""), _cell("")])
    return story + [_table(["Name", "State", "Details"], rows,
                           [CONTENT_W * 0.38, CONTENT_W * 0.14, CONTENT_W * 0.48]), Spacer(1, 12)]


def build_fleet_report(monitors: List[Dict[str, Any]], incidents: List[Dict[str, Any]],
                       sla_target: float = 99.9, scope: str = "All monitors",
                       period: str = "the last 24 hours", hcp: Optional[List[Dict[str, Any]]] = None,
                       brand: Optional[dict] = None) -> bytes:
    mons = monitors or []
    up, warn, down, off = _status_counts(mons)

    enabled = [m for m in mons if m.get("enabled") is not False]
    avg_uptime = _mean_availability(enabled)

    lats = [m.get("response_time_ms") for m in mons if (m.get("response_time_ms") or 0) > 0]
    avg_lat = sum(lats) / len(lats) if lats else None

    story: List = []
    story += _masthead(
        "Fleet Report", "System Health", scope,
        [f"{len(mons)} monitors", f"Generated {_now():%d %b %Y, %H:%M} WIB"],
        brand=brand,
    )

    if avg_uptime is not None:
        story += [VerdictBand(avg_uptime, sla_target, period, CONTENT_W), Spacer(1, 12)]

    story += [_kpis([
        ("Monitors", fmt_num(len(mons)), f"{len(enabled)} enabled · {len(mons) - len(enabled)} paused", None),
        ("Operational", fmt_num(up), f"{(up / len(mons) * 100 if mons else 100):.1f}% of fleet", GREEN),
        ("Impaired", fmt_num(down + warn),
         f"{down} down · {warn} above a limit", RED if down else (AMBER if warn else None)),
        ("Avg response", fmt_num(avg_lat, " ms"), f"{len(lats)} reporting", None),
    ]), Spacer(1, 14)]

    story += _section("Fleet composition")
    story += [
        DistBar([(up, GREEN, "Up"), (warn, AMBER, "Above a limit"),
                 (down, RED, "Down"), (off, OFF, "Paused or in maintenance")], CONTENT_W),
        Spacer(1, 3),
        Paragraph(
            f"Up {up} · Above a limit {warn} · Down {down} · Paused or in maintenance {off}", S_SMALL),
        Spacer(1, 12),
    ]

    breaching = sorted(
        [m for m in enabled if m.get("availability") is not None and m["availability"] < sla_target],
        key=lambda m: m.get("availability") or 0,
    )
    if breaching:
        story += _section("Below SLA target", f"{len(breaching)} of {len(enabled)} enabled monitors")
        rows = [[
            _cell(m.get("name") or "—", bold=True),
            _cell(m.get("host") or "—", 7.5, MUTED),
            _cell(f"{(m.get('availability') or 0):.2f}%", bold=True,
                  colour=RED if (m.get("availability") or 0) < sla_target - 1 else AMBER),
            _cell(f"−{sla_target - (m.get('availability') or 0):.2f}", 7.5, MUTED),
        ] for m in breaching]
        story += [_table(["Monitor", "Host", "Availability", "Shortfall"], rows,
                         [CONTENT_W * 0.32, CONTENT_W * 0.38, CONTENT_W * 0.15, CONTENT_W * 0.15],
                         {2: "RIGHT", 3: "RIGHT"}), Spacer(1, 12)]

    def rank(m):
        s = (m.get("status") or "").lower()
        return (0 if s == "down" else 1 if s in _LIMIT
                else 3 if s == "up" else 2, m.get("availability") or 0)

    story += _section("All monitors", "worst first")
    rows = []
    for m in sorted(mons, key=rank):
        s = (m.get("status") or "unknown").lower()
        col = GREEN if s == "up" else RED if s == "down" else AMBER if s in _LIMIT else OFF
        rows.append([
            _cell(m.get("name") or "—", bold=True),
            _cell(m.get("host") or "—", 7.5, MUTED),
            _cell(str(m.get("type") or "").upper(), 7, MUTED),
            _cell(s.upper(), 7.5, col, bold=True),
            _cell(f"{m['availability']:.2f}%" if m.get("availability") is not None else "—"),
            _cell(f"{m['response_time_ms']:,.0f} ms" if (m.get("response_time_ms") or 0) > 0 else "—"),
        ])
    story += [_table(
        ["Monitor", "Host", "Type", "Status", "Availability", "Response"], rows,
        [CONTENT_W * 0.24, CONTENT_W * 0.26, CONTENT_W * 0.09, CONTENT_W * 0.12,
         CONTENT_W * 0.14, CONTENT_W * 0.15],
        {4: "RIGHT", 5: "RIGHT"},
    ), Spacer(1, 12)]

    story += _hcp_section(hcp)

    story += _section("Recent incidents", f"{len(incidents)} most recent" if incidents else "")
    if not incidents:
        story += [Paragraph("No incidents in this period.", S_BODY)]
    else:
        rows = []
        for inc in incidents:
            ts = _parse(inc.get("started_at"))
            to_s = (inc.get("to_status") or "").lower()
            col = GREEN if to_s == "up" else RED if to_s == "down" else AMBER
            rows.append([
                _cell(inc.get("target_name") or "—", bold=True),
                # hexval() returns '0xrrggbb'; the inline markup parser wants
                # a CSS-style '#rrggbb' and raises on anything else.
                _cell(f"{escape(_clip_text((inc.get('from_status') or '?').upper(), 32))} → "
                      f"<font color='#{col.hexval()[2:]}'>{escape(_clip_text((inc.get('to_status') or '?').upper(), 32))}</font>",
                      7.5, markup=True),
                _cell(ts.strftime("%d %b %Y, %H:%M:%S") if ts else "—", 7.5, MUTED),
                _cell(_cause(inc) if to_s != "up" else "—", 7.5, MUTED),
            ])
        story += [_table(["Monitor", "Transition", "When", "Cause"], rows,
                         [CONTENT_W * 0.22, CONTENT_W * 0.17, CONTENT_W * 0.17, CONTENT_W * 0.44])]

    return _render(story, "Fleet Report", "System Health", brand=brand)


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
        domains.setdefault((system_of(m.get("tags")) or "No system").upper(), []).append(m)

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
        "Executive Summary", "Service Availability",
        f"{len(mons)} monitors across {len(domains)} systems",
        [
            f"{(sla_trend or {}).get('covered_months', 0)} of {(sla_trend or {}).get('months', 6)} months recorded",
            f"Generated {_now():%d %b %Y, %H:%M} WIB",
        ],
        brand=brand,
    )

    if current is not None:
        story += [VerdictBand(current, sla_target, period, CONTENT_W), Spacer(1, 12)]

    story += [_kpis([
        ("Period average", f"{period_avg:.2f}%" if period_avg is not None else "—",
         f"{len(observed)} months with data" if observed else "No recorded history",
         None if period_avg is None else (GREEN if period_avg >= sla_target else AMBER)),
        ("Mean time to recovery", f"{fmt_num(mttr)} min" if mttr is not None else "—",
         mttr_sub, None),
        ("Impaired now", fmt_num(down + warn), f"{down} down · {warn} above a limit",
         RED if down else (AMBER if warn else None)),
        ("Systems", fmt_num(len(domains)), f"{len(mons)} monitors", None),
    ]), Spacer(1, 14)]

    story += _section("Fleet composition")
    story += [
        DistBar([(up, GREEN, "Operational"), (warn, AMBER, "Above a limit"),
                 (down, RED, "Down"), (off, OFF, "Paused or in maintenance")], CONTENT_W),
        Spacer(1, 3),
        Paragraph(f"Operational {up} · Above a limit {warn} · Down {down} · Paused or in maintenance {off}", S_SMALL),
        Spacer(1, 12),
    ]

    if buckets:
        story += _section("Availability trend", f"{len(buckets)}-month window")
        ribbon = [{"uptime_pct": b.get("uptime_pct"), "start": None} for b in buckets]
        story += [UptimeRibbon(ribbon, CONTENT_W, 11 * mm, sla_target), Spacer(1, 3)]
        labels = Table(
            [[Paragraph(b.get("label") or "", _style("m", 6.8, 9, MUTED, align=1))
              for b in buckets]],
            colWidths=[CONTENT_W / len(buckets)] * len(buckets),
        )
        labels.setStyle(TableStyle([
            ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]))
        story += [labels, Spacer(1, 4)]
        rows = [[
            _cell(b.get("label") or "—", bold=True),
            _cell(f"{b['uptime_pct']:.3f}%" if b.get("uptime_pct") is not None else "No data",
                  colour=status_colour(b.get("uptime_pct"), sla_target), bold=True),
            _cell(f"{(b.get('checks') or 0):,}", 7.5, MUTED),
            _cell(f"{b['avg_response_ms']:,.0f} ms" if b.get("avg_response_ms") else "—", 7.5, MUTED),
        ] for b in buckets]
        story += [_table(["Month", "Availability", "Checks", "Avg response"], rows,
                         [CONTENT_W * 0.25, CONTENT_W * 0.25, CONTENT_W * 0.25, CONTENT_W * 0.25],
                         {1: "RIGHT", 2: "RIGHT", 3: "RIGHT"}), Spacer(1, 12)]

    story += _hcp_section((sla_trend or {}).get("hcp"))

    story += _section("Systems", f"lowest availability first, {period}")
    rows = []
    for name, members in sorted(domains.items(), key=lambda kv: (_mean_availability(kv[1]) or 0, kv[0])):
        pct = _mean_availability(members)
        rows.append([
            _cell(name, bold=True),
            _cell(str(sum(1 for m in members if (m.get("status") or "").lower() == "down"))),
            _cell(str(len(members)), colour=MUTED),
            _cell(f"{pct:.2f}%" if pct is not None else "No data", bold=True, colour=status_colour(pct, sla_target)),
        ])
    story += [_table(["System", "Down now", "Monitors", "Availability"], rows,
                     [CONTENT_W * 0.40, CONTENT_W * 0.18, CONTENT_W * 0.18, CONTENT_W * 0.24],
                     {1: "RIGHT", 2: "RIGHT", 3: "RIGHT"})]

    longest = (outages or {}).get("longest") or []
    if longest:
        heading = _section("Longest outages", f"{len(longest)} of {outages['count']}, {period}")
        story += [Spacer(1, 12), KeepTogether(heading + [_table(["Monitor", "Began", "Duration", "Cause"], [[
            _cell(o["name"], bold=True),
            _cell(_parse(o["started_at"]).strftime("%d %b %Y, %H:%M"), 7.5, MUTED),
            _cell(fmt_duration(o["minutes"] * 60) + (" (open)" if o["open"] else "")),
            _cell(_cause(o), 7.5, MUTED),
        ] for o in longest], [CONTENT_W * 0.24, CONTENT_W * 0.17, CONTENT_W * 0.15, CONTENT_W * 0.44])])]
    story += [Spacer(1, 8), Paragraph("Planned maintenance does not count in these figures.", S_SMALL)]

    return _render(story, "Executive Summary", "Service Availability", brand=brand)
