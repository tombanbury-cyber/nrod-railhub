"""Tests for railtour event parsing, change detection, alerts and the Railtours page."""

import json
from datetime import date, datetime, timedelta

import pytest

from nrod_railhub import rail_events as re_mod
from nrod_railhub.database import RailDB
from nrod_railhub.rail_events import FetchResult, RailEvent, plan_changes

TODAY = date(2026, 12, 14)


def eventon(event_id, title, start, status="Scheduled", slug="tour", ri="0"):
    return (
        f'<div id="event_{event_id}_0" class="eventon_list_event" data-ri="{ri}r">'
        f"<a itemprop='url'  href='https://www.railadvent.co.uk/events/{slug}'></a>"
        f"<meta itemprop='startDate' content=\"{start}+0:00\" /><meta itemprop='endDate' content=\"{start[:10]}T23:59+0:00\" />"
        f"<meta itemprop='eventStatus' content=\"https://schema.org/Event{status}\" />"
        '<div itemprop="organizer" itemscope=""><meta itemprop="name" content="Railway Touring Company"></div>'
        f"<span class='evoet_title evcal_desc2 evcal_event_title ' itemprop='name'>{title}</span>"
        "<span class='evcal_event_subtitle ' >York &#8211; Edinburgh</span>"
        '<em data-filter="event_type_2" data-v="Steam"></em><em data-filter="event_type_3" data-v="TBC"></em></div>')


def test_uk_railtours_menu_dates():
    page = ('<li class="menu-item"><a href="https://www.ukrailtours.com/product/the-ancient-kingdom/">The Ancient '
            'Kingdom<br/><span class="sub">Saturday 22th August 2026</span></a></li>'
            '<li class="menu-item"><a href="https://www.ukrailtours.com/product/uk-railtours-gift-voucher/">Voucher</a></li>')
    (event,) = re_mod.parse_uk_railtours(page)
    assert (event.title, event.start_date) == ("The Ancient Kingdom", "2026-08-22")


def test_railadvent_tours_skip_stock_movements_and_read_status():
    page = (eventon(1, "ECS Movement", "2026-12-19T01:45", slug="ecs")
            + eventon(2, "The Edinburgh Christmas Market", "2026-12-19T7:00", "Cancelled", "market")
            + eventon(3, "Polar &amp; Express", "2026-12-20T11:00", slug="polar", ri="2"))
    market, polar = re_mod.parse_railadvent_tours(page)
    assert market.cancelled and market.start_date == "2026-12-19" and market.start_time == "07:00"
    assert market.location == "York – Edinburgh"
    assert market.details == "Railway Touring Company, Steam"
    assert polar.title == "Polar & Express" and not polar.cancelled
    assert polar.key.endswith("/polar#2") and polar.url.endswith("/polar")


def test_railadvent_heritage_handles_missing_venue():
    item = {"url": "https://www.railadvent.co.uk/event/santa/", "title": "Santa&#8217;s Special", "all_day": True,
            "start_date": "2026-12-19 00:00:00", "end_date": "2026-12-19 23:59:59", "venue": [], "categories": []}
    (event,) = re_mod.parse_railadvent_heritage({"events": [item]})
    assert (event.title, event.start_date, event.start_time, event.location) == ("Santa’s Special", "2026-12-19", "", "")


def test_belmond_payload():
    payload = [{"packagePath": 1, "headline": 2, "numberOfNights": 3, "departures": 4, "pricePerCabin": 5,
                "packageDepartureStation": 6},
               "trains/europe/uk/royal-scotsman/journeys/wild", "Wild Scotland", "3", "2", 22100, "Edinburgh Waverley"]
    page = f'<script type="application/json" id="__NUXT_DATA__">{json.dumps(payload)}</script>'
    (event,) = re_mod.parse_belmond_journeys(page, "Royal Scotsman")
    assert event.title == "Royal Scotsman: Wild Scotland"
    assert event.url == "https://www.belmond.com/en/trains/europe/uk/royal-scotsman/journeys/wild"
    assert event.details == "3 nights, 2 departures on sale, from £22,100 per cabin"
    with pytest.raises(re_mod.EventSourceError):
        re_mod.parse_belmond_journeys("<html></html>", "Royal Scotsman")


def ev(key="a", start="2027-03-01", **kwargs):
    return RailEvent(key=key, title=key, url=f"https://example.com/{key}", start_date=start, **kwargs)


def stored(event, **kwargs):
    return {event.key: {**event.__dict__, "cancelled": int(event.cancelled), "upcoming_alerted": 0, "listed": 1, **kwargs}}


def alerts_for(existing, events, baseline="2026-12-01T00:00:00Z", complete=True):
    return plan_changes(existing, FetchResult(events, complete), baseline, TODAY, 7)[1]


