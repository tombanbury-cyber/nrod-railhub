#!/usr/bin/env python3
"""Unit tests for HumanView.match_td_to_schedule method."""

import datetime
from unittest.mock import Mock

from nrod_railhub.views import HumanView
from nrod_railhub.models import VstpSchedule, ItpsSchedule, TrustState, TdState, iso_to_ms


def test_match_via_trust_uid_vstp():
    """Test matching via TRUST train_uid to VSTP schedule."""
    # Create HumanView with mock resolvers
    resolver = Mock()
    smart = Mock()
    smart.lookup.return_value = {"stanox": "87701"}
    resolver.stanox_for_tiploc.return_value = "87701"
    hv = HumanView(resolver=resolver, smart=smart)

    # Setup VSTP schedule
    vs = VstpSchedule(
        uid="C12345",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("CLPHMJC", "12:30", "12:31"), ("VICTRIC", "12:45", "")]
    )
    hv.vstp_by_uid_date[("C12345", "2026-01-17")] = vs
    hv.vstp_by_headcode["2C90"] = [vs]

    # Setup TRUST state with train_uid
    ts = TrustState(
        train_id="123456789",
        train_uid="C12345",
        activated=True,
    )
    hv.trust_by_headcode["2C90"] = ts

    # Setup TD state
    td = TdState(
        descr="2C90",
        area_id="EK",
        to_berth="0152",
        last_time_ms=iso_to_ms("2026-01-17T12:30:00Z") or 0
    )
    hv.td_by_headcode[("EK", "2C90")] = td

    # Test matching
    sched, reason, matched_info = hv.match_td_to_schedule("EK", "2C90")
    
    assert sched is vs
    assert "matched via TRUST train_uid C12345" in reason
    assert matched_info["status"] == "matched"
    assert matched_info["uid"] == "C12345"
    assert matched_info["confidence"] == "high"


def test_match_via_trust_uid_itps():
    """Test matching via TRUST train_uid to ITPS schedule."""
    resolver = Mock()
    smart = Mock()
    smart.lookup.return_value = {"stanox": "87701"}
    resolver.stanox_for_tiploc.return_value = "87701"
    hv = HumanView(resolver=resolver, smart=smart)

    # Setup ITPS schedule
    itps = ItpsSchedule(
        uid="C12345",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("CLPHMJC", "12:30", "12:31"), ("VICTRIC", "12:45", "")]
    )
    hv.sched_by_uid_date[("C12345", "2026-01-17")] = itps
    hv.sched_by_headcode["2C90"] = [itps]

    # Setup TRUST state
    ts = TrustState(
        train_id="123456789",
        train_uid="C12345",
        activated=True,
    )
    hv.trust_by_headcode["2C90"] = ts

    # Setup TD state
    td = TdState(
        descr="2C90",
        area_id="EK",
        to_berth="0152",
        last_time_ms=iso_to_ms("2026-01-17T12:30:00Z") or 0
    )
    hv.td_by_headcode[("EK", "2C90")] = td

    # Test matching
    sched, reason, matched_info = hv.match_td_to_schedule("EK", "2C90")
    
    assert sched is itps
    assert "matched timetable via TRUST train_uid C12345" in reason
    assert matched_info["uid"] == "C12345"


def test_match_via_smart_stanox():
    """Test matching via SMART berth -> STANOX -> station name."""
    # Create mocks
    resolver = Mock()
    smart = Mock()
    hv = HumanView(resolver=resolver, smart=smart)

    # Setup VSTP schedule with locations
    vs1 = VstpSchedule(
        uid="C12345",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("CLPHMJC", "12:30", "12:31"), ("VICTRIC", "12:45", "")]
    )
    vs2 = VstpSchedule(
        uid="C67890",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("MARGAT", "14:30", "14:31"), ("VICTRIC", "15:45", "")]
    )
    hv.vstp_by_headcode["2C90"] = [vs1]  # First candidate

    # Setup TD state
    td = TdState(
        descr="2C90",
        area_id="EK",
        to_berth="0152",
        last_time_ms=iso_to_ms("2026-01-17T12:30:00Z") or 0
    )
    hv.td_by_headcode[("EK", "2C90")] = td

    # Mock SMART lookup to return a STANOX
    smart.lookup.return_value = {"stanox": "87701", "platform": "3"}
    
    # Mock resolver to return station name for STANOX
    resolver.name_for_stanox.return_value = "Clapham Junction"
    
    # Mock resolver to return matching station name for TIPLOC
    def mock_name_for_tiploc(tiploc):
        if tiploc == "CLPHMJC":
            return "Clapham Junction"
        elif tiploc == "VICTRIC":
            return "Victoria"
        elif tiploc == "MARGAT":
            return "Margate"
        return None
    
    resolver.name_for_tiploc.side_effect = mock_name_for_tiploc
    
    # Mock stanox_for_tiploc for area validation
    def mock_stanox_for_tiploc(tiploc):
        if tiploc == "CLPHMJC":
            return "87701"
        elif tiploc == "VICTRIC":
            return "87709"
        elif tiploc == "MARGAT":
            return "88600"
        return None
    
    resolver.stanox_for_tiploc.side_effect = mock_stanox_for_tiploc
    
    # Mock tiploc_to_name for TIPLOC index lookup
    resolver.tiploc_to_name = {
        "CLPHMJC": "Clapham Junction",
        "VICTRIC": "Victoria",
        "MARGAT": "Margate"
    }

    # Test matching
    sched, reason, matched_info = hv.match_td_to_schedule("EK", "2C90")
    
    # Should match via TIPLOC index now (new behavior)
    assert sched is vs1
    assert "TIPLOC index" in reason or "SMART stanox" in reason
    smart.lookup.assert_called_with("EK", "0152")


