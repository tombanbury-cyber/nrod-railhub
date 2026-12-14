#!/usr/bin/env python3
"""Command-line interface for nrod_railhub."""

from __future__ import annotations

import argparse
import logging
import os
import pathlib
import sys
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

import stomp
import yaml

from .models import NR_HOST, NR_PORT, TOPIC_VSTP, TOPIC_TRUST, TOPIC_TD, utc_now_iso
from .resolvers import LocationResolver, SmartResolver, ScheduleResolver, TOCResolver
from .views import HumanView
from .database import RailDB
from .db_backend import (
    DatabaseConfigError,
    DatabaseDriverError,
    normalize_provider,
    redact_target,
    resolve_database_target,
)
from .listener import Listener
from .web import start_web_dashboard
from .rail_events import start_event_checker
from .logging_config import setup_logger, get_logger

logger = get_logger("cli")


def _emit_startup_feedback(message: str, log_queue: Optional["queue.Queue[str]"] = None) -> None:
    """Show startup progress even when the default log level is quiet."""
    if log_queue is not None:
        try:
            log_queue.put_nowait(f"[INFO] {logger.name}: {message}")
        except Exception:
            pass
        return
    if logger.getEffectiveLevel() <= logging.INFO:
        logger.info(message)
    else:
        print(message, flush=True)


def load_config_file(config_path: str) -> Dict[str, Any]:
    """
    Load configuration from a YAML file.
    
    Args:
        config_path: Path to the YAML configuration file
        
    Returns:
        Dictionary containing configuration values
        
    Raises:
        FileNotFoundError: If config file doesn't exist
        yaml.YAMLError: If config file is invalid YAML
    """
    path = pathlib.Path(config_path).expanduser()
    
    if not path.exists():
        raise FileNotFoundError(f"Configuration file not found: {config_path}")
    
    with open(path, 'r') as f:
        config = yaml.safe_load(f)
    
    if config is None:
        return {}
    
    if not isinstance(config, dict):
        raise ValueError(f"Configuration file must contain a YAML dictionary, got {type(config).__name__}")
    
    return config


def merge_config_with_args(args: argparse.Namespace, config: Dict[str, Any], parser_defaults: Dict[str, Any]) -> argparse.Namespace:
    """
    Merge YAML configuration with command-line arguments.
    
    Command-line arguments take precedence over config file values.
    Config values are used when arguments are still at their default values.
    
    Args:
        args: Parsed command-line arguments
        config: Configuration dictionary from YAML file
        parser_defaults: Dictionary of default values from parser
        
    Returns:
        Updated argparse.Namespace with merged values
    """
    for key, value in config.items():
        # Skip None values in config
        if value is None:
            continue
            
        # Convert yaml key format (can be hyphenated) to args attribute format (underscored)
        attr_name = key.replace('-', '_')
        
        # Only set the value if the attribute exists in args
        if not hasattr(args, attr_name):
            continue
            
        current_value = getattr(args, attr_name)
        default_value = parser_defaults.get(attr_name)
        
        # Special handling for lists (like td_area) - only override if empty
        if isinstance(current_value, list):
            if len(current_value) == 0 and value:
                setattr(args, attr_name, value if isinstance(value, list) else [value])
        # For other values, only override if still at default
        elif current_value == default_value:
            setattr(args, attr_name, value)
    
    return args


def _normalize_toc_td_areas(value: Any) -> Optional[list[tuple[str, str]]]:
    """Convert YAML's TOC-to-area mapping into normalized mapping pairs."""
    if value is None:
        return None
    
    if not isinstance(value, dict):
        raise ValueError("toc_td_areas must be a YAML mapping of TOC codes to TD areas")

    mappings = set()
    for toc_code, areas in value.items():
        if not isinstance(toc_code, str) or not toc_code.strip():
            raise ValueError("toc_td_areas keys must be non-empty TOC codes")
        if isinstance(areas, str):
            areas = [areas]
        if not isinstance(areas, list):
            raise ValueError(f"TD areas for TOC {toc_code!r} must be a string or list of strings")
        for td_area in areas:
            if not isinstance(td_area, str) or not td_area.strip():
                raise ValueError(f"TD areas for TOC {toc_code!r} must be non-empty strings")
            mappings.add((toc_code.strip().upper(), td_area.strip().upper()))
    return sorted(mappings)


