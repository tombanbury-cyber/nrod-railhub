import datetime

from nrod_railhub.schedule_matching import (
    planned_datetime,
    resolve_ranked_candidates,
    schedule_runs_on,
    select_active_schedule_versions,
    service_date_from_train_id,
    uk_date_from_ms,
)


def test_schedule_runs_on_respects_validity_and_weekday():
    wednesday = datetime.date(2026, 3, 4)
    schedule = {
        "schedule_start_date": "2026-03-01",
        "schedule_end_date": "2026-03-31",
        "schedule_days_runs": "0010000",
    }

    assert schedule_runs_on(schedule, wednesday)
    assert not schedule_runs_on(schedule, datetime.date(2026, 3, 5))
    assert not schedule_runs_on(
        {**schedule, "schedule_end_date": "2026-03-03"}, wednesday
    )


def test_active_schedule_versions_prefer_overlay_and_honor_cancellation():
    permanent = {
        "uid": "A12345",
        "start_date": "2026-03-01",
        "stp_indicator": "P",
    }
    overlay = {
        "uid": "A12345",
        "start_date": "2026-03-01",
        "stp_indicator": "O",
    }
    cancellation = {
        "uid": "B12345",
        "start_date": "2026-03-01",
        "stp_indicator": "C",
    }

    assert select_active_schedule_versions([permanent, overlay]) == [overlay]
    assert select_active_schedule_versions([cancellation]) == []


def test_planned_datetime_handles_rail_times_after_midnight():
    schedule = {"start_date": "2026-02-01"}

    assert planned_datetime(
        schedule, "25:15", service_date=datetime.date(2026, 3, 4)
    ) == datetime.datetime(
        2026, 3, 5, 1, 15, tzinfo=datetime.timezone.utc
    )


def test_planned_datetime_and_service_date_use_uk_local_time_in_summer():
    """CIF times are local: 13:00 BST is 12:00 UTC, and 23:30 UTC is already tomorrow in the UK."""
    schedule = {"start_date": "2026-06-01"}

    assert planned_datetime(
        schedule, "13:00", service_date=datetime.date(2026, 7, 1)
    ) == datetime.datetime(2026, 7, 1, 12, 0, tzinfo=datetime.timezone.utc)

    late_utc = int(datetime.datetime(2026, 6, 30, 23, 30, tzinfo=datetime.timezone.utc).timestamp() * 1000)
    assert uk_date_from_ms(late_utc) == datetime.date(2026, 7, 1)


def test_service_date_from_train_id_uses_activation_day():
    observed = datetime.date(2026, 11, 28)

    assert service_date_from_train_id("862C90MK28", observed) == observed
    # Activated yesterday, observed after midnight.
    assert service_date_from_train_id("862C90MK27", observed) == datetime.date(2026, 11, 27)
    # Day of month spanning a month boundary.
    assert service_date_from_train_id("862C90MK30", datetime.date(2026, 12, 1)) == datetime.date(2026, 11, 30)
    # Unrelated or malformed ids give no answer.
    assert service_date_from_train_id("862C90MK15", observed) is None
    assert service_date_from_train_id("123456789", observed) is None


def test_ranked_candidate_ties_are_ambiguous():
    candidates = [
        {"uid": "A12345", "score": (1, 0)},
        {"uid": "B12345", "score": (1, 0)},
    ]

    result = resolve_ranked_candidates(
        candidates,
        rank=lambda candidate: candidate["score"],
        identity=lambda candidate: candidate["uid"],
    )

    assert result.status == "ambiguous"
    assert result.candidate is None
    assert {candidate["uid"] for candidate in result.alternatives} == {"A12345", "B12345"}