def test_match_via_time_proximity():
    """Test matching via time proximity fallback."""
    resolver = Mock()
    smart = Mock()
    hv = HumanView(resolver=resolver, smart=smart)

    # Setup two VSTP schedules with different departure times
    vs1 = VstpSchedule(
        uid="C12345",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("CLPHMJC", "12:30", "12:31"), ("VICTRIC", "12:45", "")]
    )
    vs2 = VstpSchedule(
        uid="C67890",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("MARGAT", "14:30", "14:31"), ("VICTRIC", "15:45", "")]
    )
    hv.vstp_by_headcode["2C90"] = [vs1]  # First candidate

    # Setup TD state with time closer to vs1
    td = TdState(
        descr="2C90",
        area_id="EK",
        to_berth="0152",
        last_time_ms=iso_to_ms("2026-01-17T12:29:00+00:00") or 0
    )
    hv.td_by_headcode[("EK", "2C90")] = td

    # Mock SMART to return None (no match)
    smart.lookup.return_value = None
    
    # Mock name_for_tiploc to return Kent station names (passes keyword filter)
    def mock_name_for_tiploc(tiploc):
        names = {"CLPHMJC": "Gillingham", "VICTRIC": "Dover", "MARGAT": "Margate"}
        return names.get(tiploc.upper(), "")
    resolver.name_for_tiploc.side_effect = mock_name_for_tiploc

    # Test matching - should pick vs1 based on time proximity
    sched, reason, matched_info = hv.match_td_to_schedule("EK", "2C90")
    
    assert sched is vs1
    assert "matched by time proximity" in reason
    assert matched_info["status"] == "matched"


def test_match_ambiguous_fallback_does_not_guess():
    """Multiple equally plausible schedules remain unresolved."""
    resolver = Mock()
    smart = Mock()
    hv = HumanView(resolver=resolver, smart=smart)

    # Setup VSTP schedule
    vs = VstpSchedule(
        uid="C12345",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("CLPHMJC", "12:30", "12:31"), ("VICTRIC", "12:45", "")]
    )
    other = VstpSchedule(
        uid="C67890",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("CLPHMJC", "12:30", "12:31"), ("VICTRIC", "12:45", "")]
    )
    hv.vstp_by_headcode["2C90"] = [vs, other]

    # Setup TD state without time
    td = TdState(
        descr="2C90",
        area_id="EK",
        to_berth="0152",
        last_time_ms=0  # No time available
    )
    hv.td_by_headcode[("EK", "2C90")] = td

    # Mock SMART to return None
    smart.lookup.return_value = None
    
    # Mock name_for_tiploc to return Kent station names (passes keyword filter)
    def mock_name_for_tiploc(tiploc):
        names = {"CLPHMJC": "Gillingham", "VICTRIC": "Dover"}
        return names.get(tiploc.upper(), "")
    resolver.name_for_tiploc.side_effect = mock_name_for_tiploc

    # Neither candidate has a stronger identity, location, or time signal.
    sched, reason, matched_info = hv.match_td_to_schedule("EK", "2C90")
    
    assert sched is None
    assert "ambiguous" in reason.lower()
    assert matched_info["status"] == "ambiguous"
    assert matched_info["candidate_uids"] == ["C12345", "C67890"]


def test_match_no_candidates():
    """Test when no candidate schedules exist."""
    resolver = Mock()
    smart = Mock()
    hv = HumanView(resolver=resolver, smart=smart)

    # Setup TD state but no schedules
    td = TdState(
        descr="2C90",
        area_id="EK",
        to_berth="0152",
        last_time_ms=iso_to_ms("2026-01-17T12:30:00Z") or 0
    )
    hv.td_by_headcode[("EK", "2C90")] = td

    # Mock smart to return None to avoid TIPLOC index path
    smart.lookup.return_value = None

    # Test matching
    sched, reason, matched_info = hv.match_td_to_schedule("EK", "2C90")
    
    assert sched is None
    assert "no candidate schedules" in reason
    assert matched_info is None


def test_missing_trust_uid_does_not_fall_back_to_another_headcode_schedule():
    """A known run UID that is absent must not resolve to a different reused-headcode run."""
    hv = HumanView(resolver=Mock(), smart=Mock())
    other_schedule = VstpSchedule(
        uid="C67890",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("CLPHMJC", "12:30", "12:31"), ("VICTRIC", "12:45", "")],
    )
    hv.vstp_by_headcode["2C90"] = [other_schedule]
    hv.trust_by_headcode["2C90"] = TrustState(
        train_id="123456789",
        train_uid="C12345",
    )
    hv.td_by_headcode[("EK", "2C90")] = TdState(
        descr="2C90",
        area_id="EK",
        last_time_ms=iso_to_ms("2026-01-17T12:30:00Z") or 0,
    )

    schedule, reason, info = hv.match_td_to_schedule("EK", "2C90")

    assert schedule is None
    assert "no active schedule for TRUST train_uid C12345" in reason
    assert info["status"] == "unmatched"


def test_trust_run_identity_selects_area_matching_uid_not_global_headcode_state():
    smart = Mock()
    smart.berth_map = {
        ("EK", "0101"): {"stanox": "87001"},
        ("AD", "0201"): {"stanox": "99001"},
    }
    hv = HumanView(resolver=None, smart=smart)
    ek_schedule = VstpSchedule(
        uid="C12345",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("FAVRSHM", "12:30", "12:31"), ("RAMSGTE", "13:00", "")],
    )
    ad_schedule = VstpSchedule(
        uid="C67890",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("WHITLEY", "12:30", "12:31"), ("NEWCAST", "13:00", "")],
    )
    trust_ek = TrustState(
        train_id="111111111",
        train_uid="C12345",
        headcode="2C90",
        last_location="87001",
        last_event_time="2026-01-17T12:29:00+00:00",
    )
    trust_ad = TrustState(
        train_id="222222222",
        train_uid="C67890",
        headcode="2C90",
        last_location="99001",
        last_event_time="2026-01-17T12:29:00+00:00",
    )
    hv.vstp_by_headcode["2C90"] = [ek_schedule, ad_schedule]
    hv.vstp_by_uid_date[("C12345", "2026-01-17")] = ek_schedule
    hv.vstp_by_uid_date[("C67890", "2026-01-17")] = ad_schedule
    hv.trust_by_train_id = {
        trust_ek.train_id: trust_ek,
        trust_ad.train_id: trust_ad,
    }
    hv.trust_by_headcode["2C90"] = trust_ad
    hv.td_by_headcode[("EK", "2C90")] = TdState(
        descr="2C90",
        area_id="EK",
        last_time_ms=iso_to_ms("2026-01-17T12:30:00Z") or 0,
    )

    schedule, reason, info = hv.match_td_to_schedule("EK", "2C90")

    assert schedule is ek_schedule
    assert "area-scoped TRUST train_uid C12345" in reason
    assert info["trust_train_id"] == "111111111"