def start_status_ticker(listener: Listener, interval: int = 15) -> threading.Thread:
    def loop():
        while True:
            time.sleep(interval)
            ca = listener.connected_at or "not-connected-yet"
            lm = listener.last_message_at or "none-yet"
            by_dest = ", ".join(
                f"{k.replace('/topic/', '')}={v}" for k, v in sorted(listener.msg_count_by_dest.items())
            ) or "no-messages"
            logger.info(f"STATUS connected_at={ca} last_msg={lm} total={listener.msg_count_total} [{by_dest}]")

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return t


def start_connection_watchdog(
    conn: stomp.Connection11,
    listener: Listener,
    max_silence: int,
    reconnect_callback: Callable[[], None],
    check_interval: int = 10,
    stop_event: Optional[threading.Event] = None,
) -> threading.Thread:
    """
    Monitor message flow and invoke the reconnect callback after prolonged silence.
    """
    def loop():
        while stop_event is None or not stop_event.is_set():
            time.sleep(check_interval)
            if stop_event is not None and stop_event.is_set():
                break

            now = time.time()
            activity_times = []
            for timestamp in (listener.last_message_at, listener.connected_at):
                if not timestamp:
                    continue
                try:
                    activity_times.append(datetime.fromisoformat(timestamp).timestamp())
                except ValueError:
                    continue
            if not activity_times:
                continue

            silent_for = int(now - max(activity_times))
            if silent_for >= max_silence:
                logger.error(
                    f"WATCHDOG: no message received for {silent_for}s (threshold {max_silence}s). "
                    "Forcing reconnect..."
                )
                try:
                    reconnect_callback()
                except Exception as e:
                    logger.error(f"Watchdog reconnect failed: {type(e).__name__}: {e}")

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return t


def resolve_db_target(args: argparse.Namespace) -> Optional[str]:
    """Return the database target (SQLite path or PostgreSQL URL) for the parsed args.

    Raises DatabaseConfigError / DatabaseDriverError for unusable settings.
    """
    provider = getattr(args, "db_provider", None)
    db_url = getattr(args, "db_url", None)
    if db_url and normalize_provider(provider) != "postgres":
        raise DatabaseConfigError(
            "db_url is only used with db_provider: postgres; set db_provider: postgres "
            "(or use db_path for SQLite)"
        )
    return resolve_database_target(provider, getattr(args, "db_path", None), db_url)


