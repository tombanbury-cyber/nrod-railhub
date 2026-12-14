#!/usr/bin/env python3
"""
Flask-based lightweight web dashboard for nrod-railhub.

Routes emit HTML fragments and render_page() wraps them in the shared shell
(sidebar, quick filter, theme toggle). Styling follows shadcn/ui and lives in
web/static/theme.css (shared with the visualisation app) and dashboard.css.
"""

from __future__ import annotations

import re
import time
import json
import yaml
import logging
import queue
from datetime import datetime, timedelta, timezone
import html
from urllib.parse import urlencode

import pathlib
import sqlite3
from typing import List, Dict, Any, Optional

from flask import Flask, request, redirect

from .database import RailDB
from .db_backend import DB_ERRORS, connect, is_postgres_target
from .logging_config import get_logger
from .interesting import classify_interesting_train, format_location
from .rtt import RTTError, lookup_location
from .rail_events import LONDON, SOURCES, alert_label, describe_when

logger = get_logger("web")

HISTORY_RETENTION_FIELDS = (
    ("retain_td_berth_days", "TD berth events and movements"),
    ("retain_td_signal_days", "TD signal events, bytes and changes"),
    ("retain_sclass_observations_days", "S-class movement observations"),
    ("retain_mapper_observations_days", "Mapper observations"),
    ("retain_visualisation_days", "Visualisation events and inference runs"),
)

# Icon outlines from Lucide (https://lucide.dev, ISC licence), the set shadcn/ui uses.
_ICONS = {
    'train-front': '<path d="M8 3.1V7a4 4 0 0 0 8 0V3.1"/><path d="m9 15-1-1"/><path d="m15 15 1-1"/><path d="M9 19c-2.8 0-5-2.2-5-5v-4a8 8 0 0 1 16 0v4c0 2.8-2.2 5-5 5Z"/><path d="m8 19-2 3"/><path d="m16 19 2 3"/>',
    'sparkles': '<path d="M11.017 2.814a1 1 0 0 1 1.966 0l1.051 5.558a2 2 0 0 0 1.594 1.594l5.558 1.051a1 1 0 0 1 0 1.966l-5.558 1.051a2 2 0 0 0-1.594 1.594l-1.051 5.558a1 1 0 0 1-1.966 0l-1.051-5.558a2 2 0 0 0-1.594-1.594l-5.558-1.051a1 1 0 0 1 0-1.966l5.558-1.051a2 2 0 0 0 1.594-1.594z"/><path d="M20 2v4"/><path d="M22 4h-4"/><circle cx="4" cy="20" r="2"/>',
    'ticket': '<path d="M2 9a3 3 0 0 1 0 6v2a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-2a3 3 0 0 1 0-6V7a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2Z"/><path d="M13 5v2"/><path d="M13 17v2"/><path d="M13 11v2"/>',
    'activity': '<path d="M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2"/>',
    'file-json': '<path d="M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z"/><path d="M14 2v5a1 1 0 0 0 1 1h5"/><path d="M10 12a1 1 0 0 0-1 1v1a1 1 0 0 1-1 1 1 1 0 0 1 1 1v1a1 1 0 0 0 1 1"/><path d="M14 18a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1 1 1 0 0 1-1-1v-1a1 1 0 0 0-1-1"/>',
    'radio-tower': '<path d="M4.9 16.1C1 12.2 1 5.8 4.9 1.9"/><path d="M7.8 4.7a6.14 6.14 0 0 0-.8 7.5"/><circle cx="12" cy="9" r="2"/><path d="M16.2 4.8c2 2 2.26 5.11.8 7.47"/><path d="M19.1 1.9a9.96 9.96 0 0 1 0 14.1"/><path d="M9.5 18h5"/><path d="m8 22 4-11 4 11"/>',
    'map-pin': '<path d="M20 10c0 4.993-5.539 10.193-7.399 11.799a1 1 0 0 1-1.202 0C9.539 20.193 4 14.993 4 10a8 8 0 0 1 16 0"/><circle cx="12" cy="10" r="3"/>',
    'search': '<path d="m21 21-4.34-4.34"/><circle cx="11" cy="11" r="8"/>',
    'calendar-clock': '<path d="M16 2v3"/><path d="M17 15.5v1.7l1 .625"/><path d="M21 8.936V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h3.935"/><path d="M3 9h9.873"/><path d="M8 2v3"/><circle cx="17" cy="17" r="5"/>',
    'calendar-days': '<path d="M8 2v3"/><path d="M16 2v3"/><rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18"/><path d="M8 13h.01"/><path d="M12 13h.01"/><path d="M16 13h.01"/><path d="M8 17h.01"/><path d="M12 17h.01"/><path d="M16 17h.01"/>',
    'building-2': '<path d="M10 12h4"/><path d="M10 8h4"/><path d="M14 21v-3a2 2 0 0 0-4 0v3"/><path d="M6 10H4a2 2 0 0 0-2 2v7a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2h-2"/><path d="M6 21V5a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v16"/>',
    'link-2': '<path d="M9 17H7A5 5 0 0 1 7 7h2"/><path d="M15 7h2a5 5 0 1 1 0 10h-2"/><line x1="8" x2="16" y1="12" y2="12"/>',
    'waypoints': '<path d="m10.586 5.414-5.172 5.172"/><path d="m18.586 13.414-5.172 5.172"/><path d="M6 12h12"/><circle cx="12" cy="20" r="2"/><circle cx="12" cy="4" r="2"/><circle cx="20" cy="12" r="2"/><circle cx="4" cy="12" r="2"/>',
    'flask-conical': '<path d="M14 2v6a2 2 0 0 0 .245.96l5.51 10.08A2 2 0 0 1 18 22H6a2 2 0 0 1-1.755-2.96l5.51-10.08A2 2 0 0 0 10 8V2"/><path d="M6.453 15h11.094"/><path d="M8.5 2h7"/>',
    'chart-column': '<path d="M3 3v16a2 2 0 0 0 2 2h16"/><path d="M18 17V9"/><path d="M13 17V5"/><path d="M8 17v-3"/>',
    'settings': '<path d="M9.671 4.136a2.34 2.34 0 0 1 4.659 0 2.34 2.34 0 0 0 3.319 1.915 2.34 2.34 0 0 1 2.33 4.033 2.34 2.34 0 0 0 0 3.831 2.34 2.34 0 0 1-2.33 4.033 2.34 2.34 0 0 0-3.319 1.915 2.34 2.34 0 0 1-4.659 0 2.34 2.34 0 0 0-3.32-1.915 2.34 2.34 0 0 1-2.33-4.033 2.34 2.34 0 0 0 0-3.831A2.34 2.34 0 0 1 6.35 6.051a2.34 2.34 0 0 0 3.319-1.915"/><circle cx="12" cy="12" r="3"/>',
    'sun-moon': '<path d="M12 2v2"/><path d="M14.837 16.385a6 6 0 1 1-7.223-7.222c.624-.147.97.66.715 1.248a4 4 0 0 0 5.26 5.259c.589-.255 1.396.09 1.248.715"/><path d="M16 12a4 4 0 0 0-4-4"/><path d="m19 5-1.256 1.256"/><path d="M20 12h2"/>',
    'menu': '<path d="M4 5h16"/><path d="M4 12h16"/><path d="M4 19h16"/>',
}

# (group, ((active key, path, label, icon), ...))
_NAV_GROUPS = (
    ("Live", (
        ("home", "/", "Home", "train-front"),
        ("interesting", "/interesting", "Interesting", "sparkles"),
        ("railtours", "/railtours", "Railtours", "ticket"),
        ("events", "/events", "Events", "activity"),
        ("raw", "/raw-events", "Raw Events", "file-json"),
        ("signals", "/signals", "Signals", "radio-tower"),
    )),
    ("Trains and schedules", (
        ("trust", "/trust", "TRUST", "map-pin"),
        ("rtt", "/rtt", "RTT", "search"),
        ("vstp", "/vstp", "VSTP", "calendar-clock"),
        ("cif", "/cif", "CIF", "calendar-days"),
    )),
    ("Reference", (
        ("tocs", "/tocs", "TOCs", "building-2"),
        ("toc-td-areas", "/toc-td-areas", "TOC-TD Areas", "link-2"),
        ("signal-mappings", "/signal-mappings", "Signal Mappings", "waypoints"),
        ("td-decode-lab", "/td-decode-lab", "TD Decode Lab", "flask-conical"),
    )),
    ("System", (
        ("stats", "/stats", "Stats", "chart-column"),
        ("config", "/config", "Configuration", "settings"),
    )),
)


def _icon(name: str) -> str:
    return (
        "<svg class='icon-svg' viewBox='0 0 24 24' fill='none' stroke='currentColor' stroke-width='2' "
        f"stroke-linecap='round' stroke-linejoin='round' aria-hidden='true'>{_ICONS[name]}</svg>"
    )


_CURRENT = " aria-current='page'"


def _tabs(*tabs: tuple[str, str, bool]) -> str:
    """Render (label, href, active) links as a tab strip."""
    return "<nav class='tabs' aria-label='View'>" + "".join(
        f"<a href='{html.escape(href)}'{_CURRENT if active else ''}>{label}</a>"
        for label, href, active in tabs
    ) + "</nav>"


def _retention_value(config: Dict[str, Any], key: str, default: Any) -> Any:
    value = config.get(key)
    if value is None:
        value = config.get(key.replace("_", "-"))
    return default if value is None else value


def _retention_form_error() -> Optional[str]:
    fields = [key for key, _ in HISTORY_RETENTION_FIELDS] + ["retain_cif_days"]
    fields += ["retention_interval", "retention_batch_size", "retention_max_rows"]
    for key in fields:
        value = request.form.get(key, "").strip()
        if not value:
            continue
        try:
            number = int(value)
        except ValueError:
            return f"{key} must be an integer"
        minimum = 1 if key.startswith("retention_") else 0
        if number < minimum:
            return f"{key} must be at least {minimum}"
    return None


_PREFIX_RE = re.compile(r"(?:/[A-Za-z0-9_-]+)+")
_STATIC_DIR = pathlib.Path(__file__).resolve().parent.parent / "web" / "static"
_ROOT_LINK_RE = re.compile(r"""((?:href|src|action)=["']|fetch\(["'])/(?!/)""")


def _add_url_prefix(response):
    """Re-root links when a reverse proxy serves the dashboard under a subpath.

    The proxy sends the subpath in X-Forwarded-Prefix; without it nothing changes.
    """
    prefix = request.headers.get("X-Forwarded-Prefix", "").rstrip("/")
    if not _PREFIX_RE.fullmatch(prefix):
        return response
    location = response.headers.get("Location", "")
    if location.startswith("/") and not location.startswith("//"):
        response.headers["Location"] = prefix + location
    if response.mimetype == "text/html" and not response.is_streamed:
        page = response.get_data(as_text=True)
        response.set_data(_ROOT_LINK_RE.sub(lambda m: f"{m.group(1)}{prefix}/", page))
    return response