def test_conflicting_trust_route_does_not_override_td_location(tmp_path):
    """A reused headcode's TRUST UID cannot override a different observed location."""
    resolver = Mock()
    resolver.tiploc_to_name = {
        "THANET": "Thanet Parkway",
        "RAMSGTE": "Ramsgate",
        "GLASGOW": "Glasgow Central",
        "EKILBRD": "East Kilbride",
    }
    resolver.name_for_tiploc.side_effect = resolver.tiploc_to_name.get
    resolver.name_for_stanox.return_value = "Thanet Parkway"
    resolver.stanox_for_tiploc.side_effect = {
        "THANET": "89494",
        "RAMSGTE": "88600",
        "GLASGOW": "84200",
        "EKILBRD": "83500",
    }.get
    smart = Mock()
    smart.lookup.return_value = {"stanox": "89494"}
    smart.berth_map = {("EK", "4979"): {"stanox": "89494"}}
    hv = HumanView(resolver=resolver, smart=smart)
    kent = ItpsSchedule(
        uid="K12345", signalling_id="2J28", start_date="2026-01-17",
        locations=[("THANET", "12:30", "12:31"), ("RAMSGTE", "13:00", "")],
    )
    scotland = ItpsSchedule(
        uid="S12345", signalling_id="2J28", start_date="2026-01-17",
        locations=[("GLASGOW", "", "12:31"), ("EKILBRD", "13:00", "")],
    )
    hv._index_itps_schedule(kent)
    hv._index_itps_schedule(scotland)
    trust = TrustState(train_id="123456789", train_uid="S12345")
    hv.trust_by_headcode["2J28"] = trust
    hv.td_by_headcode[("EK", "2J28")] = TdState(
        descr="2J28", area_id="EK", to_berth="4979",
        last_time_ms=iso_to_ms("2026-01-17T12:30:00Z") or 0,
    )

    for scoped in (False, True):
        if scoped:
            hv.trust_by_area_headcode[("EK", "2J28")] = trust
        fields = hv.get_timetable_fields("2J28", td_area="EK")
        assert fields["uid"] == "K12345"
        assert fields["origin"] == "Thanet Parkway"

    hv = HumanView(resolver=resolver, smart=smart)
    hv._index_itps_schedule(scotland)
    hv.trust_by_headcode["2J28"] = trust
    hv.td_by_headcode[("EK", "2J28")] = TdState(
        descr="2J28", area_id="EK", to_berth="4979",
        last_time_ms=iso_to_ms("2026-01-17T12:30:00Z") or 0,
    )
    fields = hv.get_timetable_fields("2J28", td_area="EK")
    assert fields["match_status"] == "unmatched"
    assert fields["uid"] == ""
    assert fields["origin"] == ""

    from argparse import Namespace
    from nrod_railhub.database import RailDB
    from nrod_railhub.listener import Listener

    db = RailDB(str(tmp_path / "rail.db"), enable_mapper=False)
    try:
        db.upsert_td_state(
            "EK", "2J28", 1, "", "", "4979",
            sched_dep="12:31", origin_name="Glasgow Central", uid="S12345",
        )
        listener = Listener(hv, Namespace(), db=db)
        listener._persist_td_berth_event({
            "msg_type": "CA",
            "td_state": {
                "area_id": "EK", "descr": "2J28", "to_berth": "4979",
                "last_time_ms": iso_to_ms("2026-01-17T12:30:00Z"),
            },
        })
        row = db._conn.execute(
            "SELECT uid, origin_name, sched_dep, operation_type FROM td_state "
            "WHERE td_area=? AND headcode=?", ("EK", "2J28"),
        ).fetchone()
        assert tuple(row) == ("", "", "", "Unknown")
    finally:
        db.close()


def test_match_without_td_state():
    """Test matching when TD state doesn't exist."""
    resolver = Mock()
    smart = Mock()
    hv = HumanView(resolver=resolver, smart=smart)

    # Setup VSTP schedule but no TD state
    vs = VstpSchedule(
        uid="C12345",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("CLPHMJC", "12:30", "12:31"), ("VICTRIC", "12:45", "")]
    )
    hv.vstp_by_headcode["2C90"] = [vs]
    
    # Mock name_for_tiploc to return Kent station names (passes keyword filter)
    def mock_name_for_tiploc(tiploc):
        names = {"CLPHMJC": "Gillingham", "VICTRIC": "Dover"}
        return names.get(tiploc.upper(), "")
    resolver.name_for_tiploc.side_effect = mock_name_for_tiploc

    # A sole candidate is unambiguous even without live location evidence.
    sched, reason, matched_info = hv.match_td_to_schedule("EK", "2C90")
    
    assert sched is vs
    assert "unique loaded schedule candidate" in reason.lower()
    assert matched_info["status"] == "matched"


