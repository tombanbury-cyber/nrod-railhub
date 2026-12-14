"""Railtour and heritage railway events collected from public websites.

Each source is checked every few hours. Changes are stored in the database, shown on the
dashboard's Railtours page and optionally pushed to an ntfy topic.

Only pages permitted by each site's robots.txt are read. In particular RailAdvent's
``/wp-admin/`` and Belmond's ``/api/`` endpoints are disallowed, so later months of the
RailAdvent calendar are read from the individual tour pages, and Belmond journeys have no
departure dates (RailAdvent lists the dated Belmond runs).
"""

from __future__ import annotations

import html
import json
import re
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import requests

from .logging_config import get_logger

logger = get_logger("rail_events")

USER_AGENT = "Mozilla/5.0 (compatible; rail-events-checker/1.0)"
LONDON = ZoneInfo("Europe/London")

UK_RAILTOURS_URL = "https://www.ukrailtours.com/"
RAILADVENT_TOURS_URL = "https://www.railadvent.co.uk/railtours"
RAILADVENT_TOURS_API = "https://www.railadvent.co.uk/wp-json/wp/v2/ajde_events"
RAILADVENT_HERITAGE_API = "https://www.railadvent.co.uk/wp-json/tribe/events/v1/events"
BELMOND_URL = "https://www.belmond.com/en/trains/europe/uk"

RAILADVENT_MAINLINE_TOUR = 763  # event_type term id
TOUR_LOOKBACK_DAYS = 90  # only tours edited this recently are considered
TOUR_PAGES_PER_CHECK = 60  # tour pages opened per check; the remainder waits for the next one
TOUR_PAGE_DELAY_S = 1.0
KEEP_PAST_DAYS = 28
PUSH_MAX_LINES = 15

# Stock movements share RailAdvent's tour calendar but are not events to attend.
_MOVEMENT_RE = re.compile(r"^\s*(ECS|Empty Coaching Stock|Light Engine|Loaded Test)\b", re.IGNORECASE)
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august",
           "september", "october", "november", "december")
# Accepts the sites' own slips such as "22th August 2026".
_DATE_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(" + "|".join(_MONTHS) + r")\s+(\d{4})\b", re.IGNORECASE)


class EventSourceError(Exception):
    """A source could not be read, or no longer looks the way the parser expects."""


@dataclass
class RailEvent:
    key: str  # stable identity within its source (normally the page URL)
    title: str
    url: str
    start_date: str = ""  # YYYY-MM-DD; empty when the site gives no date
    start_time: str = ""  # HH:MM local time
    end_date: str = ""
    location: str = ""
    details: str = ""
    cancelled: bool = False
    # When the site published it (UTC ISO). None: unknown, so first sight counts as new.
    # Empty: known to be an old listing, so never announced as new.
    published: Optional[str] = None


@dataclass
class FetchResult:
    events: List[RailEvent]
    complete: bool = True  # every current event is present, so missing ones were withdrawn
    pages: Optional[Dict[str, str]] = None  # tour page URL -> modified stamp read this time


def _text(value: Any) -> str:
    """Plain text from an HTML fragment."""
    stripped = re.sub(r"<[^>]+>", " ", str(value or ""))
    return re.sub(r"\s+", " ", html.unescape(stripped)).strip()


def _get(session: requests.Session, url: str, **params: Any) -> requests.Response:
    try:
        response = session.get(url, params=params or None, timeout=30)
    except requests.RequestException as exc:
        raise EventSourceError(f"could not connect ({type(exc).__name__})") from exc
    if response.status_code != 200:
        raise EventSourceError(f"HTTP {response.status_code} from {url}")
    return response


def _get_json(session: requests.Session, url: str, **params: Any) -> Tuple[Any, requests.Response]:
    response = _get(session, url, **params)
    try:
        return response.json(), response
    except ValueError as exc:
        raise EventSourceError(f"invalid JSON from {url}") from exc


# ---------------------------------------------------------------------------
# UK Railtours
# ---------------------------------------------------------------------------

