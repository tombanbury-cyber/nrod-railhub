"""Tests for the optional Realtime Trains location lookup."""

from unittest.mock import Mock

import pytest
import requests
from flask import Flask

from nrod_railhub import rtt, web


@pytest.fixture
def client(tmp_path, monkeypatch):
    app = Flask("rtt-test")
    monkeypatch.setattr(web, "Flask", lambda *args, **kwargs: app)
    monkeypatch.setattr(app, "run", lambda **kwargs: None)
    web.start_web_dashboard(str(tmp_path / "rail.db"), 8088, str(tmp_path / "nrod.yaml"))
    return app.test_client()


def test_location_lookup_uses_server_token_without_redirects(monkeypatch):
    monkeypatch.setenv("NROD_RAILHUB_RTT_TOKEN", "test-token")
    get = Mock(return_value=Mock(status_code=200, json=lambda: {"services": []}))
    monkeypatch.setattr(rtt.requests, "get", get)

    assert rtt.lookup_location("CLJ", "2026-12-09T12:00", 120) == {"services": []}
    args, kwargs = get.call_args
    assert args[0] == "https://data.rtt.io/gb-nr/location"
    assert kwargs["headers"]["Authorization"] == "Bearer test-token"
    assert kwargs["params"] == {"code": "CLJ", "timeFrom": "2026-12-09T12:00", "timeWindow": 120}
    assert kwargs["allow_redirects"] is False
    assert kwargs["timeout"] == 10


def test_location_lookup_handles_empty_and_errors(monkeypatch):
    monkeypatch.setenv("NROD_RAILHUB_RTT_TOKEN", "test-token")
    get = Mock(return_value=Mock(status_code=204))
    monkeypatch.setattr(rtt.requests, "get", get)
    assert rtt.lookup_location("CLJ", "", 60) == {"services": []}

    get.return_value = Mock(status_code=429)
    with pytest.raises(rtt.RTTError, match="rate limit"):
        rtt.lookup_location("CLJ", "", 60)
    get.return_value = Mock(status_code=302)
    with pytest.raises(rtt.RTTError, match="HTTP 302"):
        rtt.lookup_location("CLJ", "", 60)
    get.return_value = Mock(status_code=200, json=lambda: {"services": ["invalid"]})
    with pytest.raises(rtt.RTTError, match="invalid service"):
        rtt.lookup_location("CLJ", "", 60)
    get.side_effect = requests.ConnectionError("test-token")
    with pytest.raises(rtt.RTTError) as error:
        rtt.lookup_location("CLJ", "", 60)
    assert "test-token" not in str(error.value)


def test_location_lookup_requires_token(monkeypatch):
    monkeypatch.delenv("NROD_RAILHUB_RTT_TOKEN", raising=False)
    with pytest.raises(rtt.RTTError, match="NROD_RAILHUB_RTT_TOKEN"):
        rtt.lookup_location("CLJ", "", 60)


def test_location_page_displays_identifiers_times_and_status(client, monkeypatch):
    lookup = Mock(return_value={
        "systemStatus": {"realtimeNetworkRail": "REALTIME_DATA_LIMITED"},
        "services": [{
            "scheduleMetadata": {
                "trainReportingIdentity": "2C90",
                "identity": "C43876",
                "departureDate": "2026-12-09",
                "uniqueIdentity": "gb-nr:C43876:2026-12-09",
            },
            "origin": [{"location": {"description": "<London>"}}],
            "destination": [{"location": {"description": "Brighton"}}],
            "temporalData": {
                "departure": {
                    "scheduleInternal": "2026-12-09T12:00:00Z",
                    "realtimeForecast": "2026-12-09T12:05:00Z",
                }
            },
        }],
    })
    monkeypatch.setattr(web, "lookup_location", lookup)

    response = client.get("/rtt?code=clj&time_from=2026-12-09T12%3A00&window=120")
    text = response.get_data(as_text=True)
    assert response.status_code == 200
    lookup.assert_called_once_with("CLJ", "2026-12-09T12:00", 120, None)
    assert "C43876" in text and "2C90" in text
    assert "gb-nr:C43876:2026-12-09" in text
    assert "&lt;London&gt;" in text and "<London>" not in text
    assert "Forecast 2026-12-09T12:05:00Z" in text
    assert "REALTIME_DATA_LIMITED" in text
    assert "/trust?headcode=2C90&amp;view=state" in text
    assert "not TRUST train IDs" in text


def test_location_page_shows_cancellation_and_empty_results(client, monkeypatch):
    lookup = Mock(return_value={"services": [{
        "scheduleMetadata": {"identity": "C43876"},
        "temporalData": {"displayAs": "CANCELLED", "departure": {}},
    }]})
    monkeypatch.setattr(web, "lookup_location", lookup)
    assert b"Cancelled" in client.get("/rtt?code=CLJ").data
    lookup.return_value = {"services": []}
    assert b"No services found" in client.get("/rtt?code=CLJ").data


def test_location_page_validates_and_reports_failures(client, monkeypatch):
    lookup = Mock(side_effect=rtt.RTTError("Realtime Trains rate limit reached."))
    monkeypatch.setattr(web, "lookup_location", lookup)
    assert client.get("/rtt?code=CLJ&window=1440").status_code == 400
    assert client.get("/rtt?code=CLJ&time_from=not-a-date").status_code == 400
    assert client.get("/rtt?code=CLJ&time_from=2026-12-09").status_code == 400
    assert not lookup.called
    response = client.get("/rtt?code=CLJ")
    assert response.status_code == 502
    assert b"rate limit" in response.data


def test_location_page_uses_yaml_token_and_environment_override(client, tmp_path, monkeypatch):
    (tmp_path / "nrod.yaml").write_text('rtt_token: "yaml-token"\n', encoding="utf-8")
    monkeypatch.delenv("NROD_RAILHUB_RTT_TOKEN", raising=False)
    get = Mock(return_value=Mock(status_code=204))
    monkeypatch.setattr(rtt.requests, "get", get)

    assert client.get("/rtt?code=CLJ").status_code == 200
    assert get.call_args.kwargs["headers"]["Authorization"] == "Bearer yaml-token"
    assert b"yaml-token" not in client.get("/config").data

    monkeypatch.setenv("NROD_RAILHUB_RTT_TOKEN", "environment-token")
    assert client.get("/rtt?code=CLJ").status_code == 200
    assert get.call_args.kwargs["headers"]["Authorization"] == "Bearer environment-token"


def test_location_page_rejects_non_string_yaml_token(client, tmp_path, monkeypatch):
    (tmp_path / "nrod.yaml").write_text("rtt_token: 12345\n", encoding="utf-8")
    monkeypatch.delenv("NROD_RAILHUB_RTT_TOKEN", raising=False)
    response = client.get("/rtt?code=CLJ")
    assert response.status_code == 502
    assert b"must be a string" in response.data
    assert b"12345" not in response.data