def test_timetable_fields_report_ambiguous_reused_headcode():
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    hv = HumanView(resolver=Mock(), smart=Mock())
    hv.vstp_by_headcode["2C90"] = [
        VstpSchedule(
            uid="C12345",
            signalling_id="2C90",
            start_date=today,
            end_date=today,
            locations=[("AAA", "", "12:00"), ("BBB", "13:00", "")],
        ),
        VstpSchedule(
            uid="C67890",
            signalling_id="2C90",
            start_date=today,
            end_date=today,
            locations=[("CCC", "", "12:00"), ("DDD", "13:00", "")],
        ),
    ]

    fields = hv.get_timetable_fields("2C90")

    assert fields["uid"] == ""
    assert fields["match_status"] == "ambiguous"
    assert set(fields["match_info"]["candidate_uids"]) == {"C12345", "C67890"}


def test_match_prefers_uid_over_stanox():
    """Test that UID-based matching is preferred over STANOX matching."""
    resolver = Mock()
    smart = Mock()
    hv = HumanView(resolver=resolver, smart=smart)

    # Setup two VSTP schedules
    vs_correct = VstpSchedule(
        uid="C12345",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("CLPHMJC", "12:30", "12:31"), ("VICTRIC", "12:45", "")]
    )
    vs_wrong = VstpSchedule(
        uid="C67890",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("CLPHMJC", "14:30", "14:31"), ("MARGAT", "15:45", "")]
    )
    
    hv.vstp_by_uid_date[("C12345", "2026-01-17")] = vs_correct
    hv.vstp_by_headcode["2C90"] = [vs_wrong]

    # Setup TRUST state with UID pointing to vs_correct
    ts = TrustState(
        train_id="123456789",
        train_uid="C12345",
        activated=True,
    )
    hv.trust_by_headcode["2C90"] = ts

    # Setup TD state
    td = TdState(
        descr="2C90",
        area_id="EK",
        to_berth="0152",
        last_time_ms=iso_to_ms("2026-01-17T12:30:00Z") or 0
    )
    hv.td_by_headcode[("EK", "2C90")] = td

    # Mock SMART and resolver to potentially match vs_wrong via STANOX
    smart.lookup.return_value = {"stanox": "87701"}
    resolver.stanox_for_tiploc.return_value = "87701"
    resolver.name_for_stanox.return_value = "Clapham Junction"
    resolver.name_for_tiploc.return_value = "Clapham Junction"

    # Test matching - should prefer UID match (vs_correct) over STANOX
    sched, reason, matched_info = hv.match_td_to_schedule("EK", "2C90")
    
    assert sched is vs_correct
    assert "TRUST train_uid C12345" in reason
    assert matched_info["uid"] == "C12345"


def test_tiploc_index_matching_with_reused_headcode():
    """Test TIPLOC index correctly matches schedules when headcode is reused.
    
    This is the core new feature: when two schedules use the same headcode but
    serve different routes, the TIPLOC index should match the one that actually
    calls at the TD-resolved station.
    """
    resolver = Mock()
    smart = Mock()
    hv = HumanView(resolver=resolver, smart=smart)

    # Setup two ITPS schedules with same headcode but different routes
    # Schedule 1: King's Cross → Peterborough via Stevenage
    sched_kx_pboro = ItpsSchedule(
        uid="P12345",
        signalling_id="1P42",
        start_date="2026-01-17",
        end_date="2026-01-17",
        days_run="1111111",
        stp_indicator="P",
        locations=[
            ("KNGX", "08:00", "08:05"),  # King's Cross
            ("SVNSTGE", "08:25", "08:26"),  # Stevenage
            ("PBORO", "08:50", "")  # Peterborough
        ]
    )
    
    # Schedule 2: Ramsgate → Victoria via Clapham Junction
    sched_ram_vic = ItpsSchedule(
        uid="R67890",
        signalling_id="1P42",
        start_date="2026-01-17",
        end_date="2026-01-17",
        days_run="1111111",
        stp_indicator="P",
        locations=[
            ("RAMSGTE", "09:00", "09:05"),  # Ramsgate
            ("CLPHMJC", "10:25", "10:26"),  # Clapham Junction
            ("VICTRIC", "10:40", "")  # Victoria
        ]
    )
    
    # Both schedules are valid, first one is stored in headcode index
    hv.sched_by_headcode["1P42"] = [sched_kx_pboro, sched_ram_vic]
    hv.sched_by_uid_date[("P12345", "2026-01-17")] = sched_kx_pboro
    hv.sched_by_uid_date[("R67890", "2026-01-17")] = sched_ram_vic
    
    # Populate TIPLOC index manually (simulating load_schedule_gz)
    for stop_idx, loc_tuple in enumerate(sched_kx_pboro.locations):
        tiploc = loc_tuple[0].strip().upper()
        planned_hhmm = loc_tuple[2] or loc_tuple[1]
        if tiploc not in hv.schedules_by_tiploc:
            hv.schedules_by_tiploc[tiploc] = []
        hv.schedules_by_tiploc[tiploc].append((sched_kx_pboro, stop_idx, planned_hhmm))
    
    for stop_idx, loc_tuple in enumerate(sched_ram_vic.locations):
        tiploc = loc_tuple[0].strip().upper()
        planned_hhmm = loc_tuple[2] or loc_tuple[1]
        if tiploc not in hv.schedules_by_tiploc:
            hv.schedules_by_tiploc[tiploc] = []
        hv.schedules_by_tiploc[tiploc].append((sched_ram_vic, stop_idx, planned_hhmm))
    
    # Setup TD state: train 1P42 observed at Clapham Junction
    td = TdState(
        descr="1P42",
        area_id="VL",  # Victoria area
        to_berth="0152",
        last_time_ms=iso_to_ms("2026-01-17T10:25:00+00:00") or 0
    )
    hv.td_by_headcode[("VL", "1P42")] = td
    
    # Mock SMART to resolve berth to Clapham Junction STANOX
    smart.lookup.return_value = {"stanox": "87701", "platform": "3"}
    
    # Mock resolver to return station name for STANOX
    resolver.name_for_stanox.return_value = "Clapham Junction"
    
    # Mock tiploc_to_name for TIPLOC index lookup
    resolver.tiploc_to_name = {
        "KNGX": "London Kings Cross",
        "SVNSTGE": "Stevenage",
        "PBORO": "Peterborough",
        "RAMSGTE": "Ramsgate",
        "CLPHMJC": "Clapham Junction",
        "VICTRIC": "London Victoria"
    }
    
    # Test matching - should select Ramsgate→Victoria schedule via TIPLOC index
    sched, reason, matched_info = hv.match_td_to_schedule("VL", "1P42", trace=True)
    
    # Assertions
    assert sched is sched_ram_vic, f"Should match Ramsgate→Victoria schedule, got UID {getattr(sched, 'uid', None)}"
    assert "TIPLOC index" in reason, f"Should match via TIPLOC index, got: {reason}"
    assert matched_info is not None, "Should return matched_info for TIPLOC matches"
    assert matched_info["matched_tiploc"] == "CLPHMJC"
    assert matched_info["stop_index"] == 1  # Clapham Junction is 2nd stop (index 1)
    assert "10:2" in matched_info["planned_dt"]  # Should be around 10:25


