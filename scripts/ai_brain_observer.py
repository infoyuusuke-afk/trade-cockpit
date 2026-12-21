"""V10 independent local BRAIN observation engine (read-only, NO orders).

Consumes only the Controller's private live_ms2.json. Produces an isolated
local status file with coarse OR15/VWAP watch observations, not tradable
signals or verified profitability. Collector publication time is NOT a
verified exchange tick time.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import types

SCHEMA = "ai-brain-observer-1"
SOURCE = "MarketSpeed II RSS / local PC"
WORKBOOK = "Kioxia_MS2_RSS_Live_Signals.xlsx"
MAX_INPUT_BYTES = 8_000_000
MAX_AGE_SECONDS = 60
ALLOWED = {"OR15_ABOVE_VWAP_WATCH", "OR15_BELOW_VWAP_WATCH"}
MAX_OBSERVATIONS = 5

# Opt-in Agents SDK research receiver (P0-AGENTS-SDK-V10-BRAIN-INTEGRATION-20261021).
# Off unless the OWNER sets V10_AGENT_RESEARCH_INBOX (absolute private folder)
# plus both HMAC keys. When off, nothing below is imported or run and this
# observer behaves exactly as before. When on, the three modules are loaded
# only from bytes whose git blob SHA-1 equals the pins below (this file is
# itself pinned in the V10 release manifest), then the receiver runs in this
# process at most every 30 s. It writes only to the private inbox, never to the
# observer status, live data, Excel or any order path.
AGENT_INBOX_ENV = "V10_AGENT_RESEARCH_INBOX"
AGENT_RECEIVER_INTERVAL = timedelta(seconds=30)
AGENT_HOST_COMPONENT = "v10-ai-brain-observer"
AGENT_PACKAGE = "v10_pinned_agent"
AGENT_RECEIVER_MODULES = (
    ("agent_sdk_coordination_pilot", "110efa63dca4cb6449e407fe85263ab904fec305"),
    ("agent_sdk_brain_handoff", "b936f22ecb086fa56d4fad3361f0fce87c03be35"),
    ("v10_brain_agent_research_receiver", "5269ad6bb8f048b4ff45b35ac2535c9612693614"),
    ("v10_brain_agent_feedback", "0a37d68d9bfb6d4124fbd0e9d583459b82c9775e"),
)
AGENT_KNOWN_REASONS = ("PRIVATE_", "RECEIVER_", "INBOX_", "HANDOFF_", "STORED_ACK", "AGENT_RECEIVER_")

# Backtest expected value of the cockpit's own recorded signals (OWNER
# 2026-10-21). Rebuilt from RuntimeDir/records once per JST day after the close
# (or when missing) into RuntimeDir/signal_ev_table_v1.json, which the Gateway
# serves read-only for the REALTIME 5 ranking. The module is loaded only from
# bytes whose git blob equals the pin. It never touches live data or orders.
SIGNAL_EV_MODULE = ("v10_signal_ev_table", "f2d5a2301e445480097ecdffb40b331e68bc6bba")
SIGNAL_EV_FILE = "signal_ev_table_v1.json"
SIGNAL_EV_REBUILD_AFTER_JST = (15, 35)
# Night PTS -> next-morning watch candidates, rebuilt every 5 minutes from the
# Collector's PTS records into RuntimeDir/pts_pickup_v1.json (pinned module).
PTS_PICKUP_MODULE = ("v10_pts_pickup", "d58f9e4a067e823370eeb7e18e1f50c40d0b20f3")
PTS_PICKUP_FILE = "pts_pickup_v1.json"
PTS_PICKUP_INTERVAL = timedelta(minutes=5)
# OWNER 2026-10-28 「デイトレ①②・EP・AIの採用手法を全部足して、手法ごとに別々に記録…『試験中』として成績だけ」:
# methods on trial, recorded per method from the Collector's ticks (pinned module, display only).
TRIAL_MODULE = ("v10_trial_methods", "dedd029c77d91e6244991e1767acc79fa1259678")
TRIAL_INTERVAL = timedelta(seconds=60)
# OWNER 2026-11-02 「SCALP8の8銘柄の板パネルを、トレード中タブに作って…未検証の表示で…板タブを別にようい」:
# every pass, the SCALP8 board view from the Collector's board / print records (pinned module, display only).
# OWNER 2026-11-02 「楽天のCSVで確定損益を出す形にする」: today's realized P&L from the OWNER's Rakuten CSV on this PC,
# once a minute (pinned module, display only).
REALIZED_CSV_MODULE = ("v10_realized_csv", "0ffa3b40225764483bb3e89e88283b0cd168a62a")
REALIZED_CSV_INTERVAL = timedelta(seconds=60)
BOARD_MODULE = ("v10_board_live", "9bebcb11940672909db19142dcc485c70fc3aaec")
# OWNER 2026-10-23 「キオクシアの予測チャートが直ってない」: every 10 minutes, fresh copies of
# the public analysis files from main into RuntimeDir/public_feed (pinned module), in a
# background thread so a slow download never delays the Brain core. Display data only.
PUBLIC_FEED_MODULE = ("v10_public_feed_sync", "ef62639c2ac9007221faa7b45cdb65575feca0c0")
PUBLIC_FEED_DIR = "public_feed"
PUBLIC_FEED_INTERVAL = timedelta(minutes=10)
# Brain core (OWNER 2026-10-21 「全部やりたい」): every pass, score the lit live
# signals with the EV table and the rule Shadow, write the top picks to
# RuntimeDir/brain_pick_v1.json for the Gateway and log new picks to
# records/<day>/brain_picks.csv for the rule Shadow (pinned module, no orders).
# OWNER 2026-10-22 「全銘柄の信用残はブレインがPCで読む」: once a JST day (and on a failure,
# again after 30 minutes) the observer fetches JPX 銘柄別信用取引残高 (public PDF, every
# issue) into RuntimeDir/jpx_margin_all_v1.json for the Brain core. The three modules are
# loaded only from bytes whose git blob equals the pins (package-relative imports).
JPX_PACKAGE = "v10_pinned_jpx"
JPX_MODULES = (
    ("agent_sdk_public_feed_ingest", "a03ad2aa16996d91eb60f496c04babfbe8f72900"),
    ("agent_sdk_jpx_margin_ingest", "88b9749795bba809a1d37813f0b1c15468e42074"),
    ("agent_sdk_jpx_margin_all_ingest", "0990b82219d67b1895326af4c4ab5db72c01fe46"),
)
JPX_RETRY = timedelta(minutes=30)
JPX_CHILD_DEADLINE_SECONDS = 60   # audit 6327603446: fetch + parse never block the loop longer
# OWNER 2026-10-23: hand-delivered notes, read every pass (pinned module): Grok's X topics
# (RuntimeDir/grok_inbox) and, only when that slot's automatic run did not deliver, the GPT
# analysts (RuntimeDir/analyst_inbox). Brain flags and screen lists, never a score; each
# finished day is scored for hits and misses. A failure only drops them.
MANUAL_NOTES_MODULE = ("v10_manual_notes", "0acc64498fb7efd3db86a7053f7ef7ff1f0a13ea")
MANUAL_SCORE_AFTER_JST = (15, 35)
# OWNER 2026-10-23 「保有中は枠青」「8時50分と15時30分に保有銘柄告知」: virtual holdings (rule signals
# replayed on today's ticks with the pinned EV module's replay, and the 15:25 carry-over)
# every 15 s into RuntimeDir/positions_live_v1.json and the Brain pick file. Display only.
POSITIONS_MODULE = ("v10_positions_live", "53459a90c46418bfd0cb691e2ad1bf74d1653555")
POSITIONS_INTERVAL = timedelta(seconds=15)
BRAIN_CORE_MODULE = ("v10_brain_core", "85420406863828a8e455809577a0da3748af049c")
# OWNER 2026-12-18 BRAIN-DATA-005: what the Brain saw and decided, every stock, into records/<day>/brain_decisions_v1.jsonl.gz.
# OFF unless RuntimeDir/brain_decision_log_v1.json turns it on. Record only: no pick, voice, card or order reads it.
DECISION_LOG_MODULE = ("v10_decision_log", "94fe934978ef03cceda738fd81afd244b058713b")


def _aware(value):
    if not isinstance(value, str) or not value:
        raise ValueError("TIMESTAMP_MISSING")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("TIMESTAMP_INVALID") from exc
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("TIMESTAMP_TZ_MISSING")
    return result.astimezone(timezone.utc)


def _number(value):
    return (isinstance(value, (float, int)) and not isinstance(value, bool)
            and math.isfinite(value) and value > 0)


def _safe_symbol(value):
    if not isinstance(value, str) or not (3 <= len(value) <= 20):
        return False
    return all(c in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ.T" for c in value)


def analyze(snapshot, *, now, file_modified_at):
    """Strict data-quality gate plus deterministic informational observations."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("DECISION_TIME_WITHOUT_TZ")
    reasons = []
    if not isinstance(snapshot, dict):
        reasons.append("INPUT_NOT_OBJECT")
        snapshot = {}
    if snapshot.get("schema_version") != "ms2-common-1.0":
        reasons.append("WRONG_INPUT_SCHEMA")
    if snapshot.get("source") != SOURCE or snapshot.get("source_mode") != "MS2_RSS_WORKBOOK":
        reasons.append("SOURCE_IDENTITY_UNVERIFIED")
    if snapshot.get("real_submit_allowed") is not False:
        reasons.append("REAL_ORDER_FLAG_UNSAFE")
    if snapshot.get("data_conflict") is not False or snapshot.get("stale") is not False:
        reasons.append("DATA_CONFLICT_OR_STALE")
    if snapshot.get("live_values_available") is not True or snapshot.get("price_source_status") != "OK":
        reasons.append("PRICE_SOURCE_UNVERIFIED")
    if snapshot.get("timestamp_timezone") != "Asia/Tokyo":
        reasons.append("PUBLICATION_TIMEZONE_UNVERIFIED")
    publication_at = None
    try:
        publication_at = _aware(snapshot.get("observed_at_offset"))
        if publication_at.utcoffset() != timezone.utc.utcoffset(publication_at):
            raise ValueError("PUBLICATION_TIMESTAMP_ERROR")
        age = (now.astimezone(timezone.utc) - publication_at).total_seconds()
        if age < -1 or age > MAX_AGE_SECONDS:
            reasons.append("PUBLICATION_STALE_OR_FUTURE")
        # Offset of the original string, not the normalized UTC timestamp.
        original = datetime.fromisoformat(snapshot["observed_at_offset"].replace("Z", "+00:00"))
        if original.utcoffset().total_seconds() != 9 * 3600:
            reasons.append("PUBLICATION_JST_OFFSET_INVALID")
    except ValueError:
        reasons.append("PUBLICATION_TIMESTAMP_INVALID")
    if file_modified_at is None or file_modified_at.tzinfo is None or file_modified_at.utcoffset() is None:
        reasons.append("INPUT_FILE_TIME_UNVERIFIED")
    else:
        age = (now.astimezone(timezone.utc) - file_modified_at.astimezone(timezone.utc)).total_seconds()
        if age < -1 or age > MAX_AGE_SECONDS:
            reasons.append("INPUT_FILE_STALE_OR_FUTURE")
    diag = snapshot.get("live_price_diagnostics")
    if not isinstance(diag, dict):
        reasons.append("DIAGNOSTICS_MISSING")
    else:
        if diag.get("workbook_name") != WORKBOOK or diag.get("workbook_identity_verified") is not True:
            reasons.append("WORKBOOK_IDENTITY_UNVERIFIED")
        if diag.get("source_mode") != "MS2_RSS_WORKBOOK" or diag.get("price_source_status") != "OK":
            reasons.append("DIAGNOSTICS_SOURCE_UNVERIFIED")
        if diag.get("data_conflict") is not False or diag.get("live_values_available") is not True:
            reasons.append("DIAGNOSTICS_CONFLICT")
        for key in ("collector_count", "watcher_count"):
            if type(diag.get(key)) is not int or diag[key] != 1:
                reasons.append("PROCESS_COUNT_UNVERIFIED")
    rows = snapshot.get("all_targets")
    valid_count = snapshot.get("valid")
    if (not isinstance(rows, list) or len(rows) < 90 or len(rows) > 110 or
            type(valid_count) is not int or valid_count < 90 or valid_count > 110):
        reasons.append("UNIVERSE_COVERAGE_UNVERIFIED")
    unique = set()
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict) or not _safe_symbol(row.get("ticker")):
                reasons.append("ROW_IDENTITY_INVALID")
                continue
            sym = row["ticker"]
            if sym in unique or row.get("sheet_code") != sym or row.get("data") != "LIVE":
                reasons.append("ROW_IDENTITY_INVALID")
            unique.add(sym)
    watch = []
    counts = {name: 0 for name in sorted(ALLOWED)}
    non_fresh_rows = 0
    if not reasons and isinstance(rows, list):
        for row in rows:
            # Only a row the Collector judged FRESH this cycle (own quote time,
            # same day, within 120 s) is observed; a stale, undated or
            # unknown row is counted and skipped, never read as current.
            if row.get("aggregate_row_fresh") is not True:
                non_fresh_rows += 1
                continue
            price, vwap, high, low = (row.get("price"), row.get("vwap"),
                                      row.get("or_high"), row.get("or_low"))
            # Incomplete OR15 and missing VWAP are not signs.
            if not all(_number(n) for n in (price, vwap, high, low)) or high <= low:
                continue
            kind = None
            if price > high and price > vwap:
                kind = "OR15_ABOVE_VWAP_WATCH"
            elif price < low and price < vwap:
                kind = "OR15_BELOW_VWAP_WATCH"
            if kind:
                counts[kind] += 1
                if len(watch) < MAX_OBSERVATIONS:
                    watch.append({"symbol": row["ticker"], "observation": kind})
    status = "OBSERVATION_ONLY" if not reasons else "BLOCKED"
    return {
        "state": status,
        "reasons": sorted(set(reasons)),
        "source_publication_at": publication_at.isoformat() if publication_at else None,
        "last_market_data_at": None,  # source_timestamp is time-only, not an absolute exchange-time receipt
        "exchange_tick_date_verified": False,
        "signal_provenance_verified": False,
        "tested_expectancy_available": False,
        "observed_rows": len(rows) - non_fresh_rows if status == "OBSERVATION_ONLY" else 0,
        "non_fresh_rows_skipped": non_fresh_rows if status == "OBSERVATION_ONLY" else 0,
        "watch_counts": counts if status == "OBSERVATION_ONLY" else {name: 0 for name in sorted(ALLOWED)},
        "watch_observations": watch,
    }