def parse_uk_railtours(page: str) -> List[RailEvent]:
    """Tours are listed in the site menu as a product link with the date beneath the name."""
    events: Dict[str, RailEvent] = {}
    pattern = r'<a[^>]+href="([^"]+/product/[^"]+)"[^>]*>(.*?)<span class="sub">(.*?)</span>\s*</a>'
    for url, title, when in re.findall(pattern, page, re.DOTALL):
        match = _DATE_RE.search(_text(when))
        start = ""
        if match:
            try:
                start = date(int(match[3]), _MONTHS.index(match[2].lower()) + 1, int(match[1])).isoformat()
            except ValueError:
                pass
        url = html.unescape(url)
        events[url] = RailEvent(key=url, title=_text(title), url=url, start_date=start,
                                details="" if start else _text(when))
    return list(events.values())


def fetch_uk_railtours(session: requests.Session, seen_pages: Dict[str, str]) -> FetchResult:
    page = _get(session, UK_RAILTOURS_URL).text
    # An empty programme is normal between seasons, so check the menu itself is still there.
    if "menu-item" not in page:
        raise EventSourceError("page layout changed: no menu found")
    return FetchResult(parse_uk_railtours(page))


# ---------------------------------------------------------------------------
# RailAdvent
# ---------------------------------------------------------------------------

def parse_railadvent_tours(page: str) -> List[RailEvent]:
    """Parse EventON entries from the tour calendar or from a single tour page."""
    events: Dict[str, RailEvent] = {}
    for block in re.split(r'<div id="event_\d+_\d+"', page)[1:]:
        meta = dict(re.findall(r"itemprop='(startDate|endDate|eventStatus)' content=\"([^\"]+)\"", block))
        link = re.search(r"itemprop='url'\s+href='([^']+)'", block)
        title = re.search(r"evcal_event_title[^>]*>(.*?)</span>", block, re.DOTALL)
        when = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:T(\d{1,2}:\d{2}))?", meta.get("startDate", ""))
        if not (link and title and when):
            continue
        name = _text(title[1])
        if _MOVEMENT_RE.match(name):
            continue
        url = html.unescape(link[1]).rstrip("/")
        repeat = re.search(r'data-ri="(\d+)r"', block)
        key = url if not repeat or repeat[1] == "0" else f"{url}#{repeat[1]}"
        end = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})", meta.get("endDate", ""))
        route = re.search(r"class='evcal_event_subtitle\s*'[^>]*>(.*?)</span>", block, re.DOTALL)
        operator = re.search(r'itemprop="organizer".*?itemprop="name" content="([^"]*)"', block, re.DOTALL)
        facts = re.findall(r'data-filter="event_type_[23]" data-v="([^"]+)"', block)
        details = [_text(operator[1])] if operator else []
        details += [_text(fact) for fact in facts if fact != "TBC"]
        start_time = (when[4] or "").zfill(5) if when[4] else ""
        events[key] = RailEvent(
            key=key, title=name, url=url,
            start_date="{}-{:0>2}-{:0>2}".format(*when.group(1, 2, 3)),
            start_time="" if start_time == "00:00" else start_time,
            end_date="{}-{:0>2}-{:0>2}".format(*end.group(1, 2, 3)) if end else "",
            location=_text(route[1]) if route else "",
            details=", ".join(dict.fromkeys(filter(None, details))),
            cancelled="Cancelled" in meta.get("eventStatus", ""),
        )
    return list(events.values())