def connect_and_run(args: argparse.Namespace) -> None:

    # Get the database target early so we can pass it to resolvers for persistence
    db_path = resolve_db_target(args)
    startup_log_queue = None
    output_queue = None
    trust_queue = None
    vstp_queue = None
    error_queue = None
    db_queue = None
    http_queue = None

    if args.interactive:
        import queue
        import logging
        from .curses_view import QueueHandler

        output_queue = queue.Queue(maxsize=500)
        trust_queue = queue.Queue(maxsize=500)
        vstp_queue = queue.Queue(maxsize=500)
        error_queue = queue.Queue(maxsize=500)
        db_queue = queue.Queue(maxsize=500)
        http_queue = queue.Queue(maxsize=500)
        startup_log_queue = error_queue

        queue_handler = QueueHandler(error_queue)
        queue_handler.setLevel(logging.DEBUG)
        queue_handler.setFormatter(logging.Formatter('[%(levelname)s] %(name)s: %(message)s'))
        logging.getLogger("nrod_railhub").addHandler(queue_handler)

    if db_path:
        from .ref_bootstrap import ensure_reference_data
        _emit_startup_feedback("Startup: ensuring reference data tables...", startup_log_queue)
        ensure_reference_data(db_path, args.user, args.password)

    _emit_startup_feedback("Startup: loading CORPUS reference data...", startup_log_queue)
    resolver = LocationResolver(db_path=db_path)
    resolver.load_or_download(
        username=args.user,
        password=args.password,
        cache_path=args.corpus_cache,
        force=args.corpus_refresh,
        quiet=False,
    )
    _emit_startup_feedback("Startup: CORPUS reference data ready.", startup_log_queue)

    _emit_startup_feedback("Startup: loading SMART reference data...", startup_log_queue)
    smart = SmartResolver(db_path=db_path)
    smart.load_or_download(
        username=args.user,
        password=args.password,
        cache_path=args.smart_cache,
        force=args.smart_refresh,
        quiet=False,
    )
    _emit_startup_feedback("Startup: SMART reference data ready.", startup_log_queue)
    
    # Initialize TOC resolver
    _emit_startup_feedback("Startup: loading TOC reference data...", startup_log_queue)
    toc_resolver = TOCResolver()
    logger.info(f"TOC: loaded {len(toc_resolver.TOC_DATA)} TOC codes")
    _emit_startup_feedback("Startup: TOC reference data ready.", startup_log_queue)
    
    hv = HumanView(resolver=resolver, smart=smart, toc_resolver=toc_resolver)#
 
    # Create the live database before starting background workers.
    db = RailDB(
        db_path,
        enable_mapper=args.enable_mapper,
        retain_trust_days=getattr(args, "retain_trust_days", None),
        retain_vstp_days=getattr(args, "retain_vstp_days", None),
        retain_cif_days=getattr(args, "retain_cif_days", None),
        retention_check_interval_s=getattr(args, "retention_interval", 3600),
        retention_batch_size=getattr(args, "retention_batch_size", 1000),
        save_raw_json=getattr(args, "save_raw_json", True),
        retain_td_berth_days=getattr(args, "retain_td_berth_days", 28),
        retain_td_signal_days=getattr(args, "retain_td_signal_days", 28),
        retain_sclass_observations_days=getattr(args, "retain_sclass_observations_days", 28),
        retain_mapper_observations_days=getattr(args, "retain_mapper_observations_days", 28),
        retain_visualisation_days=getattr(args, "retain_visualisation_days", 28),
        retention_max_rows=getattr(args, "retention_max_rows", 200000),
    ) if db_path else None
    
    if db is not None:
        #toc_td_areas = _normalize_toc_td_areas(getattr(args, "toc_td_areas", None))
        toc_td_areas = getattr(args, "toc_td_areas", None)
        if toc_td_areas is not None:
            db.sync_toc_td_areas(toc_td_areas)
            logger.info("TOC-TD area mappings synchronized from YAML: %d", len(toc_td_areas))
        imported = db.import_smart_serial_outputs("~/python/smart_serial_outputs.csv")
        logger.info("SMART serial map rows imported: %s", imported)

    # Optional: load planned timetable (SCHEDULE feed) so we can fill ?? fields.
    #
    # Important: the daily schedule file can be large; we load it in a background thread
    # so TD/TRUST streaming starts immediately.
    

    # Load schedules before connecting to STOMP.
    # This avoids competing with the live listener for database and HumanView access.
    try:
        _emit_startup_feedback(
            "Startup: loading timetable enrichment...",
            startup_log_queue,
        )
        load_schedule_data(
            args=args,
            hv=hv,
            resolver=resolver,
            toc_resolver=toc_resolver,
            db=db,
            startup_log_queue=startup_log_queue,
        )
    except Exception:
        logger.error(
            "SCHEDULE: failed to load; continuing without timetable enrichment",
            exc_info=True,
        )

    # Persisted CIF schedules (earlier runs, per-TOC and all-TOC imports) are pulled into the
    # live matcher per headcode on first sight, so the full network never sits in memory.
    if db is not None and getattr(args, "use_schedule", True):
        hv.schedule_db = db


    
    logger.info(f"Starting. stomp.py version={getattr(stomp, '__version__', '?')}")
    logger.info(f"Broker: {args.host}:{args.port}  (plain STOMP)  vhost={args.vhost}")
    _emit_startup_feedback("Startup: connecting to broker...", startup_log_queue)

    reconnect_attempts = getattr(args, "reconnect_attempts", -1)
    conn = stomp.Connection11(
        host_and_ports=[(args.host, args.port)],
        keepalive=True,
        heartbeats=(10000, 10000),
        reconnect_attempts_max=reconnect_attempts,
        vhost=args.vhost,
    )


    
    # Populate TOC reference data in database if available
    if db and toc_resolver:
        try:
            toc_resolver.populate_database(db, quiet=False)
        except Exception as e:
            logger.error(f"Failed to populate TOC reference data: {e}")
    
    # Create listener with optional output callbacks for interactive mode
    output_callback = None
    trust_callback = None
    vstp_callback = None
    db_callback = None
    
    if args.interactive:
        output_callback = lambda text: output_queue.put(text) if not output_queue.full() else None
        trust_callback = lambda text: trust_queue.put(text) if not trust_queue.full() else None
        vstp_callback = lambda text: vstp_queue.put(text) if not vstp_queue.full() else None
        db_callback = lambda text: db_queue.put(text) if not db_queue.full() else None

    listener = Listener(hv, args, db=db, output_callback=output_callback,
                       trust_callback=trust_callback, vstp_callback=vstp_callback,
                       db_callback=db_callback)
    if args.web_port and db_path:
        # Pass config path to web dashboard for configuration editing
        config_file_path = args.config if args.config else None
        
        # In interactive mode, pass http_queue to capture web requests
        if args.interactive:
            t = threading.Thread(
                target=start_web_dashboard, 
                args=(db_path, args.web_port, config_file_path, http_queue),  # type: ignore[name-defined]
                daemon=True
            )
        else:
            t = threading.Thread(
                target=start_web_dashboard, 
                args=(db_path, args.web_port, config_file_path), 
                daemon=True
            )
        t.start()
        logger.info(f"WEB: dashboard on http://0.0.0.0:{args.web_port} using {redact_target(db_path)}")
    if db is not None:
        start_event_checker(db, args.events_check_hours, args.events_alert_days, args.events_ntfy_url)
    conn.set_listener("", listener)

    def _connect() -> None:
        conn.connect(
            login=args.user,
            passcode=args.password,
            wait=True,
            headers={"host": args.vhost},
        )

    def _force_reconnect() -> None:
        if conn.is_connected():
            conn.disconnect()
        _connect()

    logger.info("Connecting (wait=True) ...")
    try:
        # Artemis is picky about host/vhost; set it explicitly like the CLI does.
        _connect()
    except Exception as e:
        logger.error(f"CONNECT FAILED 2: {type(e).__name__}: {e!r}")
        return

    def _subscribe_topics() -> None:
        logger.info("Subscribing to topics...")
        conn.subscribe(destination=TOPIC_VSTP, id="vstp", ack="auto")
        logger.info(f"  subscribed {TOPIC_VSTP}")
        conn.subscribe(destination=TOPIC_TRUST, id="trust", ack="auto")
        logger.info(f"  subscribed {TOPIC_TRUST}")
        conn.subscribe(destination=TOPIC_TD, id="td", ack="auto")
        logger.info(f"  subscribed {TOPIC_TD}")

    listener.subscribe_callback = _subscribe_topics
    _subscribe_topics()

    if args.headcode:
        logger.info(f"Filter: headcode={args.headcode}")
    if args.uid:
        logger.info(f"Filter: uid={args.uid}")

    start_status_ticker(listener, interval=args.status_every)
    max_silence = getattr(args, "max_silence", 120)
    start_connection_watchdog(
        conn,
        listener,
        max_silence=max_silence,
        reconnect_callback=_force_reconnect,
    )

    # Run in interactive curses mode if requested
    if args.interactive:
        from .curses_view import run_interactive_dashboard
        stop_event = threading.Event()
        try:
            run_interactive_dashboard(
                listener=listener,
                output_queue=output_queue,  # type: ignore[name-defined]
                trust_queue=trust_queue,  # type: ignore[name-defined]
                vstp_queue=vstp_queue,  # type: ignore[name-defined]
                error_queue=error_queue,  # type: ignore[name-defined]
                db_queue=db_queue,  # type: ignore[name-defined]
                http_queue=http_queue,  # type: ignore[name-defined]
                db_handle=db,
                headcode=args.headcode,
                uid=args.uid,
                td_area=args.td_area,
            )
        except KeyboardInterrupt:
            logger.info("\nExiting interactive mode...")
        finally:
            stop_event.set()
            try:
                conn.disconnect()
            except Exception:
                pass
    else:
        # Normal console mode
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            logger.info("\nExiting...")
        finally:
            try:
                conn.disconnect()
            except Exception:
                pass


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Combine VSTP + TRUST + TD into a human-readable stream.")
    
    # Configuration file option (processed first)
    p.add_argument("--config", help="Path to YAML configuration file (command-line args override config file values)")
    
    p.add_argument("--host", default=NR_HOST, help="STOMP host (default: publicdatafeeds.networkrail.co.uk)")
    p.add_argument("--port", type=int, default=NR_PORT, help="STOMP port (default: 61618)")
    p.add_argument("--vhost", default=NR_HOST, help="STOMP vhost/host header (default: publicdatafeeds.networkrail.co.uk)")

    p.add_argument("--user", required=False, help="Network Rail Data Feeds username/email")
    p.add_argument("--password", required=False, help="Network Rail Data Feeds password")

    p.add_argument("--headcode", help="Filter output to a single headcode (e.g. 2C90)")
    p.add_argument("--uid", help="Filter output to a single CIF_train_uid (e.g. 43876)")

    p.add_argument(
        "--td-area",
        action="append",
        default=[],
        dest="td_area",
        help="Only show console output for these TD area IDs (repeatable, e.g. --td-area EK). Default: show all areas.",
    )
    p.add_argument(
        "--toc-filter",
        action="append",
        default=[],
        dest="toc_filter",
        help="Download schedules for these TOCs (repeatable, e.g. --toc-filter SE).",
    )

    p.add_argument(
        "--log-level",
        default="error",
        choices=["verbose", "info", "warning", "error"],
        help="Log level (default: error). Options: verbose (debug), info, warning, error",
    )
    p.add_argument("--verbose", action="store_true", 
                   help="Enable raw STOMP message preview (also sets log-level to verbose if not specified)")
    p.add_argument("--status-every", dest="status_every", type=int, default=15,
                   help="Print status line every N seconds (default 15)")             
    p.add_argument("--reconnect-attempts", dest="reconnect_attempts", type=int, default=-1,
                   help="Maximum STOMP reconnect attempts (-1 for infinite, default -1)")
    p.add_argument("--max-silence", dest="max_silence", type=int, default=120,
                   help="Reconnect if no message is received for N seconds (default 120)")

    p.add_argument(
        "--corpus-cache",
        default="~/.cache/openraildata/CORPUSExtract.json",
        help="Path to cached CORPUS JSON (default: ~/.cache/openraildata/CORPUSExtract.json)",
    )

    p.add_argument(
        "--corpus-refresh",
        action="store_true",
        help="Force re-download of CORPUS even if cache exists",
    )

    p.add_argument(
        "--smart-cache",
        default="~/.cache/openraildata/SMART.json",
        help="Path to cached SMART JSON (default: ~/.cache/openraildata/SMART.json)",
    )
    p.add_argument(
        "--smart-refresh",
        action="store_true",
        help="Force re-download of SMART even if cache exists",
    )


    p.add_argument(
        "--schedule-cache",
        default="~/.cache/openraildata/SCHEDULE_toc-full.json.gz",
        help="Path to cached SCHEDULE gzip (default: ~/.cache/openraildata/SCHEDULE_toc-full.json.gz)",
    )
    p.add_argument(
        "--schedule-refresh",
        action="store_true",
        help="Force re-download of the SCHEDULE extract even if cache exists",
    )
    p.add_argument(
        "--schedule-type",
        default="CIF_ALL_FULL_DAILY",
        help="SCHEDULE extract type (default CIF_ALL_FULL_DAILY)",
    )
    p.add_argument(
        "--schedule-day",
        default="toc-full",
        help="SCHEDULE extract day selector (default toc-full)",
    )
    p.add_argument(
        "--no-schedule",
        dest="use_schedule",
        action="store_false",
        help="Disable loading the SCHEDULE extract (timetable enrichment)",
    )
    p.set_defaults(use_schedule=True)
    p.set_defaults(only_changes=True)
    p.add_argument("--no-only-changes", dest="only_changes", action="store_false",
                   help="Print even when a headcode's rendered output has not changed")
    p.add_argument("--repeat-after", type=int, default=300,
                   help="Allow repeating identical output after N seconds (default: 300)")

    p.add_argument("--pretty", action="store_true", help="Pretty departure-board output (default)")
    p.add_argument("--raw", action="store_true", help="Use raw/debug output instead of pretty")
    p.add_argument("--interactive", action="store_true", help="Run in interactive curses mode with real-time dashboard")
    p.add_argument("--width", type=int, default=96, help="Pretty output width (default 96)")

    p.add_argument("--trace-headcode", action="store_true",
               help="Extra debug: show when VSTP/TRUST/TD mention the filtered headcode/uid")
    p.add_argument("--db-provider", default=None, metavar="{sqlite,postgres}",
                   help="Database backend for state/event storage (default: sqlite)")
    p.add_argument("--db-path", default=None,
                   help="SQLite database path for state/event storage "
                        "(required when --db-provider is sqlite)")
    p.add_argument("--db-url", default=None,
                   help="PostgreSQL connection URL, e.g. postgresql://USER@HOST:5432/DBNAME "
                        "(required when --db-provider is postgres; may also be given via the "
                        "NROD_RAILHUB_DB_URL environment variable; prefer that or the config "
                        "file over the command line so the password is not visible in the "
                        "process list)")
    p.add_argument("--web-port", type=int, default=8088,
                   help="Start tiny web dashboard on this port (requires a configured database)")
    p.add_argument("--disable-mapper", dest="enable_mapper", action="store_false", default=True,
                   help="Disable berth-to-signal correlation mapper (enabled by default)")
    
    # Retention settings
    p.add_argument("--retain-trust-days", type=int, default=None,
                   help="Days to retain TRUST messages (None = no cleanup)")
    p.add_argument("--retain-vstp-days", type=int, default=None,
                   help="Days to retain VSTP schedules (None = no cleanup)")
    p.add_argument("--retain-cif-days", type=int, default=None,
                   help="Days to retain CIF schedules (None = no cleanup)")
    p.add_argument("--retention-interval", type=int, default=3600,
                   help="Seconds between retention checks (default: 3600)")
    p.add_argument("--retention-batch-size", type=int, default=1000,
                   help="Batch size for deletion (default: 1000)")
    p.add_argument("--retain-td-berth-days", type=int, default=28,
                   help="Days to retain TD berth events and movements (0 disables; default: 28)")
    p.add_argument("--retain-td-signal-days", type=int, default=28,
                   help="Days to retain TD signal events, bytes and changes (0 disables; default: 28)")
    p.add_argument("--retain-sclass-observations-days", type=int, default=28,
                   help="Days to retain S-class movement observations (0 disables; default: 28)")
    p.add_argument("--retain-mapper-observations-days", type=int, default=28,
                   help="Days to retain mapper observations (0 disables; default: 28)")
    p.add_argument("--retain-visualisation-days", type=int, default=28,
                   help="Days to retain visualisation events and inference runs (0 disables; default: 28)")
    p.add_argument("--retention-max-rows", type=int, default=200000,
                   help="Maximum historical rows deleted per category per check (default: 200000)")
    
    # Railtour and heritage events
    p.add_argument("--events-check-hours", type=float, default=6,
                   help="Hours between checks of the railtour websites (0 disables; default: 6)")
    p.add_argument("--events-alert-days", type=int, default=7,
                   help="Alert this many days before a railtour or heritage event (default: 7)")
    p.add_argument("--events-ntfy-url", default=None, metavar="URL",
                   help="Also push railtour alerts to this ntfy topic URL (e.g. https://ntfy.sh/your-topic)")

    # Raw JSON storage setting
    p.add_argument("--no-save-raw-json", dest="save_raw_json", action="store_false", default=True,
                   help="Disable saving raw JSON messages to database (enabled by default)")

    # YAML-only structured configuration; this default makes the setting mergeable
    # without adding an awkward command-line representation for a mapping.
    p.set_defaults(toc_td_areas=None)
    
    # Get default values before parsing
    parser_defaults = {}
    for action in p._actions:
        if action.dest != 'help' and action.dest != 'config':
            parser_defaults[action.dest] = action.default
    
    # Parse arguments
    args = p.parse_args()
    
    # Load and merge config file if specified
    if args.config:
        try:
            config = load_config_file(args.config)
            logger.info(f"Loaded configuration from {args.config}")
            args = merge_config_with_args(args, config, parser_defaults)
            try:
                args.toc_td_areas = _normalize_toc_td_areas(args.toc_td_areas)
            except ValueError as e:
                p.error(str(e))
        except FileNotFoundError as e:
            logger.error(f"Configuration file error: {e}")
            sys.exit(1)
        except yaml.YAMLError as e:
            logger.error(f"Invalid YAML in configuration file: {e}")
            sys.exit(1)
        except Exception as e:
            logger.error(f"Error loading configuration file: {e}")
            sys.exit(1)
    
    for name in ("retain_td_berth_days", "retain_td_signal_days", "retain_sclass_observations_days",
                 "retain_mapper_observations_days", "retain_visualisation_days"):
        value = getattr(args, name)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            p.error(f"{name} must be a non-negative integer")
    for name in ("retention_interval", "retention_batch_size", "retention_max_rows"):
        value = getattr(args, name)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            p.error(f"{name} must be a positive integer")

    hours = args.events_check_hours
    if not isinstance(hours, (int, float)) or isinstance(hours, bool) or not (hours == 0 or hours >= 1):
        p.error("events_check_hours must be 0 (disabled) or at least 1")
    if not isinstance(args.events_alert_days, int) or isinstance(args.events_alert_days, bool) or args.events_alert_days < 0:
        p.error("events_alert_days must be a non-negative integer")
    if args.events_ntfy_url and not str(args.events_ntfy_url).startswith(("https://", "http://")):
        p.error("events_ntfy_url must be an http(s) URL")

    # Validate required fields after config merge
    if not args.user:
        p.error("--user is required (either via command-line or config file)")
    if not args.password:
        p.error("--password is required (either via command-line or config file)")
    try:
        db_target = resolve_db_target(args)
    except (DatabaseConfigError, DatabaseDriverError) as e:
        p.error(str(e))
    if not db_target:
        p.error("--db-path is required for the sqlite provider (either via command-line or config file)")
    
    return args