def status_snapshot(result, *, now, pid):
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("DECISION_TIME_WITHOUT_TZ")
    return {
        "schema_version": SCHEMA,
        "component_role": "INDEPENDENT_BRAIN_OBSERVER_NOT_TRADE_ENGINE",
        "engine_pid": pid,
        "updated_at": now.astimezone(timezone.utc).isoformat(),
        "state": result["state"],
        "reasons": result["reasons"],
        "source_publication_at": result["source_publication_at"],
        "last_market_data_at": None,
        "exchange_tick_date_verified": False,
        "signal_provenance_verified": False,
        "observed_rows": result["observed_rows"],
        "watch_counts": result["watch_counts"],
        "watch_observations": result["watch_observations"],
        "tested_expectancy_available": False,
        "source_authenticated": False,
        "cross_source_join_allowed": False,
        "promotion_eligible": False,
        "eligible_observed_n": 0,
        "real_submit_allowed": False,
    }


def read_snapshot(path: Path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("INPUT_FILE_UNAVAILABLE")
    stat = path.stat()
    if not 2 <= stat.st_size <= MAX_INPUT_BYTES:
        raise ValueError("INPUT_SIZE_INVALID")
    with path.open("r", encoding="utf-8-sig") as f:
        content = json.load(f)
    if not isinstance(content, dict):
        raise ValueError("INPUT_NOT_OBJECT")
    return content, datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)