def fetch_railadvent_tours(session: requests.Session, seen_pages: Dict[str, str]) -> FetchResult:
    """This month from the calendar page, later months from new or edited tour pages."""
    page = _get(session, RAILADVENT_TOURS_URL).text
    if "eventon" not in page:
        raise EventSourceError("page layout changed: no tour calendar found")
    events = {event.key: event for event in parse_railadvent_tours(page)}

    since = (datetime.now(timezone.utc) - timedelta(days=TOUR_LOOKBACK_DAYS)).strftime("%Y-%m-%dT00:00:00")
    listing: List[dict] = []
    number = pages = 1
    while number <= min(pages, 10):
        batch, response = _get_json(
            session, RAILADVENT_TOURS_API, per_page=100, page=number, event_type=RAILADVENT_MAINLINE_TOUR,
            modified_after=since, orderby="modified", order="desc", _fields="id,link,date_gmt,modified_gmt")
        if not isinstance(batch, list):
            raise EventSourceError("unexpected tour list format")
        listing += batch
        pages = int(response.headers.get("X-WP-TotalPages") or 1)
        number += 1

    published = {str(item["link"]).rstrip("/"): str(item["date_gmt"]) + "Z" for item in listing}
    on_calendar = {event.url for event in events.values()}
    read: Dict[str, str] = {}
    opened = 0
    for item in listing:
        url, modified = str(item["link"]).rstrip("/"), str(item["modified_gmt"])
        if seen_pages.get(url) == modified:
            continue
        if url in on_calendar:
            read[url] = modified
            continue
        if opened >= TOUR_PAGES_PER_CHECK:
            break
        opened += 1
        time.sleep(TOUR_PAGE_DELAY_S)
        try:
            tour_page = _get(session, url).text
        except EventSourceError as exc:
            logger.warning("RailAdvent tour page skipped until the next check: %s", exc)
            continue
        read[url] = modified
        for event in parse_railadvent_tours(tour_page):
            if event.url == url:
                events[event.key] = event
    for event in events.values():
        event.published = published.get(event.url, "")
    return FetchResult(list(events.values()), complete=False, pages=read)


def parse_railadvent_heritage(payload: Any) -> List[RailEvent]:
    events = []
    for item in payload["events"]:
        venue = item.get("venue") if isinstance(item.get("venue"), dict) else {}
        place = ", ".join(filter(None, (_text(venue.get("venue")), _text(venue.get("city")))))
        categories = [_text(c.get("name")) for c in item.get("categories") or []]
        start = str(item["start_date"])
        events.append(RailEvent(
            key=str(item["url"]).rstrip("/"), title=_text(item["title"]), url=str(item["url"]),
            start_date=start[:10], start_time="" if item.get("all_day") else start[11:16],
            end_date=str(item.get("end_date") or "")[:10], location=place,
            details=", ".join(categories + ([_text(item["cost"])] if item.get("cost") else [])),
        ))
    return events


def fetch_railadvent_heritage(session: requests.Session, seen_pages: Dict[str, str]) -> FetchResult:
    today = datetime.now(LONDON).date().isoformat()
    events: List[RailEvent] = []
    number = pages = 1
    while number <= min(pages, 20):
        payload, _ = _get_json(session, RAILADVENT_HERITAGE_API, per_page=50, page=number, start_date=today)
        try:
            events += parse_railadvent_heritage(payload)
            pages = int(payload.get("total_pages") or 1)
        except (KeyError, TypeError, AttributeError) as exc:
            raise EventSourceError("unexpected heritage event format") from exc
        number += 1
    return FetchResult(events, complete=number > pages)


# ---------------------------------------------------------------------------
# Belmond
# ---------------------------------------------------------------------------