def test_tiploc_index_populated_by_load_schedule():
    """Test that load_schedule_gz populates the TIPLOC index correctly."""
    import tempfile
    import gzip
    import json
    from datetime import datetime, timezone
    
    resolver = Mock()
    smart = Mock()
    hv = HumanView(resolver=resolver, smart=smart)
    
    # Create a minimal schedule JSON
    schedule_data = {
        "JsonScheduleV1": {
            "transaction_type": "Create",
            "CIF_train_uid": "TEST123",
            "schedule_start_date": "2026-01-17",
            "schedule_end_date": "2026-01-18",
            "schedule_days_runs": "1111111",
            "CIF_stp_indicator": "P",
            "schedule_segment": {
                "signalling_id": "2C90",
                "schedule_location": [
                    {
                        "tiploc_code": "CLPHMJC",
                        "public_departure": "1231"  # HHMM format (4 digits)
                    },
                    {
                        "tiploc_code": "VICTRIC",
                        "public_arrival": "1245"  # HHMM format (4 digits)
                    }
                ]
            }
        }
    }
    
    # Write to temporary gzip file
    with tempfile.NamedTemporaryFile(mode='wb', suffix='.json.gz', delete=False) as f:
        temp_path = f.name
        with gzip.open(f, 'wt', encoding='utf-8') as gz:
            gz.write(json.dumps(schedule_data) + '\n')
    
    try:
        # Load the schedule
        hv.load_schedule_gz(temp_path, service_date="2026-01-17", quiet=True)
        
        # Verify TIPLOC index was populated
        assert "CLPHMJC" in hv.schedules_by_tiploc, "CLPHMJC should be in TIPLOC index"
        assert "VICTRIC" in hv.schedules_by_tiploc, "VICTRIC should be in TIPLOC index"
        
        # Check CLPHMJC entry
        clphmjc_entries = hv.schedules_by_tiploc["CLPHMJC"]
        assert len(clphmjc_entries) >= 1, "Should have at least one entry for CLPHMJC"
        sched_obj, stop_idx, planned_hhmm = clphmjc_entries[0]
        assert stop_idx == 0, "CLPHMJC should be first stop (index 0)"
        assert planned_hhmm == "12:31", "Should use departure time 12:31"
        
        # Check VICTRIC entry
        victric_entries = hv.schedules_by_tiploc["VICTRIC"]
        assert len(victric_entries) >= 1, "Should have at least one entry for VICTRIC"
        sched_obj, stop_idx, planned_hhmm = victric_entries[0]
        assert stop_idx == 1, "VICTRIC should be second stop (index 1)"
        assert planned_hhmm == "12:45", "Should use arrival time 12:45"
        
    finally:
        import os
        os.unlink(temp_path)


def test_match_with_toc_filtering_strict():
    """Test that allowed_tocs filters candidates in strict mode."""
    resolver = Mock()
    smart = Mock()
    hv = HumanView(resolver=resolver, smart=smart)

    # Setup two VSTP schedules with same headcode but different TOCs
    vs_sw = VstpSchedule(
        uid="C12345",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("CLPHMJC", "12:30", "12:31"), ("VICTRIC", "12:45", "")]
    )
    vs_sw.toc_code = "SW"  # Southeastern
    
    vs_gw = VstpSchedule(
        uid="C67890",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("CLPHMJC", "14:30", "14:31"), ("MARGAT", "15:45", "")]
    )
    vs_gw.toc_code = "GW"  # Great Western
    
    hv.vstp_by_headcode["2C90"] = [vs_sw, vs_gw]

    # Setup TD state
    td = TdState(
        descr="2C90",
        area_id="EK",
        to_berth="0152",
        last_time_ms=iso_to_ms("2026-01-17T12:30:00Z") or 0
    )
    hv.td_by_headcode[("EK", "2C90")] = td

    # Mock SMART lookup to return a STANOX
    smart.lookup.return_value = {"stanox": "87701", "platform": "3"}
    
    # Mock resolver to return station name for STANOX
    resolver.name_for_stanox.return_value = "Clapham Junction"
    
    # Mock tiploc_to_name for TIPLOC index lookup
    resolver.tiploc_to_name = {
        "CLPHMJC": "Clapham Junction",
        "VICTRIC": "Victoria",
        "MARGAT": "Margate"
    }
    
    # Populate TIPLOC index
    for stop_idx, loc_tuple in enumerate(vs_sw.locations):
        tiploc = loc_tuple[0].strip().upper()
        planned_hhmm = loc_tuple[2] or loc_tuple[1]
        if tiploc not in hv.schedules_by_tiploc:
            hv.schedules_by_tiploc[tiploc] = []
        hv.schedules_by_tiploc[tiploc].append((vs_sw, stop_idx, planned_hhmm))
    
    for stop_idx, loc_tuple in enumerate(vs_gw.locations):
        tiploc = loc_tuple[0].strip().upper()
        planned_hhmm = loc_tuple[2] or loc_tuple[1]
        if tiploc not in hv.schedules_by_tiploc:
            hv.schedules_by_tiploc[tiploc] = []
        hv.schedules_by_tiploc[tiploc].append((vs_gw, stop_idx, planned_hhmm))

    # Test with allowed_tocs filtering for SW only
    allowed_tocs = {"SW"}
    sched, reason, matched_info = hv.match_td_to_schedule("EK", "2C90", allowed_tocs=allowed_tocs)
    
    # Should match SW schedule and skip GW
    assert sched is vs_sw, f"Should match SW schedule, got UID {getattr(sched, 'uid', None)}"
    assert "TIPLOC index" in reason
    assert matched_info is not None
    assert matched_info["matched_tiploc"] == "CLPHMJC"