# OWNER 2026-11-18 「ブレインの状態ファイルの書き込み（書けない時は少し待ってもう一度）」: 11/18 12:19 os.replace got
# WinError 5 while another program held the status file and the observer stopped. Only PermissionError is retried, a few
# times with a short wait; the same checks run before, and after the last try the error is raised as before.
STATUS_REPLACE_TRIES = 5
STATUS_REPLACE_WAIT_SECONDS = 0.2


def _replace_with_retry(temp, path, tries=STATUS_REPLACE_TRIES, wait=STATUS_REPLACE_WAIT_SECONDS, sleep=None):
    import time
    sleep = sleep or time.sleep
    for i in range(tries):
        try:
            os.replace(temp, path)
            return i + 1
        except PermissionError:
            if i + 1 >= tries:
                raise
            sleep(wait * (i + 1))
    return tries


def write_status(path: Path, status: dict):
    # Never touch original market CSV, Excel, or live_ms2.json.
    if not path.parent.is_dir() or path.parent.is_symlink() or path.is_symlink():
        raise ValueError("UNTRUSTED_STATUS_DESTINATION")
    if path.name != "ai_brain_observer_status_v1.json":
        raise ValueError("STATUS_PATH_NOT_CANONICAL")
    content = json.dumps(status, sort_keys=True, ensure_ascii=True).encode("ascii")
    if len(content) > 65536:
        raise ValueError("STATUS_TOO_LARGE")
    temp = path.with_name(path.name + "." + str(os.getpid()) + ".tmp")
    if temp.exists() or temp.is_symlink():
        raise ValueError("TEMP_STATUS_FILE_EXISTS")
    try:
        with temp.open("xb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        _replace_with_retry(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def git_blob_sha1(raw: bytes) -> str:
    """Git blob id of a checked-out file (CRLF from core.autocrlf normalised)."""
    data = raw.replace(b"\r\n", b"\n")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def load_agent_receiver(script_dir: Path):
    """Load the receiver, its two dependencies and the feedback module from pinned bytes only."""
    package = sys.modules.get(AGENT_PACKAGE)
    if package is None:
        package = types.ModuleType(AGENT_PACKAGE)
        package.__path__ = []
        sys.modules[AGENT_PACKAGE] = package
    for name, pin in AGENT_RECEIVER_MODULES:
        qualified = AGENT_PACKAGE + "." + name
        if qualified in sys.modules:
            continue
        path = script_dir / (name + ".py")
        raw = path.read_bytes()
        if git_blob_sha1(raw) != pin:
            raise RuntimeError("AGENT_RECEIVER_MODULE_PIN_MISMATCH:" + name)
        module = types.ModuleType(qualified)
        module.__file__ = str(path)
        module.__package__ = AGENT_PACKAGE
        sys.modules[qualified] = module
        try:
            exec(compile(raw, str(path), "exec"), module.__dict__)
        except Exception:
            del sys.modules[qualified]
            raise
        setattr(package, name, module)
    return sys.modules[AGENT_PACKAGE + ".v10_brain_agent_research_receiver"]


def load_pinned_module(script_dir: Path, name: str, pin: str):
    path = Path(script_dir) / (name + ".py")
    raw = path.read_bytes()
    if git_blob_sha1(raw) != pin:
        raise RuntimeError("PINNED_MODULE_MISMATCH:" + name)
    module = types.ModuleType("v10_pinned_" + name)
    module.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), module.__dict__)
    return module


