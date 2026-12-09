#!/usr/bin/env python3
"""STOMP message listener for nrod_railhub."""

from __future__ import annotations

import argparse
import json
from queue import Empty, Full, Queue
import sys
import threading
import time
from collections import defaultdict
from typing import Any, Dict, Optional

import stomp

from .models import utc_now_iso, utc_now_ms, ms_to_iso_utc, safe_int
from .views import HumanView
from .database import RailDB
from .logging_config import get_logger
from .interesting import classify_train_operation

logger = get_logger("listener")



def _normalize_arg_value(val):
    """Coerce string-like 'None'/'null'/'', and whitespace-only, to real None."""
    if val is None:
        return None
    if isinstance(val, str):
        s = val.strip()
        if not s or s.lower() in ("none", "null"):
            return None
        return s
    return val

def _normalize_area_list(val):
    """
    Accepts None, list, or comma-separated string.
    Returns None or list[str] with any 'None'/'null'/empty entries removed.
    """
    if val is None:
        return None
    if isinstance(val, str):
        s = val.strip()
        if not s or s.lower() in ("none", "null"):
            return None
        items = [p.strip() for p in s.split(",") if p.strip() and p.strip().lower() not in ("none", "null")]
        return items or None
    if isinstance(val, (list, tuple)):
        items = [str(p).strip() for p in val if p is not None]
        items = [p for p in items if p and p.lower() not in ("none", "null")]
        return items or None
    # unknown type — leave as-is
    return val