def test_match_with_toc_filtering_relaxed_fallback():
    """Test relaxed fallback when no candidates match allowed_tocs."""
    resolver = Mock()
    smart = Mock()
    hv = HumanView(resolver=resolver, smart=smart)

    # Setup VSTP schedule with TOC that's NOT in allowed_tocs
    vs = VstpSchedule(
        uid="C12345",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("CLPHMJC", "12:30", "12:31"), ("VICTRIC", "12:45", "")]
    )
    vs.toc_code = "GW"  # Great Western
    
    hv.vstp_by_headcode["2C90"] = [vs]

    # Setup TD state
    td = TdState(
        descr="2C90",
        area_id="EK",
        to_berth="0152",
        last_time_ms=iso_to_ms("2026-01-17T12:30:00Z") or 0
    )
    hv.td_by_headcode[("EK", "2C90")] = td

    # Mock SMART and resolver
    smart.lookup.return_value = {"stanox": "87701", "platform": "3"}
    resolver.name_for_stanox.return_value = "Clapham Junction"
    resolver.tiploc_to_name = {
        "CLPHMJC": "Clapham Junction",
        "VICTRIC": "Victoria"
    }
    
    # Populate TIPLOC index
    for stop_idx, loc_tuple in enumerate(vs.locations):
        tiploc = loc_tuple[0].strip().upper()
        planned_hhmm = loc_tuple[2] or loc_tuple[1]
        if tiploc not in hv.schedules_by_tiploc:
            hv.schedules_by_tiploc[tiploc] = []
        hv.schedules_by_tiploc[tiploc].append((vs, stop_idx, planned_hhmm))

    # Test with allowed_tocs that doesn't include GW
    allowed_tocs = {"SW"}  # Only allow Southeastern
    sched, reason, matched_info = hv.match_td_to_schedule("EK", "2C90", allowed_tocs=allowed_tocs)
    
    # Should still match via relaxed fallback
    assert sched is vs, "Should match via relaxed fallback"
    assert "relaxed: no mapped TOC candidates" in reason
    assert matched_info is not None


def test_match_with_toc_boost():
    """Test that TOC match gives preference in scoring."""
    resolver = Mock()
    smart = Mock()
    hv = HumanView(resolver=resolver, smart=smart)

    # Setup two VSTP schedules with different times
    vs_sw = VstpSchedule(
        uid="C12345",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("CLPHMJC", "12:35", "12:36"), ("VICTRIC", "12:45", "")]  # Departs 5 min after TD time
    )
    vs_sw.toc_code = "SW"  # Southeastern (in allowed_tocs)
    
    vs_gw = VstpSchedule(
        uid="C67890",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("CLPHMJC", "12:31", "12:32"), ("MARGAT", "15:45", "")]  # Departs 1 min after TD time (closer)
    )
    vs_gw.toc_code = "GW"  # Great Western (not in allowed_tocs)
    
    hv.vstp_by_headcode["2C90"] = [vs_sw, vs_gw]

    # Setup TD state at 12:30
    td = TdState(
        descr="2C90",
        area_id="EK",
        to_berth="0152",
        last_time_ms=iso_to_ms("2026-01-17T12:30:00Z") or 0
    )
    hv.td_by_headcode[("EK", "2C90")] = td

    # Mock SMART and resolver
    smart.lookup.return_value = {"stanox": "87701", "platform": "3"}
    resolver.name_for_stanox.return_value = "Clapham Junction"
    resolver.tiploc_to_name = {
        "CLPHMJC": "Clapham Junction",
        "VICTRIC": "Victoria",
        "MARGAT": "Margate"
    }
    
    # Populate TIPLOC index for both schedules
    for stop_idx, loc_tuple in enumerate(vs_sw.locations):
        tiploc = loc_tuple[0].strip().upper()
        planned_hhmm = loc_tuple[2] or loc_tuple[1]
        if tiploc not in hv.schedules_by_tiploc:
            hv.schedules_by_tiploc[tiploc] = []
        hv.schedules_by_tiploc[tiploc].append((vs_sw, stop_idx, planned_hhmm))
    
    for stop_idx, loc_tuple in enumerate(vs_gw.locations):
        tiploc = loc_tuple[0].strip().upper()
        planned_hhmm = loc_tuple[2] or loc_tuple[1]
        if tiploc not in hv.schedules_by_tiploc:
            hv.schedules_by_tiploc[tiploc] = []
        hv.schedules_by_tiploc[tiploc].append((vs_gw, stop_idx, planned_hhmm))

    # Test with allowed_tocs giving SW preference
    # GW is closer by 4 minutes (1 min vs 5 min delta)
    # But with strict filtering, GW is skipped since it's not in allowed_tocs
    # So SW wins by default
    allowed_tocs = {"SW"}
    sched, reason, matched_info = hv.match_td_to_schedule("EK", "2C90", allowed_tocs=allowed_tocs)
    
    # Should match SW schedule (GW was filtered out in strict mode)
    assert sched is vs_sw, f"Should match SW schedule, got UID {getattr(sched, 'uid', None)}"
    assert "TIPLOC index" in reason