def test_alert_rules():
    assert alerts_for({}, [ev()], baseline=None) == []  # first read is not news
    assert alerts_for({}, [ev()]) == [("new", "a")]
    assert alerts_for({}, [ev(published="2026-11-01T00:00:00Z")]) == []  # older listing read late
    assert alerts_for({}, [ev(published="2026-12-10T00:00:00Z")]) == [("new", "a")]
    assert alerts_for({}, [ev(start="2026-12-21")], baseline=None) == [("upcoming", "a")]
    assert alerts_for({}, [ev(start="2026-12-22")], baseline=None) == []
    assert alerts_for({}, [ev(start="2026-12-13")]) == []  # already over
    assert alerts_for(stored(ev(start="2026-12-20"), upcoming_alerted=1), [ev(start="2026-12-20")]) == []
    assert alerts_for(stored(ev()), [ev(cancelled=True)]) == [("cancelled", "a")]
    assert alerts_for(stored(ev(cancelled=True)), [ev(cancelled=True)]) == []
    assert alerts_for(stored(ev()), [ev(start="2027-04-01")]) == [("date", "a")]


def test_incremental_source_alerts_for_tours_not_refetched():
    existing = stored(ev(start="2026-12-20"))
    rows, alerts, withdrawn = plan_changes(existing, FetchResult([], complete=False), "2026-12-01T00:00:00Z", TODAY, 7)
    assert alerts == [("upcoming", "a")] and rows[0]["upcoming_alerted"] == 1 and withdrawn == []
    assert plan_changes(existing, FetchResult([]), "x", TODAY, 7)[2] == ["a"]


@pytest.fixture
def db(tmp_path):
    database = RailDB(str(tmp_path / "rail.db"), enable_mapper=False)
    yield database
    database.close()


def soon(days=3):
    return (datetime.now(re_mod.LONDON).date() + timedelta(days=days)).isoformat()


def use_source(monkeypatch, fetcher):
    monkeypatch.setattr(re_mod, "SOURCES", {"uk_railtours": ("UK Railtours", fetcher)})


def test_check_push_and_page(db, monkeypatch):
    from nrod_railhub.web import create_app

    sent = []

    class Reply:
        def raise_for_status(self):
            pass

    monkeypatch.setattr(re_mod.requests, "post", lambda url, **kw: sent.append((url, kw)) or Reply())
    events = [ev("<b>Kent</b> & Sussex", soon(), location="London Victoria")]
    use_source(monkeypatch, lambda session, seen: FetchResult(events))

    re_mod.check_due_sources(db, 3600, 7, "https://ntfy.example/topic")
    assert len(sent) == 1 and "Coming up: <b>Kent</b> & Sussex (London Victoria)" in sent[0][1]["data"].decode()
    re_mod.check_due_sources(db, 3600, 7, "https://ntfy.example/topic")  # not due, nothing pending
    re_mod.check_due_sources(db, 0, 7, "https://ntfy.example/topic")  # due, nothing changed
    assert len(sent) == 1

    client = create_app(db.path).test_client()
    body = client.get("/railtours").get_data(as_text=True)
    assert "&lt;b&gt;Kent&lt;/b&gt; &amp; Sussex" in body and "<b>Kent</b>" not in body
    assert "nav-badge" in body and "Coming up" in body
    assert "No matching events" in client.get("/railtours?q=nothing").get_data(as_text=True)


def test_failed_source_keeps_events_and_is_reported(db, monkeypatch):
    from nrod_railhub.web import create_app

    use_source(monkeypatch, lambda session, seen: FetchResult([ev("Good tour", soon(30))]))
    re_mod.check_due_sources(db, 0, 7)

    def broken(session, seen):
        raise re_mod.EventSourceError("page layout changed")

    use_source(monkeypatch, broken)
    re_mod.check_due_sources(db, 0, 7)
    assert db.stored_rail_events("uk_railtours")["Good tour"]["listed"] == 1
    body = create_app(db.path).test_client().get("/railtours").get_data(as_text=True)
    assert "page layout changed" in body and "Good tour" in body


def test_failed_push_is_retried(db, monkeypatch):
    use_source(monkeypatch, lambda session, seen: FetchResult([ev("Tour", soon())]))

    def fail(url, **kwargs):
        raise re_mod.requests.ConnectionError("down")

    monkeypatch.setattr(re_mod.requests, "post", fail)
    re_mod.check_due_sources(db, 0, 7, "https://ntfy.example/topic")
    assert len(db.pending_rail_event_alerts("2000")) == 1


def test_checker_can_be_disabled():
    assert re_mod.start_event_checker(None, 0, 7) is None