class Listener(stomp.ConnectionListener):
    def __init__(self, hv: HumanView, args: argparse.Namespace, db: Optional[RailDB] = None, 
                 output_callback: Optional[callable] = None,
                 trust_callback: Optional[callable] = None,
                 vstp_callback: Optional[callable] = None,
                 db_callback: Optional[callable] = None,
                 subscribe_callback: Optional[callable] = None) -> None:
        self.hv = hv
        self.args = args
        
        
        # Then, in Listener.__init__ (or immediately after args are attached), call:
        self.args.headcode = _normalize_arg_value( getattr(self.args, "headcode", None) )
        # td_area may be list or CSV string
        self.args.td_area = _normalize_area_list( getattr(self.args, "td_area", None) )
        
        
        self.db = db
        self.output_callback = output_callback  # Optional callback for custom output handling (TD messages)
        self.trust_callback = trust_callback  # Optional callback for TRUST messages
        self.vstp_callback = vstp_callback  # Optional callback for VSTP messages
        self.db_callback = db_callback  # Optional callback for database operations
        self.subscribe_callback = subscribe_callback  # Optional callback invoked on (re)connect to subscribe to topics

        # Initialize TOC-TD area cache on HumanView for filtering candidates
        self.hv.td_allowed_tocs_cache = {}
        if not hasattr(self.hv, "td_allowed_tocs_cache_lock"):
            self.hv.td_allowed_tocs_cache_lock = threading.Lock()

        self.connected_at: Optional[str] = None
        self.last_message_at: Optional[str] = None
        self.msg_count_total = 0
        self.msg_count_by_dest = defaultdict(int)
        # Per-headcode de-dup state for human output
        self._last_output: Dict[tuple[str,str], str] = {}
        self._last_output_ts: Dict[tuple[str,str], float] = {}
        self._print_lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._reconnect_count = 0
        self._db_work_q: Queue[Dict[str, Any]] = Queue()
        self._last_db_queue_log_at = 0.0
        self._db_worker_stop = threading.Event()
        self._db_worker_thread: Optional[threading.Thread] = None

        # Rendering/output is kept off the STOMP receiver thread.
        # A bounded queue prevents an unexpectedly slow output callback
        # from causing unbounded memory growth.
        self._output_work_q: Queue[tuple[Optional[str], str]] = Queue(maxsize=256)
        self._output_worker_stop = threading.Event()
        self._output_worker_thread: Optional[threading.Thread] = None

    def _ensure_output_worker(self) -> None:
        """Start the background rendering/output worker on first use."""
        with self._lifecycle_lock:
            if (
                self._output_worker_thread
                and self._output_worker_thread.is_alive()
            ):
                return

            self._output_worker_stop.clear()
            self._output_worker_thread = threading.Thread(
                target=self._output_worker_loop,
                name="train-output-worker",
                daemon=True,
            )
            self._output_worker_thread.start()

    def _output_worker_loop(self) -> None:
        """Render train updates and perform output callbacks off-thread."""
        while not self._output_worker_stop.is_set():
            try:
                td_area, headcode = self._output_work_q.get(timeout=0.5)
            except Empty:
                continue

            try:
                self._render_and_print_train_update(td_area, headcode)
            except Exception as exc:
                logger.error(
                    "Background train rendering/output failed: "
                    f"{type(exc).__name__}: {exc}"
                )
            finally:
                self._output_work_q.task_done()

    def _queue_train_update(
        self,
        td_area: Optional[str],
        headcode: Optional[str],
    ) -> bool:
        """
        Queue a train update for background rendering.

        If the queue is full, discard the oldest pending update and retain
        the newest one. This is preferable for a live display because stale
        train states are less useful than current ones.
        """
        if not headcode:
            return False

        self._ensure_output_worker()

        work_item = (td_area, str(headcode))

        try:
            self._output_work_q.put_nowait(work_item)
            return True
        except Full:
            pass

        # Drop the oldest queued update to make room for the latest state.
        try:
            self._output_work_q.get_nowait()
            self._output_work_q.task_done()
        except Empty:
            return False

        try:
            self._output_work_q.put_nowait(work_item)
            return True
        except Full:
            return False

    def _print_train_update(
        self,
        td_area: str | None,
        headcode: str | None = None,
    ) -> bool:
        """
        Queue rendering/output without blocking the STOMP receiver thread.

        Supports both call styles:
          * _print_train_update(td_area, headcode)  (TD)
          * _print_train_update(headcode)           (VSTP/TRUST convenience)
        """
        # Back-compat: called as _print_train_update(headcode)
        if headcode is None:
            headcode = td_area
            td_area = None

        return self._queue_train_update(td_area, headcode)

    def _render_and_print_train_update(
        self,
        td_area: Optional[str],
        headcode: str,
    ) -> bool:
        """Render and emit one train update on the output worker."""
        if not headcode:
            return False

        trace = getattr(self.args, "trace_headcode", False) and (
            (
                getattr(self.args, "headcode", None)
                and str(headcode) == self.args.headcode
            )
            or (
                getattr(self.args, "uid", None)
                and self.hv.headcode_by_uid.get(self.args.uid) == str(headcode)
            )
        )

        if td_area:
            text = self.hv.render_for_td(
                td_area,
                str(headcode),
                width=self.args.width,
                trace=trace,
            )
        else:
            text = self.hv.render_for_headcode(
                str(headcode),
                width=self.args.width,
                trace=trace,
            )

        if not text:
            return False

        key = (td_area or "?", str(headcode))
        now = time.time()

        with self._print_lock:
            last = self._last_output.get(key)
            last_ts = self._last_output_ts.get(key, 0.0)

            if (
                self.args.only_changes
                and last == text
                and (now - last_ts) < float(self.args.repeat_after)
            ):
                return False

            self._last_output[key] = text
            self._last_output_ts[key] = now

        if self.output_callback:
            self.output_callback(text)
        else:
            print(text)

        return True



    
    def on_connecting(self, host_and_port):
        try:
            h, p = host_and_port
        except Exception:
            h, p = "?", "?"
        logger.info(f"Connecting TCP to {h}:{p} ...")

    def on_connected(self, frame) -> None:
        with self._lifecycle_lock:
            self.connected_at = utc_now_iso()
            self._reconnect_count += 1

        # Defensive header extraction: frame or headers may be None
        headers = getattr(frame, "headers", {}) or {}
        session = headers.get("session", "?")
        server = headers.get("server", "?")
        version = headers.get("version", "?")

        logger.info(f"CONNECTED. version={version} session={session} server={server} reconnect_count={self._reconnect_count}")

        # Re-subscribe after a reconnect so the broker resumes delivery.
        if self.subscribe_callback:
            try:
                self.subscribe_callback()
                logger.info("Re-subscribed to topics after reconnect")
            except Exception as e:
                logger.error(f"Failed to re-subscribe after reconnect: {type(e).__name__}: {e}")

    def on_disconnected(self) -> None:
        logger.error("Disconnected. Attempting to reconnect...")

    def on_heartbeat_timeout(self) -> None:
        logger.error("Heartbeat timeout detected. Connection may be frozen; waiting for reconnect...")

    def on_receiver_loop_completed(self, frame) -> None:
        logger.warning("STOMP receiver loop ended. Connection lost if not already reconnecting.")

    def on_error(self, frame) -> None:
        body = getattr(frame, "body", "")
        hdrs = getattr(frame, "headers", {})
        logger.error(f"STOMP ERROR headers={hdrs} body={body}")

    def _ensure_db_worker(self) -> None:
        """Start the background database persistence worker on first use."""
        if not self.db:
            return
        with self._lifecycle_lock:
            if self._db_worker_thread and self._db_worker_thread.is_alive():
                return
            self._db_worker_stop.clear()
            self._db_worker_thread = threading.Thread(
                target=self._db_worker_loop,
                name="db-persist-worker",
                daemon=True,
            )
            self._db_worker_thread.start()

    def _db_worker_loop(self) -> None:

        stats: dict[str, dict[str, float | int]] = {}
        report_interval_s = 10.0
        next_report_at = time.monotonic() + report_interval_s        
        
        while not self._db_worker_stop.is_set():
            try:
                work_item = self._db_work_q.get(timeout=0.5)
            except Empty:
                continue
                
            started_at = time.monotonic()
            kind = str(work_item.get("kind") or "unknown")
            failed = False
                
            try:
                self._process_db_work_item(work_item)
            except Exception as e:
                failed = True
                self._log_db_worker_error("Background database persistence failed", e)
            finally:
                elapsed_s = time.monotonic() - started_at
                bucket = stats.setdefault(
                    kind, {"count": 0, "total_s": 0.0, "max_s": 0.0, "errors": 0}
                )
                bucket["count"] += 1
                bucket["total_s"] += elapsed_s
                bucket["max_s"] = max(bucket["max_s"], elapsed_s)
                bucket["errors"] += int(failed)                
                
                self._db_work_q.task_done()
                

            now = time.monotonic()
            if now >= next_report_at:
                summaries = []
                for item_kind, values in sorted(stats.items()):
                    count = int(values["count"])
                    avg_ms = float(values["total_s"]) * 1000 / count
                    max_ms = float(values["max_s"]) * 1000
                    summaries.append(
                        f"{item_kind}: n={count}, avg={avg_ms:.1f}ms, "
                        f"max={max_ms:.1f}ms, errors={values['errors']}"
                    )
                logger.debug(
                    "DB worker stats (~10s): queue_depth=%d; %s",
                    self._db_work_q.qsize(),
                    "; ".join(summaries) or "no work processed",
                )
                stats.clear()
                next_report_at = now + report_interval_s
                

    def _queue_db_work(self, work_item: Dict[str, Any]) -> None:
        """Queue database persistence work off the receiver thread."""
        if not self.db:
            return
        self._ensure_db_worker()
        try:
            self._db_work_q.put_nowait(work_item)
            now = time.monotonic()
            if now - self._last_db_queue_log_at >= 10:
                self._last_db_queue_log_at = now
                logger.debug(
                    "DB persistence queue depth: %d",
                    self._db_work_q.qsize(),
                )
        except Exception as e:
            self._log_db_worker_error("Database work enqueue failed", e)

    def _process_db_work_item(self, work_item: Dict[str, Any]) -> None:
        if not self.db:
            return

        kind = work_item.get("kind")
        if kind == "signal":
            logger.debug("signal event")
            self._persist_td_signal_event(work_item.get("td_msg") or {})
            return
        if kind == "berth":
            logger.debug("berth event")
            self._persist_td_berth_event(work_item)
            return
        if kind == "vstp":
            self._persist_vstp_work_item(work_item)
            return
        if kind == "vstp_withdraw":
            try:
                self.db.delete_vstp_schedule(work_item.get("uid") or "", work_item.get("start_date") or "")
            except Exception as e:
                logger.warning(f"DB: failed to remove withdrawn VSTP uid={work_item.get('uid') or '?'}: {e!r}")
            return
        if kind == "trust":
            self._persist_trust_work_item(work_item)
            return

        logger.debug(f"Ignoring unknown database work item kind={kind!r}")

    def _persist_vstp_work_item(self, work_item: Dict[str, Any]) -> None:
        if not self.db:
            return

        vs = work_item["schedule"]
        item = work_item["message"]
        try:
            self.db.upsert_vstp(
                uid=vs["uid"],
                headcode=vs["signalling_id"],
                start_date=vs["start_date"],
                end_date=vs["end_date"],
                raw=item,
            )
            if self.db_callback:
                self.db_callback(f"VSTP upsert: uid={vs['uid']} hc={vs['signalling_id'] or '?'}")
        except Exception as e:
            logger.warning(f"DB: failed to persist VSTP uid={vs['uid'] or '?'}: {e!r}")

        try:
            self.db.insert_vstp_schedule(item)
            if self.db_callback:
                self.db_callback(f"VSTP schedule insert: uid={vs['uid'] or '?'}")
        except Exception as e:
            logger.warning(
                f"DB: failed to insert VSTP schedule locations uid={vs['uid'] or '?'}: {e!r}"
            )

    def _persist_trust_work_item(self, work_item: Dict[str, Any]) -> None:
        if not self.db:
            return

        state = work_item["state"]
        headcode = work_item["headcode"]
        body = work_item["body"]
        try:
            self.db.upsert_trust(
                train_id=state["train_id"],
                headcode=headcode,
                uid=state["train_uid"],
                toc_id=state["toc_id"],
                last_event_time=state["last_event_time"],
                last_location=state["last_location"],
                last_delay_min=state["last_delay_min"],
                raw=body,
            )
            if self.db_callback:
                self.db_callback(f"TRUST upsert: train_id={state['train_id']} hc={headcode}")
        except Exception as e:
            logger.warning(f"DB: failed to persist TRUST train_id={state['train_id'] or '?'}: {e!r}")

        try:
            self.db.insert_trust_message(body)
            if self.db_callback:
                self.db_callback(f"TRUST insert: train_id={body.get('train_id', state['train_id'])}")
        except Exception as e:
            self._log_db_worker_error("DB: TRUST message persist failed", e)

    def _persist_td_signal_event(self, td_msg: Dict[str, Any]) -> None:
        if not self.db:
            return
        logger.debug("_persist_td_signal_event")
        area_id = (td_msg.get("area_id") or "").strip()
        address = td_msg.get("address", "")
        msg_type = (td_msg.get("msg_type") or "").upper()
        if not area_id or not address or msg_type not in ("SF", "SG", "SH"):
            return

        ts_ms = safe_int(td_msg.get("time")) or utc_now_ms()
        ts_iso = ms_to_iso_utc(ts_ms)
        self.db.insert_td_signal_event(
            ts_ms=ts_ms,
            ts_iso=ts_iso,
            area=area_id,
            msg_type=msg_type,
            address=address,
            data=td_msg.get("data", ""),
        )

    def _persist_td_berth_event(self, work_item: Dict[str, Any]) -> None:
        if not self.db:
            return

        td_state = work_item.get("td_state") or {}
        td_msg = work_item.get("td_msg") or {}
        msg_type = (work_item.get("msg_type") or "").upper()

        area_id = (td_state.get("area_id") or "").strip()
        headcode = (td_state.get("descr") or "").strip()
        if msg_type not in ("CA", "CB", "CC") or not area_id or not headcode:
            return

        ts_ms = safe_int(td_state.get("last_time_ms")) or safe_int(td_msg.get("time")) or utc_now_ms()
        ts_iso = ms_to_iso_utc(ts_ms)
        from_berth = (td_state.get("from_berth") or "").strip()
        to_berth = (td_state.get("to_berth") or "").strip()

        self.db.insert_td_berth_event(
            ts_ms=ts_ms,
            ts_iso=ts_iso,
            area=area_id,
            headcode=headcode,
            msg_type=msg_type,
            from_berth=from_berth,
            to_berth=to_berth,
            descr=headcode,
        )

        loc = self._decode_td_location_snapshot(area_id, from_berth, to_berth)
        tten = self.hv.get_timetable_fields(headcode, td_area=area_id)
        operation = classify_train_operation(
            headcode=headcode,
            train_category=tten.get("category", ""),
            power_type=tten.get("power_type", ""),
            train_service_code=tten.get("train_service_code", ""),
        )
        self.db.upsert_td_state(
            area=area_id,
            headcode=headcode,
            last_time_ms=ts_ms,
            last_time_iso=ts_iso,
            from_berth=from_berth,
            to_berth=to_berth,
            stanox=loc.get("stanox"),
            location_name=loc.get("name"),
            platform=loc.get("platform"),
            sched_dep=tten.get("dep"),
            sched_arr=tten.get("arr"),
            origin_name=tten.get("origin"),
            dest_name=tten.get("dest"),
            uid=tten.get("uid"),
            cif_train_category=tten.get("category"),
            cif_power_type=tten.get("power_type"),
            cif_train_service_code=tten.get("train_service_code"),
            **operation,
        )

        if area_id and not self._get_cached_tocs_for_td_area(area_id):
            tocs = self.db.get_tocs_for_td_area(area_id)
            if tocs:
                self._set_cached_tocs_for_td_area(area_id, tocs)
                logger.debug(f"Loaded TOC-TD mappings for area {area_id}: {tocs}")

    def _decode_td_location_snapshot(self, td_area: str, from_berth: str, to_berth: str) -> Dict[str, Any]:
        """Decode TD location details using a queued berth snapshot instead of live mutable state."""
        berth = (to_berth or from_berth or "").strip()
        if not berth:
            return {"berth": None, "stanox": None, "name": None, "platform": None, "raw": f"{td_area}:?"}

        if len(berth) == 4 and berth.isalpha():
            return {"berth": berth, "stanox": None, "name": None, "platform": None, "raw": f"{td_area} text-berth {berth}"}

        info = self.hv.smart.lookup(td_area, str(berth)) if self.hv.smart else None
        if not info:
            return {"berth": berth, "stanox": None, "name": None, "platform": None, "raw": f"{td_area}:{berth}"}

        stanox = info.get("stanox") or info.get("STANOX") or info.get("Stanox")
        platform = info.get("platform") or info.get("plat") or info.get("Platform")
        name = self.hv.resolver.name_for_stanox(str(stanox)) if (stanox and self.hv.resolver) else None
        raw = f"{name} ({stanox})" + (f" plat {platform}" if platform else "") if (name and stanox) else f"{td_area}:{berth}"
        return {
            "berth": berth,
            "stanox": str(stanox) if stanox is not None else None,
            "name": name,
            "platform": str(platform) if platform is not None else None,
            "raw": raw,
        }

    def _get_cached_tocs_for_td_area(self, td_area: str) -> Optional[set[str]]:
        cache_lock = getattr(self.hv, "td_allowed_tocs_cache_lock", None)
        cache = getattr(self.hv, "td_allowed_tocs_cache", None)
        if cache is None:
            cache = {}
            self.hv.td_allowed_tocs_cache = cache
        if cache_lock:
            with cache_lock:
                cached = cache.get(td_area)
        else:
            cached = cache.get(td_area)
        return set(cached) if cached else None

    def _set_cached_tocs_for_td_area(self, td_area: str, tocs: list[str]) -> None:
        if not td_area or not tocs:
            return
        cache_lock = getattr(self.hv, "td_allowed_tocs_cache_lock", None)
        cache = getattr(self.hv, "td_allowed_tocs_cache", None)
        if cache is None:
            cache = {}
            self.hv.td_allowed_tocs_cache = cache
        if cache_lock:
            with cache_lock:
                cache[td_area] = set(tocs)
        else:
            cache[td_area] = set(tocs)

    def _log_db_worker_error(self, prefix: str, exc: Exception) -> None:
        try:
            self._db_err_count = getattr(self, "_db_err_count", 0) + 1
            if self._db_err_count <= 5:
                logger.error(f"{prefix}: {type(exc).__name__}: {exc}")
        except Exception:
            pass

    def wait_for_db_work(self, timeout: float = 5.0) -> bool:
        """Best-effort helper for tests to wait until queued database work is drained."""
        deadline = time.time() + max(timeout, 0.0)
        with self._db_work_q.all_tasks_done:
            while self._db_work_q.unfinished_tasks:
                remaining = deadline - time.time()
                if remaining <= 0:
                    return False
                self._db_work_q.all_tasks_done.wait(remaining)
            return True

    def wait_for_td_work(self, timeout: float = 5.0) -> bool:
        """Backward-compatible alias for waiting on queued persistence work."""
        return self.wait_for_db_work(timeout)

    def on_message(self, frame) -> None:
        self.last_message_at = utc_now_iso()
        self.msg_count_total += 1

        # Track per-topic counts
        dest = ""
        try:
            dest = frame.headers.get("destination", "")
        except Exception:
            pass
        if dest:
            self.msg_count_by_dest[dest] += 1

        # Optional raw preview
        if self.args.verbose:
            short = (frame.body[:200] + "…") if frame.body and len(frame.body) > 200 else (frame.body or "")
            logger.debug(f"RX {dest or '?'} ({len(frame.body or '')} bytes): {short}")

        if not frame.body:
            return

        try:
            payload = json.loads(frame.body)
        except Exception:
            if self.args.verbose:
                logger.debug("Non-JSON message ignored")
            return

        items = payload if isinstance(payload, list) else [payload]
        printed = False

        for item in items:
            if not isinstance(item, dict):
                continue

            # ------------------------------------------------------------
            # VSTP
            # ------------------------------------------------------------
            if "VSTPCIFMsgV1" in item:
              
                vs = self.hv.upsert_vstp(item)
                if not vs:
                    withdrawn = self.hv.vstp_withdrawal(item)
                    if withdrawn and self.db:
                        self._queue_db_work(
                            {"kind": "vstp_withdraw", "uid": withdrawn[0], "start_date": withdrawn[1]}
                        )
                    continue
                    
                uid = vs.uid
                start_date = vs.start_date
                end_date = vs.end_date

                # Persist VSTP to DB if available
                if self.db:
                    self._queue_db_work(
                        {
                            "kind": "vstp",
                            "schedule": {
                                "uid": vs.uid,
                                "signalling_id": vs.signalling_id or "",
                                "start_date": vs.start_date or "",
                                "end_date": vs.end_date or "",
                            },
                            "message": dict(item),
                        }
                    )

                if self.args.trace_headcode:
                    if self.args.headcode and vs.signalling_id == self.args.headcode:
                        logger.debug(f"TRACE VSTP headcode={vs.signalling_id} uid={vs.uid} start={vs.start_date}")
                    if self.args.uid and vs.uid == self.args.uid:
                        logger.debug(f"TRACE VSTP uid={vs.uid} headcode={vs.signalling_id}")

                # Send formatted VSTP message to callback if available
                if self.vstp_callback:
                    # Format origin and destination from locations
                    origin = ""
                    dest = ""
                    if vs.locations:
                        origin_tiploc = vs.locations[0][0] if vs.locations else ""
                        dest_tiploc = vs.locations[-1][0] if vs.locations else ""
                        origin = self.hv.resolver.name_for_tiploc(origin_tiploc) or origin_tiploc
                        dest = self.hv.resolver.name_for_tiploc(dest_tiploc) or dest_tiploc
                        
                    vstp_msg = f"VSTP uid={vs.uid} hc={vs.signalling_id or '?'} {origin} → {dest} ({vs.start_date})"
                    self.vstp_callback(vstp_msg)

                if self._matches(vs.signalling_id, vs.uid):
                    if self._print_train_update(vs.signalling_id):
                        printed = True

            # ------------------------------------------------------------
            # TRUST
            # ------------------------------------------------------------
            elif "header" in item and "body" in item:
                ts = self.hv.upsert_trust(item)
                if not ts:
                    continue

                body = item.get("body", {})
                trust_headcode = (
                    body.get("train_reporting_number")
                    or body.get("reporting_number")
                    or ""
                ).strip()
                
                # Send TRUST message to trust callback if available
                if self.trust_callback:
                    msg_type = item.get("header", {}).get("msg_type", "")
                    trust_msg = f"TRUST {msg_type}: train_id={ts.train_id} hc={trust_headcode} uid={ts.train_uid or '?'} loc={ts.last_location or '?'}"
                    self.trust_callback(trust_msg)

                # Persist TRUST to DB if available
                if self.db:
                    self._queue_db_work(
                        {
                            "kind": "trust",
                            "state": {
                                "train_id": ts.train_id,
                                "train_uid": ts.train_uid or "",
                                "toc_id": ts.toc_id or "",
                                "last_event_time": ts.last_event_time or "",
                                "last_location": ts.last_location or "",
                                "last_delay_min": ts.last_delay_min,
                            },
                            "headcode": trust_headcode or ts.headcode or "",
                            "body": dict(body),
                        }
                    )

                # Trace TRUST visibility
                if self.args.trace_headcode:
                    if self.args.uid and ts.train_uid == self.args.uid:
                        logger.debug(f"TRACE TRUST uid={ts.train_uid} train_id={ts.train_id} time={ts.last_event_time}")
                    if self.args.headcode and (
                        trust_headcode == self.args.headcode
                        or self.hv.trust_by_headcode.get(self.args.headcode) is ts
                    ):
                        logger.debug(f"TRACE TRUST headcode={self.args.headcode} train_id={ts.train_id} uid={ts.train_uid}")

                # Decide whether to print
                hc_to_print = None

                if self.args.headcode:
                    if trust_headcode == self.args.headcode:
                        hc_to_print = self.args.headcode
                    elif ts.train_uid and self.hv.headcode_by_uid.get(ts.train_uid) == self.args.headcode:
                        hc_to_print = self.args.headcode

                elif self.args.uid and ts.train_uid == self.args.uid:
                    hc_to_print = self.hv.headcode_by_uid.get(ts.train_uid)

                elif not self.args.headcode and not self.args.uid:
                    # Unfiltered mode: print everything
                    if trust_headcode:
                        hc_to_print = trust_headcode

                if hc_to_print:
                    if self._print_train_update(hc_to_print):
                        printed = True

            # ------------------------------------------------------------
            # TD
            # ------------------------------------------------------------
            # ------------------------------------------------------------
            # TD (wrapped as CA_MSG/CC_MSG/SF_MSG etc)
            # ------------------------------------------------------------
            td_msg = self._unwrap_td_item(item)
            if td_msg and "msg_type" in td_msg and ("descr" in td_msg or "to" in td_msg or "from" in td_msg or "address" in td_msg):
                msg_type = td_msg.get("msg_type", "").upper()
                
                # Handle signal events (S-Class: SF, SG, SH) separately
                # These don't have a descr field and don't update TD state
                if msg_type in ("SF", "SG", "SH"):
                    area_id = (td_msg.get("area_id") or "").strip()
                    if self.args.td_area and area_id and area_id not in self.args.td_area:
                        continue
                    if self.db:
                        self._queue_db_work({"kind": "signal", "td_msg": dict(td_msg)})
                    continue
                
                # Handle berth events (C-Class: CA, CB, CC)
                # These have a descr field and update TD state
                #logger.error(f"Handle berth events: {td_msg}")
                td = self.hv.upsert_td(td_msg)
                if not td:
                    continue
                    
                #logger.error(f"Handle berth events: {td}")

                if self.args.trace_headcode and self.args.headcode and td.descr == self.args.headcode:
                    td_time_iso = ms_to_iso_utc(td.last_time_ms) if td.last_time_ms else "?"
                    logger.debug(f"TRACE TD headcode={td.descr} area={td.area_id} {td.from_berth}->{td.to_berth} time={td_time_iso}")

                #logger.error(f"foobar: {td.descr}") 
                #logger.error(f"headcode arg: {self.args.headcode}") 

                if self.args.headcode != None and td.descr != self.args.headcode:
                    #logger.error(f"continue 1 {self.args.headcode, td.descr}") 
                    continue
                    
                #logger.error(f"fred: {td.descr}")    

                #logger.error(f"td_area arg: {self.args.td_area, td.area_id}") 
                if self.args.td_area and td.area_id and td.area_id not in self.args.td_area:
                    #logger.error(f"continue 2 {self.args.td_area, td.area_id}") 
                    continue
                    
                #logger.error(f"td_area arg: {self.args.td_area, td.area_id}")     
                    
                #logger.error(f"test: {td.area_id}")        

                if self.db:
                    self._queue_db_work(
                        {
                            "kind": "berth",
                            "msg_type": msg_type,
                            "td_msg": dict(td_msg),
                            "td_state": {
                                "area_id": td.area_id,
                                "descr": td.descr,
                                "from_berth": td.from_berth,
                                "to_berth": td.to_berth,
                                "last_time_ms": td.last_time_ms,
                            },
                        }
                    )

                if self._print_train_update(td.area_id or '?', td.descr):
                    printed = True
                continue


        # ------------------------------------------------------------
        # If filtered and nothing printed yet, but TD exists — show state
        # ------------------------------------------------------------
        if not printed and self.args.headcode and self.args.headcode in self.hv.td_by_headcode:
            self._print_train_update(self.args.headcode)



    def _matches(self, headcode: str, uid: str) -> bool:
        if self.args.headcode and headcode and headcode == self.args.headcode:
            return True
        if self.args.uid and uid and uid.strip() == self.args.uid.strip():
            return True
        return not self.args.headcode and not self.args.uid

        
    def _unwrap_td_item(self, item: dict) -> Optional[dict]:
        """
        TD feed often wraps messages as {"CA_MSG": {...}} / {"CC_MSG": {...}} / {"SF_MSG": {...}} etc.
        Return the inner dict if found, else None.
        """
        if not isinstance(item, dict):
            return None
        if "msg_type" in item:
            return item  # already unwrapped

        # Common wrappers end in _MSG
        if len(item) == 1:
            k, v = next(iter(item.items()))
            if isinstance(k, str) and k.endswith("_MSG") and isinstance(v, dict):
                return v

        # Fallback: scan keys
        for k, v in item.items():
            if isinstance(k, str) and k.endswith("_MSG") and isinstance(v, dict) and "msg_type" in v:
                return v

        return None