def test_match_from_td_allowed_tocs_cache():
    """Test that allowed_tocs can be read from td_allowed_tocs_cache."""
    resolver = Mock()
    smart = Mock()
    hv = HumanView(resolver=resolver, smart=smart)

    # Initialize the cache
    hv.td_allowed_tocs_cache = {"EK": {"SW", "SE"}}

    # Setup VSTP schedule with TOC
    vs = VstpSchedule(
        uid="C12345",
        signalling_id="2C90",
        start_date="2026-01-17",
        locations=[("CLPHMJC", "12:30", "12:31"), ("VICTRIC", "12:45", "")]
    )
    vs.toc_code = "SW"
    
    hv.vstp_by_headcode["2C90"] = [vs]

    # Setup TD state
    td = TdState(
        descr="2C90",
        area_id="EK",
        to_berth="0152",
        last_time_ms=iso_to_ms("2026-01-17T12:30:00Z") or 0
    )
    hv.td_by_headcode[("EK", "2C90")] = td

    # Mock SMART and resolver
    smart.lookup.return_value = {"stanox": "87701", "platform": "3"}
    resolver.name_for_stanox.return_value = "Clapham Junction"
    resolver.tiploc_to_name = {
        "CLPHMJC": "Clapham Junction",
        "VICTRIC": "Victoria"
    }
    
    # Populate TIPLOC index
    for stop_idx, loc_tuple in enumerate(vs.locations):
        tiploc = loc_tuple[0].strip().upper()
        planned_hhmm = loc_tuple[2] or loc_tuple[1]
        if tiploc not in hv.schedules_by_tiploc:
            hv.schedules_by_tiploc[tiploc] = []
        hv.schedules_by_tiploc[tiploc].append((vs, stop_idx, planned_hhmm))

    # Test matching without explicit allowed_tocs (should use cache)
    sched, reason, matched_info = hv.match_td_to_schedule("EK", "2C90")
    
    # Should match and use cache
    assert sched is vs
    assert "TIPLOC index" in reason


def _cif_record(uid, headcode, days, start="2026-10-17", end="2026-12-12", stp="P", category="XX"):
    return {
        "CIF_train_uid": uid,
        "schedule_start_date": start,
        "schedule_end_date": end,
        "schedule_days_runs": days,
        "CIF_stp_indicator": stp,
        "schedule_segment": {
            "signalling_id": headcode,
            "CIF_train_category": category,
            "CIF_power_type": "EMU",
            "schedule_location": [
                {"tiploc_code": "AAAA", "public_departure": "1300"},
                {"tiploc_code": "BBBB", "public_arrival": "1330"},
            ],
        },
    }


def test_trust_headcode_derived_from_train_id():
    """TRUST movements omit the reporting number, so it is read from train_id."""
    hv = HumanView()
    st = hv.upsert_trust({"body": {"train_id": "862C90MK17", "train_uid": "C43876", "msg_type": "0003"}})
    assert st.headcode == "2C90"
    assert hv.trust_by_headcode["2C90"] is st

    malformed = hv.upsert_trust({"body": {"train_id": "123456789", "train_uid": "C43877"}})
    assert malformed.headcode == ""


def test_load_schedule_gz_keeps_schedules_for_other_weekdays(tmp_path):
    """A Wednesday start must still index Saturday-only trains for later observations."""
    import gzip
    import json

    path = tmp_path / "schedule.json.gz"
    with gzip.open(path, "wt", encoding="utf-8") as gz:
        gz.write(json.dumps({"JsonScheduleV1": _cif_record("P86282", "1S26", "0000010")}) + "\n")

    hv = HumanView()
    hv.load_schedule_gz(str(path), service_date="2026-11-25", quiet=True)

    assert [s.uid for s in hv.sched_by_headcode["1S26"]] == ["P86282"]


def test_persisted_cif_schedules_enrich_td_state(tmp_path):
    """Schedules persisted by an earlier run feed the live matcher without a download."""
    from nrod_railhub.database import RailDB

    db = RailDB(str(tmp_path / "cif.db"), save_raw_json=False)
    db.insert_cif_schedule(_cif_record("P86282", "1S26", "0000010"), "SE")
    # A cancellation of a single date shares the permanent record's UID and start date.
    db.insert_cif_schedule(
        {
            "CIF_train_uid": "P86282",
            "schedule_start_date": "2026-10-17",
            "schedule_end_date": "2026-10-17",
            "CIF_stp_indicator": "C",
        },
        "SE",
    )

    hv = HumanView()
    assert hv.load_schedules_from_db(db, service_date="2026-11-28", quiet=True) == 1
    assert hv.load_schedules_from_db(db, service_date="2026-11-28", quiet=True) == 0

    saturday = iso_to_ms("2026-11-28T13:08:10Z") or 0
    friday = iso_to_ms("2026-11-27T13:08:10Z") or 0
    hv.td_by_headcode[("ZZ", "1S26")] = TdState(descr="1S26", area_id="ZZ", last_time_ms=saturday)
    hv.td_by_headcode[("YY", "1S26")] = TdState(descr="1S26", area_id="YY", last_time_ms=friday)

    matched = hv.get_timetable_fields("1S26", td_area="ZZ")
    assert matched["uid"] == "P86282"
    assert matched["category"] == "XX"
    assert hv.get_timetable_fields("1S26", td_area="YY")["uid"] == ""
    db.close()