def import_all_toc_schedules(
    args: argparse.Namespace,
    db: RailDB,
    startup_log_queue=None,
) -> int:
    """Persist unexpired schedules from the all-TOC SCHEDULE extract; return how many were saved.

    Operators without a per-TOC feed (freight, Network Rail, test, ...) are only
    available in this file. Records are stored under their own ATOC code.
    """
    import gzip
    import json

    path = pathlib.Path(args.schedule_cache).expanduser()
    if getattr(args, "schedule_refresh", False) or not path.exists():
        _emit_startup_feedback("Schedule: downloading all-TOC timetable...", startup_log_queue)
        ScheduleResolver().download(
            username=args.user,
            password=args.password,
            out_gz=str(path),
            schedule_type=getattr(args, "schedule_type", "CIF_ALL_FULL_DAILY"),
            day=getattr(args, "schedule_day", "toc-full"),
            quiet=False,
        )

    today = datetime.now(timezone.utc).date().isoformat()
    saved = 0
    scanned = 0
    with gzip.open(path, "rt", encoding="utf-8", errors="replace") as schedule_file:
        for line in schedule_file:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            record = obj.get("JsonScheduleV1")
            if not isinstance(record, dict):
                continue
            if (record.get("transaction_type") or "").lower() == "delete":
                continue
            end_date = (record.get("schedule_end_date") or "").strip()
            if end_date and end_date < today:
                continue

            scanned += 1
            if db.insert_cif_schedule(record, (record.get("atoc_code") or "ZZ").strip() or "ZZ", store_raw=False):
                saved += 1
            if scanned % 20000 == 0:
                logger.info(f"Schedule: all-TOC import processed {scanned} records")

    _emit_startup_feedback(
        f"Schedule: all-TOC import finished ({saved} of {scanned} unexpired records saved).",
        startup_log_queue,
    )
    return saved