def signal_ev_pass(state: dict, live_path: Path, *, now=None, script_dir=None):
    """Rebuild the EV table (and rule Shadow) when missing, when it was built on an
    earlier JST day (the OWNER stops V10 right after the close, so the next morning's
    start picks up the previous session), and once after 15:35. Never raises."""
    now = now or datetime.now(timezone.utc)
    jst = now.astimezone(timezone(timedelta(hours=9)))
    target = Path(live_path).parent / SIGNAL_EV_FILE
    after_close = (jst.hour, jst.minute) >= SIGNAL_EV_REBUILD_AFTER_JST
    built_day = None
    try:
        built_day = datetime.fromisoformat(json.loads(target.read_text(encoding="utf-8"))["generated_at"]).astimezone(
            timezone(timedelta(hours=9))).date().isoformat()
    except Exception:
        built_day = None
    due = (built_day is None or built_day < jst.date().isoformat()
           or (after_close and state.get("built_after_close_for") != jst.date().isoformat()))
    if not due or (state.get("next_try") is not None and now < state["next_try"]):
        return None
    state["next_try"] = now + timedelta(minutes=10)
    try:
        module = state.get("module") or load_pinned_module(Path(script_dir or Path(__file__).resolve().parent), *SIGNAL_EV_MODULE)
        state["module"] = module
        table = module.write_table(Path(live_path).parent / "records", target, now=now)
        if after_close:
            state["built_after_close_for"] = jst.date().isoformat()
        summary = {"signal_ev": "BUILT", "days": len(table["days"]), "filled": table["counts"]["filled"]}
    except Exception as exc:  # fail closed, keep the observer running
        summary = {"signal_ev": "BLOCKED", "reason": str(exc) if str(exc).startswith("PINNED_MODULE_MISMATCH") else type(exc).__name__}
    summary["real_submit_allowed"] = False
    print(json.dumps(summary, sort_keys=True), flush=True)
    return summary


