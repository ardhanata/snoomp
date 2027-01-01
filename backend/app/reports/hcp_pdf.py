"""Hitachi Content Platform (HCP) A4 PDF report generation."""

from __future__ import annotations

import datetime
from typing import Any, Dict, Optional
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.platypus import Flowable, PageBreak, Paragraph, Spacer

from app.reports.pdf import (
    CONTENT_W,
    FILL,
    FILL_DOWN,
    FILL_UP,
    FILL_WARN,
    FONT,
    FONT_B,
    INK,
    MUTED,
    S_BODY,
    S_SMALL,
    _cell,
    _clip_text,
    _masthead,
    _render,
    _section,
    _state_cell,
    _state_fill,
    _states,
    _STATE_WORDS,
    _table,
)
from app.services.hcp_service import format_bytes

MAX_HCP_TABLE_ROWS = 100
MAX_HCP_CELL_CHARS = 160
MAX_EMPTY_LIST_NAMES = 40

TRACK = colors.HexColor("#e8ebee")


def _plural(count: int, singular: str, plural: Optional[str] = None) -> str:
    return f"{count} {singular if count == 1 else (plural or singular + 's')}"


def _is_active_tenant(tenant: Dict[str, Any]) -> bool:
    return bool(
        (tenant.get("storage_used_bytes") or 0) > 0
        or (tenant.get("object_count") or 0) > 0
        or (tenant.get("status") or "ok").lower() != "ok"
        or tenant.get("fetch_failed")
        or (tenant.get("error_namespaces_count") or 0) > 0
    )


def _is_active_bucket(ns: Dict[str, Any]) -> bool:
    return bool(
        (ns.get("storage_used_bytes") or 0) > 0
        or (ns.get("object_count") or 0) > 0
        or (ns.get("status") or "ok").lower() != "ok"
        or ns.get("error")
    )


def _empty_summary(items: list, singular: str) -> Paragraph:
    names = sorted((item.get("name") or "unknown") for item in items)
    shown = [escape(_clip_text(name, MAX_HCP_CELL_CHARS)) for name in names[:MAX_EMPTY_LIST_NAMES]]
    extra = len(names) - MAX_EMPTY_LIST_NAMES
    suffix = f", and {extra} more" if extra > 0 else ""
    label = f"{_plural(len(names), f'empty {singular}')} (0 B, 0 objects, all OK): "
    return Paragraph(escape(label) + ", ".join(shown) + escape(suffix), S_SMALL)


def _bar_fill(status: Optional[str]):
    """A bar has a colour only if something is wrong."""
    fill = _state_fill((status or "ok").lower())
    return MUTED if fill in (FILL_UP, FILL) else fill


def _percent(value: float) -> str:
    return "<0.1%" if 0 < value < 0.05 else f"{value:.1f}%"


def _format_objects(count: Optional[int]) -> str:
    if count is None:
        return "0"
    return f"{count:,}"