def create_app(db_path: str, config_path: Optional[str] = None) -> Flask:
    """Build the dashboard app without starting a server (used by gunicorn)."""
    app = Flask(__name__, static_folder=str(_STATIC_DIR), static_url_path="/static")
    app.after_request(_add_url_prefix)
    if not is_postgres_target(db_path):
        db_path = str(pathlib.Path(db_path).expanduser())
    conn = connect(db_path, named_rows=True)
    rail_db = RailDB(db_path)
    if not conn.is_postgres:
        conn.execute("PRAGMA busy_timeout=5000;")
    
    # Store config path for reading/writing
    _config_path = str(pathlib.Path(config_path).expanduser()) if config_path else None
    
    def load_yaml_config() -> Dict[str, Any]:
        """Load configuration from YAML file."""
        if not _config_path or not pathlib.Path(_config_path).exists():
            return {}
        try:
            with open(_config_path, 'r') as f:
                config = yaml.safe_load(f)
                return config if isinstance(config, dict) else {}
        except Exception as e:
            logger.error("Error loading config from %s (%s)", _config_path, type(e).__name__)
            return {}
    
    def save_yaml_config(config: Dict[str, Any]) -> bool:
        """Save configuration to YAML file."""
        if not _config_path:
            return False
        try:
            with open(_config_path, 'w') as f:
                yaml.dump(config, f, default_flow_style=False, sort_keys=False)
            logger.info(f"Saved configuration to {_config_path}")
            return True
        except Exception as e:
            logger.error(f"Error saving config to {_config_path}: {e}")
            return False

    def q(sql: str, params=()):
        cur = conn.cursor()
        cur.execute(sql, params)
        rows = cur.fetchall()
        cur.close()
        return rows

    def operation_fields(row):
        keys = set(row.keys())

        def value(key):
            return row[key] if key in keys and row[key] else ""

        return (
            value("operation_type") or "Unknown",
            value("operation_source") or "Not recorded",
            value("operation_confidence") or "Not recorded",
            value("operation_evidence") or "No supporting evidence recorded",
        )

    def operation_cell(row) -> str:
        operation, source, confidence, evidence = operation_fields(row)
        confidence_display = (
            f"{html.escape(confidence)} confidence"
            if confidence != "Not recorded"
            else "Confidence not recorded"
        )
        details = f"{html.escape(source)} · {confidence_display}"
        return (
            f"<strong>{html.escape(operation)}</strong><br>"
            f"<small class='dim'>{details}<br>Evidence: {html.escape(evidence)}</small>"
        )

    def recent_railtour_alerts() -> int:
        since = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            return int(q("SELECT COUNT(*) AS n FROM rail_event_alerts WHERE created_utc >= ?", (since,))[0]["n"])
        except DB_ERRORS as exc:
            logger.warning("Could not count railtour alerts: %s", exc)
            return 0

    # Shared UI parts
    def nav_html(active: str = "") -> str:
        area = html.escape(request.args.get("area", "").strip())
        hc = html.escape(request.args.get("hc", "").strip())
        links = []
        for group, items in _NAV_GROUPS:
            links.append(f"<div class='nav-label'>{group}</div>")
            for key, href, label, icon in items:
                state = f" active'{_CURRENT}" if key == active else "'"
                badge = ""
                if key == "railtours":
                    recent = recent_railtour_alerts()
                    if recent:
                        badge = f"<span class='nav-badge' title='Alerts in the last 24 hours'>{recent}</span>"
                links.append(f"<a href='{href}' class='navlink{state}>{_icon(icon)}{label}{badge}</a>")
        # quick filter form posts as GET to home
        return (
            "<nav class='sidebar' id='sidebar' aria-label='Main'>"
            f"<a href='/' class='brand'><span>{_icon('train-front')}</span>NR RailHub</a>"
            + "".join(links) +
            "</nav>"
            "<header class='topbar'>"
            "<button type='button' class='ghost icon menu-toggle' data-menu-toggle aria-label='Menu' "
            f"aria-controls='sidebar' aria-expanded='false'>{_icon('menu')}</button>"
            "<form method='get' action='/'>"
            f"<input name='area' placeholder='Area' aria-label='TD area' value='{area}'> "
            f"<input name='hc' placeholder='Headcode' aria-label='Headcode' value='{hc}'> "
            "<button type='submit' class='outline'>Filter</button></form>"
            "<button type='button' class='ghost icon' data-theme-toggle aria-label='Toggle light or dark theme' "
            f"title='Toggle theme'>{_icon('sun-moon')}</button>"
            "</header>"
        )

    def render_page(title: str, body_parts: List[str], active: str = "home", auto_refresh: int = 0) -> str:
        # body_parts is a list of HTML fragments; they will be joined
        refresh_meta = f"<meta http-equiv='refresh' content='{auto_refresh}'>" if auto_refresh and auto_refresh > 0 else ""
        head = (
            "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'>"
            f"<title>{html.escape(title)}</title>"
            f"{refresh_meta}"
            "<link rel='stylesheet' href='/static/theme.css'>"
            "<link rel='stylesheet' href='/static/dashboard.css'>"
            "<script src='/static/theme.js'></script>"
            "</head><body>"
        )
        # Wide tables scroll inside their own frame instead of stretching the page.
        content = "".join(body_parts).replace("<table", "<div class='table-wrap'><table").replace("</table>", "</table></div>")
        return "\n".join([head, nav_html(active), f"<main class='container'>{content}</main>", "</body></html>"])

    def _parse_date_bound(value: str, *, end_of_day: bool = False) -> Optional[int]:
        value = (value or "").strip()
        if not value:
            return None
        try:
            parsed = datetime.strptime(value, "%Y-%m-%d")
            if end_of_day:
                parsed = parsed.replace(hour=23, minute=59, second=59, microsecond=999000)
            return int(parsed.replace(tzinfo=timezone.utc).timestamp() * 1000)
        except Exception:
            return None

    def _sclass_bit_state(raw_data: str, byte_offset: int, bit: int) -> Optional[int]:
        try:
            payload = bytes.fromhex((raw_data or "").strip())
        except Exception:
            return None
        if byte_offset < 0 or byte_offset >= len(payload):
            return None
        return 1 if payload[byte_offset] & (1 << bit) else 0

    def _sclass_badge(state: str, confidence: Optional[float] = None, source: Optional[str] = None) -> str:
        state_value = (state or "inferred").strip().lower()
        if state_value not in {"inferred", "reviewed", "confirmed"}:
            state_value = "inferred"
        label_map = {
            "inferred": "Inferred",
            "reviewed": "Manually reviewed",
            "confirmed": "Confirmed",
        }
        label = label_map[state_value]
        if source:
            label = f"{label} · {html.escape(source)}"
        if confidence is not None:
            label = f"{label} · {confidence:.2f}"
        return f"<span class='badge {state_value}'>{label}</span>"

    def _physical_signal_badge(status: str, confidence: Optional[float] = None, source: Optional[str] = None) -> str:
        status_value = (status or "unknown").strip().lower()
        if status_value not in {"unknown", "inferred", "probable", "confirmed", "corrected", "revoked"}:
            status_value = "unknown"
        label_map = {
            "unknown": "Unknown",
            "inferred": "Inferred",
            "probable": "Probable",
            "confirmed": "Confirmed",
            "corrected": "Corrected",
            "revoked": "Revoked",
        }
        label = label_map[status_value]
        if source:
            label = f"{label} · {html.escape(source)}"
        if confidence is not None:
            label = f"{label} · {confidence:.2f}"
        return f"<span class='badge {status_value}'>{label}</span>"

    @app.get("/")
    def index():
        # Count both berth and signal events
        counts = q("""
            SELECT 
                (SELECT COUNT(*) FROM td_state) AS td_state, 
                (SELECT COUNT(*) FROM td_berth_events) + (SELECT COUNT(*) FROM td_signal_events) AS td_event,
                (SELECT COUNT(*) FROM trust_state) AS trust_state, 
                (SELECT COUNT(*) FROM vstp_state) AS vstp_state
        """)[0]

        area = request.args.get("area", "").strip()
        hc_filter = request.args.get("hc", "").strip()
        if area:
            rows = q("SELECT * FROM td_state WHERE td_area=? ORDER BY last_time_ms DESC LIMIT 200", (area,))
        elif hc_filter:
            rows = q("SELECT * FROM td_state WHERE headcode=? ORDER BY last_time_ms DESC LIMIT 200", (hc_filter,))
        else:
            rows = q("SELECT * FROM td_state ORDER BY last_time_ms DESC LIMIT 200")
        areas = [r[0] for r in q("SELECT DISTINCT td_area FROM td_state ORDER BY td_area")]
        body = []
        body.append("<h2>Live trains</h2><p class='dim'>Latest position of each train reported by the Train Describer feed.</p>")
        body.append("<div class='stat-row'>" + "".join(
            f"<div class='card stat-card'><h3>{label}</h3><div class='stat-value'>{counts[key]:,}</div></div>"
            for label, key in (
                ("Tracked trains", "td_state"), ("TD events", "td_event"),
                ("TRUST trains", "trust_state"), ("VSTP schedules", "vstp_state"),
            )
        ) + "</div>")
        # area pills
        pills = [("All areas", "/", not area)] + [(html.escape(a or ""), "/?" + urlencode({"area": a or ""}), a == area) for a in areas]
        body.append("<div class='pills'>" + "".join(
            f"<a class='pill{' active' if on else ''}' href='{href}'>{label}</a>" for label, href, on in pills
        ) + "</div>")
        body.append("<h3>Latest TD state" + (f" (area {html.escape(area)})" if area else "") + "</h3>")
        # Add search filter box
        body.append("<div class='table-filter'><input type='text' id='tableFilter' placeholder='Filter by headcode, location, berth...' aria-label='Filter rows'/> <span id='filterCount' class='dim' role='status'></span></div>")
        body.append("<table id='tdStateTable'><thead><tr><th onclick='sortTable(0)'>Area <span id='sort0'></span></th><th onclick='sortTable(1)'>Headcode <span id='sort1'></span></th><th onclick='sortTable(2)'>Time <span id='sort2'></span></th><th onclick='sortTable(3)'>From <span id='sort3'></span></th><th onclick='sortTable(4)'>To <span id='sort4'></span></th><th onclick='sortTable(5)'>Location <span id='sort5'></span></th><th onclick='sortTable(6)'>Plat <span id='sort6'></span></th><th onclick='sortTable(7)'>Sched <span id='sort7'></span></th><th onclick='sortTable(8)'>Operation <span id='sort8'></span></th></tr></thead><tbody>")
        for r in rows:
            # Build schedule string similar to original
            sched = ""
            sched_dep = r["sched_dep"] if "sched_dep" in r.keys() and r["sched_dep"] else None
            sched_arr = r["sched_arr"] if "sched_arr" in r.keys() and r["sched_arr"] else None
            if sched_dep or sched_arr:
                origin = r["origin_name"] if "origin_name" in r.keys() and r["origin_name"] else ""
                dest = r["dest_name"] if "dest_name" in r.keys() and r["dest_name"] else ""
                sched = f"{sched_dep or ''}→{sched_arr or ''} {origin}→{dest}"
            # Build location string similar to original
            loc = r["location_name"] if "location_name" in r.keys() and r["location_name"] else ""
            stanox = r["stanox"] if "stanox" in r.keys() and r["stanox"] else ""
            if stanox:
                loc = f"{loc} ({stanox})".strip()
            body.append("<tr>" + "".join([
                f"<td>{r['td_area']}</td>",
                f"<td><a href='/train?area={r['td_area']}&hc={r['headcode']}'>{r['headcode']}</a></td>",
                f"<td class='mono dim'>{r['last_time_iso'] if r['last_time_iso'] else ''}</td>",
                f"<td>{r['from_berth'] if r['from_berth'] else ''}</td>",
                f"<td>{r['to_berth'] if r['to_berth'] else ''}</td>",
                f"<td>{loc}</td>",
                f"<td>{r['platform'] if 'platform' in r.keys() and r['platform'] else ''}</td>",
                f"<td>{sched}</td>",
                f"<td>{operation_cell(r)}</td>",
            ]) + "</tr>")
        body.append("</tbody></table>")
        
        # Add JavaScript for sorting and filtering
        body.append("""
<script>
// Sorting functionality
let sortDirection = {};
function sortTable(columnIndex) {
    const table = document.getElementById('tdStateTable');
    const tbody = table.querySelector('tbody');
    const rows = Array.from(tbody.querySelectorAll('tr'));
    
    // Toggle sort direction
    sortDirection[columnIndex] = !sortDirection[columnIndex];
    const ascending = sortDirection[columnIndex];
    
    // Clear all sort indicators
    for (let i = 0; i < 9; i++) {
        const sortSpan = document.getElementById('sort' + i);
        if (sortSpan) sortSpan.textContent = '';
    }
    
    // Set current sort indicator
    const currentSortSpan = document.getElementById('sort' + columnIndex);
    if (currentSortSpan) currentSortSpan.textContent = ascending ? ' ▲' : ' ▼';
    
    // Sort rows
    rows.sort((a, b) => {
        let aVal = a.cells[columnIndex].textContent.trim();
        let bVal = b.cells[columnIndex].textContent.trim();
        
        // Handle timestamps (ISO format YYYY-MM-DD...)
        if (columnIndex === 2 && aVal && bVal) {
            return ascending ? aVal.localeCompare(bVal) : bVal.localeCompare(aVal);
        }
        
        // Handle empty values
        if (!aVal) return ascending ? 1 : -1;
        if (!bVal) return ascending ? -1 : 1;
        
        // Default: case-insensitive string comparison
        const comparison = aVal.toLowerCase().localeCompare(bVal.toLowerCase());
        return ascending ? comparison : -comparison;
    });
    
    // Re-append sorted rows
    rows.forEach(row => tbody.appendChild(row));
}

// Filtering functionality
const filterInput = document.getElementById('tableFilter');
const filterCount = document.getElementById('filterCount');
const table = document.getElementById('tdStateTable');
const tbody = table.querySelector('tbody');
const allRows = Array.from(tbody.querySelectorAll('tr'));

function updateFilter() {
    const filterText = filterInput.value.toLowerCase();
    let visibleCount = 0;
    
    allRows.forEach(row => {
        const text = row.textContent.toLowerCase();
        if (text.includes(filterText)) {
            row.style.display = '';
            visibleCount++;
        } else {
            row.style.display = 'none';
        }
    });
    
    if (filterText) {
        filterCount.textContent = `Showing ${visibleCount} of ${allRows.length} rows`;
    } else {
        filterCount.textContent = '';
    }
}

filterInput.addEventListener('input', updateFilter);
</script>
""")
        # auto-refresh if ?refresh=N provided
        refresh_sec = 0
        try:
            refresh_sec = int(request.args.get("refresh", "0") or 0)
        except Exception:
            refresh_sec = 0
        return render_page("Home - NR RailHub", body, active="home", auto_refresh=refresh_sec)

    def _extract_schedule_meta(raw_json: str) -> tuple[str, str]:
        if not raw_json:
            return "", ""
        try:
            payload = json.loads(raw_json)
            if isinstance(payload, str):
                payload = json.loads(payload)
        except Exception:
            return "", ""
        if not isinstance(payload, dict):
            return "", ""

        root = (
            payload.get("VSTPCIFMsgV1")
            or payload.get("VSTPCIFMsgV1_1")
            or payload.get("VSTPCIFMsgV1_0")
            or payload.get("JsonScheduleV1")
            or payload
        )
        if not isinstance(root, dict):
            return "", ""

        schedule = root.get("schedule") if isinstance(root.get("schedule"), dict) else root
        segments = schedule.get("schedule_segment") or root.get("schedule_segment") or []
        if isinstance(segments, dict):
            segments = [segments]
        if not isinstance(segments, list) or not segments:
            return "", ""
        first = segments[0] if isinstance(segments[0], dict) else {}
        train_category = (first.get("CIF_train_category") or root.get("CIF_train_category") or "").strip()
        power_type = (first.get("CIF_power_type") or root.get("CIF_power_type") or "").strip()
        return train_category, power_type

    @app.get("/interesting")
    def interesting():
        """Show a grouped list of interesting trains and their current locations."""
        td_rows = q(
            """
            SELECT td_area, headcode, last_time_ms, last_time_iso, from_berth, to_berth,
                   stanox, location_name, platform, sched_dep, sched_arr, origin_name,
                   dest_name, uid
            FROM td_state
            ORDER BY last_time_ms DESC
            LIMIT 500
            """
        )

        schedule_meta: Dict[str, tuple[str, str]] = {}
        try:
            for row in q("SELECT uid, CIF_headcode, CIF_train_category, CIF_power_type FROM cif_schedules ORDER BY created_at_ts DESC"):
                meta = ((row["CIF_train_category"] or "").strip(), (row["CIF_power_type"] or "").strip())
                if row["uid"] and row["uid"] not in schedule_meta:
                    schedule_meta[row["uid"]] = meta
                if row["CIF_headcode"] and row["CIF_headcode"] not in schedule_meta:
                    schedule_meta[row["CIF_headcode"]] = meta
        except Exception:
            pass
        try:
            for row in q("SELECT uid, headcode, raw_json FROM vstp_schedules ORDER BY created_at_ts DESC"):
                meta = _extract_schedule_meta(row["raw_json"] or "")
                if row["uid"] and row["uid"] not in schedule_meta:
                    schedule_meta[row["uid"]] = meta
                if row["headcode"] and row["headcode"] not in schedule_meta:
                    schedule_meta[row["headcode"]] = meta
        except Exception:
            pass

        trust_by_headcode: Dict[str, sqlite3.Row] = {}
        try:
            for row in q("SELECT headcode, last_location, last_event_time FROM trust_state WHERE headcode IS NOT NULL AND headcode <> ''"):
                trust_by_headcode[row["headcode"]] = row
        except Exception:
            pass

        categories = ["Steam", "Track Equipment", "ECS", "Specials", "Diesel"]
        grouped: Dict[str, list[Dict[str, Any]]] = {category: [] for category in categories}

        for row in td_rows:
            headcode = (row["headcode"] or "").strip()
            uid = (row["uid"] or "").strip()
            category, power_type = schedule_meta.get(uid) or schedule_meta.get(headcode) or ("", "")
            interesting_type = classify_interesting_train(
                headcode=headcode,
                train_category=category,
                power_type=power_type,
                description=" ".join(
                    part for part in (
                        row["location_name"] or "",
                        row["origin_name"] or "",
                        row["dest_name"] or "",
                        power_type or "",
                        category or "",
                    )
                    if part
                ),
            )
            if not interesting_type:
                continue

            trust_row = trust_by_headcode.get(headcode)
            current_location = format_location(
                row["location_name"] or (trust_row["last_location"] if trust_row else "") or "",
                row["stanox"] or "",
                row["platform"] or "",
            )
            if current_location == "N/A" and trust_row and trust_row["last_location"]:
                current_location = trust_row["last_location"]

            grouped[interesting_type].append(
                {
                    "headcode": headcode,
                    "td_area": row["td_area"] or "",
                    "location": current_location,
                    "route": (
                        f"{row['origin_name'] or ''} → {row['dest_name'] or ''}".strip(" →")
                        if row["origin_name"] or row["dest_name"]
                        else f"{row['sched_dep'] or ''} → {row['sched_arr'] or ''}".strip(" →")
                    ),
                    "last_time": row["last_time_iso"] or "",
                    "uid": uid,
                    "category": category or "",
                    "power_type": power_type or "",
                }
            )

        body = ["<h2>Interesting Trains</h2>", "<p class='dim'>Diesels, ECS, specials, steam, and track equipment currently visible in the database.</p>"]
        total = sum(len(rows) for rows in grouped.values())
        body.append(f"<p class='dim'>Showing {total} train(s).</p>")

        for category in categories:
            rows = grouped[category]
            if not rows:
                continue
            body.append(f"<h3>{category} ({len(rows)})</h3>")
            body.append("<table>")
            body.append("<tr><th>Headcode</th><th>Current Location</th><th>Route</th><th>Last Seen</th><th>TD Area</th></tr>")
            for row in rows:
                body.append(
                    "<tr>"
                    f"<td><a href='/train?area={html.escape(row['td_area'])}&hc={html.escape(row['headcode'])}'><b>{html.escape(row['headcode'])}</b></a></td>"
                    f"<td>{html.escape(row['location'])}</td>"
                    f"<td>{html.escape(row['route'])}</td>"
                    f"<td class='mono dim'>{html.escape(row['last_time'])}</td>"
                    f"<td>{html.escape(row['td_area'])}</td>"
                    "</tr>"
                )
            body.append("</table>")

        if total == 0:
            body.append("<p><i>No interesting trains identified right now.</i></p>")

        return render_page("Interesting Trains - NR RailHub", body, active="interesting")

    @app.get("/railtours")
    def railtours():
        source = request.args.get("source", "").strip()
        search = request.args.get("q", "").strip()
        today = datetime.now(LONDON).date().isoformat()
        week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")

        def source_label(key: str) -> str:
            return html.escape(SOURCES[key][0] if key in SOURCES else key)

        def event_link(row) -> str:
            title = html.escape(row["title"])
            if not row["url"].startswith(("https://", "http://")):
                return title
            return f"<a href='{html.escape(row['url'])}' target='_blank' rel='noopener noreferrer'>{title}</a>"

        body = ["<h2>Railtours and heritage events</h2>",
                "<p class='dim'>Collected from UK Railtours, RailAdvent and Belmond. "
                "Tours change at short notice, so check with the operator before travelling.</p>"]

        status = {row["source"]: row for row in q("SELECT source, checked_utc, ok_utc, error FROM rail_event_sources")}
        if not status:
            body.append("<p class='alert warning'>No websites have been checked yet. Checks run in the main "
                        "nrod_railhub process, shortly after it starts.</p>")
        for key, row in status.items():
            if row["error"]:
                last_ok = row["ok_utc"][:16].replace("T", " ") + " UTC" if row["ok_utc"] else "never"
                body.append(f"<p class='alert error'><b>{source_label(key)} could not be read:</b> "
                            f"{html.escape(row['error'])}. Last successful check: {html.escape(last_ok)}.</p>")

        alerts = q("""
            SELECT a.created_utc, a.kind, a.source, e.title, e.url, e.start_date, e.start_time, e.location
            FROM rail_event_alerts a
            JOIN rail_events e ON e.source = a.source AND e.event_key = a.event_key
            WHERE a.created_utc >= ? AND (e.start_date = '' OR e.start_date >= ?)
            ORDER BY CASE WHEN a.kind = 'upcoming' THEN 1 ELSE 0 END, e.start_date, e.title LIMIT 100
        """, (week_ago, today))
        body.append("<h3>Alerts from the last 7 days</h3>")
        if alerts:
            body.append("<table><tr><th>Alert</th><th>Event</th><th>Date</th><th>Where</th><th>Raised (UTC)</th></tr>")
            for row in alerts:
                body.append(
                    f"<tr><td style='white-space:nowrap'><b>{html.escape(alert_label(row['kind']))}</b></td><td>{event_link(row)}</td>"
                    f"<td>{html.escape(describe_when(row['start_date'], row['start_time']))}</td>"
                    f"<td>{html.escape(row['location'])}</td>"
                    f"<td class='dim'>{html.escape(row['created_utc'][:16].replace('T', ' '))}</td></tr>")
            body.append("</table>")
        else:
            body.append("<p class='dim'>No alerts.</p>")

        where = ["listed = 1", "(start_date = '' OR start_date >= ? OR end_date >= ?)"]
        params: List[Any] = [today, today]
        if source in SOURCES:
            where.append("source = ?")
            params.append(source)
        if search:
            where.append("(title LIKE ? OR location LIKE ? OR details LIKE ?)")
            params += [f"%{search}%"] * 3
        limit = 300
        rows = q(f"""
            SELECT source, title, url, start_date, start_time, location, details, cancelled
            FROM rail_events WHERE {' AND '.join(where)}
            ORDER BY CASE WHEN start_date = '' THEN 1 ELSE 0 END, start_date, start_time, title LIMIT {limit + 1}
        """, tuple(params))

        options = "".join(
            f"<option value='{key}'{' selected' if key == source else ''}>{html.escape(label)}</option>"
            for key, (label, _) in SOURCES.items())
        body.append(
            "<h3>Upcoming</h3><form method='get' action='/railtours'>"
            f"<select name='source' aria-label='Source'><option value=''>All sources</option>{options}</select> "
            f"<input name='q' placeholder='Name, place or loco' aria-label='Search' value='{html.escape(search)}'> "
            "<button type='submit'>Filter</button></form>")
        if rows:
            body.append("<table><tr><th>Date</th><th>Event</th><th>Where</th><th>Details</th><th>Source</th></tr>")
            for row in rows[:limit]:
                flag = "<b>Cancelled</b> " if row["cancelled"] else ""
                body.append(
                    f"<tr><td>{html.escape(describe_when(row['start_date'], row['start_time']))}</td>"
                    f"<td>{flag}{event_link(row)}</td><td>{html.escape(row['location'])}</td>"
                    f"<td>{html.escape(row['details'])}</td><td class='dim'>{source_label(row['source'])}</td></tr>")
            body.append("</table>")
            if len(rows) > limit:
                body.append(f"<p class='dim'>Showing the first {limit}. Filter to see later events.</p>")
        else:
            body.append("<p class='dim'>No matching events.</p>")
        checked = [f"{source_label(key)} {html.escape(row['checked_utc'][:16].replace('T', ' '))}"
                   for key, row in status.items()]
        if checked:
            body.append(f"<p class='dim'>Last checked (UTC): {'; '.join(checked)}</p>")
        return render_page("Railtours - NR RailHub", body, active="railtours")

    @app.get("/train")
    def train():
        area = request.args.get("area", "")
        hc = request.args.get("hc", "")
        st = q("SELECT * FROM td_state WHERE td_area=? AND headcode=?", (area, hc))
        # Query both berth and signal events
        ev = q("SELECT ts_ms, ts_iso, msg_type, from_berth, to_berth, descr FROM td_berth_events WHERE td_area=? AND headcode=? ORDER BY ts_ms DESC LIMIT 200", (area, hc))
        body = [f"<h2>{html.escape(area)} / {html.escape(hc)}</h2>"]
        body.append("<p><a class='button outline sm' href='/'>← All trains</a></p>")
        if st:
            r = st[0]
            body.append("<h3>Train State</h3>")
            body.append("<table>")
            body.append("<tr><th>Field</th><th>Value</th></tr>")
            body.append(f"<tr><td><b>TD Area</b></td><td>{r['td_area']}</td></tr>")
            body.append(f"<tr><td><b>Headcode</b></td><td>{r['headcode']}</td></tr>")
            
            # Format timestamp
            last_time = r['last_time_iso'] if r['last_time_iso'] else 'N/A'
            body.append(f"<tr><td><b>Last Time</b></td><td class='mono'>{last_time}</td></tr>")
            
            body.append(f"<tr><td><b>From Berth</b></td><td>{r['from_berth'] if r['from_berth'] else 'N/A'}</td></tr>")
            body.append(f"<tr><td><b>To Berth</b></td><td>{r['to_berth'] if r['to_berth'] else 'N/A'}</td></tr>")
            
            # Location with STANOX
            loc = r['location_name'] if 'location_name' in r.keys() and r['location_name'] else ''
            stanox = r['stanox'] if 'stanox' in r.keys() and r['stanox'] else ''
            location_display = f"{loc} ({stanox})" if stanox and loc else (loc if loc else stanox if stanox else 'N/A')
            body.append(f"<tr><td><b>Location</b></td><td>{location_display}</td></tr>")
            
            body.append(f"<tr><td><b>Platform</b></td><td>{r['platform'] if 'platform' in r.keys() and r['platform'] else 'N/A'}</td></tr>")
            
            # Schedule information
            sched_dep = r['sched_dep'] if 'sched_dep' in r.keys() and r['sched_dep'] else ''
            sched_arr = r['sched_arr'] if 'sched_arr' in r.keys() and r['sched_arr'] else ''
            origin = r['origin_name'] if 'origin_name' in r.keys() and r['origin_name'] else ''
            dest = r['dest_name'] if 'dest_name' in r.keys() and r['dest_name'] else ''
            
            if sched_dep or sched_arr:
                sched_times = f"{sched_dep if sched_dep else 'N/A'} → {sched_arr if sched_arr else 'N/A'}"
                body.append(f"<tr><td><b>Schedule Times</b></td><td class='mono'>{sched_times}</td></tr>")
            
            if origin or dest:
                sched_route = f"{origin if origin else 'N/A'} → {dest if dest else 'N/A'}"
                body.append(f"<tr><td><b>Schedule Route</b></td><td>{sched_route}</td></tr>")

            operation, source, confidence, evidence = operation_fields(r)
            body.append(f"<tr><td><b>Operation</b></td><td>{html.escape(operation)}</td></tr>")
            body.append(f"<tr><td><b>Classification Source</b></td><td>{html.escape(source)}</td></tr>")
            body.append(f"<tr><td><b>Classification Confidence</b></td><td>{html.escape(confidence)}</td></tr>")
            body.append(f"<tr><td><b>Classification Evidence</b></td><td>{html.escape(evidence)}</td></tr>")
            
            body.append("</table>")
        if ev:
            body.append("<h3>Recent berth events</h3><table><tr><th>Time</th><th>Type</th><th>From</th><th>To</th></tr>")
            for r in ev:
                body.append(f"<tr><td class='mono'>{r['ts_iso']}</td><td>{r['msg_type']}</td><td>{r['from_berth']}</td><td>{r['to_berth']}</td></tr>")
            body.append("</table>")
        return render_page(f"Train {hc}", body, active="home")

    @app.route("/config", methods=["GET", "POST"])
    def config():
        """Configuration interface for adjusting and saving YAML config, including mapper settings."""
        body = ["<h2>Configuration</h2>"]
        
        # Handle POST - save configuration
        if request.method == "POST":
            action = request.form.get("action", "")
            
            if action == "save_config":
                error = _retention_form_error()
                if error:
                    return render_page("Configuration - NR RailHub", [html.escape(error)], active="config"), 400
                # Build config dict from form data
                config_data = load_yaml_config()
                
                # Authentication
                if request.form.get("user"):
                    config_data["user"] = request.form.get("user")
                if request.form.get("password"):
                    config_data["password"] = request.form.get("password")
                
                # STOMP Connection
                if request.form.get("host"):
                    config_data["host"] = request.form.get("host")
                if request.form.get("port"):
                    config_data["port"] = int(request.form.get("port", 61618))
                if request.form.get("vhost"):
                    config_data["vhost"] = request.form.get("vhost")
                
                # Filtering
                headcode = request.form.get("headcode", "").strip()
                config_data["headcode"] = headcode if headcode else ""
                uid = request.form.get("uid", "").strip()
                config_data["uid"] = uid if uid else ""
                td_area_str = request.form.get("td_area", "").strip()
                config_data["td_area"] = [a.strip() for a in td_area_str.split(",") if a.strip()] if td_area_str else []
                # TOC filter (multi-select list)
                toc_codes = request.form.getlist("toc_filter")
                config_data["toc_filter"] = [t.strip() for t in toc_codes if t.strip()] if toc_codes else []
                
                # Display Options
                config_data["width"] = int(request.form.get("width", 96))
                config_data["pretty"] = request.form.get("pretty") == "on"
                config_data["interactive"] = request.form.get("interactive") == "on"
                config_data["only_changes"] = request.form.get("only_changes") == "on"
                config_data["repeat_after"] = int(request.form.get("repeat_after", 300))
                
                # Logging
                config_data["log_level"] = request.form.get("log_level", "error")
                config_data["verbose"] = request.form.get("verbose") == "on"
                config_data["trace_headcode"] = request.form.get("trace_headcode") == "on"
                config_data["status_every"] = int(request.form.get("status_every", 15))
                
                # Reference Data Caching
                if request.form.get("corpus_cache"):
                    config_data["corpus_cache"] = request.form.get("corpus_cache")
                config_data["corpus_refresh"] = request.form.get("corpus_refresh") == "on"
                if request.form.get("smart_cache"):
                    config_data["smart_cache"] = request.form.get("smart_cache")
                config_data["smart_refresh"] = request.form.get("smart_refresh") == "on"
                if request.form.get("schedule_cache"):
                    config_data["schedule_cache"] = request.form.get("schedule_cache")
                config_data["schedule_refresh"] = request.form.get("schedule_refresh") == "on"
                config_data["use_schedule"] = request.form.get("use_schedule") == "on"
                if request.form.get("schedule_type"):
                    config_data["schedule_type"] = request.form.get("schedule_type")
                if request.form.get("schedule_day"):
                    config_data["schedule_day"] = request.form.get("schedule_day")
                
                # Database & Web
                if request.form.get("db_path"):
                    config_data["db_path"] = request.form.get("db_path")
                web_port_str = request.form.get("web_port", "").strip()
                config_data["web_port"] = int(web_port_str) if web_port_str else None
                config_data["enable_mapper"] = request.form.get("enable_mapper") == "on"
                config_data["save_raw_json"] = request.form.get("save_raw_json") == "on"
                
                # Data Retention
                retain_trust_days_str = request.form.get("retain_trust_days", "").strip()
                config_data.pop("retain_trust_days", None)
                if retain_trust_days_str:
                    config_data["retain-trust-days"] = int(retain_trust_days_str)
                elif "retain-trust-days" in config_data:
                    del config_data["retain-trust-days"]
                
                retain_vstp_days_str = request.form.get("retain_vstp_days", "").strip()
                config_data.pop("retain_vstp_days", None)
                if retain_vstp_days_str:
                    config_data["retain-vstp-days"] = int(retain_vstp_days_str)
                elif "retain-vstp-days" in config_data:
                    del config_data["retain-vstp-days"]

                for key, _label in (("retain_cif_days", "CIF"), *HISTORY_RETENTION_FIELDS):
                    if key not in request.form:
                        continue
                    value = request.form.get(key, "").strip()
                    config_data.pop(key, None)
                    if value:
                        config_data[key.replace("_", "-")] = int(value)
                    elif key == "retain_cif_days":
                        config_data.pop(key.replace("_", "-"), None)
                    else:
                        config_data[key.replace("_", "-")] = 0
                if "retention_max_rows" in request.form:
                    value = request.form.get("retention_max_rows", "").strip()
                    if value:
                        config_data.pop("retention_max_rows", None)
                        config_data["retention-max-rows"] = int(value)
                
                retention_interval_str = request.form.get("retention_interval", "").strip()
                if retention_interval_str:
                    config_data.pop("retention_interval", None)
                    config_data["retention-interval"] = int(retention_interval_str)
                elif "retention-interval" in config_data:
                    del config_data["retention-interval"]
                
                retention_batch_size_str = request.form.get("retention_batch_size", "").strip()
                if retention_batch_size_str:
                    config_data.pop("retention_batch_size", None)
                    config_data["retention-batch-size"] = int(retention_batch_size_str)
                elif "retention-batch-size" in config_data:
                    del config_data["retention-batch-size"]
                
                # Save to file
                if save_yaml_config(config_data):
                    body.append("<p class='alert success'><b>✓ Configuration saved successfully!</b></p>")
                else:
                    body.append("<p class='alert error'><b>✗ Error saving configuration. Check logs for details.</b></p>")
            
            elif action == "rebuild_mapper":
                # Handle mapper rebuild (moved from /mapper route)
                pre_ms = int(request.form.get("pre_ms", 1000))
                post_ms = int(request.form.get("post_ms", 5000))
                tau_ms = int(request.form.get("tau_ms", 2500))
                td_area_filter = request.form.get("td_area_filter", "").strip()
                save_mapper_config = request.form.get("save_mapper_config") == "on"
                
                try:
                    # Save config if requested
                    if save_mapper_config:
                        cursor = conn.cursor()
                        cursor.execute("UPDATE mapper_config SET value=?, updated_at_utc=__NOW_ISO__ WHERE key='pre_ms'", (pre_ms,))
                        cursor.execute("UPDATE mapper_config SET value=?, updated_at_utc=__NOW_ISO__ WHERE key='post_ms'", (post_ms,))
                        cursor.execute("UPDATE mapper_config SET value=?, updated_at_utc=__NOW_ISO__ WHERE key='tau_ms'", (tau_ms,))
                        conn.commit()
                        body.append("<p class='alert success'><b>Mapper configuration saved to database</b></p>")
                    
                    # Import mapper function
                    from .mapper import process_batch_for_mapper
                    from datetime import timezone
                    
                    # Delete existing scores (the rebuild below commits or rolls back as a unit)
                    conn.begin()
                    cursor = conn.cursor()
                    if td_area_filter:
                        cursor.execute("DELETE FROM berth_signal_scores WHERE td_area=?", (td_area_filter,))
                        deleted = cursor.rowcount
                    else:
                        cursor.execute("DELETE FROM berth_signal_scores")
                        deleted = cursor.rowcount
                    
                    # Fetch observations and rebuild
                    if td_area_filter:
                        obs_sql = "SELECT * FROM berth_signal_observations WHERE td_area=? ORDER BY step_timestamp"
                        obs = q(obs_sql, (td_area_filter,))
                    else:
                        obs_sql = "SELECT * FROM berth_signal_observations ORDER BY step_timestamp"
                        obs = q(obs_sql)
                    
                    total_observations = len(obs)
                    total_inserted = 0
                    progress_messages = [f"Processing {total_observations} observations with pre_ms={pre_ms}, post_ms={post_ms}, tau_ms={tau_ms}"]
                    
                    if obs:
                        # Group observations by TD area for batched processing
                        from collections import defaultdict
                        area_groups = defaultdict(list)
                        for row in obs:
                            td_area_val = row["td_area"]
                            area_groups[td_area_val].append(row)
                        
                        # Process each area
                        for td_area_val, area_obs in area_groups.items():
                            progress_messages.append(f"Processing area {td_area_val}: {len(area_obs)} observations")
                            
                            # Build event list from observations
                            events = []
                            for row in area_obs:
                                step_ts = row["step_timestamp"]
                                from_b = row["from_berth"]
                                to_b = row["to_berth"]
                                descr = row["descr"]
                                sig_ts = row["signal_timestamp"]
                                addr = row["address"]
                                data = row["data"]
                                
                                # Add step event
                                if step_ts and from_b and to_b:
                                    try:
                                        step_dt = datetime.fromtimestamp(step_ts / 1000.0, tz=timezone.utc)
                                        step_utc = step_dt.strftime('%Y-%m-%dT%H:%M:%S.%fZ')
                                    except Exception:
                                        step_utc = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
                                    
                                    events.append({
                                        'msg_ts': step_ts,
                                        'msg_type': 'CA',
                                        'td_area': td_area_val,
                                        'from_berth': from_b,
                                        'to_berth': to_b,
                                        'descr': descr,
                                        'address': None,
                                        'data': None,
                                        'received_at_utc': step_utc
                                    })
                                
                                # Add signal event
                                if sig_ts and addr:
                                    try:
                                        sig_dt = datetime.fromtimestamp(sig_ts / 1000.0, tz=timezone.utc)
                                        sig_utc = sig_dt.strftime('%Y-%m-%dT%H:%M:%S.%fZ')
                                    except Exception:
                                        sig_utc = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
                                    
                                    events.append({
                                        'msg_ts': sig_ts,
                                        'msg_type': 'SF',
                                        'td_area': td_area_val,
                                        'from_berth': None,
                                        'to_berth': None,
                                        'descr': None,
                                        'address': addr,
                                        'data': data,
                                        'received_at_utc': sig_utc
                                    })
                            
                            # Deduplicate events
                            seen = set()
                            unique_events = []
                            for e in events:
                                key = (e['msg_type'], e['msg_ts'], e.get('address'), e.get('from_berth'), e.get('to_berth'))
                                if key not in seen:
                                    seen.add(key)
                                    unique_events.append(e)
                            
                            if unique_events:
                                # Reprocess with new parameters
                                obs_rows, score_rows = process_batch_for_mapper(
                                    unique_events,
                                    pre_ms=pre_ms,
                                    post_ms=post_ms,
                                    tau_ms=tau_ms
                                )
                                
                                if score_rows:
                                    # Insert new scores
                                    cursor.executemany("""
                                        INSERT INTO berth_signal_scores (
                                            td_area, from_berth, to_berth, address, score, last_seen_ts, last_seen_utc, last_data
                                        )
                                        VALUES (?,?,?,?,?,?,?,?)
                                        ON CONFLICT(td_area, from_berth, to_berth, address)
                                        DO UPDATE SET
                                            score = berth_signal_scores.score + excluded.score,
                                            obs_count = berth_signal_scores.obs_count + 1,
                                            last_seen_ts = CASE WHEN excluded.last_seen_ts > berth_signal_scores.last_seen_ts THEN excluded.last_seen_ts ELSE berth_signal_scores.last_seen_ts END,
                                            last_seen_utc = CASE WHEN excluded.last_seen_ts > berth_signal_scores.last_seen_ts THEN excluded.last_seen_utc ELSE berth_signal_scores.last_seen_utc END,
                                            last_data = CASE WHEN excluded.last_seen_ts > berth_signal_scores.last_seen_ts THEN excluded.last_data ELSE berth_signal_scores.last_data END
                                    """, score_rows)
                                    
                                    total_inserted += len(score_rows)
                                    progress_messages.append(f"  Generated {len(score_rows)} score entries")
                        
                        conn.commit()
                        progress_messages.append(f"Rebuild complete: processed {total_observations} observations, generated {total_inserted} score entries")
                        
                        body.append("<div class='card'>")
                        for msg in progress_messages:
                            body.append(f"<p class='dim'>{msg}</p>")
                        body.append("</div>")
                        
                        body.append(f"<p class='alert success'><b>Rebuild complete!</b></p>")
                        body.append(f"<p>Deleted: {deleted} | Inserted: {total_inserted} | Observations: {total_observations}</p>")
                
                except Exception as e:
                    conn.rollback()
                    logger.error(f"Web dashboard: Error during mapper rebuild: {e}")
                    body.append(f"<p class='alert error'>Error during rebuild: {e}</p>")
                    import traceback
                    body.append(f"<pre>{traceback.format_exc()}</pre>")
        
        # Load current configuration
        config_data = load_yaml_config()
        
        # Check if config file exists
        if not _config_path or not pathlib.Path(_config_path).exists():
            body.append(f"<p class='alert warning'><b>⚠ No configuration file specified or file not found.</b></p>")
            if _config_path:
                body.append(f"<p class='dim'>Expected: {_config_path}</p>")
            body.append("<p>Configuration changes will not be saved to file. You can still adjust mapper settings below.</p>")
        
        # Get mapper config from database
        mapper_config = {"pre_ms": 1000, "post_ms": 5000, "tau_ms": 2500}
        mapper_stats = {"obs_count": 0, "score_count": 0, "areas": 0}
        try:
            mapper_cfg_rows = q("SELECT key, value FROM mapper_config")
            mapper_config = {row[0]: int(row[1]) for row in mapper_cfg_rows}
            
            obs_count = q("SELECT COUNT(*) as cnt FROM berth_signal_observations")[0]["cnt"]
            score_count = q("SELECT COUNT(*) as cnt FROM berth_signal_scores")[0]["cnt"]
            areas = q("SELECT COUNT(DISTINCT td_area) as cnt FROM berth_signal_observations")[0]["cnt"]
            mapper_stats = {"obs_count": obs_count, "score_count": score_count, "areas": areas}
        except Exception:
            pass
        
        # Render configuration form
        body.append("<h3>Application Configuration</h3>")
        body.append("<p class='dim'>Adjust settings below and click 'Save Configuration' to persist changes to the YAML file.</p>")
        
        body.append("<form method='post' class='settings-form'>")
        body.append("<input type='hidden' name='action' value='save_config'>")
        
        # Authentication Section
        body.append("<fieldset>")
        body.append("<legend>Network Rail Authentication</legend>")
        body.append(f"<div class='form-row'><label>Email/Username:</label><input type='text' name='user' value=\"{config_data.get('user', '')}\"></div>")
        body.append(f"<div class='form-row'><label>Password:</label><input type='password' name='password' value=\"{config_data.get('password', '')}\"></div>")
        body.append("</fieldset>")
        
        # STOMP Connection Section
        body.append("<fieldset>")
        body.append("<legend>STOMP Connection</legend>")
        body.append(f"<div class='form-row'><label>Host:</label><input type='text' name='host' value=\"{config_data.get('host', 'publicdatafeeds.networkrail.co.uk')}\"></div>")
        body.append(f"<div class='form-row'><label>Port:</label><input type='number' name='port' value=\"{config_data.get('port', 61618)}\"></div>")
        body.append(f"<div class='form-row'><label>Virtual Host:</label><input type='text' name='vhost' value=\"{config_data.get('vhost', 'publicdatafeeds.networkrail.co.uk')}\"></div>")
        body.append("</fieldset>")
        
        # Filtering Section
        body.append("<fieldset>")
        body.append("<legend>Filtering Options</legend>")
        body.append(f"<div class='form-row'><label>Headcode Filter:</label><input type='text' name='headcode' value=\"{config_data.get('headcode', '')}\" placeholder='e.g., 2C90'></div>")
        body.append(f"<div class='form-row'><label>UID Filter:</label><input type='text' name='uid' value=\"{config_data.get('uid', '')}\" placeholder='e.g., C43876'></div>")
        td_area_val = ','.join(config_data.get('td_area', [])) if isinstance(config_data.get('td_area'), list) else ''
        body.append(f"<div class='form-row'><label>TD Area Filter:</label><input type='text' name='td_area' value=\"{td_area_val}\" placeholder='e.g., EK,WR'><span class='dim'>Comma-separated</span></div>")
        
        # TOC Filter (multi-select)
        body.append("<div class='form-row'>")
        body.append("<label>TOC Filter:</label>")
        body.append("<div class='scroll-list'>")
        
        # Get TOC codes from database
        try:
            toc_rows = q("SELECT toc_code, toc_name FROM toc_reference ORDER BY toc_code")
            selected_tocs = config_data.get('toc_filter', [])
            if not isinstance(selected_tocs, list):
                selected_tocs = []
            
            if toc_rows:
                for toc_row in toc_rows:
                    code = toc_row['toc_code']
                    name = toc_row['toc_name']
                    checked = 'checked' if code in selected_tocs else ''
                    body.append(f"<div><label><input type='checkbox' name='toc_filter' value='{code}' {checked}> <span class='mono'>{code}</span> - {name}</label></div>")
            else:
                body.append("<p class='dim'>No TOC data available</p>")
        except Exception as e:
            logger.error(f"Failed to load TOC list for config: {e}")
            body.append(f"<p class='dim'>Error loading TOC list: {e}</p>")
        
        body.append("</div>")
        body.append("<span class='dim'>Select TOCs to filter TRUST messages (leave unchecked for all)</span>")
        body.append("</div>")
        
        body.append("</fieldset>")
        
        # Display Options Section
        body.append("<fieldset>")
        body.append("<legend>Display Options</legend>")
        body.append(f"<div class='form-row'><label>Console Width:</label><input type='number' name='width' value=\"{config_data.get('width', 96)}\"></div>")
        body.append(f"<div class='form-row'><label>Pretty Output:</label><input type='checkbox' name='pretty' {'checked' if config_data.get('pretty', True) else ''}></div>")
        body.append(f"<div class='form-row'><label>Interactive Mode:</label><input type='checkbox' name='interactive' {'checked' if config_data.get('interactive', False) else ''}></div>")
        body.append(f"<div class='form-row'><label>Only Show Changes:</label><input type='checkbox' name='only_changes' {'checked' if config_data.get('only_changes', True) else ''}></div>")
        body.append(f"<div class='form-row'><label>Repeat After (sec):</label><input type='number' name='repeat_after' value=\"{config_data.get('repeat_after', 300)}\"></div>")
        body.append("</fieldset>")
        
        # Logging Section
        body.append("<fieldset>")
        body.append("<legend>Logging & Debugging</legend>")
        log_level = config_data.get('log_level', 'error')
        body.append(f"<div class='form-row'><label>Log Level:</label><select name='log_level'>")
        for level in ['error', 'warning', 'info', 'verbose']:
            selected = 'selected' if level == log_level else ''
            body.append(f"<option value='{level}' {selected}>{level.title()}</option>")
        body.append("</select></div>")
        body.append(f"<div class='form-row'><label>Verbose Mode:</label><input type='checkbox' name='verbose' {'checked' if config_data.get('verbose', False) else ''}></div>")
        body.append(f"<div class='form-row'><label>Trace Headcode:</label><input type='checkbox' name='trace_headcode' {'checked' if config_data.get('trace_headcode', False) else ''}></div>")
        body.append(f"<div class='form-row'><label>Status Every (sec):</label><input type='number' name='status_every' value=\"{config_data.get('status_every', 15)}\"></div>")
        body.append("</fieldset>")
        
        # Reference Data Section
        body.append("<fieldset>")
        body.append("<legend>Reference Data Caching</legend>")
        body.append(f"<div class='form-row'><label>CORPUS Cache:</label><input type='text' name='corpus_cache' value=\"{config_data.get('corpus_cache', '~/.cache/openraildata/CORPUSExtract.json')}\"></div>")
        body.append(f"<div class='form-row'><label>CORPUS Refresh:</label><input type='checkbox' name='corpus_refresh' {'checked' if config_data.get('corpus_refresh', False) else ''}></div>")
        body.append(f"<div class='form-row'><label>SMART Cache:</label><input type='text' name='smart_cache' value=\"{config_data.get('smart_cache', '~/.cache/openraildata/SMART.json')}\"></div>")
        body.append(f"<div class='form-row'><label>SMART Refresh:</label><input type='checkbox' name='smart_refresh' {'checked' if config_data.get('smart_refresh', False) else ''}></div>")
        body.append(f"<div class='form-row'><label>Schedule Cache:</label><input type='text' name='schedule_cache' value=\"{config_data.get('schedule_cache', '~/.cache/openraildata/SCHEDULE_toc-full.json.gz')}\"></div>")
        body.append(f"<div class='form-row'><label>Schedule Refresh:</label><input type='checkbox' name='schedule_refresh' {'checked' if config_data.get('schedule_refresh', False) else ''}></div>")
        body.append(f"<div class='form-row'><label>Use Schedule:</label><input type='checkbox' name='use_schedule' {'checked' if config_data.get('use_schedule', True) else ''}></div>")
        body.append(f"<div class='form-row'><label>Schedule Type:</label><input type='text' name='schedule_type' value=\"{config_data.get('schedule_type', 'CIF_ALL_FULL_DAILY')}\"></div>")
        body.append(f"<div class='form-row'><label>Schedule Day:</label><input type='text' name='schedule_day' value=\"{config_data.get('schedule_day', 'toc-full')}\"></div>")
        body.append("</fieldset>")
        
        # Database & Web Section
        body.append("<fieldset>")
        body.append("<legend>Database & Web Dashboard</legend>")
        body.append(f"<div class='form-row'><label>Database Path:</label><input type='text' name='db_path' value=\"{config_data.get('db_path', '')}\"></div>")
        body.append(f"<div class='form-row'><label>Web Port:</label><input type='number' name='web_port' value=\"{config_data.get('web_port', 8088) or ''}\"><span class='dim'>Leave empty to disable</span></div>")
        body.append(f"<div class='form-row'><label>Enable Mapper:</label><input type='checkbox' name='enable_mapper' {'checked' if config_data.get('enable_mapper', True) else ''}></div>")
        body.append(f"<div class='form-row'><label>Save Raw JSON:</label><input type='checkbox' name='save_raw_json' {'checked' if config_data.get('save_raw_json', True) else ''}><span class='dim'>Disabling reduces database size</span></div>")
        body.append("</fieldset>")
        
        # Data Retention Section
        body.append("<fieldset>")
        body.append("<legend>Data Retention</legend>")
        body.append("<p class='dim'>Configure automatic data retention. Changes require application restart.</p>")
        retain_trust_days = config_data.get('retain_trust_days') if config_data.get('retain_trust_days') is not None else config_data.get('retain-trust-days', '')
        retain_vstp_days = config_data.get('retain_vstp_days') if config_data.get('retain_vstp_days') is not None else config_data.get('retain-vstp-days', '')
        retention_interval = config_data.get('retention_interval') if config_data.get('retention_interval') is not None else config_data.get('retention-interval', 3600)
        retention_batch_size = config_data.get('retention_batch_size') if config_data.get('retention_batch_size') is not None else config_data.get('retention-batch-size', 1000)
        body.append(f"<div class='form-row'><label>Retain TRUST (days):</label><input type='number' name='retain_trust_days' value=\"{retain_trust_days}\" placeholder='Leave empty to disable'><span class='dim'>Days to keep TRUST messages</span></div>")
        body.append(f"<div class='form-row'><label>Retain VSTP (days):</label><input type='number' name='retain_vstp_days' value=\"{retain_vstp_days}\" placeholder='Leave empty to disable'><span class='dim'>Days to keep VSTP schedules</span></div>")
        retain_cif_days = _retention_value(config_data, "retain_cif_days", "")
        body.append(f"<div class='form-row'><label>Retain CIF schedules (days):</label><input type='number' name='retain_cif_days' value=\"{retain_cif_days}\" placeholder='Leave empty to disable'></div>")
        for key, label in HISTORY_RETENTION_FIELDS:
            value = _retention_value(config_data, key, 28)
            body.append(f"<div class='form-row'><label>Retain {label} (days):</label><input type='number' min='0' name='{key}' value=\"{value}\"><span class='dim'>0 disables cleanup</span></div>")
        max_rows = _retention_value(config_data, "retention_max_rows", 200000)
        body.append(f"<div class='form-row'><label>Maximum rows per category:</label><input type='number' min='1' name='retention_max_rows' value=\"{max_rows}\"></div>")
        body.append(f"<div class='form-row'><label>Check Interval (sec):</label><input type='number' name='retention_interval' value=\"{retention_interval}\"><span class='dim'>Time between retention checks</span></div>")
        body.append(f"<div class='form-row'><label>Batch Size:</label><input type='number' name='retention_batch_size' value=\"{retention_batch_size}\"><span class='dim'>Records per deletion batch</span></div>")
        body.append("</fieldset>")
        
        # Save button
        body.append("<div class='form-actions'><button type='submit'>Save Configuration</button></div>")
        body.append("</form>")
        
        # Mapper Configuration & Rebuild Section
        body.append("<hr>")
        body.append("<h3>Mapper Configuration & Rebuild</h3>")
        body.append(f"<p><b>Observations:</b> {mapper_stats['obs_count']} | <b>Score Entries:</b> {mapper_stats['score_count']} | <b>TD Areas:</b> {mapper_stats['areas']}</p>")
        
        body.append("""
            <p class='dim'>
            Adjust the mapper parameters below and rebuild the berth-signal correlation scores.
            The rebuild will reprocess all existing observations with the new parameters.
            </p>
        """)
        
        body.append("<form method='post' class='card settings-form'>")
        body.append("<input type='hidden' name='action' value='rebuild_mapper'>")
        body.append(f"<div class='form-row'><label>pre_ms:</label><input type='number' name='pre_ms' value='{mapper_config.get('pre_ms', 1000)}' min='0' max='60000' required><span class='dim'>Time window before step (ms)</span></div>")
        body.append(f"<div class='form-row'><label>post_ms:</label><input type='number' name='post_ms' value='{mapper_config.get('post_ms', 5000)}' min='0' max='60000' required><span class='dim'>Time window after step (ms)</span></div>")
        body.append(f"<div class='form-row'><label>tau_ms:</label><input type='number' name='tau_ms' value='{mapper_config.get('tau_ms', 2500)}' min='1' max='60000' required><span class='dim'>Exponential weight decay (ms)</span></div>")
        body.append("<div class='form-row'><label>TD Area Filter:</label><input type='text' name='td_area_filter' value='' placeholder='(all areas)'><span class='dim'>Optional: rebuild only this area</span></div>")
        body.append("<div class='form-row'><label>Save Config:</label><input type='checkbox' name='save_mapper_config' value='yes' checked><span class='dim'>Save these parameters as defaults</span></div>")
        body.append("<div class='form-actions'><button type='submit'>Rebuild Mapper Scores</button></div>")
        body.append("</form>")
        
        body.append("""
            <h4>Parameter Explanations</h4>
            <ul>
                <li><b>pre_ms</b>: Milliseconds to look back before a berth step event when correlating with signal events</li>
                <li><b>post_ms</b>: Milliseconds to look forward after a berth step event when correlating with signal events</li>
                <li><b>tau_ms</b>: Time constant for exponential weighting - smaller values favor closer time matches</li>
            </ul>
            <p class='dim'>
            The mapper uses these parameters to correlate berth step movements (CA/CB/CC) with signal events (SF).
            Adjusting these values affects the confidence scores for berth-to-signal mappings.
            </p>
        """)
        
        return render_page("Configuration - NR RailHub", body, active="config")


    @app.get("/events")
    def events():
        # Query berth events
        rows = q("SELECT ts_ms, ts_iso, td_area, headcode, msg_type, from_berth, to_berth FROM td_berth_events ORDER BY ts_ms DESC LIMIT 500")
        body = ["<h2>Recent TD berth events</h2><p></p>"]
        body.append("<table><tr><th>Time</th><th>Area</th><th>Headcode</th><th>Type</th><th>From</th><th>To</th></tr>")
        for r in rows:
            body.append(f"<tr><td class='mono'>{r['ts_iso']}</td><td>{r['td_area']}</td><td>{r['headcode']}</td><td>{r['msg_type']}</td><td>{r['from_berth']}</td><td>{r['to_berth']}</td></tr>")
        body.append("</table>")
        return render_page("Events - NR RailHub", body, active="events")

    @app.get("/signals")
    def signals():
        # Query TD signal events
        rows = q("SELECT ts_ms, ts_iso, td_area, msg_type, address, data FROM td_signal_events ORDER BY ts_ms DESC LIMIT 500")
        body = ["<h2>TD Signal Events (S-Class)</h2>"]
        body.append("<table><tr><th>Time</th><th>Area</th><th>Type</th><th>Address</th><th>Data</th></tr>")
        for r in rows:
            body.append(f"<tr><td class='mono'>{r['ts_iso']}</td><td>{r['td_area']}</td><td>{r['msg_type']}</td><td>{r['address']}</td><td>{r['data'] if r['data'] else ''}</td></tr>")
        body.append("</table>")

        body.append("<h3>Decoded S-Class Bit Changes</h3>")
        try:
            change_rows = q(
                """
                SELECT ts_ms, ts_iso, td_area, msg_type, address, byte_offset, bit, old_state, new_state, raw_old, raw_new
                FROM td_sclass_changes
                ORDER BY ts_ms DESC, id DESC
                LIMIT 500
                """
            )
        except Exception:
            change_rows = []

        body.append("<table><tr><th>Time</th><th>Area</th><th>Type</th><th>Bit</th><th>Change</th><th>Raw</th></tr>")
        for r in change_rows:
            bit_label = f"{r['address']}.{r['bit']}" if int(r["byte_offset"] or 0) == 0 else f"{r['address']}+{r['byte_offset']}.{r['bit']}"
            change_label = f"{'ON' if r['old_state'] else 'OFF'} → {'ON' if r['new_state'] else 'OFF'}"
            body.append(
                f"<tr><td class='mono'>{r['ts_iso']}</td><td>{r['td_area']}</td><td>{r['msg_type']}</td>"
                f"<td class='mono'>{bit_label}</td><td>{change_label}</td><td class='mono'>{r['raw_old']} → {r['raw_new']}</td></tr>"
            )
        body.append("</table>")

        try:
            status = rail_db.get_sclass_correlation_status()
            cfg = status["config"]
            body.append("<h3>S-Class / Berth Correlation Status</h3>")
            body.append(
                "<table><tr><th>Metric</th><th>Value</th></tr>"
                f"<tr><td>Window Before</td><td>{cfg.get('pre_ms', 0)} ms</td></tr>"
                f"<tr><td>Window After</td><td>{cfg.get('post_ms', 0)} ms</td></tr>"
                f"<tr><td>Weight Tau</td><td>{cfg.get('tau_ms', 0)} ms</td></tr>"
                f"<tr><td>Movements</td><td>{status['movement_count']}</td></tr>"
                f"<tr><td>Changes</td><td>{status['change_count']}</td></tr>"
                f"<tr><td>Observations</td><td>{status['observation_count']}</td></tr>"
                f"<tr><td>Scores</td><td>{status['score_count']}</td></tr>"
                f"<tr><td>Areas</td><td>{status['area_count']}</td></tr>"
                "</table>"
            )

            score_rows = q(
                """
                SELECT td_area, from_berth, to_berth, observation_count, matching_count, movement_count,
                       correlation_pct, mean_dt_ms, median_dt_ms, variance_dt_ms,
                       lead_count, lag_count, on_count, off_count, associated_bits_json, last_seen_iso
                FROM td_sclass_movement_scores
                ORDER BY correlation_pct DESC, observation_count DESC, td_area, from_berth, to_berth
                LIMIT 100
                """
            )
            if score_rows:
                body.append("<h3>Correlated S-Class / Berth Pairs</h3>")
                body.append("<table><tr><th>Area</th><th>From</th><th>To</th><th>Obs</th><th>Match</th><th>%</th><th>Mean Δt</th><th>Median</th><th>Var</th><th>Lead</th><th>Lag</th><th>ON</th><th>OFF</th><th>Bits</th><th>Last Seen</th></tr>")
                for r in score_rows:
                    body.append(
                        "<tr>"
                        f"<td>{r['td_area']}</td>"
                        f"<td>{r['from_berth']}</td>"
                        f"<td>{r['to_berth']}</td>"
                        f"<td>{r['observation_count']}</td>"
                        f"<td>{r['matching_count']}</td>"
                        f"<td>{(r['correlation_pct'] * 100.0):.1f}%</td>"
                        f"<td>{int(r['mean_dt_ms']) if r['mean_dt_ms'] is not None else ''}</td>"
                        f"<td>{int(r['median_dt_ms']) if r['median_dt_ms'] is not None else ''}</td>"
                        f"<td>{int(r['variance_dt_ms']) if r['variance_dt_ms'] is not None else ''}</td>"
                        f"<td>{r['lead_count']}</td>"
                        f"<td>{r['lag_count']}</td>"
                        f"<td>{r['on_count']}</td>"
                        f"<td>{r['off_count']}</td>"
                        f"<td class='mono wrap'>{r['associated_bits_json']}</td>"
                        f"<td class='mono dim'>{r['last_seen_iso']}</td>"
                        "</tr>"
                    )
                body.append("</table>")
        except Exception as e:
            logger.error(f"Web dashboard: Error querying S-class correlations: {e}")
            body.append(f"<p><i>Error querying S-class correlations: {e}</i></p>")
        return render_page("Signals - NR RailHub", body, active="signals")

    @app.get("/td-decode-lab")
    def td_decode_lab():
        """Explore S-Class bit transitions and berth correlations."""
        view = request.args.get("view", "bit").strip().lower()
        if view not in {"bit", "berth"}:
            view = "bit"

        area = request.args.get("area", "").strip().upper()
        address = request.args.get("address", "").strip().upper()
        berth = request.args.get("berth", "").strip().upper()
        try:
            byte_offset = max(0, int(request.args.get("byte_offset", "0") or 0))
        except ValueError:
            byte_offset = 0
        try:
            bit = int(request.args.get("bit", "").strip()) if request.args.get("bit", "").strip() else None
        except ValueError:
            bit = None
        from_date = request.args.get("from_date", "").strip()
        to_date = request.args.get("to_date", "").strip()
        min_confidence_raw = request.args.get("min_confidence", "").strip()
        try:
            min_confidence = float(min_confidence_raw) if min_confidence_raw else None
        except ValueError:
            min_confidence = None

        try:
            page = max(1, int(request.args.get("page", "1")))
        except ValueError:
            page = 1
        per_page = 25
        offset = (page - 1) * per_page

        start_ms = _parse_date_bound(from_date)
        end_ms = _parse_date_bound(to_date, end_of_day=True)

        def annotation_map(relation_type: str) -> dict[tuple[Any, ...], sqlite3.Row]:
            sql = """
                SELECT relation_type, td_area, address, byte_offset, bit, from_berth, to_berth,
                       state, source, confidence, notes, updated_at_utc
                FROM td_sclass_lab_annotations
                WHERE relation_type=?
            """
            params: list[Any] = [relation_type]
            if area:
                sql += " AND td_area=?"
                params.append(area)
            rows = q(sql, params)
            mapping: dict[tuple[Any, ...], sqlite3.Row] = {}
            for row in rows:
                if relation_type == "bit":
                    mapping[(row["td_area"], row["address"], row["byte_offset"], row["bit"])] = row
                else:
                    mapping[(row["td_area"], row["from_berth"], row["to_berth"])] = row
            return mapping

        bit_annotations = annotation_map("bit")
        berth_annotations = annotation_map("berth")
        body = ["<h2>TD Decode Lab</h2>"]
        body.append(
            "<p class='dim'>Explore S-Class transition bits, correlated berth moves, and the evidence behind each inferred mapping.</p>"
        )
        area_query = f"&{urlencode({'area': area})}" if area else ""
        body.append(_tabs(
            ("Bit view", f"/td-decode-lab?view=bit{area_query}", view == "bit"),
            ("Berth view", f"/td-decode-lab?view=berth{area_query}", view == "berth"),
        ))

        body.append(
            """
            <form method='get' class='card'>
                <input type='hidden' name='view' value='"""+view+"""'>
                <div class='form-grid'>
                    <div><label>TD Area:</label><input type='text' name='area' value='"""+html.escape(area)+"""' placeholder='e.g. EK'></div>
                    <div><label>Address:</label><input type='text' name='address' value='"""+html.escape(address)+"""' placeholder='e.g. D0'></div>
                    <div><label>Bit:</label><input type='number' min='0' max='7' name='bit' value='"""+(str(bit) if bit is not None else "")+"""' placeholder='0-7'></div>
                    <div><label>Byte Offset:</label><input type='number' min='0' name='byte_offset' value='"""+str(byte_offset)+"""'></div>
                    <div><label>Berth:</label><input type='text' name='berth' value='"""+html.escape(berth)+"""' placeholder='e.g. 0152'></div>
                    <div><label>From Date:</label><input type='date' name='from_date' value='"""+html.escape(from_date)+"""'></div>
                    <div><label>To Date:</label><input type='date' name='to_date' value='"""+html.escape(to_date)+"""'></div>
                    <div><label>Min Confidence:</label><input type='number' step='0.01' min='0' max='1' name='min_confidence' value='"""+html.escape(min_confidence_raw)+"""' placeholder='0.75'></div>
                </div>
                <div class='form-actions'>
                    <button type='submit'>Apply Filters</button>
                    <a href='/td-decode-lab?view="""+view+"""' class='button outline'>Clear Filters</a>
                </div>
            </form>
            """
        )

        counts = q(
            """
            SELECT
                (SELECT COUNT(*) FROM td_sclass_state) AS state_count,
                (SELECT COUNT(*) FROM td_sclass_changes) AS change_count,
                (SELECT COUNT(*) FROM td_sclass_movement_observations) AS observation_count,
                (SELECT COUNT(*) FROM td_sclass_movement_scores) AS score_count,
                (SELECT COUNT(*) FROM td_sclass_lab_annotations) AS annotation_count
            """
        )[0]
        body.append(
            "<div class='card'>"
            f"<b>Current states:</b> {counts['state_count']} &nbsp; "
            f"<b>Changes:</b> {counts['change_count']} &nbsp; "
            f"<b>Observations:</b> {counts['observation_count']} &nbsp; "
            f"<b>Scores:</b> {counts['score_count']} &nbsp; "
            f"<b>Reviewed mappings:</b> {counts['annotation_count']}"
            "</div>"
        )

        if view == "bit":
            summary_sql = """
                SELECT td_area, address, byte_offset, bit,
                       COUNT(*) AS change_count,
                       SUM(CASE WHEN new_state=1 THEN 1 ELSE 0 END) AS on_count,
                       SUM(CASE WHEN new_state=0 THEN 1 ELSE 0 END) AS off_count,
                       MAX(ts_ms) AS last_seen_ts,
                       MAX(ts_iso) AS last_seen_iso
                FROM td_sclass_changes
                WHERE 1=1
            """
            params: list[Any] = []
            if area:
                summary_sql += " AND td_area=?"
                params.append(area)
            if address:
                summary_sql += " AND address=?"
                params.append(address)
            if bit is not None:
                summary_sql += " AND bit=?"
                params.append(bit)
            if start_ms is not None:
                summary_sql += " AND ts_ms>=?"
                params.append(start_ms)
            if end_ms is not None:
                summary_sql += " AND ts_ms<=?"
                params.append(end_ms)
            summary_sql += " GROUP BY td_area, address, byte_offset, bit ORDER BY last_seen_ts DESC, change_count DESC LIMIT ? OFFSET ?"
            params.extend([per_page, offset])
            summary_rows = q(summary_sql, params)

            state_rows = {}
            for row in summary_rows:
                state_row = q(
                    "SELECT td_area, address, msg_type, last_seen_ts, last_seen_iso, raw_data, byte_length FROM td_sclass_state WHERE td_area=? AND address=?",
                    (row["td_area"], row["address"]),
                )
                if state_row:
                    state_rows[(row["td_area"], row["address"])] = state_row[0]

            body.append("<h3>Bit / Address Summary</h3>")
            body.append("<table>")
            body.append("<tr><th>Area</th><th>Address</th><th>Bit</th><th>Current</th><th>Changes</th><th>ON</th><th>OFF</th><th>Last Seen</th><th>State</th><th>Evidence</th></tr>")
            for row in summary_rows:
                key = (row["td_area"], row["address"])
                state_row = state_rows.get(key)
                current_state = _sclass_bit_state(state_row["raw_data"], row["byte_offset"], row["bit"]) if state_row else None
                bit_label = f"{row['address']}.{row['bit']}" if int(row["byte_offset"] or 0) == 0 else f"{row['address']}+{row['byte_offset']}.{row['bit']}"
                ann = bit_annotations.get((row["td_area"], row["address"], row["byte_offset"], row["bit"]))
                relation_state = ann["state"] if ann else "inferred"
                display_confidence = ann["confidence"] if ann and ann["confidence"] is not None else None
                if min_confidence is not None:
                    max_conf = display_confidence if display_confidence is not None else 0.0
                    if max_conf < min_confidence:
                        continue
                body.append(
                    "<tr>"
                    f"<td>{html.escape(row['td_area'])}</td>"
                    f"<td><a href='#bit-detail'>{html.escape(row['address'])}</a></td>"
                    f"<td class='mono'>{html.escape(bit_label)}</td>"
                    f"<td>{'ON' if current_state == 1 else 'OFF' if current_state == 0 else 'N/A'}</td>"
                    f"<td>{row['change_count']}</td>"
                    f"<td>{row['on_count']}</td>"
                    f"<td>{row['off_count']}</td>"
                    f"<td class='mono dim'>{html.escape(row['last_seen_iso'] or '')}</td>"
                    f"<td>{_sclass_badge(relation_state, display_confidence, ann['source'] if ann else None)}</td>"
                    f"<td><a href='/td-decode-lab?view=bit&area={html.escape(row['td_area'])}&address={html.escape(row['address'])}&byte_offset={row['byte_offset']}&bit={row['bit']}#bit-detail'>Inspect</a></td>"
                    "</tr>"
                )
            body.append("</table>")

            if address and bit is not None:
                selected_label = f"{address}.{bit}" if byte_offset == 0 else f"{address}+{byte_offset}.{bit}"
                body.append(f"<h3 id='bit-detail'>Bit Detail · {html.escape(area or 'ALL')} / {html.escape(selected_label)}</h3>")
                detail_params = [area or None, address, byte_offset, bit]
                detail_sql = """
                    SELECT id, ts_ms, ts_iso, td_area, msg_type, address, byte_offset, bit, old_state, new_state, raw_old, raw_new
                    FROM td_sclass_changes
                    WHERE 1=1
                """
                detail_query_params: list[Any] = []
                if area:
                    detail_sql += " AND td_area=?"
                    detail_query_params.append(area)
                detail_sql += " AND address=? AND byte_offset=? AND bit=?"
                detail_query_params.extend([address, byte_offset, bit])
                if start_ms is not None:
                    detail_sql += " AND ts_ms>=?"
                    detail_query_params.append(start_ms)
                if end_ms is not None:
                    detail_sql += " AND ts_ms<=?"
                    detail_query_params.append(end_ms)
                detail_sql += " ORDER BY ts_ms DESC, id DESC LIMIT ? OFFSET ?"
                detail_query_params.extend([per_page, offset])
                detail_rows = q(detail_sql, detail_query_params)

                body.append(
                    "<table><tr><th>Time</th><th>Type</th><th>Bit</th><th>Transition</th><th>Raw</th></tr>"
                )
                for row in detail_rows:
                    bit_name = f"{row['address']}.{row['bit']}" if int(row["byte_offset"] or 0) == 0 else f"{row['address']}+{row['byte_offset']}.{row['bit']}"
                    if row["old_state"] == 0 and row["new_state"] == 1:
                        transition_label = "OFF → ON"
                    elif row["old_state"] == 1 and row["new_state"] == 0:
                        transition_label = "ON → OFF"
                    else:
                        transition_label = f"{row['old_state']} → {row['new_state']}"
                    body.append(
                        f"<tr><td class='mono'>{html.escape(row['ts_iso'])}</td><td>{html.escape(row['msg_type'])}</td>"
                        f"<td class='mono'>{html.escape(bit_name)}</td><td>{transition_label}</td>"
                        f"<td class='mono'>{html.escape(row['raw_old'])} → {html.escape(row['raw_new'])}</td></tr>"
                    )
                body.append("</table>")

                score_sql = """
                    SELECT td_area, from_berth, to_berth, observation_count, matching_count, movement_count,
                           correlation_pct, mean_dt_ms, median_dt_ms, variance_dt_ms,
                           lead_count, lag_count, on_count, off_count, associated_bits_json, last_seen_iso
                    FROM td_sclass_movement_scores
                    WHERE 1=1
                """
                score_params: list[Any] = []
                if area:
                    score_sql += " AND td_area=?"
                    score_params.append(area)
                score_sql += " AND associated_bits_json LIKE ?"
                score_params.append(f"%{selected_label}%")
                if min_confidence is not None:
                    score_sql += " AND correlation_pct>=?"
                    score_params.append(min_confidence)
                if start_ms is not None:
                    score_sql += " AND last_seen_ts_ms>=?"
                    score_params.append(start_ms)
                if end_ms is not None:
                    score_sql += " AND last_seen_ts_ms<=?"
                    score_params.append(end_ms)
                score_sql += " ORDER BY correlation_pct DESC, observation_count DESC LIMIT ? OFFSET ?"
                score_params.extend([per_page, offset])
                score_rows = q(score_sql, score_params)

                body.append("<h4>Strongest berth correlations</h4>")
                if score_rows:
                    body.append("<table><tr><th>State</th><th>From</th><th>To</th><th>Confidence</th><th>Obs</th><th>Mean Δt</th><th>Median</th><th>Bits</th><th>Last Seen</th><th>Evidence</th></tr>")
                    for row in score_rows:
                        ann = berth_annotations.get((row["td_area"], row["from_berth"], row["to_berth"]))
                        relation_state = ann["state"] if ann else "inferred"
                        display_confidence = ann["confidence"] if ann and ann["confidence"] is not None else row["correlation_pct"]
                        bits = []
                        try:
                            bits = json.loads(row["associated_bits_json"] or "[]")
                        except Exception:
                            bits = [row["associated_bits_json"]]
                        body.append(
                            "<tr>"
                            f"<td>{_sclass_badge(relation_state, display_confidence, ann['source'] if ann else None)}</td>"
                            f"<td><a href='/td-decode-lab?view=berth&area={html.escape(row['td_area'])}&berth={html.escape(row['from_berth'])}'>{html.escape(row['from_berth'])}</a></td>"
                            f"<td><a href='/td-decode-lab?view=berth&area={html.escape(row['td_area'])}&berth={html.escape(row['to_berth'])}'>{html.escape(row['to_berth'])}</a></td>"
                            f"<td>{row['correlation_pct']:.2f}</td>"
                            f"<td>{row['observation_count']}</td>"
                            f"<td>{int(row['mean_dt_ms']) if row['mean_dt_ms'] is not None else ''}</td>"
                            f"<td>{int(row['median_dt_ms']) if row['median_dt_ms'] is not None else ''}</td>"
                            f"<td class='mono wrap'>{html.escape(', '.join(bits))}</td>"
                            f"<td class='mono dim'>{html.escape(row['last_seen_iso'] or '')}</td>"
                            f"<td><a href='#bit-observations'>View</a></td>"
                            "</tr>"
                        )
                    body.append("</table>")
                else:
                    body.append("<p><i>No correlated berth mappings found for this bit.</i></p>")

                obs_sql = """
                    SELECT id, movement_ts_ms, movement_ts_iso, headcode, from_berth, to_berth,
                           source_msg_type, change_ts_iso, dt_ms, weight, evidence_json
                    FROM td_sclass_movement_observations
                    WHERE 1=1
                """
                obs_params: list[Any] = []
                if area:
                    obs_sql += " AND td_area=?"
                    obs_params.append(area)
                obs_sql += " AND address=? AND byte_offset=? AND bit=?"
                obs_params.extend([address, byte_offset, bit])
                if start_ms is not None:
                    obs_sql += " AND movement_ts_ms>=?"
                    obs_params.append(start_ms)
                if end_ms is not None:
                    obs_sql += " AND movement_ts_ms<=?"
                    obs_params.append(end_ms)
                if min_confidence is not None:
                    obs_sql += " AND weight>=?"
                    obs_params.append(min_confidence)
                obs_sql += " ORDER BY movement_ts_ms DESC, id DESC LIMIT ? OFFSET ?"
                obs_params.extend([per_page, offset])
                obs_rows = q(obs_sql, obs_params)

                body.append("<h4 id='bit-observations'>Underlying observations</h4>")
                if obs_rows:
                    body.append("<table><tr><th>Time</th><th>Headcode</th><th>From</th><th>To</th><th>Δt</th><th>Weight</th><th>Evidence</th></tr>")
                    for row in obs_rows:
                        body.append(
                            f"<tr id='obs-{row['id']}'><td class='mono'>{html.escape(row['movement_ts_iso'])}</td>"
                            f"<td>{html.escape(row['headcode'])}</td>"
                            f"<td><a href='/td-decode-lab?view=berth&area={html.escape(area)}&berth={html.escape(row['from_berth'])}'>{html.escape(row['from_berth'])}</a></td>"
                            f"<td><a href='/td-decode-lab?view=berth&area={html.escape(area)}&berth={html.escape(row['to_berth'])}'>{html.escape(row['to_berth'])}</a></td>"
                            f"<td>{row['dt_ms']}</td><td>{row['weight']:.3f}</td>"
                            f"<td class='mono dim wrap'>{html.escape(row['evidence_json'])}</td></tr>"
                        )
                    body.append("</table>")
                else:
                    body.append("<p><i>No observations found for the selected bit.</i></p>")

        else:
            summary_sql = """
                SELECT td_area, from_berth, to_berth, observation_count, matching_count, movement_count,
                       correlation_pct, mean_dt_ms, median_dt_ms, variance_dt_ms,
                       lead_count, lag_count, on_count, off_count, associated_bits_json, last_seen_ts_ms, last_seen_iso
                FROM td_sclass_movement_scores
                WHERE 1=1
            """
            params = []
            if area:
                summary_sql += " AND td_area=?"
                params.append(area)
            if berth:
                summary_sql += " AND (from_berth LIKE ? OR to_berth LIKE ?)"
                params.extend([f"%{berth}%", f"%{berth}%"])
            if start_ms is not None:
                summary_sql += " AND last_seen_ts_ms>=?"
                params.append(start_ms)
            if end_ms is not None:
                summary_sql += " AND last_seen_ts_ms<=?"
                params.append(end_ms)
            if min_confidence is not None:
                summary_sql += " AND correlation_pct>=?"
                params.append(min_confidence)
            summary_sql += " ORDER BY correlation_pct DESC, observation_count DESC LIMIT ? OFFSET ?"
            params.extend([per_page, offset])
            summary_rows = q(summary_sql, params)

            body.append("<h3>Berth Relationship Summary</h3>")
            body.append("<table>")
            body.append("<tr><th>State</th><th>Area</th><th>From</th><th>To</th><th>Confidence</th><th>Obs</th><th>Mean Δt</th><th>Median</th><th>Bits</th><th>Last Seen</th></tr>")
            for row in summary_rows:
                ann = berth_annotations.get((row["td_area"], row["from_berth"], row["to_berth"]))
                relation_state = ann["state"] if ann else "inferred"
                display_confidence = ann["confidence"] if ann and ann["confidence"] is not None else row["correlation_pct"]
                if min_confidence is not None and display_confidence is not None and display_confidence < min_confidence:
                    continue
                try:
                    bits = json.loads(row["associated_bits_json"] or "[]")
                except Exception:
                    bits = [row["associated_bits_json"]]
                body.append(
                    "<tr>"
                    f"<td>{_sclass_badge(relation_state, display_confidence, ann['source'] if ann else None)}</td>"
                    f"<td>{html.escape(row['td_area'])}</td>"
                    f"<td><a href='/td-decode-lab?view=berth&area={html.escape(row['td_area'])}&berth={html.escape(row['from_berth'])}#berth-detail'>{html.escape(row['from_berth'])}</a></td>"
                    f"<td><a href='/td-decode-lab?view=berth&area={html.escape(row['td_area'])}&berth={html.escape(row['to_berth'])}#berth-detail'>{html.escape(row['to_berth'])}</a></td>"
                    f"<td>{row['correlation_pct']:.2f}</td>"
                    f"<td>{row['observation_count']}</td>"
                    f"<td>{int(row['mean_dt_ms']) if row['mean_dt_ms'] is not None else ''}</td>"
                    f"<td>{int(row['median_dt_ms']) if row['median_dt_ms'] is not None else ''}</td>"
                    f"<td class='mono wrap'>{html.escape(', '.join(bits))}</td>"
                    f"<td class='mono dim'>{html.escape(row['last_seen_iso'] or '')}</td>"
                    "</tr>"
                )
            body.append("</table>")

            if berth:
                body.append(f"<h3 id='berth-detail'>Berth Detail · {html.escape(area or 'ALL')} / {html.escape(berth)}</h3>")
                obs_sql = """
                    SELECT id, td_area, movement_ts_ms, movement_ts_iso, headcode, from_berth, to_berth,
                           source_msg_type, address, byte_offset, bit, dt_ms, weight, evidence_json
                    FROM td_sclass_movement_observations
                    WHERE 1=1
                """
                obs_params = []
                if area:
                    obs_sql += " AND td_area=?"
                    obs_params.append(area)
                obs_sql += " AND (from_berth LIKE ? OR to_berth LIKE ?)"
                obs_params.extend([f"%{berth}%", f"%{berth}%"])
                if start_ms is not None:
                    obs_sql += " AND movement_ts_ms>=?"
                    obs_params.append(start_ms)
                if end_ms is not None:
                    obs_sql += " AND movement_ts_ms<=?"
                    obs_params.append(end_ms)
                if min_confidence is not None:
                    obs_sql += " AND weight>=?"
                    obs_params.append(min_confidence)
                obs_sql += " ORDER BY movement_ts_ms DESC, id DESC LIMIT ? OFFSET ?"
                obs_params.extend([per_page, offset])
                obs_rows = q(obs_sql, obs_params)

                body.append("<h4>Observed exits and route relationships</h4>")
                if obs_rows:
                    body.append("<table><tr><th>Time</th><th>Headcode</th><th>From</th><th>To</th><th>Signal</th><th>Weight</th><th>Bit</th><th>Evidence</th></tr>")
                    for row in obs_rows:
                        bit_name = f"{row['address']}.{row['bit']}" if int(row["byte_offset"] or 0) == 0 else f"{row['address']}+{row['byte_offset']}.{row['bit']}"
                        body.append(
                            f"<tr id='obs-{row['id']}'><td class='mono'>{html.escape(row['movement_ts_iso'])}</td>"
                            f"<td>{html.escape(row['headcode'])}</td>"
                            f"<td>{html.escape(row['from_berth'])}</td><td>{html.escape(row['to_berth'])}</td>"
                            f"<td class='mono'>{html.escape(row['address'])}</td><td>{row['weight']:.3f}</td>"
                            f"<td><a href='/td-decode-lab?view=bit&area={html.escape(row['td_area'])}&address={html.escape(row['address'])}&byte_offset={row['byte_offset']}&bit={row['bit']}#bit-detail'>{html.escape(bit_name)}</a></td>"
                            f"<td class='mono dim wrap'>{html.escape(row['evidence_json'])}</td></tr>"
                        )
                    body.append("</table>")
                else:
                    body.append("<p><i>No berth observations found for the selected berth.</i></p>")

        if page > 1:
            prev_params = {k: v for k, v in request.args.items() if k != "page"}
            prev_params["page"] = str(page - 1)
            body.append(f"<p><a href='/td-decode-lab?{urlencode(prev_params)}'>← Previous</a></p>")
        next_params = {k: v for k, v in request.args.items() if k != "page"}
        next_params["page"] = str(page + 1)
        body.append(f"<p><a href='/td-decode-lab?{urlencode(next_params)}'>Next →</a></p>")
        return render_page("TD Decode Lab - NR RailHub", body, active="td-decode-lab")

    @app.get("/rtt")
    def rtt_location():
        code = request.args.get("code", "").strip().upper()
        time_from = request.args.get("time_from", "").strip()
        window = request.args.get("window", "60").strip()
        body = [
            "<h2>Realtime Trains location lookup</h2>",
            "<p>Search by CRS or TIPLOC to find service UIDs and headcodes. "
            "RTT service identities are not TRUST train IDs.</p>",
            "<form method='get' class='card form-inline'>"
            f"<label>Location code <input name='code' maxlength='16' required value='{html.escape(code)}'></label> "
            f"<label>From (local time) <input type='datetime-local' name='time_from' value='{html.escape(time_from)}'></label> "
            f"<label>Window in minutes <input type='number' name='window' min='1' max='1439' value='{html.escape(window)}'></label> "
            "<button type='submit'>Search</button></form>",
        ]
        if not request.args:
            return render_page("Realtime Trains - NR RailHub", body, active="rtt")

        try:
            if not code or len(code) > 16 or not code.isascii() or not code.isalnum():
                raise ValueError("Enter a valid CRS or TIPLOC location code.")
            if time_from:
                if "T" not in time_from:
                    raise ValueError("Enter a date and local time.")
                parsed_time = datetime.fromisoformat(time_from)
                if parsed_time.tzinfo is not None:
                    raise ValueError("Enter a local time without a timezone.")
            if not window.isascii() or not window.isdigit() or not 1 <= int(window) <= 1439:
                raise ValueError("The time window must be between 1 and 1439 minutes.")
        except ValueError as exc:
            body.append(f"<p>{html.escape(str(exc))}</p>")
            return render_page("Realtime Trains - NR RailHub", body, active="rtt"), 400

        try:
            config = load_yaml_config()
            config_token = config.get("rtt_token", config.get("rtt-token"))
            result = lookup_location(code, time_from, int(window), config_token)
        except RTTError as exc:
            body.append(f"<p>{html.escape(str(exc))}</p>")
            return render_page("Realtime Trains - NR RailHub", body, active="rtt"), 502

        status = result.get("systemStatus")
        if isinstance(status, dict):
            for key, label in (("realtimeNetworkRail", "Network Rail feed"), ("rttCore", "RTT core")):
                if status.get(key) and status[key] != "OK":
                    body.append(f"<p>{label}: {html.escape(str(status[key]))}</p>")

        def display(value):
            return html.escape(str(value)) if value is not None else ""

        def places(service, key):
            entries = service.get(key)
            if not isinstance(entries, list):
                return ""
            return ", ".join(
                display(entry.get("location", {}).get("description"))
                for entry in entries
                if isinstance(entry, dict) and isinstance(entry.get("location"), dict)
            )

        body.append("<p>Times include the offset supplied by RTT. TRUST links search local state by headcode and may include other services.</p>")
        body.append("<table><tr><th>Headcode</th><th>UID</th><th>Origin date</th>"
                    "<th>Origin</th><th>Destination</th><th>Activity</th>"
                    "<th>Scheduled</th><th>Actual / forecast</th><th>RTT service identity</th></tr>")
        for service in result["services"]:
            metadata = service.get("scheduleMetadata") or {}
            temporal = service.get("temporalData") or {}
            headcode = metadata.get("trainReportingIdentity") or ""
            activity = next((name for name in ("departure", "arrival", "pass")
                             if isinstance(temporal.get(name), dict)), "")
            times = temporal.get(activity, {})
            scheduled = times.get("scheduleAdvertised") or times.get("scheduleInternal")
            realtime = times.get("realtimeActual") or times.get("realtimeForecast") or times.get("realtimeEstimate")
            realtime_label = ("Actual" if times.get("realtimeActual") else
                              "Forecast" if times.get("realtimeForecast") else
                              "Estimate" if times.get("realtimeEstimate") else "")
            if times.get("isCancelled") or temporal.get("displayAs") == "CANCELLED":
                realtime_label = "Cancelled"
            elif times.get("realtimeNoReport") and not realtime:
                realtime_label = "No report"
            headcode_cell = display(headcode)
            if headcode:
                url = "/trust?" + urlencode({"headcode": headcode, "view": "state"})
                headcode_cell = f"<a href='{html.escape(url)}'>{headcode_cell}</a>"
            body.append(
                f"<tr><td>{headcode_cell}</td><td>{display(metadata.get('identity'))}</td>"
                f"<td>{display(metadata.get('departureDate'))}</td><td>{places(service, 'origin')}</td>"
                f"<td>{places(service, 'destination')}</td><td>{display(activity)}</td>"
                f"<td>{display(scheduled)}</td><td>{display(realtime_label)} {display(realtime)}</td>"
                f"<td>{display(metadata.get('uniqueIdentity'))}</td></tr>"
            )
        body.append("</table>")
        if not result["services"]:
            body.append("<p>No services found for this location and time window.</p>")
        return render_page("Realtime Trains - NR RailHub", body, active="rtt")

    @app.get("/trust")
    def trust():
        """Display current TRUST state and recent TRUST messages."""
        # Get filter parameters
        train_id = request.args.get("train_id", "").strip()
        headcode = request.args.get("headcode", "").strip()
        view = request.args.get("view", "state").strip()  # 'state' or 'messages'
        
        # Additional filter parameters
        event_type = request.args.get("event_type", "").strip()
        stanox = request.args.get("stanox", "").strip()
        platform = request.args.get("platform", "").strip()
        variation_status = request.args.get("variation_status", "").strip()
        location = request.args.get("location", "").strip()
        
        # Get sort parameters
        sort_by = request.args.get("sort", "time").strip()
        sort_order = request.args.get("order", "desc").strip().lower()
        if sort_order not in ["asc", "desc"]:
            sort_order = "desc"
        
        # Load TOC filter from config
        config_data = load_yaml_config()
        toc_filter = config_data.get('toc_filter', [])
        if not isinstance(toc_filter, list):
            toc_filter = []
        
        body = []
        
        if view == "messages":
            # Show trust_messages history
            body.append("<h2>TRUST Messages History</h2>")
            body.append(_tabs(("Current state", "/trust?view=state", False), ("Message history", "/trust?view=messages", True)))
            
            sql = """SELECT tm.id, tm.train_id, tm.actual_timestamp_ms, tm.event_type, tm.reporting_stanox, 
                     tm.toc_id AS msg_toc_id, tm.toc_code AS canonical_toc_code, tr.toc_name, 
                     tm.timetable_variation, tm.variation_status, tm.platform, tm.created_at_utc 
                     FROM trust_messages tm 
                     LEFT JOIN toc_reference tr ON tm.toc_code = tr.toc_code 
                     WHERE 1=1"""
            params = []
            
            if train_id:
                sql += " AND tm.train_id=?"
                params.append(train_id)
            if headcode:
                # Note: trust_messages doesn't have a separate headcode column,
                # but train_id often contains the headcode, so we search within it
                sql += " AND tm.train_id LIKE ?"
                params.append(f"%{headcode}%")
            if event_type:
                sql += " AND tm.event_type=?"
                params.append(event_type)
            if stanox:
                sql += " AND tm.reporting_stanox=?"
                params.append(stanox)
            if platform:
                sql += " AND tm.platform=?"
                params.append(platform)
            if variation_status:
                sql += " AND tm.variation_status=?"
                params.append(variation_status)
            
            # Apply TOC filter if configured (filter on canonical toc_code)
            if toc_filter:
                placeholders = ','.join('?' * len(toc_filter))
                sql += f" AND tm.toc_code IN ({placeholders})"
                params.extend(toc_filter)
            
            # Map sort column names to database columns
            sort_columns = {
                "id": "tm.id",
                "train_id": "tm.train_id",
                "time": "tm.actual_timestamp_ms",
                "event_type": "tm.event_type",
                "stanox": "tm.reporting_stanox",
                "toc": "tr.toc_name",
                "variation": "tm.timetable_variation",
                "status": "tm.variation_status",
                "platform": "tm.platform",
            }
            
            # Validate and apply sorting
            if sort_by in sort_columns:
                order_clause = f" ORDER BY {sort_columns[sort_by]} {sort_order.upper()}"
            else:
                order_clause = " ORDER BY tm.actual_timestamp_ms DESC"
            
            sql += order_clause + " LIMIT 500"
            
            try:
                rows = q(sql, params)
                
                # Helper function to build sort URL with current filters
                def sort_url(column: str) -> str:
                    """Build URL for column sorting while preserving filters."""
                    params = {"view": "messages"}
                    if train_id:
                        params['train_id'] = train_id
                    if headcode:
                        params['headcode'] = headcode
                    if event_type:
                        params['event_type'] = event_type
                    if stanox:
                        params['stanox'] = stanox
                    if platform:
                        params['platform'] = platform
                    if variation_status:
                        params['variation_status'] = variation_status
                    params['sort'] = column
                    # Toggle order if already sorting by this column
                    if sort_by == column:
                        params['order'] = 'asc' if sort_order == 'desc' else 'desc'
                    else:
                        # Default to desc for time/id, asc for others
                        params['order'] = 'desc' if column in ['time', 'id', 'variation'] else 'asc'
                    return f"/trust?{urlencode(params)}"
                
                def sort_indicator(column: str) -> str:
                    """Return sort indicator (arrow) if this column is currently sorted."""
                    if sort_by == column:
                        return " ▼" if sort_order == 'desc' else " ▲"
                    return ""
                
                # Filter form
                body.append("<h3>Filters</h3>")
                body.append("""
                    <form method='get' class='card'>
                        <input type='hidden' name='view' value='messages'>
                        <div class='form-grid'>
                            <div>
                                <label>Train ID:</label>
                                <input type='text' name='train_id' value='""" + html.escape(train_id) + """' placeholder='e.g. 123A45678'>
                            </div>
                            <div>
                                <label>Headcode:</label>
                                <input type='text' name='headcode' value='""" + html.escape(headcode) + """' placeholder='e.g. 2C90'>
                            </div>
                            <div>
                                <label>Event Type:</label>
                                <input type='text' name='event_type' value='""" + html.escape(event_type) + """' placeholder='e.g. ARRIVAL'>
                            </div>
                            <div>
                                <label>STANOX:</label>
                                <input type='text' name='stanox' value='""" + html.escape(stanox) + """' placeholder='e.g. 87701'>
                            </div>
                            <div>
                                <label>Platform:</label>
                                <input type='text' name='platform' value='""" + html.escape(platform) + """' placeholder='e.g. 2'>
                            </div>
                            <div>
                                <label>Variation Status:</label>
                                <input type='text' name='variation_status' value='""" + html.escape(variation_status) + """' placeholder='e.g. LATE'>
                            </div>
                        </div>
                        <div class='form-actions'>
                            <button type='submit'>Apply Filters</button>
                            <a href='/trust?view=messages' class='button outline'>Clear Filters</a>
                        </div>
                    </form>
                """)
                
                if rows:
                    body.append(f"<p class='dim'>Showing {len(rows)} message(s)</p>")
                    body.append("<table>")
                    body.append("<tr>")
                    body.append(f"<th><a href='{sort_url('id')}'>ID{sort_indicator('id')}</a></th>")
                    body.append(f"<th><a href='{sort_url('train_id')}'>Train ID{sort_indicator('train_id')}</a></th>")
                    body.append(f"<th><a href='{sort_url('time')}'>Timestamp{sort_indicator('time')}</a></th>")
                    body.append(f"<th><a href='{sort_url('event_type')}'>Event Type{sort_indicator('event_type')}</a></th>")
                    body.append(f"<th><a href='{sort_url('stanox')}'>STANOX{sort_indicator('stanox')}</a></th>")
                    body.append(f"<th><a href='{sort_url('toc')}'>TOC{sort_indicator('toc')}</a></th>")
                    body.append(f"<th><a href='{sort_url('variation')}'>Variation (min){sort_indicator('variation')}</a></th>")
                    body.append(f"<th><a href='{sort_url('status')}'>Status{sort_indicator('status')}</a></th>")
                    body.append(f"<th><a href='{sort_url('platform')}'>Platform{sort_indicator('platform')}</a></th>")
                    body.append("<th>Created</th>")
                    body.append("</tr>")
                    for r in rows:
                        ts = datetime.fromtimestamp(r['actual_timestamp_ms'] / 1000.0).strftime('%Y-%m-%d %H:%M:%S') if r['actual_timestamp_ms'] else ''
                        variation = r['timetable_variation'] if r['timetable_variation'] is not None else ''
                        # Display TOC name (from canonical join), fallback to canonical code, then raw message code
                        toc_display_text = r['toc_name'] if r['toc_name'] else (r['canonical_toc_code'] or r['msg_toc_id'] or '')
                        toc_tooltip = r['msg_toc_id'] or ''
                        body.append(
                            f"<tr>"
                            f"<td>{r['id']}</td>"
                            f"<td class='mono'>{r['train_id']}</td>"
                            f"<td class='mono'>{ts}</td>"
                            f"<td>{r['event_type'] or ''}</td>"
                            f"<td>{r['reporting_stanox'] or ''}</td>"
                            f"<td title='Raw: {toc_tooltip}'>{toc_display_text}</td>"
                            f"<td>{variation}</td>"
                            f"<td>{r['variation_status'] or ''}</td>"
                            f"<td>{r['platform'] or ''}</td>"
                            f"<td class='mono dim'>{r['created_at_utc'][:19] if r['created_at_utc'] else ''}</td>"
                            f"</tr>"
                        )
                    body.append("</table>")
                else:
                    body.append("<p><i>No TRUST messages found</i></p>")
            except Exception as e:
                logger.error(f"Web dashboard: Error querying trust_messages: {e}")
                body.append(f"<p><i>Error querying trust_messages: {e}</i></p>")
        else:
            # Show trust_state (current state)
            body.append("<h2>TRUST Current State</h2>")
            body.append(_tabs(("Current state", "/trust?view=state", True), ("Message history", "/trust?view=messages", False)))
            
            sql = """SELECT ts.train_id, ts.headcode, ts.uid, ts.toc_id, tr.toc_name, 
                     ts.last_event_time, ts.last_location, ts.last_delay_min 
                     FROM trust_state ts 
                     LEFT JOIN toc_reference tr ON ts.toc_id = tr.toc_code 
                     WHERE 1=1"""
            params = []
            
            if train_id:
                sql += " AND ts.train_id=?"
                params.append(train_id)
            if headcode:
                sql += " AND ts.headcode=?"
                params.append(headcode)
            if location:
                sql += " AND ts.last_location LIKE ?"
                params.append(f"%{location}%")
            
            # Apply TOC filter if configured
            if toc_filter:
                placeholders = ','.join('?' * len(toc_filter))
                sql += f" AND ts.toc_id IN ({placeholders})"
                params.extend(toc_filter)
            
            # Map sort column names to database columns
            sort_columns = {
                "train_id": "ts.train_id",
                "headcode": "ts.headcode",
                "uid": "ts.uid",
                "toc": "tr.toc_name",
                "time": "ts.last_event_time",
                "location": "ts.last_location",
                "delay": "ts.last_delay_min",
            }
            
            # Validate and apply sorting
            if sort_by in sort_columns:
                order_clause = f" ORDER BY {sort_columns[sort_by]} {sort_order.upper()}"
            else:
                order_clause = " ORDER BY ts.last_event_time DESC"
            
            sql += order_clause + " LIMIT 500"
            
            try:
                rows = q(sql, params)
                
                # Helper function to build sort URL with current filters
                def sort_url(column: str) -> str:
                    """Build URL for column sorting while preserving filters."""
                    params = {"view": "state"}
                    if train_id:
                        params['train_id'] = train_id
                    if headcode:
                        params['headcode'] = headcode
                    if location:
                        params['location'] = location
                    params['sort'] = column
                    # Toggle order if already sorting by this column
                    if sort_by == column:
                        params['order'] = 'asc' if sort_order == 'desc' else 'desc'
                    else:
                        # Default to desc for time/delay, asc for others
                        params['order'] = 'desc' if column in ['time', 'delay'] else 'asc'
                    return f"/trust?{urlencode(params)}"
                
                def sort_indicator(column: str) -> str:
                    """Return sort indicator (arrow) if this column is currently sorted."""
                    if sort_by == column:
                        return " ▼" if sort_order == 'desc' else " ▲"
                    return ""
                
                # Filter form
                body.append("<h3>Filters</h3>")
                body.append("""
                    <form method='get' class='card'>
                        <input type='hidden' name='view' value='state'>
                        <div class='form-grid'>
                            <div>
                                <label>Train ID:</label>
                                <input type='text' name='train_id' value='""" + html.escape(train_id) + """' placeholder='e.g. 123A45678'>
                            </div>
                            <div>
                                <label>Headcode:</label>
                                <input type='text' name='headcode' value='""" + html.escape(headcode) + """' placeholder='e.g. 2C90'>
                            </div>
                            <div>
                                <label>Location:</label>
                                <input type='text' name='location' value='""" + html.escape(location) + """' placeholder='e.g. Clapham'>
                            </div>
                        </div>
                        <div class='form-actions'>
                            <button type='submit'>Apply Filters</button>
                            <a href='/trust?view=state' class='button outline'>Clear Filters</a>
                        </div>
                    </form>
                """)
                
                if rows:
                    body.append(f"<p class='dim'>Showing {len(rows)} train(s)</p>")
                    body.append("<table>")
                    body.append("<tr>")
                    body.append(f"<th><a href='{sort_url('train_id')}'>Train ID{sort_indicator('train_id')}</a></th>")
                    body.append(f"<th><a href='{sort_url('headcode')}'>Headcode{sort_indicator('headcode')}</a></th>")
                    body.append(f"<th><a href='{sort_url('uid')}'>UID{sort_indicator('uid')}</a></th>")
                    body.append(f"<th><a href='{sort_url('toc')}'>TOC{sort_indicator('toc')}</a></th>")
                    body.append(f"<th><a href='{sort_url('time')}'>Last Event Time{sort_indicator('time')}</a></th>")
                    body.append(f"<th><a href='{sort_url('location')}'>Last Location{sort_indicator('location')}</a></th>")
                    body.append(f"<th><a href='{sort_url('delay')}'>Delay (min){sort_indicator('delay')}</a></th>")
                    body.append("<th>Actions</th>")
                    body.append("</tr>")
                    for r in rows:
                        delay_display = f"{r['last_delay_min']}" if r['last_delay_min'] is not None else 'N/A'
                        # Display TOC name with code in tooltip
                        toc_display = r['toc_name'] if r['toc_name'] else (r['toc_id'] or '')
                        toc_code = r['toc_id'] or ''
                        body.append(
                            f"<tr>"
                            f"<td class='mono'>{r['train_id']}</td>"
                            f"<td><b>{r['headcode'] or ''}</b></td>"
                            f"<td class='mono'>{r['uid'] or ''}</td>"
                            f"<td title='{toc_code}'>{toc_display}</td>"
                            f"<td class='mono'>{r['last_event_time'] or ''}</td>"
                            f"<td>{r['last_location'] or ''}</td>"
                            f"<td>{delay_display}</td>"
                            f"<td><a href='/trust?view=messages&train_id={r['train_id']}'>View Messages</a></td>"
                            f"</tr>"
                        )
                    body.append("</table>")
                else:
                    body.append("<p><i>No TRUST state data found</i></p>")
            except Exception as e:
                logger.error(f"Web dashboard: Error querying trust_state: {e}")
                body.append(f"<p><i>Error querying trust_state: {e}</i></p>")
        
        return render_page("TRUST - NR RailHub", body, active="trust")

    @app.get("/vstp")
    def vstp():
        """Display VSTP schedules with filtering, sorting, and pagination."""
        # Get filter parameters
        uid = request.args.get("uid", "").strip()
        headcode = request.args.get("headcode", "").strip()
        status = request.args.get("status", "").strip()
        category = request.args.get("category", "").strip()
        start_date_from = request.args.get("start_date_from", "").strip()
        start_date_to = request.args.get("start_date_to", "").strip()
        
        # Get sorting parameters
        sort_by = request.args.get("sort_by", "created_at_utc").strip()
        sort_dir = request.args.get("sort_dir", "DESC").strip().upper()
        if sort_dir not in ["ASC", "DESC"]:
            sort_dir = "DESC"
        
        # Validate sort_by to prevent SQL injection
        valid_sort_columns = ["uid", "schedule_start_date", "schedule_end_date", "transaction_type", 
                              "train_status", "created_at_utc", "CIF_train_category"]
        if sort_by not in valid_sort_columns:
            sort_by = "created_at_utc"
        
        # Pagination
        try:
            page = max(1, int(request.args.get("page", "1")))
        except ValueError:
            page = 1
        per_page = 50
        offset = (page - 1) * per_page
        
        view = request.args.get("view", "schedules").strip()  # 'schedules' or 'state'
        
        body = []
        
        if view == "state":
            # Show vstp_state (simplified view)
            body.append("<h2>VSTP State Summary</h2>")
            body.append(_tabs(("State summary", "/vstp?view=state", True), ("Detailed schedules", "/vstp?view=schedules", False)))
            
            sql = "SELECT uid, headcode, start_date, end_date FROM vstp_state WHERE 1=1"
            params = []
            
            if uid:
                sql += " AND uid=?"
                params.append(uid)
            if headcode:
                sql += " AND headcode=?"
                params.append(headcode)
            
            sql += " ORDER BY start_date DESC LIMIT 500"
            
            try:
                rows = q(sql, params)
                if rows:
                    body.append(f"<p class='dim'>Showing {len(rows)} schedule(s)</p>")
                    body.append("<table>")
                    body.append("<tr><th>UID</th><th>Headcode</th><th>Start Date</th><th>End Date</th><th>Actions</th></tr>")
                    for r in rows:
                        body.append(
                            f"<tr>"
                            f"<td class='mono'>{r['uid']}</td>"
                            f"<td><b>{r['headcode'] or ''}</b></td>"
                            f"<td class='mono'>{r['start_date']}</td>"
                            f"<td class='mono'>{r['end_date'] or ''}</td>"
                            f"<td><a href='/vstp?view=schedules&uid={r['uid']}'>View Details</a></td>"
                            f"</tr>"
                        )
                    body.append("</table>")
                else:
                    body.append("<p><i>No VSTP state data found</i></p>")
            except Exception as e:
                logger.error(f"Web dashboard: Error querying vstp_state: {e}")
                body.append(f"<p><i>Error querying vstp_state: {e}</i></p>")
        else:
            # Show vstp_schedules with locations
            body.append("<h2>VSTP Schedules</h2>")
            body.append(_tabs(("State summary", "/vstp?view=state", False), ("Detailed schedules", "/vstp?view=schedules", True)))
            
            # Add filter form
            body.append("<div class='card'>")
            body.append("<form method='get' action='/vstp' class='form-grid'>")
            body.append(f"<input type='hidden' name='view' value='schedules'/>")
            body.append(f"<div><label>UID:</label><input type='text' name='uid' value='{html.escape(uid)}' placeholder='Schedule UID'/></div>")
            body.append(f"<div><label>Headcode:</label><input type='text' name='headcode' value='{html.escape(headcode)}' placeholder='Train headcode'/></div>")
            body.append(f"<div><label>Status:</label><input type='text' name='status' value='{html.escape(status)}' placeholder='Train status'/></div>")
            body.append(f"<div><label>Category:</label><input type='text' name='category' value='{html.escape(category)}' placeholder='Category'/></div>")
            body.append(f"<div><label>Start Date From:</label><input type='date' name='start_date_from' value='{html.escape(start_date_from)}'/></div>")
            body.append(f"<div><label>Start Date To:</label><input type='date' name='start_date_to' value='{html.escape(start_date_to)}'/></div>")
            body.append("<div class='full form-actions'><button type='submit'>Apply Filters</button>")
            body.append("<a href='/vstp?view=schedules' class='button outline'>Clear Filters</a></div>")
            body.append("</form></div>")
            
            sql = """SELECT uid, schedule_start_date, schedule_end_date, transaction_type, 
                     train_status, signalling_id, CIF_train_service_code, CIF_train_category, 
                     CIF_power_type, sender_organisation, created_at_utc 
                     FROM vstp_schedules WHERE 1=1"""
            params = []
            
            if uid:
                sql += " AND uid=?"
                params.append(uid)
            if headcode:
                # Note: VSTP schedules don't have headcode field directly, but we can filter by UID pattern
                sql += " AND uid LIKE ?"
                params.append(f"%{headcode}%")
            if status:
                sql += " AND train_status LIKE ?"
                params.append(f"%{status}%")
            if category:
                sql += " AND CIF_train_category LIKE ?"
                params.append(f"%{category}%")
            if start_date_from:
                sql += " AND schedule_start_date >= ?"
                params.append(start_date_from)
            if start_date_to:
                sql += " AND schedule_start_date <= ?"
                params.append(start_date_to)
            
            # Get total count for pagination
            count_sql = f"SELECT COUNT(*) as total FROM ({sql})"
            total_count = q(count_sql, params)[0]['total']
            total_pages = (total_count + per_page - 1) // per_page
            
            sql += f" ORDER BY {sort_by} {sort_dir} LIMIT ? OFFSET ?"
            params.extend([per_page, offset])
            
            try:
                rows = q(sql, params)
                if rows:
                    body.append(f"<p class='dim'>Showing {len(rows)} of {total_count} schedule(s) (Page {page} of {total_pages}). Click UID to see locations.</p>")
                    
                    # Add sorting helper function
                    def sort_link(column, label):
                        # Preserve all current query params
                        params_dict = {
                            'view': 'schedules',
                            'uid': uid,
                            'headcode': headcode,
                            'status': status,
                            'category': category,
                            'start_date_from': start_date_from,
                            'start_date_to': start_date_to,
                            'page': str(page),
                            'sort_by': column,
                            'sort_dir': 'ASC' if sort_by == column and sort_dir == 'DESC' else 'DESC'
                        }
                        # Remove empty params
                        params_dict = {k: v for k, v in params_dict.items() if v}
                        arrow = ""
                        if sort_by == column:
                            arrow = " ↓" if sort_dir == "DESC" else " ↑"
                        return f"<a href='/vstp?{urlencode(params_dict)}'>{label}{arrow}</a>"
                    
                    body.append("<table>")
                    body.append(f"<tr><th>{sort_link('uid', 'UID')}</th><th>{sort_link('schedule_start_date', 'Start Date')}</th><th>{sort_link('schedule_end_date', 'End Date')}</th><th>{sort_link('transaction_type', 'Type')}</th><th>{sort_link('train_status', 'Status')}</th><th>Signalling ID</th><th>Service Code</th><th>{sort_link('CIF_train_category', 'Category')}</th><th>Power</th><th>{sort_link('created_at_utc', 'Created')}</th></tr>")
                    for r in rows:
                        # Create a detail link with all current filters
                        detail_params = {k: v for k, v in request.args.items() if k not in ['page', 'detail']}
                        detail_params['detail'] = '1'
                        detail_params['uid'] = r['uid']
                        detail_url = f"/vstp?{urlencode(detail_params)}"
                        body.append(
                            f"<tr>"
                            f"<td><a href='{detail_url}'><b>{r['uid']}</b></a></td>"
                            f"<td class='mono'>{r['schedule_start_date']}</td>"
                            f"<td class='mono'>{r['schedule_end_date'] or ''}</td>"
                            f"<td>{r['transaction_type'] or ''}</td>"
                            f"<td>{r['train_status'] or ''}</td>"
                            f"<td class='mono'>{r['signalling_id'] or ''}</td>"
                            f"<td>{r['CIF_train_service_code'] or ''}</td>"
                            f"<td>{r['CIF_train_category'] or ''}</td>"
                            f"<td>{r['CIF_power_type'] or ''}</td>"
                            f"<td class='mono dim'>{r['created_at_utc'][:19] if r['created_at_utc'] else ''}</td>"
                            f"</tr>"
                        )
                    body.append("</table>")
                    
                    # Add pagination controls
                    if total_pages > 1:
                        body.append("<div class='pagination'>")
                        # Preserve filter params in pagination
                        page_params = {k: v for k, v in request.args.items() if k != 'page'}
                        
                        if page > 1:
                            page_params['page'] = str(page - 1)
                            body.append(f"<a href='/vstp?{urlencode(page_params)}' class='button outline sm'>← Previous</a>")
                        
                        # Show page numbers
                        start_page = max(1, page - 2)
                        end_page = min(total_pages, page + 2)
                        
                        for p in range(start_page, end_page + 1):
                            if p == page:
                                body.append(f"<span class='button sm' aria-current='page'>{p}</span>")
                            else:
                                page_params['page'] = str(p)
                                body.append(f"<a href='/vstp?{urlencode(page_params)}' class='button outline sm'>{p}</a>")
                        
                        if page < total_pages:
                            page_params['page'] = str(page + 1)
                            body.append(f"<a href='/vstp?{urlencode(page_params)}' class='button outline sm'>Next →</a>")
                        
                        body.append("</div>")
                    
                    # If detail is requested, show locations for the selected schedule
                    if uid and request.args.get("detail"):
                        body.append(f"<h3>Locations for Schedule {uid}</h3>")
                        # Get schedule_start_date from the schedule row first
                        schedule_row = q("SELECT schedule_start_date FROM vstp_schedules WHERE uid=? ORDER BY created_at_utc DESC LIMIT 1", (uid,))
                        if schedule_row:
                            schedule_start_date = schedule_row[0]['schedule_start_date']
                            loc_sql = """SELECT tiploc, scheduled_pass_time, scheduled_departure_time, 
                                         scheduled_arrival_time, public_departure_time, public_arrival_time,
                                         CIF_pathing_allowance, CIF_activity, CIF_line
                                         FROM vstp_schedule_locations 
                                         WHERE uid=? AND schedule_start_date=?
                                         ORDER BY segment_index, location_index"""
                            loc_rows = q(loc_sql, (uid, schedule_start_date))
                            
                            if loc_rows:
                                body.append("<table>")
                                body.append("<tr><th>TIPLOC</th><th>Pass Time</th><th>Departure</th><th>Arrival</th><th>Public Dep</th><th>Public Arr</th><th>Pathing</th><th>Activity</th><th>Line</th></tr>")
                                for loc in loc_rows:
                                    body.append(
                                        f"<tr>"
                                        f"<td class='mono'>{loc['tiploc'] or ''}</td>"
                                        f"<td class='mono'>{loc['scheduled_pass_time'] or ''}</td>"
                                        f"<td class='mono'>{loc['scheduled_departure_time'] or ''}</td>"
                                        f"<td class='mono'>{loc['scheduled_arrival_time'] or ''}</td>"
                                        f"<td class='mono'>{loc['public_departure_time'] or ''}</td>"
                                        f"<td class='mono'>{loc['public_arrival_time'] or ''}</td>"
                                        f"<td>{loc['CIF_pathing_allowance'] or ''}</td>"
                                        f"<td>{loc['CIF_activity'] or ''}</td>"
                                        f"<td>{loc['CIF_line'] or ''}</td>"
                                        f"</tr>"
                                    )
                                body.append("</table>")
                            else:
                                body.append("<p><i>No locations found for this schedule</i></p>")
                        else:
                            body.append("<p><i>Schedule not found</i></p>")
                else:
                    body.append("<p><i>No VSTP schedules found</i></p>")
            except Exception as e:
                logger.error(f"Web dashboard: Error querying vstp_schedules: {e}")
                body.append(f"<p><i>Error querying vstp_schedules: {e}</i></p>")
        
        return render_page("VSTP - NR RailHub", body, active="vstp")

    @app.get("/cif")
    def cif():
        """Display CIF schedules with filtering, sorting, and pagination."""
        # Get filter parameters
        uid = request.args.get("uid", "").strip()
        headcode = request.args.get("headcode", "").strip()
        toc_code = request.args.get("toc_code", "").strip()
        status = request.args.get("status", "").strip()
        category = request.args.get("category", "").strip()
        start_date_from = request.args.get("start_date_from", "").strip()
        start_date_to = request.args.get("start_date_to", "").strip()
        
        # Get sorting parameters
        sort_by = request.args.get("sort_by", "created_at_utc").strip()
        sort_dir = request.args.get("sort_dir", "DESC").strip().upper()
        if sort_dir not in ["ASC", "DESC"]:
            sort_dir = "DESC"
        
        # Validate sort_by to prevent SQL injection
        valid_sort_columns = ["uid", "schedule_start_date", "schedule_end_date", "toc_code",
                              "transaction_type", "train_status", "created_at_utc", "CIF_train_category",
                              "CIF_headcode"]
        if sort_by not in valid_sort_columns:
            sort_by = "created_at_utc"
        
        # Pagination
        try:
            page = max(1, int(request.args.get("page", "1")))
        except ValueError:
            page = 1
        per_page = 50
        offset = (page - 1) * per_page
        
        body = []
        body.append("<h2>CIF Schedules</h2>")
        body.append("<p>Schedules loaded from daily Train Operating Company (TOC) downloads.</p>")
        
        # Add filter form
        body.append("<div class='card'>")
        body.append("<form method='get' action='/cif' class='form-grid'>")
        body.append(f"<div><label>UID:</label><input type='text' name='uid' value='{html.escape(uid)}' placeholder='Schedule UID'/></div>")
        body.append(f"<div><label>Headcode:</label><input type='text' name='headcode' value='{html.escape(headcode)}' placeholder='Train headcode'/></div>")
        body.append(f"<div><label>TOC Code:</label><input type='text' name='toc_code' value='{html.escape(toc_code)}' placeholder='TOC code'/></div>")
        body.append(f"<div><label>Status:</label><input type='text' name='status' value='{html.escape(status)}' placeholder='Train status'/></div>")
        body.append(f"<div><label>Category:</label><input type='text' name='category' value='{html.escape(category)}' placeholder='Category'/></div>")
        body.append(f"<div><label>Start Date From:</label><input type='date' name='start_date_from' value='{html.escape(start_date_from)}'/></div>")
        body.append(f"<div><label>Start Date To:</label><input type='date' name='start_date_to' value='{html.escape(start_date_to)}'/></div>")
        body.append("<div class='full form-actions'><button type='submit'>Apply Filters</button>")
        body.append("<a href='/cif' class='button outline'>Clear Filters</a></div>")
        body.append("</form></div>")
        
        sql = """SELECT uid, schedule_start_date, schedule_end_date, toc_code, transaction_type, 
                 train_status, signalling_id, CIF_train_service_code, CIF_train_category, 
                 CIF_power_type, CIF_headcode, CIF_stp_indicator, created_at_utc 
                 FROM cif_schedules WHERE 1=1"""
        params = []
        
        if uid:
            sql += " AND uid=?"
            params.append(uid)
        if headcode:
            sql += " AND CIF_headcode LIKE ?"
            params.append(f"%{headcode}%")
        if toc_code:
            sql += " AND toc_code=?"
            params.append(toc_code)
        if status:
            sql += " AND train_status LIKE ?"
            params.append(f"%{status}%")
        if category:
            sql += " AND CIF_train_category LIKE ?"
            params.append(f"%{category}%")
        if start_date_from:
            sql += " AND schedule_start_date >= ?"
            params.append(start_date_from)
        if start_date_to:
            sql += " AND schedule_start_date <= ?"
            params.append(start_date_to)
        
        # Get total count for pagination
        count_sql = f"SELECT COUNT(*) as total FROM ({sql})"
        try:
            total_count = q(count_sql, params)[0]['total']
        except Exception as e:
            logger.error(f"Web dashboard: Error counting cif_schedules: {e}")
            total_count = 0
        
        total_pages = (total_count + per_page - 1) // per_page if total_count > 0 else 1
        
        sql += f" ORDER BY {sort_by} {sort_dir} LIMIT ? OFFSET ?"
        params.extend([per_page, offset])
        
        try:
            rows = q(sql, params)
            if rows:
                body.append(f"<p class='dim'>Showing {len(rows)} of {total_count} schedule(s) (Page {page} of {total_pages}). Click UID to see locations.</p>")
                
                # Add sorting helper function
                def sort_link(column, label):
                    # Preserve all current query params
                    params_dict = {
                        'uid': uid,
                        'headcode': headcode,
                        'toc_code': toc_code,
                        'status': status,
                        'category': category,
                        'start_date_from': start_date_from,
                        'start_date_to': start_date_to,
                        'page': str(page),
                        'sort_by': column,
                        'sort_dir': 'ASC' if sort_by == column and sort_dir == 'DESC' else 'DESC'
                    }
                    # Remove empty params
                    params_dict = {k: v for k, v in params_dict.items() if v}
                    arrow = ""
                    if sort_by == column:
                        arrow = " ↓" if sort_dir == "DESC" else " ↑"
                    return f"<a href='/cif?{urlencode(params_dict)}'>{label}{arrow}</a>"
                
                body.append("<table>")
                body.append(f"<tr><th>{sort_link('uid', 'UID')}</th><th>{sort_link('CIF_headcode', 'Headcode')}</th><th>{sort_link('toc_code', 'TOC')}</th><th>{sort_link('schedule_start_date', 'Start Date')}</th><th>{sort_link('schedule_end_date', 'End Date')}</th><th>{sort_link('transaction_type', 'Type')}</th><th>{sort_link('train_status', 'Status')}</th><th>{sort_link('CIF_train_category', 'Category')}</th><th>Power</th><th>STP</th><th>{sort_link('created_at_utc', 'Created')}</th></tr>")
                for r in rows:
                    # Create a detail link with all current filters
                    detail_params = {k: v for k, v in request.args.items() if k not in ['page', 'detail']}
                    detail_params['detail'] = '1'
                    detail_params['uid'] = r['uid']
                    detail_url = f"/cif?{urlencode(detail_params)}"
                    body.append(
                        f"<tr>"
                        f"<td><a href='{detail_url}'><b>{r['uid']}</b></a></td>"
                        f"<td class='mono'><b>{r['CIF_headcode'] or ''}</b></td>"
                        f"<td class='mono'>{r['toc_code'] or ''}</td>"
                        f"<td class='mono'>{r['schedule_start_date']}</td>"
                        f"<td class='mono'>{r['schedule_end_date'] or ''}</td>"
                        f"<td>{r['transaction_type'] or ''}</td>"
                        f"<td>{r['train_status'] or ''}</td>"
                        f"<td>{r['CIF_train_category'] or ''}</td>"
                        f"<td>{r['CIF_power_type'] or ''}</td>"
                        f"<td>{r['CIF_stp_indicator'] or ''}</td>"
                        f"<td class='mono dim'>{r['created_at_utc'][:19] if r['created_at_utc'] else ''}</td>"
                        f"</tr>"
                    )
                body.append("</table>")
                
                # Add pagination controls
                if total_pages > 1:
                    body.append("<div class='pagination'>")
                    # Preserve filter params in pagination
                    page_params = {k: v for k, v in request.args.items() if k != 'page'}
                    
                    if page > 1:
                        page_params['page'] = str(page - 1)
                        body.append(f"<a href='/cif?{urlencode(page_params)}' class='button outline sm'>← Previous</a>")
                    
                    # Show page numbers
                    start_page = max(1, page - 2)
                    end_page = min(total_pages, page + 2)
                    
                    for p in range(start_page, end_page + 1):
                        if p == page:
                            body.append(f"<span class='button sm' aria-current='page'>{p}</span>")
                        else:
                            page_params['page'] = str(p)
                            body.append(f"<a href='/cif?{urlencode(page_params)}' class='button outline sm'>{p}</a>")
                    
                    if page < total_pages:
                        page_params['page'] = str(page + 1)
                        body.append(f"<a href='/cif?{urlencode(page_params)}' class='button outline sm'>Next →</a>")
                    
                    body.append("</div>")
                
                # If detail is requested, show locations for the selected schedule
                if uid and request.args.get("detail"):
                    body.append(f"<h3>Locations for Schedule {uid}</h3>")
                    # Get schedule_start_date and stp_indicator from the schedule row first
                    schedule_row = q("SELECT schedule_start_date, CIF_stp_indicator FROM cif_schedules WHERE uid=? ORDER BY created_at_utc DESC LIMIT 1", (uid,))
                    if schedule_row:
                        schedule_start_date = schedule_row[0]['schedule_start_date']
                        loc_sql = """SELECT tiploc, scheduled_pass_time, scheduled_departure_time, 
                                     scheduled_arrival_time, public_departure_time, public_arrival_time,
                                     platform, CIF_pathing_allowance, CIF_activity, CIF_line
                                     FROM cif_schedule_locations 
                                     WHERE uid=? AND schedule_start_date=?
                                     ORDER BY segment_index, location_index"""
                        loc_rows = q(loc_sql, (uid, schedule_start_date))
                        
                        if loc_rows:
                            body.append("<table>")
                            body.append("<tr><th>TIPLOC</th><th>Pass Time</th><th>Departure</th><th>Arrival</th><th>Public Dep</th><th>Public Arr</th><th>Platform</th><th>Pathing</th><th>Activity</th><th>Line</th></tr>")
                            for loc in loc_rows:
                                body.append(
                                    f"<tr>"
                                    f"<td class='mono'>{loc['tiploc'] or ''}</td>"
                                    f"<td class='mono'>{loc['scheduled_pass_time'] or ''}</td>"
                                    f"<td class='mono'>{loc['scheduled_departure_time'] or ''}</td>"
                                    f"<td class='mono'>{loc['scheduled_arrival_time'] or ''}</td>"
                                    f"<td class='mono'>{loc['public_departure_time'] or ''}</td>"
                                    f"<td class='mono'>{loc['public_arrival_time'] or ''}</td>"
                                    f"<td class='mono'>{loc['platform'] or ''}</td>"
                                    f"<td>{loc['CIF_pathing_allowance'] or ''}</td>"
                                    f"<td>{loc['CIF_activity'] or ''}</td>"
                                    f"<td>{loc['CIF_line'] or ''}</td>"
                                    f"</tr>"
                                )
                            body.append("</table>")
                        else:
                            body.append("<p><i>No locations found for this schedule</i></p>")
                    else:
                        body.append("<p><i>Schedule not found</i></p>")
            else:
                body.append("<p><i>No CIF schedules found. Schedules are loaded from daily TOC downloads. Check if the application has downloaded TOC schedules.</i></p>")
        except Exception as e:
            logger.error(f"Web dashboard: Error querying cif_schedules: {e}")
            body.append(f"<p><i>Error querying cif_schedules: {e}</i></p>")
        
        return render_page("CIF Schedules - NR RailHub", body, active="cif")

    @app.get("/tocs")
    def tocs():
        """Display Train Operating Company (TOC) reference data."""
        body = ["<h2>Train Operating Companies (TOCs)</h2>"]
        body.append("<p>Reference data for UK train operating companies. TOC codes are used in TRUST messages.</p>")
        
        try:
            rows = q("SELECT toc_name, toc_code, business_code, sector_code, atoc_code, sector, updated_at_utc FROM toc_reference ORDER BY toc_name")
            if rows:
                body.append(f"<p class='dim'>Showing {len(rows)} TOC(s)</p>")
                
                # Add search filter box
                body.append("<div class='table-filter'><input type='text' id='tableFilter' placeholder='Filter by TOC name, code, sector...' aria-label='Filter rows'/> <span id='filterCount' class='dim' role='status'></span></div>")
                
                # Table with sortable headers
                body.append("<table id='tocTable'><thead><tr>")
                body.append("<th onclick='sortTable(0)'>TOC Name <span id='sort0'></span></th>")
                body.append("<th onclick='sortTable(1)'>TOC Code <span id='sort1'></span></th>")
                body.append("<th onclick='sortTable(2)'>Business Code <span id='sort2'></span></th>")
                body.append("<th onclick='sortTable(3)'>Sector Code <span id='sort3'></span></th>")
                body.append("<th onclick='sortTable(4)'>ATOC Code <span id='sort4'></span></th>")
                body.append("<th onclick='sortTable(5)'>Sector <span id='sort5'></span></th>")
                body.append("<th onclick='sortTable(6)'>Last Updated <span id='sort6'></span></th>")
                body.append("</tr></thead><tbody>")
                
                for r in rows:
                    body.append("<tr>")
                    body.append(f"<td><b>{r['toc_name']}</b></td>")
                    body.append(f"<td class='mono'>{r['toc_code']}</td>")
                    body.append(f"<td class='mono'>{r['business_code'] or ''}</td>")
                    body.append(f"<td class='mono'>{r['sector_code'] or ''}</td>")
                    body.append(f"<td class='mono'>{r['atoc_code'] or ''}</td>")
                    body.append(f"<td>{r['sector'] or ''}</td>")
                    body.append(f"<td class='mono dim'>{r['updated_at_utc'][:19] if r['updated_at_utc'] else ''}</td>")
                    body.append("</tr>")
                
                body.append("</tbody></table>")
                
                # Add JavaScript for sorting and filtering
                body.append("""
<script>
// Sorting functionality
let sortDirection = {};
function sortTable(columnIndex) {
    const table = document.getElementById('tocTable');
    const tbody = table.querySelector('tbody');
    const rows = Array.from(tbody.querySelectorAll('tr'));
    
    // Toggle sort direction
    sortDirection[columnIndex] = !sortDirection[columnIndex];
    const ascending = sortDirection[columnIndex];
    
    // Clear all sort indicators
    const numColumns = table.querySelector('thead tr').cells.length;
    for (let i = 0; i < numColumns; i++) {
        const sortSpan = document.getElementById('sort' + i);
        if (sortSpan) sortSpan.textContent = '';
    }
    
    // Set current sort indicator
    const currentSortSpan = document.getElementById('sort' + columnIndex);
    if (currentSortSpan) currentSortSpan.textContent = ascending ? ' ▲' : ' ▼';
    
    // Sort rows
    rows.sort((a, b) => {
        let aVal = a.cells[columnIndex].textContent.trim();
        let bVal = b.cells[columnIndex].textContent.trim();
        
        // Handle timestamps (ISO format YYYY-MM-DD...)
        if (columnIndex === 6 && aVal && bVal) {
            return ascending ? aVal.localeCompare(bVal) : bVal.localeCompare(aVal);
        }
        
        // Handle empty values
        if (!aVal) return ascending ? 1 : -1;
        if (!bVal) return ascending ? -1 : 1;
        
        // Default: case-insensitive string comparison
        const comparison = aVal.toLowerCase().localeCompare(bVal.toLowerCase());
        return ascending ? comparison : -comparison;
    });
    
    // Re-append sorted rows
    rows.forEach(row => tbody.appendChild(row));
}

// Filtering functionality
const filterInput = document.getElementById('tableFilter');
const filterCount = document.getElementById('filterCount');
const table = document.getElementById('tocTable');
const tbody = table.querySelector('tbody');
const allRows = Array.from(tbody.querySelectorAll('tr'));

function updateFilter() {
    const filterText = filterInput.value.toLowerCase();
    let visibleCount = 0;
    
    allRows.forEach(row => {
        const text = row.textContent.toLowerCase();
        if (text.includes(filterText)) {
            row.style.display = '';
            visibleCount++;
        } else {
            row.style.display = 'none';
        }
    });
    
    if (filterText) {
        filterCount.textContent = `Showing ${visibleCount} of ${allRows.length} rows`;
    } else {
        filterCount.textContent = '';
    }
}

filterInput.addEventListener('input', updateFilter);
</script>
""")
            else:
                body.append("<p><i>No TOC reference data found. Make sure the application has been started with a database path.</i></p>")
        except Exception as e:
            logger.error(f"Web dashboard: Error querying toc_reference: {e}")
            body.append(f"<p><i>Error querying toc_reference: {e}</i></p>")
        
        return render_page("TOCs - NR RailHub", body, active="tocs")

    @app.route("/toc-td-areas", methods=["GET", "POST"])
    def toc_td_areas():
        """Admin page for managing TOC-TD area mappings."""
        
        # Handle POST requests (add or delete mappings)
        if request.method == "POST":
            action = request.form.get("action", "").strip()
            
            if action == "add":
                toc_code = request.form.get("toc_code", "").strip().upper()
                td_area = request.form.get("td_area", "").strip().upper()
                is_primary = request.form.get("is_primary") == "on"
                notes = request.form.get("notes", "").strip()
                
                if toc_code and td_area:
                    try:
                        rail_db.upsert_toc_td_area(
                            toc_code=toc_code,
                            td_area=td_area,
                            is_primary=is_primary,
                            source="web_ui",
                            created_by="admin",
                            notes=notes if notes else None,
                        )
                        logger.info(f"Added/updated TOC-TD mapping: {toc_code} <-> {td_area}")
                    except Exception as e:
                        logger.error(f"Error adding TOC-TD mapping: {e}")
                        return render_page("Error - NR RailHub", [f"<p>Error adding mapping: {e}</p>"], active="")
                
                return redirect("/toc-td-areas")
            
            elif action == "delete":
                toc_code = request.form.get("toc_code", "").strip()
                td_area = request.form.get("td_area", "").strip()
                
                if toc_code and td_area:
                    try:
                        rail_db.delete_toc_td_area(toc_code=toc_code, td_area=td_area)
                        logger.info(f"Deleted TOC-TD mapping: {toc_code} <-> {td_area}")
                    except Exception as e:
                        logger.error(f"Error deleting TOC-TD mapping: {e}")
                
                return redirect("/toc-td-areas")
        
        # Handle GET request (display page)
        body = ["<h2>TOC ↔ TD Area Mappings</h2>"]
        body.append("<p>Manage many-to-many relationships between Train Operating Companies and TD areas. ")
        body.append("These mappings help constrain candidate schedules when matching berth events to trains.</p>")
        
        # Add new mapping form
        body.append("<div class='card'>")
        body.append("<h3>Add New Mapping</h3>")
        body.append("<form method='post' action='/toc-td-areas' class='form-inline'>")
        body.append("<input type='hidden' name='action' value='add'/>")
        
        # Get available TOCs for dropdown
        try:
            toc_rows = q("SELECT toc_code, toc_name FROM toc_reference ORDER BY toc_code")
            body.append("<label>TOC: <select name='toc_code' required>")
            body.append("<option value=''>Select TOC...</option>")
            for toc_row in toc_rows:
                body.append(f"<option value='{toc_row['toc_code']}'>{toc_row['toc_code']} - {toc_row['toc_name']}</option>")
            body.append("</select></label>")
        except Exception as e:
            logger.error(f"Error loading TOCs: {e}")
            body.append("<label>TOC: <input name='toc_code' required placeholder='e.g., SW' size='4'/></label>")
        
        body.append("<label>TD Area: <input name='td_area' required placeholder='e.g., EK' size='4' maxlength='2'/></label>")
        body.append("<label class='check'><input type='checkbox' name='is_primary'/> Primary</label>")
        body.append("<label>Notes: <input name='notes' placeholder='Optional notes'/></label>")
        body.append("<button type='submit'>Add Mapping</button>")
        body.append("</form>")
        body.append("</div>")
        
        # Display current mappings
        try:
            rows = q("""
                SELECT toc_code, td_area, is_primary, source, confidence, notes, created_at_ts
                FROM toc_td_areas
                ORDER BY toc_code, td_area
            """)
            
            if rows:
                body.append(f"<p class='dim'>Showing {len(rows)} mapping(s)</p>")
                
                # Add search filter box
                body.append("<div class='table-filter'><input type='text' id='tableFilter' placeholder='Filter by TOC, TD area...' aria-label='Filter rows'/> <span id='filterCount' class='dim' role='status'></span></div>")
                
                # Table with sortable headers
                body.append("<table id='mappingTable'><thead><tr>")
                body.append("<th onclick='sortTable(0)'>TOC <span id='sort0'></span></th>")
                body.append("<th onclick='sortTable(1)'>TD Area <span id='sort1'></span></th>")
                body.append("<th onclick='sortTable(2)'>Primary <span id='sort2'></span></th>")
                body.append("<th onclick='sortTable(3)'>Source <span id='sort3'></span></th>")
                body.append("<th onclick='sortTable(4)'>Confidence <span id='sort4'></span></th>")
                body.append("<th>Notes</th>")
                body.append("<th>Action</th>")
                body.append("</tr></thead><tbody>")
                
                for r in rows:
                    body.append("<tr>")
                    body.append(f"<td class='mono'><b>{r['toc_code']}</b></td>")
                    body.append(f"<td class='mono'><b>{r['td_area']}</b></td>")
                    body.append(f"<td>{'Yes' if r['is_primary'] else 'No'}</td>")
                    body.append(f"<td>{r['source'] or ''}</td>")
                    body.append(f"<td>{r['confidence'] if r['confidence'] is not None else ''}</td>")
                    body.append(f"<td>{r['notes'] or ''}</td>")
                    body.append("<td>")
                    body.append("<form method='post' action='/toc-td-areas'>")
                    body.append("<input type='hidden' name='action' value='delete'/>")
                    body.append(f"<input type='hidden' name='toc_code' value='{r['toc_code']}'/>")
                    body.append(f"<input type='hidden' name='td_area' value='{r['td_area']}'/>")
                    body.append("<button type='submit' onclick='return confirm(\"Delete this mapping?\")' class='danger sm'>Delete</button>")
                    body.append("</form>")
                    body.append("</td>")
                    body.append("</tr>")
                
                body.append("</tbody></table>")
                
                # Add JavaScript for sorting and filtering
                body.append("""
<script>
// Sorting functionality
let sortDirection = {};
function sortTable(columnIndex) {
    const table = document.getElementById('mappingTable');
    const tbody = table.querySelector('tbody');
    const rows = Array.from(tbody.querySelectorAll('tr'));
    
    // Toggle sort direction
    sortDirection[columnIndex] = !sortDirection[columnIndex];
    const ascending = sortDirection[columnIndex];
    
    // Clear all sort indicators
    for (let i = 0; i < 5; i++) {
        const sortSpan = document.getElementById('sort' + i);
        if (sortSpan) sortSpan.textContent = '';
    }
    
    // Set current sort indicator
    const currentSortSpan = document.getElementById('sort' + columnIndex);
    if (currentSortSpan) currentSortSpan.textContent = ascending ? ' ▲' : ' ▼';
    
    // Sort rows
    rows.sort((a, b) => {
        let aVal = a.cells[columnIndex].textContent.trim();
        let bVal = b.cells[columnIndex].textContent.trim();
        
        // Handle empty values
        if (!aVal) return ascending ? 1 : -1;
        if (!bVal) return ascending ? -1 : 1;
        
        // Default: case-insensitive string comparison
        const comparison = aVal.toLowerCase().localeCompare(bVal.toLowerCase());
        return ascending ? comparison : -comparison;
    });
    
    // Re-append sorted rows
    rows.forEach(row => tbody.appendChild(row));
}

// Filtering functionality
const filterInput = document.getElementById('tableFilter');
const filterCount = document.getElementById('filterCount');
const table = document.getElementById('mappingTable');
const tbody = table.querySelector('tbody');
const allRows = Array.from(tbody.querySelectorAll('tr'));

function updateFilter() {
    const filterText = filterInput.value.toLowerCase();
    let visibleCount = 0;
    
    allRows.forEach(row => {
        const text = row.textContent.toLowerCase();
        if (text.includes(filterText)) {
            row.style.display = '';
            visibleCount++;
        } else {
            row.style.display = 'none';
        }
    });
    
    if (filterText) {
        filterCount.textContent = `Showing ${visibleCount} of ${allRows.length} rows`;
    } else {
        filterCount.textContent = '';
    }
}

filterInput.addEventListener('input', updateFilter);
</script>
""")
            else:
                body.append("<p><i>No TOC-TD area mappings found. Use the form above to add your first mapping.</i></p>")
        except Exception as e:
            logger.error(f"Web dashboard: Error querying toc_td_areas: {e}")
            body.append(f"<p><i>Error querying toc_td_areas: {e}</i></p>")
        
        return render_page("TOC-TD Areas - NR RailHub", body, active="toc-td-areas")

    @app.get("/raw-events")
    def raw_events():
        msg_type = request.args.get("msg_type", "").strip()
        area = request.args.get("area", "").strip()

        body = ["<h2>Raw TD Events</h2>"]
        body.append("<p>This page shows combined berth and signal events.</p>")
        
        # Query both berth and signal events
        berth_sql = "SELECT ts_ms, ts_iso, td_area, headcode, msg_type, from_berth, to_berth, NULL as address, NULL as data FROM td_berth_events WHERE 1=1"
        signal_sql = "SELECT ts_ms, ts_iso, td_area, NULL as headcode, msg_type, NULL as from_berth, NULL as to_berth, address, data FROM td_signal_events WHERE 1=1"
        
        params = []
        if msg_type:
            berth_sql += " AND msg_type=?"
            signal_sql += " AND msg_type=?"
            params.append(msg_type)
            params.append(msg_type)
        if area:
            berth_sql += " AND td_area=?"
            signal_sql += " AND td_area=?"
            params.append(area)
            params.append(area)
        
        combined_sql = f"SELECT * FROM ({berth_sql} UNION ALL {signal_sql}) ORDER BY ts_ms DESC LIMIT 500"
        
        try:
            rows = q(combined_sql, params)
            if rows:
                # table header from row keys
                keys = rows[0].keys()
                body.append("<table><tr>" + "".join(f"<th>{k}</th>" for k in keys) + "</tr>")
                for r in rows:
                    row_data = [str(r[k]) if r[k] is not None else '' for k in keys]
                    body.append("<tr>" + "".join([f"<td class='mono'>{d}</td>" for d in row_data]) + "</tr>")
                body.append("</table>")
                body.append(f"<p class='dim'>Showing {len(rows)} event(s) from combined berth and signal tables</p>")
            else:
                body.append("<p><i>No events matching filters</i></p>")
        except Exception as e:
            logger.error(f"Web dashboard: Error querying events: {e}")
            body.append(f"<p><i>Error querying events: {e}</i></p>")
        return render_page("Raw Events - NR RailHub", body, active="raw")



    # --- API endpoints: time-series data for charts ---
    
    @app.get("/api/stats/messages-per-second")
    def api_messages_per_second():
        """
        Returns JSON:
          { "labels": [ISO timestamps], "data": [counts per second] }
        Last 5 minutes, grouped per-second.
        """
        try:
            now_ms = int(time.time() * 1000)
            start_ms = now_ms - (5 * 60 * 1000)  # last 5 minutes
            sql = """
                SELECT ((ts_ms / 1000) * 1000) AS sec_ts, COUNT(*) AS cnt
                FROM (
                    SELECT ts_ms FROM td_signal_events WHERE ts_ms >= ?
                    UNION ALL
                    SELECT ts_ms FROM td_berth_events WHERE ts_ms >= ?
                )
                GROUP BY sec_ts
                ORDER BY sec_ts
            """
            rows = q(sql, (start_ms, start_ms))
            labels = []
            data = []
            # Build a full per-second array (fill missing seconds with 0)
            sec_points = {}
            for r in rows:
                sec_points[int(r["sec_ts"])] = int(r["cnt"])
            for s in range(int(start_ms / 1000), int(now_ms / 1000) + 1):
                ts_ms = s * 1000
                labels.append(datetime.utcfromtimestamp(s).isoformat() + "Z")
                data.append(sec_points.get(ts_ms, 0))
            return json.dumps({"labels": labels, "data": data})
        except Exception as e:
            logger.error(f"API messages-per-second error: {e}")
            return json.dumps({"error": str(e)})
    
    @app.get("/api/stats/records-per-minute")
    def api_records_per_minute():
        """
        Returns JSON:
          { "labels": [ISO timestamps], "data": [counts per minute] }
        Last 60 minutes, grouped per-minute (berth+signal).
        """
        try:
            now_ms = int(time.time() * 1000)
            start_ms = now_ms - (60 * 60 * 1000)  # last 60 minutes
            sql = """
                SELECT ((ts_ms / 60000) * 60000) AS minute_ts, COUNT(*) AS cnt
                FROM (
                    SELECT ts_ms FROM td_signal_events WHERE ts_ms >= ?
                    UNION ALL
                    SELECT ts_ms FROM td_berth_events WHERE ts_ms >= ?
                )
                GROUP BY minute_ts
                ORDER BY minute_ts
            """
            rows = q(sql, (start_ms, start_ms))
            minute_points = {int(r["minute_ts"]): int(r["cnt"]) for r in rows}
            labels = []
            data = []
            start_min = int(start_ms / 60000)
            end_min = int(now_ms / 60000)
            for m in range(start_min, end_min + 1):
                ts_ms = m * 60000
                labels.append(datetime.utcfromtimestamp(m * 60).isoformat() + "Z")
                data.append(minute_points.get(ts_ms, 0))
            return json.dumps({"labels": labels, "data": data})
        except Exception as e:
            logger.error(f"API records-per-minute error: {e}")
            return json.dumps({"error": str(e)})



    

    # --- Rich /stats page with cards and charts ---
    
    @app.get("/stats")
    def stats():
        body = ["<h2>Stats</h2>"]
        try:
            # basic totals (existing)
            counts = q("""
                SELECT 
                    (SELECT COUNT(*) FROM td_state) AS td_state,
                    (SELECT COUNT(*) FROM td_berth_events) AS td_berth_events,
                    (SELECT COUNT(*) FROM td_signal_events) AS td_signal_events,
                    (SELECT COUNT(*) FROM td_sclass_movement_observations) AS td_sclass_obs,
                    (SELECT COUNT(*) FROM td_sclass_movement_scores) AS td_sclass_scores
            """)[0]
    
            # Top 10 signals by event count
            top_signals = q("""
                SELECT address, COUNT(*) AS cnt
                FROM td_signal_events
                WHERE address IS NOT NULL
                GROUP BY address
                ORDER BY cnt DESC
                LIMIT 10
            """)
    
            # Top 10 berths combining from_berth and to_berth
            top_berths = q("""
                SELECT berth, SUM(cnt) AS total
                FROM (
                    SELECT from_berth AS berth, COUNT(*) AS cnt FROM td_berth_events WHERE from_berth IS NOT NULL GROUP BY from_berth
                    UNION ALL
                    SELECT to_berth AS berth, COUNT(*) AS cnt FROM td_berth_events WHERE to_berth IS NOT NULL GROUP BY to_berth
                )
                GROUP BY berth
                ORDER BY total DESC
                LIMIT 10
            """)
    
            # Top 10 TD areas
            top_areas = q("""
                SELECT td_area, COUNT(*) AS cnt FROM (
                    SELECT td_area FROM td_signal_events
                    UNION ALL
                    SELECT td_area FROM td_berth_events
                ) GROUP BY td_area ORDER BY cnt DESC LIMIT 10
            """)
    
            # Top 10 headcodes (from td_berth_events)
            top_headcodes = q("""
                SELECT headcode, COUNT(*) AS cnt FROM td_berth_events
                WHERE headcode IS NOT NULL
                GROUP BY headcode
                ORDER BY cnt DESC
                LIMIT 10
            """)
    
            # Compose summary cards
            body.append("<div class='stat-row'>")
            body.append(f"<div class='card stat-card'><h3>Total tracked trains</h3><div class='stat-value'>{counts['td_state']:,}</div></div>")
            body.append(f"<div class='card stat-card'><h3>Total berth events</h3><div class='stat-value'>{counts['td_berth_events']:,}</div></div>")
            body.append(f"<div class='card stat-card'><h3>Total signal events</h3><div class='stat-value'>{counts['td_signal_events']:,}</div></div>")
            body.append(f"<div class='card stat-card'><h3>S-Class correlations</h3><div class='stat-value'>{counts['td_sclass_obs']:,}</div><div class='dim'>observations, {counts['td_sclass_scores']:,} scores</div></div>")
            body.append("</div>")
    
            # Top lists
            body.append("<div class='stat-row'>")
            # Signals
            s_html = "<div class='card stat-card'><h3>Top 10 Signal Addresses</h3><ol class='top-list'>"
            for r in top_signals:
                s_html += f"<li><span>{r['address']}</span><span>{r['cnt']}</span></li>"
            s_html += "</ol></div>"
            body.append(s_html)
            # Berths
            b_html = "<div class='card stat-card'><h3>Top 10 Berths</h3><ol class='top-list'>"
            for r in top_berths:
                b_html += f"<li><span>{r['berth']}</span><span>{r['total']}</span></li>"
            b_html += "</ol></div>"
            body.append(b_html)
            # Areas
            a_html = "<div class='card stat-card'><h3>Top 10 Areas</h3><ol class='top-list'>"
            for r in top_areas:
                a_html += f"<li><span>{r['td_area']}</span><span>{r['cnt']}</span></li>"
            a_html += "</ol></div>"
            body.append(a_html)
            # Headcodes
            h_html = "<div class='card stat-card'><h3>Top 10 Headcodes</h3><ol class='top-list'>"
            for r in top_headcodes:
                h_html += f"<li><span>{r['headcode']}</span><span>{r['cnt']}</span></li>"
            h_html += "</ol></div>"
            body.append(h_html)
    
            body.append("</div>")
    
            # Charts area (Chart.js via CDN)
            body.append("""
            <div class='chart-wrap'>
              <div class='card chart-card'>
                <h3>Messages per second (last 5 min)</h3>
                <canvas id='msgRateChart' height='160'></canvas>
              </div>
              <div class='card chart-card'>
                <h3>Records inserted per minute (last 60 min)</h3>
                <canvas id='recordsChart' height='160'></canvas>
              </div>
            </div>
    
            <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
            <script>
            async function drawCharts() {
              try {
                const m = await fetch('/api/stats/messages-per-second').then(r=>r.json());
                const r = await fetch('/api/stats/records-per-minute').then(r=>r.json());
    
                const css = getComputedStyle(document.documentElement);
                const tone = (name) => css.getPropertyValue(name).trim();
                Chart.defaults.color = tone('--muted-foreground');
                Chart.defaults.borderColor = tone('--border');
                Chart.defaults.animation = false;
                const options = { responsive:true, plugins:{ legend:{display:false} }, scales:{ x:{display:false}, y:{beginAtZero:true} } };
                // Chart.js refuses to draw on a canvas that still has a chart.
                window.msgRateChart?.destroy?.();
                window.recordsChart?.destroy?.();

                const ctx1 = document.getElementById('msgRateChart').getContext('2d');
                window.msgRateChart = new Chart(ctx1, {
                  type: 'line',
                  data: {
                    labels: m.labels,
                    datasets: [{ label: 'msgs/sec', data: m.data, borderColor: tone('--chart-1'), borderWidth: 2, pointRadius:0 }]
                  },
                  options
                });
    
                const ctx2 = document.getElementById('recordsChart').getContext('2d');
                window.recordsChart = new Chart(ctx2, {
                  type: 'bar',
                  data: {
                    labels: r.labels,
                    datasets: [{ label: 'records/min', data: r.data, backgroundColor: tone('--chart-2'), borderRadius: 4 }]
                  },
                  options
                });
              } catch (err) {
                console.error('Chart draw error', err);
              }
            }
            drawCharts();
            document.addEventListener('themechange', drawCharts);
            // Optionally refresh charts every 30s
            setInterval(drawCharts, 30 * 1000);
            </script>
            """)
        except Exception as e:
            logger.error(f"Web dashboard: Error fetching stats: {e}")
            body.append(f"<p><i>Error fetching stats: {e}</i></p>")
    
        return render_page("Stats - NR RailHub", body, active="stats")

    @app.route("/mapper", methods=["GET", "POST"])
    def mapper():
        """Redirect to unified configuration page."""
        return redirect("/config", code=302)

    def _physical_signal_request_payload() -> Dict[str, Any]:
        payload = request.get_json(silent=True)
        if isinstance(payload, dict):
            return payload
        return {key: value for key, value in request.form.items()}

    def _physical_signal_mapping_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
        def text(name: str) -> Optional[str]:
            value = payload.get(name)
            if value is None:
                return None
            value = str(value).strip()
            return value or None

        def integer(name: str) -> Optional[int]:
            value = payload.get(name)
            if value in (None, ""):
                return None
            try:
                return int(value)
            except (TypeError, ValueError):
                return None

        def number(name: str) -> Optional[float]:
            value = payload.get(name)
            if value in (None, ""):
                return None
            try:
                return float(value)
            except (TypeError, ValueError):
                return None

        return {
            "td_area": text("td_area"),
            "address": text("address"),
            "byte_offset": integer("byte_offset"),
            "bit": integer("bit"),
            "from_berth": text("from_berth"),
            "to_berth": text("to_berth"),
            "physical_signal_number": text("physical_signal_number"),
            "physical_signal_location": text("physical_signal_location"),
            "mapping_confidence": number("mapping_confidence"),
            "correlation_confidence": number("correlation_confidence"),
            "verification_status": (text("verification_status") or "unknown").lower(),
            "source": text("source"),
            "reviewer": text("reviewer"),
            "evidence_json": payload.get("evidence_json"),
            "notes": text("notes"),
            "supersedes_id": integer("supersedes_id"),
            "mapping_id": integer("mapping_id"),
        }

    @app.post("/signal-mappings")
    def signal_mappings_update():
        payload = _physical_signal_request_payload()
        action = (payload.get("action") or "create").strip().lower()
        data = _physical_signal_mapping_payload(payload)
        if not data["td_area"] or not data["address"] or data["bit"] is None:
            if request.is_json:
                return {"status": "error", "message": "td_area, address, and bit are required"}, 400
            return redirect("/signal-mappings")

        if action == "revoke":
            if data["mapping_id"] is None:
                if request.is_json:
                    return {"status": "error", "message": "mapping_id is required to revoke"}, 400
                return redirect("/signal-mappings")
            rail_db.revoke_physical_signal_mapping(
                data["mapping_id"],
                reviewer=data["reviewer"],
                notes=data["notes"],
            )
            mapping_id = data["mapping_id"]
        elif action in {"confirm", "update"} and data["mapping_id"] is not None:
            rail_db.update_physical_signal_mapping(
                data["mapping_id"],
                verification_status="confirmed" if action == "confirm" else data["verification_status"],
                reviewer=data["reviewer"],
                physical_signal_number=data["physical_signal_number"],
                physical_signal_location=data["physical_signal_location"],
                mapping_confidence=data["mapping_confidence"],
                correlation_confidence=data["correlation_confidence"],
                source=data["source"],
                evidence_json=data["evidence_json"],
                notes=data["notes"],
                supersedes_id=data["supersedes_id"],
            )
            mapping_id = data["mapping_id"]
        else:
            supersedes_id = data["supersedes_id"] if data["supersedes_id"] is not None else data["mapping_id"] if action == "correct" else None
            mapping_id = rail_db.add_physical_signal_mapping(
                data["td_area"],
                data["address"],
                data["byte_offset"] or 0,
                data["bit"],
                physical_signal_number=data["physical_signal_number"],
                physical_signal_location=data["physical_signal_location"],
                from_berth=data["from_berth"],
                to_berth=data["to_berth"],
                mapping_confidence=data["mapping_confidence"],
                correlation_confidence=data["correlation_confidence"],
                verification_status=(
                    "confirmed" if action == "confirm" else
                    "corrected" if action == "correct" else
                    data["verification_status"]
                ),
                source=data["source"],
                reviewer=data["reviewer"],
                evidence_json=data["evidence_json"],
                notes=data["notes"],
                supersedes_id=supersedes_id,
            )

        if request.is_json:
            return {
                "status": "ok",
                "action": action,
                "id": mapping_id,
                "mapping": rail_db.get_physical_signal_mapping(mapping_id) if mapping_id else None,
            }
        return redirect("/signal-mappings")

    @app.get("/api/physical-signal-mappings")
    def api_physical_signal_mappings():
        payload = _physical_signal_request_payload()
        rows = rail_db.get_physical_signal_mappings(
            td_area=payload.get("td_area"),
            address=payload.get("address"),
            verification_status=payload.get("verification_status"),
            limit=int(payload.get("limit") or 200),
        )
        return {"items": rows, "count": len(rows)}

    @app.post("/api/physical-signal-mappings")
    def api_create_physical_signal_mapping():
        payload = _physical_signal_request_payload()
        data = _physical_signal_mapping_payload(payload)
        if not data["td_area"] or not data["address"] or data["bit"] is None:
            return {"status": "error", "message": "td_area, address, and bit are required"}, 400
        mapping_id = rail_db.add_physical_signal_mapping(
            data["td_area"],
            data["address"],
            data["byte_offset"] or 0,
            data["bit"],
            physical_signal_number=data["physical_signal_number"],
            physical_signal_location=data["physical_signal_location"],
            from_berth=data["from_berth"],
            to_berth=data["to_berth"],
            mapping_confidence=data["mapping_confidence"],
            correlation_confidence=data["correlation_confidence"],
            verification_status=data["verification_status"],
            source=data["source"],
            reviewer=data["reviewer"],
            evidence_json=data["evidence_json"],
            notes=data["notes"],
            supersedes_id=data["supersedes_id"],
        )
        return {"status": "ok", "id": mapping_id}

    @app.patch("/api/physical-signal-mappings/<int:mapping_id>")
    def api_update_physical_signal_mapping(mapping_id: int):
        payload = _physical_signal_request_payload()
        data = _physical_signal_mapping_payload(payload)
        rail_db.update_physical_signal_mapping(
            mapping_id,
            verification_status=data["verification_status"] if "verification_status" in payload else None,
            reviewer=data["reviewer"],
            physical_signal_number=data["physical_signal_number"],
            physical_signal_location=data["physical_signal_location"],
            mapping_confidence=data["mapping_confidence"],
            correlation_confidence=data["correlation_confidence"],
            source=data["source"],
            evidence_json=data["evidence_json"],
            notes=data["notes"],
            supersedes_id=data["supersedes_id"],
        )
        return {"status": "ok", "id": mapping_id}

    @app.delete("/api/physical-signal-mappings/<int:mapping_id>")
    def api_delete_physical_signal_mapping(mapping_id: int):
        payload = _physical_signal_request_payload()
        rail_db.revoke_physical_signal_mapping(
            mapping_id,
            reviewer=(payload.get("reviewer") or None),
            notes=(payload.get("notes") or None),
        )
        return {"status": "ok", "id": mapping_id, "verification_status": "revoked"}

    @app.get("/api/signalling-topology")
    def api_signalling_topology():
        try:
            topology = rail_db.get_signalling_topology(
                td_area=request.args.get("area"),
                start_node_id=request.args.get("start"),
                max_depth=int(request.args.get("depth", "5")),
                verification_status=request.args.get("status"),
                limit=int(request.args.get("limit", "2000")),
            )
        except (TypeError, ValueError) as exc:
            return {"status": "error", "message": str(exc)}, 400
        return topology

    @app.post("/api/signalling-topology/rebuild")
    def api_rebuild_signalling_topology():
        payload = request.get_json(silent=True)
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            return {"status": "error", "message": "Expected a JSON object"}, 400
        return {"status": "ok", **rail_db.rebuild_signalling_topology(payload.get("area"))}

    @app.patch("/api/signalling-topology/edges/<edge_id>")
    def api_review_signalling_topology_edge(edge_id: str):
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return {"status": "error", "message": "Expected a JSON object"}, 400
        try:
            updated = rail_db.set_topology_edge_status(
                edge_id,
                payload.get("verification_status"),
                reviewer=payload.get("reviewer"),
                notes=payload.get("notes"),
            )
        except ValueError as exc:
            return {"status": "error", "message": str(exc)}, 400
        if not updated:
            return {"status": "error", "message": "Topology edge not found"}, 404
        return {"status": "ok", "edge_id": edge_id}

    _corridor_cache: Dict[str, Any] = {}

    def _corridor_section_html() -> str:
        """Station-to-station corridor explorer (form plus results when both stations are given)."""
        from . import corridor

        from_text = request.args.get("from_station", "").strip()[:80]
        to_text = request.args.get("to_station", "").strip()[:80]
        direction = request.args.get("direction", "both").strip().lower()
        if direction not in {"both", "up", "down", "a_to_b", "b_to_a"}:
            direction = "both"
        date_text = request.args.get("date", "").strip()
        on_date = datetime.now().date()
        if date_text:
            try:
                on_date = datetime.strptime(date_text, "%Y-%m-%d").date()
            except ValueError:
                date_text = ""
        if not _corridor_cache.get("suggestions"):
            try:
                _corridor_cache["suggestions"] = [
                    (r["crs"], r["name"]) for r in q(
                        "SELECT DISTINCT crs, name FROM corpus_locations WHERE crs IS NOT NULL AND crs<>'' "
                        "ORDER BY name LIMIT 3000"
                    )
                ]
            except DB_ERRORS:
                _corridor_cache["suggestions"] = []
        suggestions = _corridor_cache["suggestions"]
        parts = [corridor.render_corridor_form(from_text, to_text, direction, date_text, suggestions)]
        if from_text or to_text:
            try:
                result = corridor.build_corridor(conn, from_text, to_text, on_date)
                parts.append(corridor.render_corridor_html(result, direction))
            except DB_ERRORS:
                logger.exception("Web dashboard: Error building corridor view")
                parts.append("<p class='alert error'>Unable to build the corridor view; see the log for details.</p>")
        return "".join(parts)

    @app.get("/signal-mappings")
    def signal_mappings():
        """Signal mappings enquiry screen showing berth-signal relationships."""
        body = ["<h2>Signal Mappings Enquiry</h2>"]
        body.append(_corridor_section_html())
        
        # Check if mapper tables exist
        try:
            if not conn.table_exists("berth_signal_scores"):
                body.append("<p><i>Signal mappings table not found. Ensure database was created with mapper support enabled.</i></p>")
                return render_page("Signal Mappings - NR RailHub", body, active="signal-mappings")
        except Exception as e:
            logger.error(f"Web dashboard: Error checking signal mappings table: {e}")
            body.append(f"<p><i>Error checking signal mappings table: {e}</i></p>")
            return render_page("Signal Mappings - NR RailHub", body, active="signal-mappings")
        
        # Get filter parameters from query string
        td_area_filter = request.args.get("area", "").strip()
        address_filter = request.args.get("address", "").strip()
        from_berth_filter = request.args.get("from_berth", "").strip()
        to_berth_filter = request.args.get("to_berth", "").strip()
        min_score = request.args.get("min_score", "").strip()
        min_obs = request.args.get("min_obs", "").strip()
        signal_status_filter = request.args.get("signal_status", "").strip()
        
        # Get sort parameters
        sort_by = request.args.get("sort", "score").strip()
        sort_order = request.args.get("order", "desc").strip().lower()
        if sort_order not in ["asc", "desc"]:
            sort_order = "desc"
        
        # Build SQL query with filters
        # Check if corpus_tiploc table exists for location enrichment
        corpus_exists = False
        try:
            corpus_exists = conn.table_exists("corpus_tiploc")
        except Exception:
            pass
        
        if corpus_exists:
            sql = """
                SELECT 
                    bss.td_area,
                    bss.address,
                    bss.from_berth,
                    bss.to_berth,
                    bss.score,
                    bss.obs_count,
                    bss.last_seen_ts,
                    bss.last_seen_utc,
                    bss.last_data,
                    ct.nlcdesc as location_name,
                    ct.stanox
                FROM berth_signal_scores bss
                LEFT JOIN corpus_tiploc ct ON CAST(bss.address AS TEXT) = CAST(ct.stanox AS TEXT)
                WHERE 1=1
            """
        else:
            sql = """
                SELECT 
                    td_area,
                    address,
                    from_berth,
                    to_berth,
                    score,
                    obs_count,
                    last_seen_ts,
                    last_seen_utc,
                    last_data,
                    NULL as location_name,
                    address as stanox
                FROM berth_signal_scores
                WHERE 1=1
            """
        params = []
        
        # Use the appropriate table alias based on whether corpus exists
        table_alias = "bss." if corpus_exists else ""
        
        if td_area_filter:
            sql += f" AND {table_alias}td_area = ?"
            params.append(td_area_filter)
        if address_filter:
            sql += f" AND {table_alias}address = ?"
            params.append(address_filter)
        if from_berth_filter:
            # Support wildcard filtering with % or *
            if '%' in from_berth_filter or '*' in from_berth_filter:
                sql += f" AND {table_alias}from_berth LIKE ?"
                params.append(from_berth_filter.replace('*', '%'))
            else:
                sql += f" AND {table_alias}from_berth = ?"
                params.append(from_berth_filter)
        if to_berth_filter:
            # Support wildcard filtering with % or *
            if '%' in to_berth_filter or '*' in to_berth_filter:
                sql += f" AND {table_alias}to_berth LIKE ?"
                params.append(to_berth_filter.replace('*', '%'))
            else:
                sql += f" AND {table_alias}to_berth = ?"
                params.append(to_berth_filter)
        if min_score:
            try:
                sql += f" AND {table_alias}score >= ?"
                params.append(float(min_score))
            except ValueError:
                pass
        if min_obs:
            try:
                sql += f" AND {table_alias}obs_count >= ?"
                params.append(int(min_obs))
            except ValueError:
                pass
        
        # Map sort column names to database columns
        sort_columns = {
            "area": f"{table_alias}td_area",
            "address": f"{table_alias}address",
            "from_berth": f"{table_alias}from_berth",
            "to_berth": f"{table_alias}to_berth",
            "score": f"{table_alias}score",
            "obs_count": f"{table_alias}obs_count",
            "last_seen": f"{table_alias}last_seen_ts",
            "location": "location_name" if corpus_exists else f"{table_alias}address",
        }
        
        # Validate and apply sorting
        if sort_by in sort_columns:
            order_clause = f" ORDER BY {sort_columns[sort_by]} {sort_order.upper()}"
        else:
            order_clause = f" ORDER BY {table_alias}score DESC"
        
        sql += order_clause + " LIMIT 500"
        
        try:
            rows = q(sql, params)
            
            # Get summary statistics
            summary_sql = """
                SELECT 
                    COUNT(*) as total_mappings,
                    COUNT(DISTINCT td_area) as total_areas,
                    COUNT(DISTINCT address) as total_addresses,
                    SUM(obs_count) as total_observations,
                    AVG(score) as avg_score,
                    MAX(score) as max_score
                FROM berth_signal_scores
                WHERE 1=1
            """
            summary_params = []
            if td_area_filter:
                summary_sql += " AND td_area = ?"
                summary_params.append(td_area_filter)
            if address_filter:
                summary_sql += " AND address = ?"
                summary_params.append(address_filter)
            if from_berth_filter:
                # Support wildcard filtering with % or *
                if '%' in from_berth_filter or '*' in from_berth_filter:
                    summary_sql += " AND from_berth LIKE ?"
                    summary_params.append(from_berth_filter.replace('*', '%'))
                else:
                    summary_sql += " AND from_berth = ?"
                    summary_params.append(from_berth_filter)
            if to_berth_filter:
                # Support wildcard filtering with % or *
                if '%' in to_berth_filter or '*' in to_berth_filter:
                    summary_sql += " AND to_berth LIKE ?"
                    summary_params.append(to_berth_filter.replace('*', '%'))
                else:
                    summary_sql += " AND to_berth = ?"
                    summary_params.append(to_berth_filter)
            if min_score:
                try:
                    summary_sql += " AND score >= ?"
                    summary_params.append(float(min_score))
                except ValueError:
                    pass
            if min_obs:
                try:
                    summary_sql += " AND obs_count >= ?"
                    summary_params.append(int(min_obs))
                except ValueError:
                    pass
            
            summary = q(summary_sql, summary_params)[0]
            
            # Get list of areas for quick filter
            areas = q("SELECT DISTINCT td_area FROM berth_signal_scores ORDER BY td_area")
            
            body.append("<p class='dim'>")
            body.append("This screen shows signal address to berth mappings based on observed correlations between TD berth movements and signal events.")
            body.append("</p>")
            
            # Summary statistics
            body.append("<div class='card'>")
            body.append(f"<p><b>Total Mappings:</b> {summary['total_mappings']} | ")
            body.append(f"<b>TD Areas:</b> {summary['total_areas']} | ")
            body.append(f"<b>Unique Addresses:</b> {summary['total_addresses']} | ")
            body.append(f"<b>Total Observations:</b> {summary['total_observations']}</p>")
            if summary['avg_score']:
                body.append(f"<p><b>Avg Score:</b> {summary['avg_score']:.3f} | ")
                body.append(f"<b>Max Score:</b> {summary['max_score']:.3f}</p>")
            body.append("</div>")
            
            # Area pills
            body.append("<div class='pills'>Quick filter: ")
            for area_row in areas:
                area = area_row[0]
                body.append(f"<a class='pill' href='/signal-mappings?area={area}'>{area}</a>")
            body.append(" <a class='pill' href='/signal-mappings'>ALL</a></div>")
            
            # Filter form
            body.append("<h3>Filters</h3>")
            body.append("<p class='dim'>Use * or % as wildcards in berth fields (e.g., '01*' or '%52')</p>")
            body.append("""
                <form method='get' class='card'>
                    <div class='form-grid'>
                        <div>
                            <label>TD Area:</label>
                            <input type='text' name='area' value='""" + html.escape(td_area_filter) + """' placeholder='e.g. EK'>
                        </div>
                        <div>
                            <label>Signal Address:</label>
                            <input type='text' name='address' value='""" + html.escape(address_filter) + """' placeholder='e.g. 87701'>
                        </div>
                        <div>
                            <label>From Berth <span>(supports wildcards)</span>:</label>
                            <input type='text' name='from_berth' value='""" + html.escape(from_berth_filter) + """' placeholder='e.g. 0152 or 01*'>
                        </div>
                        <div>
                            <label>To Berth <span>(supports wildcards)</span>:</label>
                            <input type='text' name='to_berth' value='""" + html.escape(to_berth_filter) + """' placeholder='e.g. 0154 or %54'>
                        </div>
                        <div>
                            <label>Min Score:</label>
                            <input type='number' step='0.01' name='min_score' value='""" + html.escape(min_score) + """' placeholder='e.g. 0.5'>
                        </div>
                        <div>
                            <label>Min Observations:</label>
                            <input type='number' name='min_obs' value='""" + html.escape(min_obs) + """' placeholder='e.g. 5'>
                        </div>
                    </div>
                    <div class='form-actions'>
                        <button type='submit'>Apply Filters</button>
                        <a href='/signal-mappings' class='button outline'>Clear Filters</a>
                    </div>
                </form>
            """)
            
            # Results table
            body.append(f"<h3>Signal Mappings ({len(rows)} results, max 500 shown)</h3>")
            
            # Helper function to build sort URL with current filters
            from urllib.parse import urlencode
            def sort_url(column: str) -> str:
                """Build URL for column sorting while preserving filters."""
                params = {}
                if td_area_filter:
                    params['area'] = td_area_filter
                if address_filter:
                    params['address'] = address_filter
                if from_berth_filter:
                    params['from_berth'] = from_berth_filter
                if to_berth_filter:
                    params['to_berth'] = to_berth_filter
                if min_score:
                    params['min_score'] = min_score
                if min_obs:
                    params['min_obs'] = min_obs
                params['sort'] = column
                # Toggle order if already sorting by this column
                if sort_by == column:
                    params['order'] = 'asc' if sort_order == 'desc' else 'desc'
                else:
                    # Default to desc for score/obs_count, asc for others
                    params['order'] = 'desc' if column in ['score', 'obs_count'] else 'asc'
                return f"/signal-mappings?{urlencode(params)}"
            
            def sort_indicator(column: str) -> str:
                """Return sort indicator (arrow) if this column is currently sorted."""
                if sort_by == column:
                    return " ▼" if sort_order == 'desc' else " ▲"
                return ""
            
            if rows:
                body.append("<table>")
                body.append("<tr>")
                body.append(f"<th><a href='{sort_url('area')}'>TD Area{sort_indicator('area')}</a></th>")
                body.append(f"<th><a href='{sort_url('address')}'>Signal Address{sort_indicator('address')}</a></th>")
                body.append(f"<th><a href='{sort_url('from_berth')}'>From Berth{sort_indicator('from_berth')}</a></th>")
                body.append(f"<th><a href='{sort_url('to_berth')}'>To Berth{sort_indicator('to_berth')}</a></th>")
                body.append(f"<th><a href='{sort_url('score')}'>Score{sort_indicator('score')}</a></th>")
                body.append(f"<th><a href='{sort_url('obs_count')}'>Obs Count{sort_indicator('obs_count')}</a></th>")
                body.append(f"<th><a href='{sort_url('last_seen')}'>Last Seen{sort_indicator('last_seen')}</a></th>")
                body.append(f"<th><a href='{sort_url('location')}'>Location{sort_indicator('location')}</a></th>")
                body.append("<th>Last Data</th>")
                body.append("</tr>")
                
                for r in rows:
                    # Format score with color coding
                    score = r['score'] if r['score'] is not None else 0
                    score_class = 'score-high' if score > 1.0 else 'score-mid' if score > 0.5 else 'score-low'
                    score_str = f"<span class='{score_class}'>{score:.3f}</span>"
                    
                    # Format location
                    loc = ""
                    if r['location_name']:
                        loc = r['location_name']
                        if r['stanox']:
                            loc += f" ({r['stanox']})"
                    elif r['stanox']:
                        loc = r['stanox']
                    
                    # Format timestamp
                    time_str = r['last_seen_utc'] if r['last_seen_utc'] else ""
                    if time_str:
                        # Show just the date and time part (remove milliseconds for readability)
                        time_str = time_str[:19].replace('T', ' ')
                    
                    body.append("<tr>")
                    body.append(f"<td>{r['td_area']}</td>")
                    body.append(f"<td class='mono'>{r['address']}</td>")
                    body.append(f"<td>{r['from_berth']}</td>")
                    body.append(f"<td>{r['to_berth']}</td>")
                    body.append(f"<td>{score_str}</td>")
                    body.append(f"<td>{r['obs_count']}</td>")
                    body.append(f"<td class='mono dim'>{time_str}</td>")
                    body.append(f"<td>{loc}</td>")
                    body.append(f"<td class='dim'>{r['last_data'] if r['last_data'] else ''}</td>")
                    body.append("</tr>")
                
                body.append("</table>")
            else:
                body.append("<p><i>No mappings found matching the current filters.</i></p>")

            body.append("<hr>")
            body.append("<h3>Physical Signal Identity Review</h3>")
            body.append(
                "<p class='dim'>Record reviewed physical signal numbers and locations for S-Class bits. "
                "Keep mapping confidence separate from the underlying berth/signal correlation score.</p>"
            )
            physical_rows = rail_db.get_physical_signal_mappings(
                td_area=td_area_filter or None,
                address=address_filter or None,
                verification_status=signal_status_filter or None,
                limit=200,
            )
            body.append(
                "<form method='post' action='/signal-mappings' class='card'>"
                "<input type='hidden' name='action' value='create'/>"
                "<div class='form-grid'>"
                f"<div><label>TD Area:</label><input type='text' name='td_area' value='{html.escape(td_area_filter)}' placeholder='e.g. EK'></div>"
                f"<div><label>Address:</label><input type='text' name='address' value='{html.escape(address_filter)}' placeholder='e.g. D0'></div>"
                "<div><label>Byte Offset:</label><input type='number' min='0' name='byte_offset' value='0'></div>"
                "<div><label>Bit:</label><input type='number' min='0' max='7' name='bit' placeholder='0-7'></div>"
                "<div><label>Physical Signal No:</label><input type='text' name='physical_signal_number' placeholder='e.g. SN123'></div>"
                "<div><label>Location:</label><input type='text' name='physical_signal_location' placeholder='e.g. Up platform end'></div>"
                "<div><label>From Berth:</label><input type='text' name='from_berth' placeholder='e.g. 0152'></div>"
                "<div><label>To Berth:</label><input type='text' name='to_berth' placeholder='e.g. 0153'></div>"
                "<div><label>Mapping Confidence:</label><input type='number' step='0.01' min='0' max='1' name='mapping_confidence' placeholder='0.80'></div>"
                "<div><label>Correlation Confidence:</label><input type='number' step='0.01' min='0' max='1' name='correlation_confidence' placeholder='0.95'></div>"
                "<div><label>Verification Status:</label><input type='text' name='verification_status' value='unknown'></div>"
                "<div><label>Source:</label><input type='text' name='source' placeholder='manual, import, review'></div>"
                "<div><label>Reviewer:</label><input type='text' name='reviewer' placeholder='optional'></div>"
                "<div class='full'><label>Evidence (JSON or free text):</label><textarea name='evidence_json' rows='3'></textarea></div>"
                "<div class='full'><label>Notes:</label><input type='text' name='notes' placeholder='review notes'></div>"
                "</div>"
                "<div class='form-actions'>"
                "<button type='submit'>Add Mapping</button>"
                "</div>"
                "</form>"
            )
            if physical_rows:
                body.append(
                    f"<p class='dim'>Showing {len(physical_rows)} physical signal mapping(s)</p>"
                )
                body.append("<table>")
                body.append(
                    "<tr><th>Status</th><th>TD Area</th><th>Bit</th><th>Signal No.</th><th>Location</th>"
                    "<th>From</th><th>To</th><th>Mapping Conf.</th><th>Correlation Conf.</th>"
                    "<th>Source</th><th>Reviewer</th><th>Evidence</th><th>Actions</th></tr>"
                )
                for row in physical_rows:
                    bit_label = f"{row['address']}.{row['bit']}" if int(row["byte_offset"] or 0) == 0 else f"{row['address']}+{row['byte_offset']}.{row['bit']}"
                    mapping_conf_text = f"{row['mapping_confidence']:.2f}" if row["mapping_confidence"] is not None else ""
                    correlation_conf_text = f"{row['correlation_confidence']:.2f}" if row["correlation_confidence"] is not None else ""
                    body.append("<tr>")
                    body.append(
                        f"<td>{_physical_signal_badge(row['verification_status'], row['mapping_confidence'], row['source'])}</td>"
                    )
                    body.append(f"<td>{html.escape(row['td_area'])}</td>")
                    body.append(f"<td class='mono'>{html.escape(bit_label)}</td>")
                    body.append(f"<td>{html.escape(row['physical_signal_number'] or '')}</td>")
                    body.append(f"<td>{html.escape(row['physical_signal_location'] or '')}</td>")
                    body.append(f"<td>{html.escape(row['from_berth'] or '')}</td>")
                    body.append(f"<td>{html.escape(row['to_berth'] or '')}</td>")
                    body.append(f"<td>{mapping_conf_text}</td>")
                    body.append(f"<td>{correlation_conf_text}</td>")
                    body.append(f"<td>{html.escape(row['source'] or '')}</td>")
                    body.append(f"<td>{html.escape(row['reviewer'] or '')}</td>")
                    body.append(f"<td class='mono dim wrap'>{html.escape(row['evidence_json'] or '')}</td>")
                    body.append(
                        "<td>"
                        f"<form method='post' action='/signal-mappings'>"
                        f"<input type='hidden' name='action' value='confirm'/>"
                        f"<input type='hidden' name='mapping_id' value='{row['id']}'/>"
                        f"<input type='hidden' name='reviewer' value='web_ui'/>"
                        f"<button type='submit' class='outline sm'>Confirm</button>"
                        f"</form>"
                        f"<form method='post' action='/signal-mappings'>"
                        f"<input type='hidden' name='action' value='revoke'/>"
                        f"<input type='hidden' name='mapping_id' value='{row['id']}'/>"
                        f"<input type='hidden' name='reviewer' value='web_ui'/>"
                        f"<button type='submit' onclick='return confirm(\"Revoke this mapping?\")' class='danger sm'>Revoke</button>"
                        f"</form>"
                        "</td>"
                    )
                    body.append("</tr>")
                body.append("</table>")
            else:
                body.append("<p><i>No physical signal mappings recorded yet.</i></p>")
        except Exception as e:
            logger.error(f"Web dashboard: Error querying signal mappings: {e}")
            body.append(f"<p class='alert error'>Error querying signal mappings: {e}</p>")
            import traceback
            body.append(f"<pre>{traceback.format_exc()}</pre>")
        
        return render_page("Signal Mappings - NR RailHub", body, active="signal-mappings")

    # Helper functions for manual purge
    def _purge_trust_messages(conn_obj, cutoff_ms: int, batch_size: int) -> int:
        """Purge trust_messages older than cutoff_ms in batches."""
        total_deleted = 0
        while True:
            cursor = conn_obj.cursor()
            cursor.execute(
                "SELECT id FROM trust_messages WHERE created_at_ts < ? LIMIT ?",
                (cutoff_ms, batch_size)
            )
            ids = [row[0] for row in cursor.fetchall()]
            
            if not ids:
                break
            
            placeholders = ','.join('?' * len(ids))
            cursor.execute(f"DELETE FROM trust_messages WHERE id IN ({placeholders})", ids)
            conn_obj.commit()
            deleted = cursor.rowcount
            total_deleted += deleted
            
            if deleted < batch_size:
                break
        
        return total_deleted
    
    def _purge_vstp_schedules(conn_obj, cutoff_ms: int, batch_size: int) -> int:
        """Purge vstp_schedules (and locations) older than cutoff_ms in batches."""
        total_deleted = 0
        while True:
            cursor = conn_obj.cursor()
            cursor.execute(
                "SELECT uid, schedule_start_date FROM vstp_schedules WHERE created_at_ts < ? LIMIT ?",
                (cutoff_ms, batch_size)
            )
            keys = cursor.fetchall()
            
            if not keys:
                break
            
            # Delete locations first
            for uid, start_date in keys:
                cursor.execute(
                    "DELETE FROM vstp_schedule_locations WHERE uid=? AND schedule_start_date=?",
                    (uid, start_date)
                )
            
            # Delete schedule headers
            for uid, start_date in keys:
                cursor.execute(
                    "DELETE FROM vstp_schedules WHERE uid=? AND schedule_start_date=?",
                    (uid, start_date)
                )
            
            conn_obj.commit()
            deleted = len(keys)
            total_deleted += deleted
            
            if deleted < batch_size:
                break
        
        return total_deleted

    @app.route("/settings", methods=["GET", "POST"])
    def settings():
        """Settings page for configuring retention and manual purge."""
        body = ["<h2>Settings</h2>"]
        
        if request.method == "POST":
            action = request.form.get("action", "")
            
            if action == "save":
                error = _retention_form_error()
                if error:
                    return render_page("Settings - NR RailHub", [html.escape(error)], active="config"), 400
                # Save retention settings to YAML config
                config = load_yaml_config()
                
                # Get form values
                retain_trust_days = request.form.get("retain_trust_days", "").strip()
                retain_vstp_days = request.form.get("retain_vstp_days", "").strip()
                retention_interval = request.form.get("retention_interval", "").strip()
                retention_batch_size = request.form.get("retention_batch_size", "").strip()
                save_raw_json = request.form.get("save_raw_json") == "on"
                
                # Update config (convert to int if not empty)
                config.pop("retain_trust_days", None)
                if retain_trust_days:
                    config["retain-trust-days"] = int(retain_trust_days)
                elif "retain-trust-days" in config:
                    del config["retain-trust-days"]
                
                config.pop("retain_vstp_days", None)
                if retain_vstp_days:
                    config["retain-vstp-days"] = int(retain_vstp_days)
                elif "retain-vstp-days" in config:
                    del config["retain-vstp-days"]

                for key, _label in (("retain_cif_days", "CIF"), *HISTORY_RETENTION_FIELDS):
                    if key not in request.form:
                        continue
                    value = request.form.get(key, "").strip()
                    config.pop(key, None)
                    if value:
                        config[key.replace("_", "-")] = int(value)
                    elif key == "retain_cif_days":
                        config.pop(key.replace("_", "-"), None)
                    else:
                        config[key.replace("_", "-")] = 0
                if "retention_max_rows" in request.form:
                    value = request.form.get("retention_max_rows", "").strip()
                    if value:
                        config.pop("retention_max_rows", None)
                        config["retention-max-rows"] = int(value)
                
                if retention_interval:
                    config.pop("retention_interval", None)
                    config["retention-interval"] = int(retention_interval)
                
                if retention_batch_size:
                    config.pop("retention_batch_size", None)
                    config["retention-batch-size"] = int(retention_batch_size)
                
                # Update save-raw-json setting
                config["save-raw-json"] = save_raw_json
                
                # Save config
                if save_yaml_config(config):
                    body.append("<p class='alert success'>✓ Settings saved to config file. Restart application to apply.</p>")
                else:
                    body.append("<p class='alert error'>✗ Error saving config file.</p>")
            
            elif action == "purge":
                # Manual purge now
                now_ms = int(time.time() * 1000)
                
                retain_trust_days = request.form.get("retain_trust_days", "").strip()
                retain_vstp_days = request.form.get("retain_vstp_days", "").strip()
                batch_size = int(request.form.get("retention_batch_size", "1000") or 1000)
                
                deleted_trust = 0
                deleted_vstp = 0
                
                try:
                    if retain_trust_days:
                        cutoff_ms = now_ms - (int(retain_trust_days) * 24 * 60 * 60 * 1000)
                        deleted_trust = _purge_trust_messages(conn, cutoff_ms, batch_size)
                    
                    if retain_vstp_days:
                        cutoff_ms = now_ms - (int(retain_vstp_days) * 24 * 60 * 60 * 1000)
                        deleted_vstp = _purge_vstp_schedules(conn, cutoff_ms, batch_size)
                    
                    body.append(
                        f"<p class='alert success'>✓ Purge completed: "
                        f"deleted {deleted_trust} trust_messages, {deleted_vstp} vstp_schedules</p>"
                    )
                except Exception as e:
                    body.append(f"<p class='alert error'>✗ Purge error: {e}</p>")
        
        # Load current config
        config = load_yaml_config()
        retain_trust_days = config.get("retain_trust_days", config.get("retain-trust-days", ""))
        retain_vstp_days = config.get("retain_vstp_days", config.get("retain-vstp-days", ""))
        retention_interval = config.get("retention_interval", config.get("retention-interval", 3600))
        retention_batch_size = config.get("retention_batch_size", config.get("retention-batch-size", 1000))
        save_raw_json = config.get("save-raw-json", True)
        
        # Render form
        body.append("<h3>Retention Settings</h3>")
        body.append("<p>Configure automatic data retention. Changes require application restart.</p>")
        body.append("<form method='post'>")
        body.append("<input type='hidden' name='action' value='save'>")
        body.append("<table>")
        body.append("<tr><td><label for='retain_trust_days'>Retain TRUST messages (days):</label></td>")
        body.append(f"<td><input type='number' name='retain_trust_days' id='retain_trust_days' value='{retain_trust_days}' placeholder='Leave empty to disable'></td></tr>")
        body.append("<tr><td><label for='retain_vstp_days'>Retain VSTP schedules (days):</label></td>")
        body.append(f"<td><input type='number' name='retain_vstp_days' id='retain_vstp_days' value='{retain_vstp_days}' placeholder='Leave empty to disable'></td></tr>")
        retain_cif_days = _retention_value(config, "retain_cif_days", "")
        body.append(f"<tr><td><label for='retain_cif_days'>Retain CIF schedules (days):</label></td><td><input type='number' name='retain_cif_days' id='retain_cif_days' value='{retain_cif_days}' placeholder='Leave empty to disable'></td></tr>")
        for key, label in HISTORY_RETENTION_FIELDS:
            value = _retention_value(config, key, 28)
            body.append(f"<tr><td><label for='{key}'>Retain {label} (days):</label></td><td><input type='number' min='0' name='{key}' id='{key}' value='{value}'> <span>0 disables cleanup</span></td></tr>")
        max_rows = _retention_value(config, "retention_max_rows", 200000)
        body.append(f"<tr><td><label for='retention_max_rows'>Maximum rows per category:</label></td><td><input type='number' min='1' name='retention_max_rows' id='retention_max_rows' value='{max_rows}'></td></tr>")
        body.append("<tr><td><label for='retention_interval'>Retention check interval (seconds):</label></td>")
        body.append(f"<td><input type='number' name='retention_interval' id='retention_interval' value='{retention_interval}'></td></tr>")
        body.append("<tr><td><label for='retention_batch_size'>Retention batch size:</label></td>")
        body.append(f"<td><input type='number' name='retention_batch_size' id='retention_batch_size' value='{retention_batch_size}'></td></tr>")
        body.append("<tr><td><label for='save_raw_json'>Save raw JSON messages:</label></td>")
        body.append(f"<td><input type='checkbox' name='save_raw_json' id='save_raw_json' {'checked' if save_raw_json else ''}> <span class='dim'>(Disabling reduces database size but loses original message data)</span></td></tr>")
        body.append("<tr><td colspan='2'><button type='submit'>Save Settings</button></td></tr>")
        body.append("</table>")
        body.append("</form>")
        
        body.append("<h3>Manual Purge</h3>")
        body.append("<p>Run a manual purge of TRUST messages and VSTP schedules only (does not require restart).</p>")
        body.append("<form method='post'>")
        body.append("<input type='hidden' name='action' value='purge'>")
        body.append(f"<input type='hidden' name='retain_trust_days' value='{retain_trust_days}'>")
        body.append(f"<input type='hidden' name='retain_vstp_days' value='{retain_vstp_days}'>")
        body.append(f"<input type='hidden' name='retention_batch_size' value='{retention_batch_size}'>")
        body.append("<button type='submit' class='danger'>Run Purge Now</button>")
        body.append("</form>")
        
        return render_page("Settings - NR RailHub", body, active="config")

    return app