def parse_belmond_journeys(page: str, train: str) -> List[RailEvent]:
    """Read the journey search results embedded in a train's journeys page (Nuxt payload)."""
    script = re.search(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', page, re.DOTALL)
    if not script:
        raise EventSourceError("page layout changed: no journey data found")
    try:
        data = json.loads(script[1])
    except ValueError as exc:
        raise EventSourceError("unreadable journey data") from exc
    events: Dict[str, RailEvent] = {}
    for entry in data:
        if not (isinstance(entry, dict) and "packagePath" in entry and "headline" in entry):
            continue
        # Values are indexes into the payload array.
        item = {k: data[v] if isinstance(v, int) and 0 <= v < len(data) else "" for k, v in entry.items()}
        url = "https://www.belmond.com/en/" + str(item["packagePath"]).strip("/")
        nights = str(item.get("numberOfNights") or "0")
        details = ["Day trip" if nights == "0" else f"{nights} night{'s' if nights != '1' else ''}"]
        if item.get("departures"):
            details.append(f"{item['departures']} departures on sale")
        for field, unit in (("pricePerPerson", "person"), ("pricePerCabin", "cabin")):
            if isinstance(item.get(field), (int, float)) and item[field] > 0:
                details.append(f"from £{item[field]:,.0f} per {unit}")
                break
        events[url] = RailEvent(key=url, title=f"{train}: {_text(item['headline'])}", url=url,
                                location=_text(item.get("packageDepartureStation")), details=", ".join(details))
    return list(events.values())


def fetch_belmond(session: requests.Session, seen_pages: Dict[str, str]) -> FetchResult:
    index = _get(session, BELMOND_URL).text
    trains = sorted(set(re.findall(r'href="/en/trains/europe/uk/([a-z0-9-]+)"', index)))
    events: List[RailEvent] = []
    for slug in trains:
        time.sleep(TOUR_PAGE_DELAY_S)
        page = _get(session, f"{BELMOND_URL}/{slug}/journeys").text
        events += parse_belmond_journeys(page, slug.replace("-", " ").title())
    if not events:
        raise EventSourceError("page layout changed: no journeys found")
    return FetchResult(events)


Fetcher = Callable[[requests.Session, Dict[str, str]], FetchResult]
# source id -> (label, fetcher). Order is also the priority order in pushed alerts.
SOURCES: Dict[str, Tuple[str, Fetcher]] = {
    "uk_railtours": ("UK Railtours", fetch_uk_railtours),
    "railadvent_tours": ("RailAdvent mainline tours", fetch_railadvent_tours),
    "belmond": ("Belmond", fetch_belmond),
    "railadvent_heritage": ("RailAdvent heritage events", fetch_railadvent_heritage),
}


# ---------------------------------------------------------------------------
# Change detection, alerts and scheduling
# ---------------------------------------------------------------------------

def describe_when(start_date: str, start_time: str = "") -> str:
    if not start_date:
        return "dates on site"
    day = date.fromisoformat(start_date)
    return f"{day:%a} {day.day} {day:%b %Y}" + (f" {start_time}" if start_time else "")


def plan_changes(
    stored: Dict[str, dict], result: FetchResult, baseline: Optional[str], today: date, alert_days: int,
) -> Tuple[List[dict], List[Tuple[str, str]], List[str]]:
    """Compare a fetch with the stored rows.

    Returns (rows to save, [(alert kind, event key)], keys no longer listed). ``baseline`` is
    when the source was first read successfully; nothing is "new" during that first read.
    """
    horizon = (today + timedelta(days=alert_days)).isoformat()
    rows, alerts = [], []
    for event in result.events:
        before = stored.get(event.key)
        future = not event.start_date or event.start_date >= today.isoformat()
        row = {**event.__dict__, "cancelled": int(event.cancelled),
               "upcoming_alerted": before["upcoming_alerted"] if before else 0}
        kind = None
        if before is None:
            is_new = baseline is not None and (event.published is None or event.published > baseline)
            if is_new and future and not event.cancelled:
                kind = "new"
        elif future and event.cancelled and not before["cancelled"]:
            kind = "cancelled"
        elif future and not event.cancelled and event.start_date and before["start_date"] != event.start_date:
            kind = "date"
            row["upcoming_alerted"] = 0
        soon = bool(event.start_date) and today.isoformat() <= event.start_date <= horizon
        if soon and not event.cancelled and not row["upcoming_alerted"]:
            kind = kind or "upcoming"
            row["upcoming_alerted"] = 1
        if kind:
            alerts.append((kind, event.key))
        rows.append(row)

    fetched = {event.key for event in result.events}
    # Tours read on earlier checks still need their "coming up" alert as the date approaches.
    if not result.complete:
        for key, before in stored.items():
            if (key not in fetched and before["listed"] and not before["cancelled"]
                    and not before["upcoming_alerted"] and before["start_date"]
                    and today.isoformat() <= before["start_date"] <= horizon):
                alerts.append(("upcoming", key))
                rows.append({**before, "upcoming_alerted": 1})
    withdrawn = [key for key in stored if key not in fetched] if result.complete else []
    return rows, alerts, withdrawn


_ALERT_LABELS = {"cancelled": "CANCELLED", "date": "New date", "new": "New", "upcoming": "Coming up"}
ALERT_KINDS = tuple(_ALERT_LABELS)


def alert_label(kind: str) -> str:
    return _ALERT_LABELS.get(kind, kind)


def format_digest(alerts: List[dict]) -> str:
    """One message for all pending alerts, most important first."""
    order = list(SOURCES)

    def rank(alert: dict) -> tuple:
        source = order.index(alert["source"]) if alert["source"] in order else len(order)
        return ALERT_KINDS.index(alert["kind"]), source, alert["start_date"] or "9999", alert["title"]

    lines = []
    for alert in sorted(alerts, key=rank)[:PUSH_MAX_LINES]:
        place = f" ({alert['location']})" if alert["location"] else ""
        when = describe_when(alert["start_date"], alert["start_time"])
        lines.append(f"{alert_label(alert['kind'])}: {alert['title']}{place}, {when}")
    if len(alerts) > PUSH_MAX_LINES:
        lines.append(f"...and {len(alerts) - PUSH_MAX_LINES} more on the Railtours page")
    return "\n".join(lines)


def push_alerts(db: Any, ntfy_url: str) -> int:
    """Send unsent alerts from the last day as one ntfy message; returns how many were sent."""
    pending = db.pending_rail_event_alerts(_utc_now(-24 * 3600))
    if not pending:
        return 0
    try:
        response = requests.post(
            ntfy_url, data=format_digest(pending).encode("utf-8"), timeout=20,
            headers={"Title": f"Railtours: {len(pending)} alert{'s' if len(pending) != 1 else ''}"})
        response.raise_for_status()
    except requests.RequestException as exc:
        # The URL can contain a private topic name, so it stays out of the log.
        logger.error("Railtour alert push failed (%s); retrying at the next check", type(exc).__name__)
        return 0
    db.mark_rail_event_alerts_pushed([alert["id"] for alert in pending])
    return len(pending)


def _utc_now(offset_s: float = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_s)).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_source(db: Any, source: str, alert_days: int, session: requests.Session) -> int:
    """Fetch one source and store the outcome; returns the number of alerts raised."""
    label, fetcher = SOURCES[source]
    try:
        result = fetcher(session, db.rail_event_pages(source))
    except Exception as exc:  # one broken site must not stop the others
        expected = isinstance(exc, EventSourceError)
        message = str(exc) if expected else f"{type(exc).__name__}: {exc}"
        logger.error("%s check failed: %s", label, message, exc_info=not expected)
        db.record_rail_event_failure(source, _utc_now(), message[:300])
        return 0
    today = datetime.now(LONDON).date()
    rows, alerts, withdrawn = plan_changes(
        db.stored_rail_events(source), result, db.rail_event_baseline(source), today, alert_days)
    db.save_rail_events(source, _utc_now(), rows, alerts, withdrawn, result.pages or {})
    logger.info("%s: %d events read, %d alerts", label, len(result.events), len(alerts))
    return len(alerts)