class CapacityHeroGauge(Flowable):
    """The storage in use, as a figure and as a part of the quota, then the other key figures."""

    def __init__(
        self,
        used_str: str,
        hard_str: str,
        used_pct: float,
        free_str: str,
        objects_str: str,
        status: str,
        width: float,
        is_cluster: bool = True,
        tenant_count: int = 0,
        ns_count: int = 0,
        status_note: str = "",
    ):
        super().__init__()
        self.used_str = used_str
        self.hard_str = hard_str
        self.used_pct = max(0.0, used_pct)
        self.free_str = free_str
        self.objects_str = objects_str
        self.status = status.lower()
        self.width = width
        self.is_cluster = is_cluster
        self.tenant_count = tenant_count
        self.ns_count = ns_count
        self.status_note = status_note
        self.has_quota = hard_str.lower() != "unlimited"
        self.height = 122.0 if self.has_quota else 86.0

    def wrap(self, availWidth: float, availHeight: float) -> tuple[float, float]:
        return self.width, self.height

    def draw(self) -> None:
        c = self.canv
        top = self.height

        c.setFont(FONT_B, 30)
        c.setFillColor(INK)
        c.drawString(0, top - 25, self.used_str)
        used_w = c.stringWidth(self.used_str, FONT_B, 30)
        c.setFont(FONT, 10)
        c.setFillColor(MUTED)
        c.drawString(used_w + 8, top - 25, f"used of {self.hard_str}" if self.has_quota else "used, with no quota")

        c.setFillColor(_state_fill(self.status))
        c.circle(3, top - 41, 3, stroke=0, fill=1)
        c.setFont(FONT_B, 10)
        c.setFillColor(INK)
        word = _STATE_WORDS.get(self.status, self.status.capitalize())
        c.drawString(10, top - 44, word)
        if self.status_note:
            c.setFont(FONT, 9)
            c.setFillColor(MUTED)
            c.drawString(20 + c.stringWidth(word, FONT_B, 10), top - 44, self.status_note)

        if self.has_quota:
            bar_y, bar_h = top - 72, 10.0
            c.setFillColor(TRACK)
            c.rect(0, bar_y, self.width, bar_h, stroke=0, fill=1)
            # The state of a cluster is that of its tenants, so it does not colour the bar of the whole cluster.
            level = self.status if not self.is_cluster else "critical" if self.used_pct >= 100 else "warning" if self.used_pct >= 85 else "ok"
            c.setFillColor(_bar_fill(level))
            c.rect(0, bar_y, min(100.0, self.used_pct) / 100.0 * self.width, bar_h, stroke=0, fill=1)
            mark = 0.85 * self.width
            c.setStrokeColor(INK)
            c.setLineWidth(0.8)
            c.line(mark, bar_y - 2, mark, bar_y + bar_h + 2)
            c.setFont(FONT, 8)
            c.setFillColor(MUTED)
            c.drawRightString(mark - 3, bar_y + bar_h + 4, "Soft quota 85%")

        facts = [("Used", _percent(self.used_pct))] if self.has_quota else []
        facts += [("Free", self.free_str), ("Objects", self.objects_str)]
        if self.is_cluster:
            facts.append(("Tenants", str(self.tenant_count)))
        facts.append(("Buckets", str(self.ns_count)))
        for i, (label, value) in enumerate(facts):
            x = i * self.width / 5.0
            c.setFont(FONT, 8)
            c.setFillColor(MUTED)
            c.drawString(x, 22, label)
            c.setFont(FONT_B, 13)
            c.setFillColor(INK)
            c.drawString(x, 6, value)


class InlineUsageCell(Flowable):
    """A share of a quota: a short bar, then the figure. The bar ends at 100%, the figure does not."""

    def __init__(self, pct: float, width: float = 72, height: float = 11.5, status: str = "ok"):
        super().__init__()
        self.pct = max(0.0, pct)
        self.width = width
        self.height = height
        self.status = status

    def wrap(self, availWidth: float, availHeight: float) -> tuple[float, float]:
        return self.width, self.height

    def draw(self) -> None:
        c = self.canv
        bar_w, bar_h, y = self.width - 36, 5.0, 3.0
        c.setFillColor(TRACK)
        c.rect(0, y, bar_w, bar_h, stroke=0, fill=1)
        if self.pct > 0:
            c.setFillColor(_bar_fill(self.status))
            c.rect(0, y, max(1.0, min(100.0, self.pct) / 100.0 * bar_w), bar_h, stroke=0, fill=1)
        c.setFont(FONT, 8)
        c.setFillColor(INK)
        c.drawRightString(self.width, y + 0.6, _percent(self.pct))


