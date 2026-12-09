#!/usr/bin/env python3
"""Unit tests for data retention functionality."""

import json
import sqlite3
import tempfile
import time
from pathlib import Path

from nrod_railhub.database import RailDB


def test_history_retention_preserves_recent_data_and_signal_parents(tmp_path):
    db = RailDB(
        str(tmp_path / "history.db"), enable_mapper=False,
        retain_td_berth_days=5, retain_td_signal_days=5,
        retain_sclass_observations_days=5, retain_mapper_observations_days=5,
        retain_visualisation_days=5, retention_batch_size=2, retention_max_rows=20,
    )
    db.stop_retention()
    try:
        conn = db._conn
        conn.execute("PRAGMA foreign_keys=ON")
        now = int(time.time() * 1000)
        old, recent = now - 10 * 86400000, now - 86400000
        for ts in (old, recent):
            conn.execute("INSERT INTO td_berth_events(ts_ms, ts_iso, msg_type) VALUES (?, 'time', 'CA')", (ts,))
            conn.execute(
                "INSERT INTO td_berth_movements(ts_ms, ts_iso, td_area, headcode, from_berth, to_berth, source_msg_type) "
                "VALUES (?, 'time', 'EK', '2C90', '1', '2', 'CA')", (ts,),
            )
            conn.execute(
                "INSERT INTO td_sclass_movement_observations("
                "td_area,movement_event_id,movement_ts_ms,movement_ts_iso,headcode,from_berth,to_berth,"
                "source_msg_type,change_event_id,change_ts_ms,change_ts_iso,address,bit,old_state,new_state,dt_ms,weight,evidence_json) "
                "VALUES ('EK',?,?, 'time','2C90','1','2','CA',?,?, 'time','A',1,0,1,0,1,'{}')",
                (ts, ts, ts, ts),
            )
        conn.execute("INSERT INTO td_state(td_area,headcode,last_time_ms) VALUES ('EK','2C90',?)", (old,))
        parent = conn.execute_returning_id(
            "INSERT INTO td_signal_events(ts_ms,ts_iso,msg_type) VALUES (?, 'time', 'SG')", (old,)
        )
        protected_parent = conn.execute_returning_id(
            "INSERT INTO td_signal_events(ts_ms,ts_iso,msg_type) VALUES (?, 'time', 'SG')", (old,)
        )
        for ts, raw_id in ((old, parent), (recent, protected_parent)):
            conn.execute(
                "INSERT INTO td_signal_bytes(ts_ms,ts_iso,area_id,address_int,value_int,address,value,source_type,raw_message_id) "
                "VALUES (?, 'time','EK',1,1,'01','01','SG',?)", (ts, raw_id),
            )
        conn.execute("CREATE TABLE berth_signal_observations(id INTEGER PRIMARY KEY, step_timestamp INTEGER, created_at_ts INTEGER)")
        conn.executemany(
            "INSERT INTO berth_signal_observations(step_timestamp,created_at_ts) VALUES (?,?)",
            [(old, old), (None, old), (recent, recent)],
        )
        conn.execute("CREATE TABLE event(id INTEGER PRIMARY KEY, created_at TEXT)")
        conn.execute("CREATE TABLE route_inference_runs(id INTEGER PRIMARY KEY, started_at TEXT)")
        for table, column in (("event", "created_at"), ("route_inference_runs", "started_at")):
            conn.executemany(
                f"INSERT INTO {table}({column}) VALUES (?)",
                [("2000-01-01T00:00:00Z",), ("2999-01-01T00:00:00Z",)],
            )
        conn.commit()

        result = db.purge_old_data()

        assert result["td_berth"] == 2
        assert result["td_signal"] == 2
        assert result["sclass_observations"] == 1
        assert result["mapper_observations"] == 2
        assert result["visualisation"] == 2
        assert conn.execute("SELECT id FROM td_signal_events").fetchone()[0] == protected_parent
        assert conn.execute("SELECT COUNT(*) FROM td_state").fetchone()[0] == 1
        for table in ("td_berth_events", "td_berth_movements", "td_signal_bytes",
                      "td_sclass_movement_observations", "berth_signal_observations", "event",
                      "route_inference_runs"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 1
    finally:
        db.close()


def test_retention_limits_each_category_and_can_disable_history(tmp_path):
    db = RailDB(str(tmp_path / "limit.db"), enable_mapper=False, retain_trust_days=1,
                retain_td_berth_days=1, retain_td_signal_days=0,
                retention_batch_size=2, retention_max_rows=3)
    db.stop_retention()
    try:
        old = int(time.time() * 1000) - 2 * 86400000
        for i in range(5):
            db._conn.execute("INSERT INTO td_berth_events(ts_ms,ts_iso,msg_type) VALUES (?, 'time', 'CA')", (old,))
            db._conn.execute("INSERT INTO trust_messages(train_id,created_at_ts) VALUES (?,?)", (str(i), old))
        db._conn.execute("INSERT INTO td_signal_events(ts_ms,ts_iso,msg_type) VALUES (?, 'time', 'SG')", (old,))
        db._conn.commit()
        result = db.purge_old_data()
        assert result["td_berth"] == result["trust_messages"] == 3
        assert result["td_signal"] == 0
        assert db._conn.execute("SELECT COUNT(*) FROM td_berth_events").fetchone()[0] == 2
        assert db._conn.execute("SELECT COUNT(*) FROM td_signal_events").fetchone()[0] == 1
        assert db.purge_old_data()["td_berth"] == 2
    finally:
        db.close()


def test_cif_retention_preserves_locations_for_newer_stp_variant(tmp_path):
    db = RailDB(str(tmp_path / "cif.db"), enable_mapper=False, retain_cif_days=1)
    db.stop_retention()
    try:
        old = int(time.time() * 1000) - 2 * 86400000
        recent = int(time.time() * 1000)
        db._conn.executemany(
            "INSERT INTO cif_schedules(uid,schedule_start_date,CIF_stp_indicator,created_at_ts) VALUES (?,?,?,?)",
            [("U1", "2026-01-01", "P", old), ("U1", "2026-01-01", "O", recent),
             ("U2", "2026-01-01", None, old)],
        )
        db._conn.execute(
            "INSERT INTO cif_schedule_locations(uid,schedule_start_date,segment_index,location_index) VALUES ('U1','2026-01-01',0,0)"
        )
        db._conn.commit()
        assert db.purge_old_data()["cif_schedules"] == 2
        assert db._conn.execute("SELECT COUNT(*) FROM cif_schedule_locations").fetchone()[0] == 1
        assert db._conn.execute("SELECT CIF_stp_indicator FROM cif_schedules").fetchone()[0] == "O"
    finally:
        db.close()


def test_purge_trust_messages():
    """Test purging old trust_messages."""
    # Create temporary database
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp_db:
        db_path = tmp_db.name
    
    try:
        # Create database without retention
        db = RailDB(db_path, enable_mapper=False)
        
        # Insert test messages with different timestamps
        now_ms = int(time.time() * 1000)
        old_ms = now_ms - (10 * 24 * 60 * 60 * 1000)  # 10 days ago
        recent_ms = now_ms - (2 * 24 * 60 * 60 * 1000)  # 2 days ago
        
        # Insert old message
        test_body_old = {
            "train_id": "OLD_TRAIN_001",
            "actual_timestamp": str(old_ms),
            "event_type": "DEPARTURE"
        }
        db.insert_trust_message(test_body_old)
        
        # Manually update created_at_ts to old timestamp
        cursor = db._conn.cursor()
        cursor.execute(
            "UPDATE trust_messages SET created_at_ts=? WHERE train_id=?",
            (old_ms, "OLD_TRAIN_001")
        )
        db._conn.commit()
        
        # Insert recent message
        test_body_recent = {
            "train_id": "RECENT_TRAIN_001",
            "actual_timestamp": str(recent_ms),
            "event_type": "ARRIVAL"
        }
        db.insert_trust_message(test_body_recent)
        
        # Manually update created_at_ts to recent timestamp
        cursor.execute(
            "UPDATE trust_messages SET created_at_ts=? WHERE train_id=?",
            (recent_ms, "RECENT_TRAIN_001")
        )
        db._conn.commit()
        
        # Verify both messages exist
        cursor.execute("SELECT COUNT(*) FROM trust_messages")
        assert cursor.fetchone()[0] == 2
        
        # Purge messages older than 5 days (should delete the old one)
        cutoff_ms = now_ms - (5 * 24 * 60 * 60 * 1000)
        deleted = db._purge_trust_messages(cutoff_ms, 1000)
        
        # Verify only 1 message was deleted
        assert deleted == 1
        
        # Verify only recent message remains
        cursor.execute("SELECT COUNT(*) FROM trust_messages")
        assert cursor.fetchone()[0] == 1
        
        cursor.execute("SELECT train_id FROM trust_messages")
        remaining_train_id = cursor.fetchone()[0]
        assert remaining_train_id == "RECENT_TRAIN_001"
        
        db.close()
    finally:
        Path(db_path).unlink(missing_ok=True)


def test_purge_vstp_schedules():
    """Test purging old vstp_schedules and their locations."""
    # Create temporary database
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp_db:
        db_path = tmp_db.name
    
    try:
        # Create database without retention
        db = RailDB(db_path, enable_mapper=False)
        
        # Insert test schedules with different timestamps
        now_ms = int(time.time() * 1000)
        old_ms = now_ms - (10 * 24 * 60 * 60 * 1000)  # 10 days ago
        recent_ms = now_ms - (2 * 24 * 60 * 60 * 1000)  # 2 days ago
        
        # Insert old schedule
        test_vstp_old = {
            "VSTPCIFMsgV1": {
                "schedule_start_date": "2026-01-01",
                "schedule_end_date": "2026-01-01",
                "CIF_train_uid": "OLD_UID_001",
                "schedule": {
                    "schedule_segment": [
                        {
                            "signalling_id": "2C90",
                            "schedule_location": [
                                {"tiploc": "CLPHMJC", "scheduled_departure_time": "12:30"}
                            ]
                        }
                    ]
                }
            }
        }
        db.insert_vstp_schedule(test_vstp_old)
        
        # Manually update created_at_ts to old timestamp
        cursor = db._conn.cursor()
        cursor.execute(
            "UPDATE vstp_schedules SET created_at_ts=? WHERE uid=?",
            (old_ms, "OLD_UID_001")
        )
        db._conn.commit()
        
        # Insert recent schedule
        test_vstp_recent = {
            "VSTPCIFMsgV1": {
                "schedule_start_date": "2026-02-01",
                "schedule_end_date": "2026-02-01",
                "CIF_train_uid": "RECENT_UID_001",
                "schedule": {
                    "schedule_segment": [
                        {
                            "signalling_id": "2C91",
                            "schedule_location": [
                                {"tiploc": "VICTRIC", "scheduled_arrival_time": "12:45"}
                            ]
                        }
                    ]
                }
            }
        }
        db.insert_vstp_schedule(test_vstp_recent)
        
        # Manually update created_at_ts to recent timestamp
        cursor.execute(
            "UPDATE vstp_schedules SET created_at_ts=? WHERE uid=?",
            (recent_ms, "RECENT_UID_001")
        )
        db._conn.commit()
        
        # Verify both schedules exist
        cursor.execute("SELECT COUNT(*) FROM vstp_schedules")
        assert cursor.fetchone()[0] == 2
        
        cursor.execute("SELECT COUNT(*) FROM vstp_schedule_locations")
        assert cursor.fetchone()[0] == 2
        
        # Purge schedules older than 5 days (should delete the old one)
        cutoff_ms = now_ms - (5 * 24 * 60 * 60 * 1000)
        deleted = db._purge_vstp_schedules(cutoff_ms, 1000)
        
        # Verify only 1 schedule was deleted
        assert deleted == 1
        
        # Verify only recent schedule remains
        cursor.execute("SELECT COUNT(*) FROM vstp_schedules")
        assert cursor.fetchone()[0] == 1
        
        cursor.execute("SELECT uid FROM vstp_schedules")
        remaining_uid = cursor.fetchone()[0]
        assert remaining_uid == "RECENT_UID_001"
        
        # Verify location was also deleted
        cursor.execute("SELECT COUNT(*) FROM vstp_schedule_locations")
        assert cursor.fetchone()[0] == 1
        
        cursor.execute("SELECT uid FROM vstp_schedule_locations")
        remaining_loc_uid = cursor.fetchone()[0]
        assert remaining_loc_uid == "RECENT_UID_001"
        
        db.close()
    finally:
        Path(db_path).unlink(missing_ok=True)


def test_batched_deletion():
    """Test that batched deletion works correctly with large datasets."""
    # Create temporary database
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp_db:
        db_path = tmp_db.name
    
    try:
        # Create database without retention
        db = RailDB(db_path, enable_mapper=False)
        
        # Insert 100 old messages
        now_ms = int(time.time() * 1000)
        old_ms = now_ms - (10 * 24 * 60 * 60 * 1000)  # 10 days ago
        
        cursor = db._conn.cursor()
        for i in range(100):
            test_body = {
                "train_id": f"TRAIN_{i:03d}",
                "actual_timestamp": str(old_ms),
                "event_type": "DEPARTURE"
            }
            db.insert_trust_message(test_body)
            # Manually update created_at_ts to old timestamp
            cursor.execute(
                "UPDATE trust_messages SET created_at_ts=? WHERE train_id=?",
                (old_ms, f"TRAIN_{i:03d}")
            )
        db._conn.commit()
        
        # Verify all messages exist
        cursor.execute("SELECT COUNT(*) FROM trust_messages")
        assert cursor.fetchone()[0] == 100
        
        # Purge with small batch size (10)
        cutoff_ms = now_ms - (5 * 24 * 60 * 60 * 1000)
        deleted = db._purge_trust_messages(cutoff_ms, 10)
        
        # Verify all 100 messages were deleted
        assert deleted == 100
        
        cursor.execute("SELECT COUNT(*) FROM trust_messages")
        assert cursor.fetchone()[0] == 0
        
        db.close()
    finally:
        Path(db_path).unlink(missing_ok=True)


def test_purge_old_data_method():
    """Test the high-level purge_old_data method."""
    # Create temporary database
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp_db:
        db_path = tmp_db.name
    
    try:
        # Create database with retention settings (but don't start thread)
        db = RailDB(
            db_path,
            enable_mapper=False,
            retain_trust_days=5,
            retain_vstp_days=7,
        )
        # Stop the retention thread immediately
        db.stop_retention()
        
        # Insert old data
        now_ms = int(time.time() * 1000)
        old_ms = now_ms - (10 * 24 * 60 * 60 * 1000)  # 10 days ago
        
        # Insert old trust message
        test_body = {
            "train_id": "OLD_TRAIN",
            "actual_timestamp": str(old_ms),
            "event_type": "DEPARTURE"
        }
        db.insert_trust_message(test_body)
        
        # Manually update created_at_ts to old timestamp
        cursor = db._conn.cursor()
        cursor.execute(
            "UPDATE trust_messages SET created_at_ts=? WHERE train_id=?",
            (old_ms, "OLD_TRAIN")
        )
        db._conn.commit()
        
        # Insert old vstp schedule
        test_vstp = {
            "VSTPCIFMsgV1": {
                "schedule_start_date": "2026-01-01",
                "CIF_train_uid": "OLD_UID",
                "schedule": {"schedule_segment": [{"signalling_id": "2C90"}]}
            }
        }
        db.insert_vstp_schedule(test_vstp)
        
        # Update timestamps to old
        cursor.execute("UPDATE vstp_schedules SET created_at_ts=? WHERE uid=?", (old_ms, "OLD_UID"))
        db._conn.commit()
        
        # Run purge
        result = db.purge_old_data()
        
        # Verify deletion counts
        assert result['trust_messages'] == 1
        assert result['vstp_schedules'] == 1
        
        # Verify data was deleted
        cursor.execute("SELECT COUNT(*) FROM trust_messages")
        assert cursor.fetchone()[0] == 0
        
        cursor.execute("SELECT COUNT(*) FROM vstp_schedules")
        assert cursor.fetchone()[0] == 0
        
        db.close()
    finally:
        Path(db_path).unlink(missing_ok=True)


def test_retention_with_no_settings():
    """Test that purge_old_data does nothing when retention is not configured."""
    # Create temporary database
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp_db:
        db_path = tmp_db.name
    
    try:
        # Create database without retention settings
        db = RailDB(db_path, enable_mapper=False)
        
        # Insert data
        test_body = {
            "train_id": "TEST_TRAIN",
            "actual_timestamp": str(int(time.time() * 1000)),
            "event_type": "DEPARTURE"
        }
        db.insert_trust_message(test_body)
        
        # Run purge (should do nothing)
        result = db.purge_old_data()
        
        # Verify no deletions
        assert result['trust_messages'] == 0
        assert result['vstp_schedules'] == 0
        
        # Verify data still exists
        cursor = db._conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM trust_messages")
        assert cursor.fetchone()[0] == 1
        
        db.close()
    finally:
        Path(db_path).unlink(missing_ok=True)