def start_web_dashboard(db_path: str, port: int, config_path: Optional[str] = None, log_queue: Optional["queue.Queue[str]"] = None) -> None:
    app = create_app(db_path, config_path)

    # Configure werkzeug logging to suppress console output in interactive mode
    if log_queue is not None:
        # Suppress Flask's default logging to console
        import logging
        from .curses_view import QueueHandler
        
        # Disable werkzeug's default console logging
        werkzeug_logger = logging.getLogger('werkzeug')
        werkzeug_logger.handlers.clear()  # Remove default handlers
        werkzeug_logger.propagate = False
        
        # Add queue handler for HTTP request logging
        queue_handler = QueueHandler(log_queue)
        queue_handler.setLevel(logging.INFO)
        queue_handler.setFormatter(logging.Formatter('[HTTP] %(message)s'))
        werkzeug_logger.addHandler(queue_handler)
        werkzeug_logger.setLevel(logging.INFO)
        
        # Also suppress Flask's app logger
        flask_app_logger = logging.getLogger('flask.app')
        flask_app_logger.handlers.clear()
        flask_app_logger.propagate = False
        
        logger.info(f"Starting web dashboard on http://0.0.0.0:{port} (log_queue mode)")
    else:
        logger.info(f"Starting web dashboard on http://0.0.0.0:{port}")
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)