def build_hcp_cluster_report(hcp: Any, cluster_data: Dict[str, Any], brand: Optional[dict] = None) -> bytes:
    """
    The storage of a whole HCP endpoint: what is in use, the buckets near or over
    their quota, and all tenants, largest first.
    """
    now = datetime.datetime.utcnow() + datetime.timedelta(hours=7)  # Jakarta
    timestamp_str = now.strftime("%d %b %Y, %H:%M")

    if "tenants" not in cluster_data and cluster_data.get("tenant"):
        # An endpoint with one tenant: its figures are those of the whole report.
        tenant = cluster_data["tenant"]
        state = (tenant.get("status") or "ok").lower()
        cluster_data = {
            **cluster_data, "cluster": tenant, "tenants": [tenant],
            "tenants_summary": {f"{name}_count": int(state == key) for name, key in (
                ("healthy", "ok"), ("warning", "warning"), ("critical", "critical"))},
        }
    cluster = cluster_data.get("cluster", {})
    tenants = cluster_data.get("tenants", [])
    namespaces = cluster_data.get("namespaces", [])
    status = (cluster_data.get("status") or "ok").lower()

    host_display = getattr(hcp, "host", "")
    site_tag = getattr(hcp, "site", None)

    right_meta = [f"Generated {timestamp_str} WIB"]
    if host_display:
        right_meta.append(escape(_clip_text(host_display, MAX_HCP_CELL_CHARS)))
    if site_tag:
        right_meta.append(f"Site {escape(_clip_text(site_tag.upper(), MAX_HCP_CELL_CHARS))}")

    story = _masthead(
        kind="HCP cluster report",
        title=str(getattr(hcp, "name", None) or "HCP storage"),
        subtitle="",
        right=right_meta,
        brand=brand,
    )

    used_fmt = cluster.get("storage_used_formatted") or cluster.get("total_storage_used_formatted", "0 B")
    hard_fmt = cluster.get("hard_quota_formatted", "Unlimited")
    free_fmt = cluster.get("storage_free_formatted")
    if not free_fmt:
        hard_b = cluster.get("hard_quota_bytes")
        used_b = cluster.get("storage_used_bytes")
        if hard_b and used_b is not None:
            free_fmt = format_bytes(max(0, int(hard_b) - int(used_b)))
        else:
            free_fmt = "Not limited"
    used_pct = float(cluster.get("used_percent") or 0.0)
    obj_count = _format_objects(cluster.get("object_count") if cluster.get("object_count") is not None else cluster.get("total_object_count"))

    t_summary = cluster_data.get("tenants_summary", {})
    warn_count = t_summary.get("warning_count", cluster.get("warning_count", 0))
    crit_count = t_summary.get("critical_count", cluster.get("critical_count", 0))
    healthy_count = t_summary.get("healthy_count", cluster.get("healthy_count", len(tenants)))

    ns_error_count = sum(1 for ns in namespaces if ns.get("error") or (ns.get("status") or "").lower() == "error")
    breaches = [
        ns for ns in namespaces
        if not ns.get("error")
        and (ns.get("status") or "").lower() != "error"
        and (
            (ns.get("used_percent") or 0) >= (ns.get("soft_quota_pct") or 85.0)
            or (ns.get("status") or "").lower() in ("warning", "critical")
        )
    ]
    breaches.sort(key=lambda x: (x.get("used_percent") or 0), reverse=True)

    attention_tenants = warn_count + crit_count
    if breaches and ns_error_count:
        status_note = f"{_plural(len(breaches), 'bucket')} over soft quota; no data for {ns_error_count}"
    elif breaches:
        status_note = f"{_plural(len(breaches), 'bucket')} over soft quota"
    elif attention_tenants:
        verb = "needs" if attention_tenants == 1 else "need"
        status_note = f"{_plural(attention_tenants, 'tenant')} {verb} attention"
    elif ns_error_count:
        status_note = f"No data for {_plural(ns_error_count, 'bucket')}"
    elif namespaces:
        status_note = f"All {_plural(len(tenants), 'tenant')} and {_plural(len(namespaces), 'bucket')} within quota"
    else:
        status_note = "All tenants within quota"

    story += [
        CapacityHeroGauge(
            used_str=used_fmt,
            hard_str=hard_fmt,
            used_pct=used_pct,
            free_str=free_fmt,
            objects_str=obj_count,
            status=status,
            width=CONTENT_W,
            is_cluster=True,
            tenant_count=len(tenants),
            ns_count=len(namespaces),
            status_note=status_note,
        ),
        Spacer(1, 17),
    ]

    story += _section("Tenants by state") + _states([
        ("OK", healthy_count, FILL_UP), ("Warning", warn_count, FILL_WARN), ("Critical", crit_count, FILL_DOWN)])
    story.append(Spacer(1, 17))

    story += _section("Buckets near or over their quota", str(len(breaches)) if breaches else "")

    if not breaches:
        empty_msg = (
            f"Every readable bucket is below its soft quota; no data for {ns_error_count} bucket(s)."
            if ns_error_count
            else "Every bucket is below its soft quota."
        )
        story += [
            Paragraph(empty_msg, S_BODY),
            Spacer(1, 17),
        ]
    else:
        rows = []
        for ns in breaches[:MAX_HCP_TABLE_ROWS]:
            ns_status = (ns.get("status") or "ok").lower()
            u_pct = float(ns.get("used_percent", 0))

            rows.append([
                _cell(ns.get("tenant_name") or "default", bold=True, max_chars=MAX_HCP_CELL_CHARS),
                _cell(ns.get("name") or "unknown", max_chars=MAX_HCP_CELL_CHARS),
                _cell(ns.get("storage_used_formatted") or "0 B", max_chars=MAX_HCP_CELL_CHARS),
                _cell(ns.get("hard_quota_formatted") or "Unlimited", max_chars=MAX_HCP_CELL_CHARS),
                InlineUsageCell(u_pct, status=ns_status),
                _state_cell(ns_status),
            ])
        if len(breaches) > MAX_HCP_TABLE_ROWS:
            rows.append([
                _cell(f"and {len(breaches) - MAX_HCP_TABLE_ROWS} more", 7.5, MUTED),
                _cell(""), _cell(""), _cell(""), _cell(""), _cell(""),
            ])

        story += [
            _table(
                ["Tenant", "Bucket", "Used", "Quota", "Used of quota", "State"],
                rows,
                [CONTENT_W * 0.24, CONTENT_W * 0.22, CONTENT_W * 0.12, CONTENT_W * 0.12, CONTENT_W * 0.18, CONTENT_W * 0.12],
                {2: "RIGHT", 3: "RIGHT"},
            ),
            Spacer(1, 17),
        ]

    if tenants:
        story.append(PageBreak())

    sorted_tenants = sorted(tenants, key=lambda t: (-(t.get("storage_used_bytes") or 0), (t.get("name") or "").lower()))
    active_tenants = [t for t in sorted_tenants if _is_active_tenant(t)]
    empty_ok_tenants = [t for t in sorted_tenants if not _is_active_tenant(t)]

    story += _section(
        "All tenants",
        f"{len(active_tenants)} active, largest first" if empty_ok_tenants else "largest first",
    )

    if not active_tenants:
        story += [Paragraph(
            "No tenants with active storage." if empty_ok_tenants else "No tenants recorded.",
            S_BODY,
        )]
    else:
        tenant_rows = []
        for t in active_tenants[:MAX_HCP_TABLE_ROWS]:
            t_status = (t.get("status") or "ok").lower()
            t_pct = float(t.get("used_percent", 0))

            tenant_rows.append([
                _cell(t.get("name") or "unknown", bold=True, max_chars=MAX_HCP_CELL_CHARS),
                _cell(t.get("storage_used_formatted") or "0 B", max_chars=MAX_HCP_CELL_CHARS),
                _cell(t.get("hard_quota_formatted") or "Unlimited", max_chars=MAX_HCP_CELL_CHARS),
                InlineUsageCell(t_pct, status=t_status),
                _cell(_format_objects(t.get("object_count")), max_chars=MAX_HCP_CELL_CHARS),
                _state_cell(t_status),
            ])
        if len(active_tenants) > MAX_HCP_TABLE_ROWS:
            tenant_rows.append([
                _cell(f"and {len(active_tenants) - MAX_HCP_TABLE_ROWS} more", 7.5, MUTED),
                _cell(""), _cell(""), _cell(""), _cell(""), _cell(""),
            ])

        story += [
            _table(
                ["Tenant", "Used", "Quota", "Used of quota", "Objects", "State"],
                tenant_rows,
                [CONTENT_W * 0.28, CONTENT_W * 0.13, CONTENT_W * 0.13, CONTENT_W * 0.20, CONTENT_W * 0.14, CONTENT_W * 0.12],
                {1: "RIGHT", 2: "RIGHT", 4: "RIGHT"},
            ),
        ]

    if empty_ok_tenants:
        story += [Spacer(1, 12), _empty_summary(empty_ok_tenants, "tenant")]

    return _render(story, "HCP cluster report", str(getattr(hcp, "name", None) or "HCP storage"), brand=brand)