def load_schedule_data(
    args: argparse.Namespace,
    hv: HumanView,
    resolver: LocationResolver,
    toc_resolver: TOCResolver,
    db: Optional[RailDB],
    startup_log_queue=None,
) -> None:
    """Download, load, and persist timetable data before STOMP connects."""
    if not getattr(args, "use_schedule", True):
        return

    toc_filter = getattr(args, "toc_filter", None)

    if not toc_filter:
        logger.info("No TOC filter specified in configuration")
        logger.info("Per-TOC schedule downloads are disabled")
        return

    logger.info(f"TOC filter configured: {', '.join(toc_filter)}")

    # Only TOCs with a business code have a per-TOC feed; the rest need the all-TOC file.
    no_feed = [
        toc for toc in toc_filter
        if not (toc_resolver.TOC_DATA.get(toc.upper()) or {}).get("business_code")
    ]
    if no_feed:
        if db is None:
            _emit_startup_feedback(
                f"Schedule: no per-TOC feed for {', '.join(no_feed)}; a database is required to import the all-TOC timetable.",
                startup_log_queue,
            )
        else:
            _emit_startup_feedback(
                f"Schedule: no per-TOC feed for {', '.join(no_feed)}; importing the all-TOC timetable in the background.",
                startup_log_queue,
            )

            def _run_all_toc_import() -> None:
                try:
                    import_all_toc_schedules(args, db, startup_log_queue)
                except Exception:
                    logger.error("Schedule: all-TOC import failed", exc_info=True)

            threading.Thread(target=_run_all_toc_import, name="schedule-all-toc-import", daemon=True).start()

    schedule_resolver = ScheduleResolver()
    cache_dir = str(pathlib.Path(args.schedule_cache).expanduser().parent)

    downloaded_files = schedule_resolver.download_multiple_toc_schedules(
        username=args.user,
        password=args.password,
        toc_filter=toc_filter,
        toc_resolver=toc_resolver,
        cache_dir=cache_dir,
        update_mode=False,
        day="toc-full",
        quiet=False,
        progress_callback=lambda message: _emit_startup_feedback(
            message,
            startup_log_queue,
        ),
    )

    if not downloaded_files:
        logger.warning("No TOC schedules downloaded")
        return

    total_schedules = 0
    total_tiplocs = 0

    for toc_code, file_path in downloaded_files:
        tiploc_records = schedule_resolver.extract_tiploc_data(
            file_path,
            quiet=False,
        )

        if tiploc_records:
            resolver.add_tiploc_data(
                tiploc_records,
                quiet=False,
            )
            total_tiplocs += len(tiploc_records)

        hv.load_schedule_gz(
            file_path,
            service_date=datetime.now(timezone.utc).date().isoformat(),
            headcode_filter=args.headcode,
            uid_filter=args.uid,
            quiet=False,
        )

        if not db:
            continue

        import gzip
        import json

        batch = []
        batch_size = 250

        with gzip.open(
            file_path,
            "rt",
            encoding="utf-8",
            errors="replace",
        ) as schedule_file:
            for line in schedule_file:
                line = line.strip()
                if not line:
                    continue

                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue

                schedule_data = obj.get("JsonScheduleV1")
                if not isinstance(schedule_data, dict):
                    continue

                batch.append(schedule_data)

                if len(batch) >= batch_size:
                    total_schedules += db.insert_cif_schedules_batch(
                        batch,
                        toc_code,
                    )
                    batch.clear()

                    if total_schedules % 1000 == 0:
                        logger.info(
                            f"Persisting {toc_code} schedules: "
                            f"{total_schedules} records..."
                        )

        if batch:
            total_schedules += db.insert_cif_schedules_batch(
                batch,
                toc_code,
            )

        logger.info(
            f"Persisted schedules for {toc_code}"
        )

    logger.info(
        f"SCHEDULE: loaded {len(downloaded_files)} TOC(s), "
        f"{total_tiplocs} TIPLOC records, "
        f"{total_schedules} schedules persisted"
    )