def pts_pickup_pass(state: dict, live_path: Path, *, now=None, script_dir=None):
    """Rebuild the PTS watch list at most every 5 minutes. Never raises."""
    now = now or datetime.now(timezone.utc)
    if state.get("next_at") is not None and now < state["next_at"]:
        return None
    state["next_at"] = now + PTS_PICKUP_INTERVAL
    try:
        module = state.get("module") or load_pinned_module(Path(script_dir or Path(__file__).resolve().parent), *PTS_PICKUP_MODULE)
        state["module"] = module
        view = module.write_pickup(Path(live_path).parent / "records", Path(live_path).parent / PTS_PICKUP_FILE, now=now)
        summary = {"pts_pickup": "BUILT", "session": view["pts_session_date"], "rows": len(view["rows"])}
    except Exception as exc:  # fail closed, keep the observer running
        summary = {"pts_pickup": "BLOCKED", "reason": str(exc) if str(exc).startswith("PINNED_MODULE_MISMATCH") else type(exc).__name__}
    summary["real_submit_allowed"] = False
    print(json.dumps(summary, sort_keys=True), flush=True)
    return summary


def trial_methods_pass(state: dict, live_path: Path, *, now=None, script_dir=None):
    """Record the methods on trial at most every minute. Never raises."""
    now = now or datetime.now(timezone.utc)
    if state.get("next_at") is not None and now < state["next_at"]:
        return None
    state["next_at"] = now + TRIAL_INTERVAL
    try:
        module = state.get("module") or load_pinned_module(Path(script_dir or Path(__file__).resolve().parent), *TRIAL_MODULE)
        state["module"] = module
        view = module.build(Path(live_path).parent, now=now, state=state.setdefault("module_state", {}))
        summary = {"trial_methods": "BUILT", "methods": len(view["today"])}
    except Exception as exc:  # fail closed, keep the observer running
        summary = {"trial_methods": "BLOCKED", "reason": str(exc) if str(exc).startswith("PINNED_MODULE_MISMATCH") else type(exc).__name__}
    summary["real_submit_allowed"] = False
    print(json.dumps(summary, sort_keys=True), flush=True)
    return summary


def realized_csv_pass(state: dict, live_path: Path, *, now=None, script_dir=None):
    """Sum today's rows of the newest Rakuten realized P&L CSV at most every minute; prints only on change. Never raises."""
    now = now or datetime.now(timezone.utc)
    if state.get("next_at") is not None and now < state["next_at"]:
        return None
    state["next_at"] = now + REALIZED_CSV_INTERVAL
    try:
        module = state.get("module") or load_pinned_module(Path(script_dir or Path(__file__).resolve().parent), *REALIZED_CSV_MODULE)
        state["module"] = module
        view = module.build(Path(live_path).parent, now=now)
        summary = {"realized_csv": view["state"]}
    except Exception as exc:  # fail closed, keep the observer running
        summary = {"realized_csv": "BLOCKED", "reason": str(exc) if str(exc).startswith("PINNED_MODULE_MISMATCH") else type(exc).__name__}
    summary["real_submit_allowed"] = False
    if summary != state.get("last_summary"):
        state["last_summary"] = summary
        print(json.dumps(summary, sort_keys=True), flush=True)
    return summary


def board_live_pass(state: dict, live_path: Path, *, now=None, script_dir=None):
    """Rebuild the SCALP8 board view every pass; prints only when the outcome changes. Never raises."""
    now = now or datetime.now(timezone.utc)
    try:
        module = state.get("module") or load_pinned_module(Path(script_dir or Path(__file__).resolve().parent), *BOARD_MODULE)
        state["module"] = module
        view = module.build(Path(live_path).parent, now=now, state=state.setdefault("module_state", {}))
        summary = {"board_live": "BUILT", "stocks": len(view["stocks"])}
    except Exception as exc:  # fail closed, keep the observer running
        summary = {"board_live": "BLOCKED", "reason": str(exc) if str(exc).startswith("PINNED_MODULE_MISMATCH") else type(exc).__name__}
    summary["real_submit_allowed"] = False
    if summary != state.get("last_summary"):
        state["last_summary"] = summary
        print(json.dumps(summary, sort_keys=True), flush=True)
    return summary


def public_feed_pass(state: dict, live_path: Path, *, now=None, script_dir=None):
    """Start a refresh of the public display files at most every 10 minutes. Never raises."""
    now = now or datetime.now(timezone.utc)
    worker = state.get("worker")
    if worker is not None and worker.is_alive():
        return None
    if state.get("next_at") is not None and now < state["next_at"]:
        return None
    state["next_at"] = now + PUBLIC_FEED_INTERVAL
    try:
        module = state.get("module") or load_pinned_module(Path(script_dir or Path(__file__).resolve().parent), *PUBLIC_FEED_MODULE)
        state["module"] = module
        target = Path(live_path).parent / PUBLIC_FEED_DIR

        def run():
            try:
                meta = module.sync(target)
                ok = sum(1 for v in meta["files"].values() if v.get("ok"))
                print(json.dumps({"public_feed": "SYNCED", "ok": ok, "files": len(meta["files"]),
                                  "real_submit_allowed": False}, sort_keys=True), flush=True)
            except Exception as exc:  # keep the previous copies
                print(json.dumps({"public_feed": "BLOCKED", "reason": type(exc).__name__,
                                  "real_submit_allowed": False}, sort_keys=True), flush=True)
        worker = threading.Thread(target=run, name="public-feed", daemon=True)
        state["worker"] = worker
        worker.start()
        return {"public_feed": "STARTED", "real_submit_allowed": False}
    except Exception as exc:  # fail closed, keep the observer running
        summary = {"public_feed": "BLOCKED", "reason": str(exc) if str(exc).startswith("PINNED_MODULE_MISMATCH") else type(exc).__name__,
                   "real_submit_allowed": False}
        print(json.dumps(summary, sort_keys=True), flush=True)
        return summary