def build_hcp_tenant_report(hcp: Any, tenant_name: str, tenant_data: Dict[str, Any], brand: Optional[dict] = None) -> bytes:
    """
    The storage of one tenant: what it uses of its quota, and all its buckets,
    largest first.
    """
    now = datetime.datetime.utcnow() + datetime.timedelta(hours=7)  # Jakarta
    timestamp_str = now.strftime("%d %b %Y, %H:%M")

    tenant_info = tenant_data.get("tenant", {})
    namespaces = tenant_data.get("namespaces", [])
    status = (tenant_data.get("status") or tenant_info.get("status") or "ok").lower()

    cluster_host = getattr(hcp, "host", "")
    tenant_host = f"{tenant_name}.{cluster_host.replace('admin.', '')}" if cluster_host else tenant_name
    site_tag = getattr(hcp, "site", None)

    right_meta = [
        f"Generated {timestamp_str} WIB",
        escape(_clip_text(tenant_host, MAX_HCP_CELL_CHARS)),
    ]
    if site_tag:
        right_meta.append(f"Site {escape(_clip_text(site_tag.upper(), MAX_HCP_CELL_CHARS))}")

    story = _masthead(
        kind="HCP tenant report",
        title=tenant_name,
        subtitle="",
        right=right_meta,
        brand=brand,
    )

    hard_fmt = tenant_info.get("hard_quota_formatted", "Unlimited")
    used_fmt = tenant_info.get("storage_used_formatted", "0 B")
    free_fmt = tenant_info.get("storage_free_formatted", "Unlimited")
    used_pct = float(tenant_info.get("used_percent") or 0.0)
    obj_count = _format_objects(tenant_info.get("object_count"))

    ns_error = sum(1 for ns in namespaces if ns.get("error") or (ns.get("status") or "").lower() == "error")
    ns_warn = sum(1 for ns in namespaces if not ns.get("error") and (ns.get("status") or "").lower() in ("warning", "warn"))
    ns_crit = sum(1 for ns in namespaces if not ns.get("error") and (ns.get("status") or "").lower() in ("critical", "down"))
    ns_ok = max(0, len(namespaces) - (ns_warn + ns_crit + ns_error))

    if status == "critical":
        t_status_note = "Critical quota usage"
    elif ns_warn:
        t_status_note = f"{_plural(ns_warn, 'bucket')} over soft quota"
    elif status == "warning":
        t_status_note = "Above soft quota"
    elif ns_error:
        t_status_note = f"No data for {_plural(ns_error, 'bucket')}"
    else:
        t_status_note = "Within quota"

    story += [
        CapacityHeroGauge(
            used_str=used_fmt,
            hard_str=hard_fmt,
            used_pct=used_pct,
            free_str=free_fmt,
            objects_str=obj_count,
            status=status,
            width=CONTENT_W,
            is_cluster=False,
            tenant_count=1,
            ns_count=len(namespaces),
            status_note=t_status_note,
        ),
        Spacer(1, 17),
    ]

    if namespaces:
        state_items = [("OK", ns_ok, FILL_UP), ("Warning", ns_warn, FILL_WARN), ("Critical", ns_crit, FILL_DOWN)]
        if ns_error:
            state_items.append(("No data", ns_error, FILL))
        story += _section("Buckets by state") + _states(state_items)
        story.append(Spacer(1, 17))

    namespaces = sorted(namespaces, key=lambda ns: ns.get("storage_used_bytes") or 0, reverse=True)
    active_buckets = [ns for ns in namespaces if _is_active_bucket(ns)]
    empty_ok_buckets = [ns for ns in namespaces if not _is_active_bucket(ns)]

    if not namespaces:
        story += _section("All buckets")
        story += [
            Paragraph("This tenant has no buckets, or Snoomp cannot read them.", S_BODY),
            Spacer(1, 12),
        ]
    else:
        story += _section(
            "All buckets",
            f"{len(active_buckets)} active, largest first" if empty_ok_buckets else "largest first",
        )
        if not active_buckets:
            story += [Paragraph("No buckets with active storage.", S_BODY)]
        else:
            ns_rows = []
            for ns in active_buckets[:MAX_HCP_TABLE_ROWS]:
                has_error = bool(ns.get("error")) or (ns.get("status") or "").lower() == "error"
                ns_status = "error" if has_error else (ns.get("status") or "ok").lower()
                u_pct = float(ns.get("used_percent", 0))
                share = ns.get("tenant_used_percent")

                ns_rows.append([
                    _cell(ns.get("name") or "unknown", bold=True, max_chars=MAX_HCP_CELL_CHARS),
                    _cell("No data", colour=MUTED) if has_error else _cell(ns.get("storage_used_formatted") or "0 B", max_chars=MAX_HCP_CELL_CHARS),
                    _cell("No data", colour=MUTED) if has_error else _cell(ns.get("hard_quota_formatted") or "Unlimited", max_chars=MAX_HCP_CELL_CHARS),
                    _cell("No data", colour=MUTED) if has_error else (InlineUsageCell(u_pct, width=70, status=ns_status) if ns.get("hard_quota_bytes") else _cell("No quota", colour=MUTED)),
                    _cell("No data", colour=MUTED) if has_error else (_cell("No quota", colour=MUTED) if share is None else InlineUsageCell(float(share), width=70)),
                    _cell("—", colour=MUTED) if has_error else _cell(_format_objects(ns.get("object_count")), max_chars=MAX_HCP_CELL_CHARS),
                    _state_cell("No data" if has_error else ns_status),
                ])
            if len(active_buckets) > MAX_HCP_TABLE_ROWS:
                ns_rows.append([
                    _cell(f"and {len(active_buckets) - MAX_HCP_TABLE_ROWS} more", 7.5, MUTED),
                    _cell(""), _cell(""), _cell(""), _cell(""), _cell(""), _cell(""),
                ])

            story += [
                _table(
                    ["Bucket", "Used", "Quota", "Of its quota", "Of the tenant", "Objects", "State"],
                    ns_rows,
                    [CONTENT_W * 0.24, CONTENT_W * 0.11, CONTENT_W * 0.12, CONTENT_W * 0.155, CONTENT_W * 0.155, CONTENT_W * 0.11, CONTENT_W * 0.11],
                    {1: "RIGHT", 2: "RIGHT", 5: "RIGHT"},
                ),
            ]
        if empty_ok_buckets:
            story += [Spacer(1, 12), _empty_summary(empty_ok_buckets, "bucket")]

    return _render(story, "HCP tenant report", tenant_name, brand=brand)