def test_schedule_db_is_queried_per_headcode_on_demand(tmp_path):
    """With a schedule DB attached, schedules are pulled in on first sight and rechecked later."""
    from nrod_railhub.database import RailDB

    db = RailDB(str(tmp_path / "lazy.db"), save_raw_json=False)
    hv = HumanView()
    hv.schedule_db = db
    hv.schedule_db_refresh_s = 0  # recheck on every lookup
    hv.td_by_headcode[("ZZ", "1S26")] = TdState(
        descr="1S26", area_id="ZZ", last_time_ms=iso_to_ms("2026-11-28T13:08:10Z") or 0
    )

    assert hv.get_timetable_fields("1S26", td_area="ZZ")["uid"] == ""
    assert "1S26" not in hv.sched_by_headcode  # nothing preloaded

    # Imported later (e.g. by the background all-TOC import) and picked up on the next lookup.
    db.insert_cif_schedule(_cif_record("P86282", "1S26", "0000010", end="2099-12-31"), "ZZ")
    assert hv.get_timetable_fields("1S26", td_area="ZZ")["uid"] == "P86282"
    assert len(hv.sched_by_headcode["1S26"]) == 1  # rechecks don't duplicate
    db.close()


def _vstp_msg(uid="W01880", start="2026-02-16", end="2026-02-16", headcode="8Y92",
              days="1111111", transaction="Create", stp="N", with_segments=True):
    schedule = {
        "CIF_train_uid": uid,
        "schedule_start_date": start,
        "schedule_end_date": end,
        "schedule_days_runs": days,
        "CIF_stp_indicator": stp,
    }
    if with_segments:
        schedule["schedule_segment"] = [{
            "signalling_id": headcode,
            "CIF_train_category": "DD",
            "schedule_location": [
                {"location": {"tiploc": {"tiploc_id": "AAAA"}},
                 "scheduled_departure_time": "130000", "scheduled_arrival_time": " "},
                {"location": {"tiploc": {"tiploc_id": "BBBB"}},
                 "scheduled_arrival_time": "133000", "scheduled_departure_time": " "},
            ],
        }]
    return {"VSTPCIFMsgV1": {"schedule": schedule, "transaction_type": transaction}}


def test_vstp_delete_and_cancellation_remove_the_schedule():
    hv = HumanView()
    assert hv.upsert_vstp(_vstp_msg()) is not None
    assert [s.uid for s in hv.vstp_by_headcode["8Y92"]] == ["W01880"]
    assert hv.vstp_by_headcode["8Y92"][0].days_run == "1111111"

    # Re-sending the same schedule replaces it rather than duplicating it.
    hv.upsert_vstp(_vstp_msg())
    assert len(hv.vstp_by_headcode["8Y92"]) == 1
    assert len(hv.schedules_by_tiploc["AAAA"]) == 1

    delete = _vstp_msg(transaction="Delete", with_segments=False)
    assert HumanView.vstp_withdrawal(delete) == ("W01880", "2026-02-16")
    assert hv.upsert_vstp(delete) is None
    assert "8Y92" not in hv.vstp_by_headcode
    assert ("W01880", "2026-02-16") not in hv.vstp_by_uid_date
    assert hv.schedules_by_tiploc["AAAA"] == []

    hv.upsert_vstp(_vstp_msg())
    assert hv.upsert_vstp(_vstp_msg(stp="C", with_segments=False)) is None
    assert "8Y92" not in hv.vstp_by_headcode


def test_vstp_with_stp_c_but_full_schedule_still_matches():
    """Some real VSTP creates carry STP 'C' with a complete schedule; they must not be dropped."""
    hv = HumanView()
    msg = _vstp_msg(stp="C")

    assert HumanView.vstp_withdrawal(msg) is None
    assert hv.upsert_vstp(msg) is not None
    assert len(hv.vstp_by_headcode["8Y92"]) == 1


def test_persisted_vstp_schedules_are_reloaded_after_restart(tmp_path):
    from nrod_railhub.database import RailDB

    db = RailDB(str(tmp_path / "vstp.db"), save_raw_json=False)
    db.insert_vstp_schedule(_vstp_msg(days="1000000"))

    hv = HumanView()
    assert hv.load_vstp_from_db(db, service_date="2026-02-16", quiet=True) == 1
    assert hv.load_vstp_from_db(db, service_date="2026-02-16", quiet=True) == 0

    loaded = hv.vstp_by_headcode["8Y92"][0]
    assert loaded.days_run == "1000000"
    assert loaded.locations == [("AAAA", "", "13:00"), ("BBBB", "13:30", "")]
    assert hv.schedules_by_tiploc["BBBB"][0][0] is loaded

    assert HumanView().load_vstp_from_db(db, service_date="2026-03-01", quiet=True) == 0  # expired

    db.delete_vstp_schedule("W01880", "2026-02-16")
    assert HumanView().load_vstp_from_db(db, service_date="2026-02-16", quiet=True) == 0
    db.close()


def test_overnight_train_matches_schedule_of_its_activation_day():
    """A Friday-only train seen at 00:20 on Saturday is matched via the TRUST activation day."""
    friday_only = ItpsSchedule(
        uid="P12345", signalling_id="2C90", start_date="2026-10-01", end_date="2026-12-31",
        days_run="0000100", stp_indicator="P",
        locations=[("AAAA", "", "23:50"), ("BBBB", "00:40", "")],
    )

    def lookup(train_id_day):
        hv = HumanView()
        hv.sched_by_headcode["2C90"] = [friday_only]
        hv.sched_by_uid_date[("P12345", "2026-10-01")] = friday_only
        hv.upsert_trust({"body": {
            "train_id": f"862C90MK{train_id_day}", "train_uid": "P12345", "msg_type": "0003",
            "event_timestamp": iso_to_ms("2026-11-28T00:19:00Z"),
        }})
        hv.td_by_headcode[("ZZ", "2C90")] = TdState(
            descr="2C90", area_id="ZZ", last_time_ms=iso_to_ms("2026-11-28T00:20:00Z") or 0
        )
        return hv.match_td_to_schedule("ZZ", "2C90")[0]

    assert lookup("27") is friday_only
    assert lookup("28") is None  # activated on Saturday: the Friday-only schedule does not apply