def load_pinned_package(script_dir: Path, package_name: str, modules) -> types.ModuleType:
    """Load modules in order into one package, each only from bytes matching its pin."""
    package = sys.modules.get(package_name)
    if package is None:
        package = types.ModuleType(package_name)
        package.__path__ = []
        sys.modules[package_name] = package
    for name, pin in modules:
        qualified = package_name + "." + name
        if qualified in sys.modules:
            continue
        path = Path(script_dir) / (name + ".py")
        raw = path.read_bytes()
        if git_blob_sha1(raw) != pin:
            raise RuntimeError("PINNED_MODULE_MISMATCH:" + name)
        module = types.ModuleType(qualified)
        module.__file__ = str(path)
        module.__package__ = package_name
        sys.modules[qualified] = module
        try:
            exec(compile(raw, str(path), "exec"), module.__dict__)
        except Exception:
            del sys.modules[qualified]
            raise
        setattr(package, name, module)
    return sys.modules[package_name + "." + modules[-1][0]]


def jpx_margin_pass(state: dict, live_path: Path, *, now=None, script_dir=None):
    """Refresh the JPX all-issue margin cache once per JST day. Never raises."""
    now = now or datetime.now(timezone.utc)
    jst_day = now.astimezone(timezone(timedelta(hours=9))).date().isoformat()
    proc = state.get("proc")
    if proc is None:
        if state.get("done_for") == jst_day or (state.get("next_try") is not None and now < state["next_try"]):
            return None
        state["next_try"] = now + JPX_RETRY
    try:
        if state.get("module") is not None:   # injected in tests: in-process
            cache = state["module"].write_cache(Path(live_path).parent, now=now)
        elif proc is None:
            # audit 6327787186: started and left running; this loop never waits for it. Each
            # pass polls it; at JPX_CHILD_DEADLINE_SECONDS it is killed (the child also exits
            # on its own deadline).
            state["proc"] = subprocess.Popen(
                [sys.executable, "-B", str(Path(__file__).resolve()), "--jpx-cache-once",
                 str(Path(live_path).parent), "--script-dir", str(Path(script_dir or Path(__file__).resolve().parent))],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            state["started"] = now
            return None
        elif proc.poll() is None:
            if (now - state["started"]).total_seconds() < JPX_CHILD_DEADLINE_SECONDS:
                return None
            proc.kill()
            proc.wait(timeout=5)
            state["proc"] = None
            raise subprocess.TimeoutExpired("jpx", JPX_CHILD_DEADLINE_SECONDS)
        else:
            out = proc.stdout.read() if proc.stdout else ""
            state["proc"] = None
            cache = json.loads((out.strip().splitlines() or ["{}"])[-1])
            if proc.returncode != 0 or "as_of_date" not in cache:
                raise RuntimeError(str(cache.get("reason") or "JPX_CHILD_FAILED"))
        state["done_for"] = jst_day
        summary = {"jpx_margin_all": "BUILT", "as_of": cache["as_of_date"], "issues": cache["issue_count"],
                   "dropped": cache["dropped_blocks"]}
    except subprocess.TimeoutExpired:
        summary = {"jpx_margin_all": "BLOCKED", "reason": "JPX_CHILD_DEADLINE"}
        summary["real_submit_allowed"] = False
        print(json.dumps(summary, sort_keys=True), flush=True)
        return summary
    except Exception as exc:  # fail closed: the Brain keeps the weekly ratio
        text = str(exc)
        summary = {"jpx_margin_all": "BLOCKED", "reason": text if text.isupper() or text.startswith("PINNED_MODULE_MISMATCH")
                   else type(exc).__name__}
    summary["real_submit_allowed"] = False
    print(json.dumps(summary, sort_keys=True), flush=True)
    return summary


def _decision_log(state: dict, runtime: Path, *, now, script_dir=None):
    """The decision record's writer when its switch file says ON and the market is open, else None. Never raises."""
    try:
        if state.get("decision_log") is None:
            if not (runtime / "brain_decision_log_v1.json").is_file():
                return None
            module = load_pinned_module(Path(script_dir or Path(__file__).resolve().parent), *DECISION_LOG_MODULE)
            state["decision_log"] = module.DecisionLog(runtime, core_pin=BRAIN_CORE_MODULE[1], background=True)
        stopped = state["decision_log"].stopped
        if stopped and stopped != state.get("decision_log_stopped"):   # the writer thread stopped it: said once
            state["decision_log_stopped"] = stopped
            print(json.dumps({"decision_log": "STOPPED:" + stopped, "real_submit_allowed": False}, sort_keys=True), flush=True)
        return state["decision_log"] if state["decision_log"].wants(now) else None
    except Exception as exc:
        why = type(exc).__name__
        if state.get("decision_log_blocked") != why:   # switched on but not recording: said once
            state["decision_log_blocked"] = why
            print(json.dumps({"decision_log": "BLOCKED:" + why, "real_submit_allowed": False}, sort_keys=True), flush=True)
        return None


def brain_core_pass(state: dict, live_path: Path, *, now=None, script_dir=None):
    """Pick the top live signals once per observer pass. Never raises; prints only on a change of state."""
    now = now or datetime.now(timezone.utc)
    try:
        module = state.get("module") or load_pinned_module(Path(script_dir or Path(__file__).resolve().parent), *BRAIN_CORE_MODULE)
        state["module"] = module
        raw = Path(live_path).read_bytes()
        if len(raw) > MAX_INPUT_BYTES:
            raise ValueError("INPUT_TOO_LARGE")
        live = json.loads(raw.decode("utf-8-sig"))
        attention = None
        fb_mod = sys.modules.get(AGENT_PACKAGE + ".v10_brain_agent_feedback")
        inbox = os.environ.get(AGENT_INBOX_ENV, "")
        if fb_mod is not None and inbox:
            try:  # specialists' watched issues (research lane); a failure only drops the flag
                attention = fb_mod.specialist_watch_codes(
                    inbox, now=now, known_codes=[str(r.get("ticker", "")).replace(".T", "") for r in live.get("all_targets") or []])
            except Exception:
                attention = None
        positions = state.get("positions_view")
        if state.get("positions_next") is None or now >= state["positions_next"]:
            state["positions_next"] = now + POSITIONS_INTERVAL
            try:
                base = Path(script_dir or Path(__file__).resolve().parent)
                pos_mod = state.get("positions_module") or load_pinned_module(base, *POSITIONS_MODULE)
                ev_mod = state.get("positions_ev_module") or load_pinned_module(base, *SIGNAL_EV_MODULE)
                state["positions_module"], state["positions_ev_module"] = pos_mod, ev_mod
                positions = pos_mod.build(Path(live_path).parent, now=now, ev=ev_mod, rules=ev_mod.RULES,
                                          state=state.setdefault("positions_state", {}))
            except Exception as exc:
                positions = {"status": "POSITIONS_UNAVAILABLE", "reason": type(exc).__name__, "rule_positions": [],
                             "overnight": [], "swing": None, "value": None, "counts": {}}
            state["positions_view"] = positions
        grok, analysts = None, None
        try:
            base = Path(script_dir or Path(__file__).resolve().parent)
            notes_mod = state.get("notes_module") or load_pinned_module(base, *MANUAL_NOTES_MODULE)
            state["notes_module"] = notes_mod
            known = {str(r.get("ticker", "")).replace(".T", ""): str(r.get("name") or "") for r in live.get("all_targets") or []}
            got = notes_mod.load(Path(live_path).parent, now=now, known=known, agent_inbox=os.environ.get(AGENT_INBOX_ENV, ""),
                                 logged=state.setdefault("notes_logged", set()))
            grok, analysts = got["view"], got["analysts"]
            if got.get("arrived_today"):   # OWNER 2026-10-26: today's answers that arrived, also after their 8 hours
                analysts = dict(analysts, _arrived_today=got["arrived_today"])
            attention = dict(attention or {})
            for code, entries in got["attention"].items():
                attention[code] = list(attention.get(code) or []) + entries
            jst = now.astimezone(timezone(timedelta(hours=9)))
            if state.get("notes_scored_for") != (jst.date(), (jst.hour, jst.minute) >= MANUAL_SCORE_AFTER_JST):
                state["notes_scored_for"] = (jst.date(), (jst.hour, jst.minute) >= MANUAL_SCORE_AFTER_JST)
                ev_mod = state.get("positions_ev_module") or load_pinned_module(base, *SIGNAL_EV_MODULE)
                state["positions_ev_module"] = ev_mod
                for back in range(0, 6):   # finished days not yet scored (V10 is stopped right after the close)
                    d = jst.date() - timedelta(days=back)
                    if back == 0 and (jst.hour, jst.minute) < MANUAL_SCORE_AFTER_JST:
                        continue
                    notes_mod.score_day(Path(live_path).parent / "records" / d.isoformat(), ev=ev_mod)
        except Exception:
            grok = {"notes": [], "status": "MANUAL_NOTES_UNAVAILABLE"}
        trace, decision_log = {}, _decision_log(state, Path(live_path).parent, now=now, script_dir=script_dir)
        view = module.write_pick(Path(live_path).parent, live, now=now, logged=state.setdefault("logged", set()),
                                 attention=attention, logged_rules=state.setdefault("logged_rules", set()), grok=grok,
                                 positions=positions, manual_analysts=analysts, **({"trace": trace} if decision_log else {}))
        if decision_log:
            try:   # the picks are already written; nothing of the record may change this pass
                got = str(decision_log.record(trace, live, view, now=now))
            except Exception as exc:
                got = "ERROR:" + type(exc).__name__
            if got != state.get("decision_log_last") and got.startswith("ERROR"):
                print(json.dumps({"decision_log": got, "real_submit_allowed": False}, sort_keys=True), flush=True)
            state["decision_log_last"] = got
        summary = {"brain_core": view["state"], "picks": len(view["picks"]), "logged_new": view["logged_new"]}
    except Exception as exc:  # fail closed, keep the observer running
        summary = {"brain_core": "BLOCKED", "reason": str(exc) if str(exc).startswith("PINNED_MODULE_MISMATCH") else type(exc).__name__}
    summary["real_submit_allowed"] = False
    if summary != state.get("last"):
        state["last"] = summary
        print(json.dumps(summary, sort_keys=True), flush=True)
    return summary


def agent_receiver_pass(state: dict, *, now=None, script_dir=None):
    """Opt-in: receive signed agent research once per interval. Never raises."""
    inbox = os.environ.get(AGENT_INBOX_ENV, "")
    if not inbox:
        return None
    now = now or datetime.now(timezone.utc)
    if state.get("next_at") is not None and now < state["next_at"]:
        return None
    state["next_at"] = now + AGENT_RECEIVER_INTERVAL
    try:
        receiver = state.get("module") or load_agent_receiver(Path(script_dir or Path(__file__).resolve().parent))
        state["module"] = receiver
        out = receiver.receive_inbox(inbox, now=now, host_component=AGENT_HOST_COMPONENT)
        counts = {}
        for item in out["results"]:
            counts[item["state"]] = counts.get(item["state"], 0) + 1
        summary = {"agent_receiver": "PASS", "results": counts, "restored_acks": len(out["restored_acks"])}
        # P0-100B-THREE-ANALYST-BRAIN-BIDIRECTIONAL: Brain -> specialist feedback and its
        # read receipts from the next run (pinned module, same private inbox).
        try:
            fb = sys.modules[AGENT_PACKAGE + ".v10_brain_agent_feedback"].process_feedback(inbox, now=now)
            summary["feedback"] = {"issued": fb["issued"], "delivered": fb["delivered"],
                                   "rejected_receipts": len(fb["rejected_receipts"])}
        except Exception as exc:  # the forward direction keeps working
            text = str(exc)
            summary["feedback"] = {"state": "BLOCKED", "reason": text if text.startswith(AGENT_KNOWN_REASONS) or
                                   text.isupper() else type(exc).__name__}
    except Exception as exc:  # fail closed, keep the observer running
        text = str(exc)
        reason = text if text.startswith(AGENT_KNOWN_REASONS) else type(exc).__name__
        summary = {"agent_receiver": "BLOCKED", "reason": reason}
    summary["real_submit_allowed"] = False
    print(json.dumps(summary, sort_keys=True), flush=True)
    return summary


def run_once(live_path: Path, status_path: Path, *, now=None, pid=None):
    now = now or datetime.now(timezone.utc)
    pid = pid if pid is not None else os.getpid()
    try:
        data, mtime = read_snapshot(live_path)
        result = analyze(data, now=now, file_modified_at=mtime)
    except (OSError, ValueError, UnicodeError, json.JSONDecodeError) as exc:
        # Never reveal raw values or private paths in the status.
        result = analyze({}, now=now, file_modified_at=None)
        result["reasons"] = sorted(set(result["reasons"] + ["INPUT_UNAVAILABLE_OR_INVALID"]))
    status = status_snapshot(result, now=now, pid=pid)
    write_status(status_path, status)
    return status


def jpx_cache_once(runtime_dir: str, script_dir: str) -> int:
    """Child entry: pinned modules, one fetch + parse + cache write, one JSON line out."""
    import threading
    killer = threading.Timer(JPX_CHILD_DEADLINE_SECONDS - 5, lambda: os._exit(3))   # the child's own deadline
    killer.daemon = True
    killer.start()
    try:
        module = load_pinned_package(Path(script_dir), JPX_PACKAGE, JPX_MODULES)
        cache = module.write_cache(Path(runtime_dir), now=datetime.now(timezone.utc))
        print(json.dumps({"as_of_date": cache["as_of_date"], "issue_count": cache["issue_count"],
                          "dropped_blocks": cache["dropped_blocks"]}))
        return 0
    except Exception as exc:
        text = str(exc)
        print(json.dumps({"reason": text if text.isupper() or text.startswith("PINNED_MODULE_MISMATCH") else type(exc).__name__}))
        return 2


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only independent V10 BRAIN observation processor")
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) == 4 and argv[0] == "--jpx-cache-once" and argv[2] == "--script-dir":
        return jpx_cache_once(argv[1], argv[3])
    parser.add_argument("--live", required=True)
    parser.add_argument("--status", required=True)
    parser.add_argument("--interval", type=float, default=5.0)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    if not 2 <= args.interval <= 60:
        parser.error("interval must be between 2 and 60 seconds")
    live, status_path = Path(args.live), Path(args.status)
    if args.once:
        run_once(live, status_path)
        return 0
    agent_state = {}
    ev_state = {}
    pts_state = {}
    trial_state = {}
    board_state = {}
    realized_state = {}
    brain_state = {}
    jpx_state = {}
    feed_state = {}
    while True:
        run_once(live, status_path)
        agent_receiver_pass(agent_state)
        signal_ev_pass(ev_state, live)
        pts_pickup_pass(pts_state, live)
        trial_methods_pass(trial_state, live)
        board_live_pass(board_state, live)
        realized_csv_pass(realized_state, live)
        jpx_margin_pass(jpx_state, live)
        public_feed_pass(feed_state, live)
        brain_core_pass(brain_state, live)
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