def check_due_sources(db: Any, interval_s: float, alert_days: int, ntfy_url: Optional[str] = None) -> None:
    """Check every source not attempted within ``interval_s``, then push any alerts."""
    last_checked = db.rail_event_last_checks()
    cutoff = _utc_now(-interval_s)
    with requests.Session() as session:
        session.headers["User-Agent"] = USER_AGENT
        for source in SOURCES:
            if last_checked.get(source, "") <= cutoff:
                check_source(db, source, alert_days, session)
    today = datetime.now(LONDON).date()
    db.purge_rail_events(
        before_date=(today - timedelta(days=KEEP_PAST_DAYS)).isoformat(),
        before_utc=_utc_now(-KEEP_PAST_DAYS * 86400),
        pages_before=(today - timedelta(days=TOUR_LOOKBACK_DAYS + 1)).isoformat())
    if ntfy_url:
        push_alerts(db, ntfy_url)


def start_event_checker(
    db: Any, check_hours: float, alert_days: int, ntfy_url: Optional[str] = None,
) -> Optional[threading.Thread]:
    """Check sources in the background every ``check_hours``; 0 disables checking."""
    if check_hours <= 0:
        return None
    interval_s = check_hours * 3600

    def loop() -> None:
        while True:
            try:
                check_due_sources(db, interval_s, alert_days, ntfy_url)
            except Exception:
                logger.error("Railtour event check failed", exc_info=True)
            # Wake often enough that a restart never delays a check by a whole interval.
            time.sleep(min(interval_s, 900))

    thread = threading.Thread(target=loop, name="rail-events", daemon=True)
    thread.start()
    return thread
