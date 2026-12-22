"""BRAIN-DECISION-v1: the record of what the Brain saw and decided, every stock of every decision (NO orders).

OWNER 2026-12-18 「CLAUDE-BRAIN-DATA-005 承認。設計どおりに判断の記録を作業用の場所で作り、合成データの検査まで進める。
本番・定時・Collector・注文・声・画面は変えない」. Written from the trace of the very pick() call the Brain used, never from a second
calculation. OFF unless RuntimeDir/brain_decision_log_v1.json says {"schema": CONFIG_SCHEMA, "enabled": true}.

records/<day>/brain_decisions_v1.jsonl.gz   one gzip member per decision (append only)
records/<day>/brain_decisions_v1.idx.csv    offset, length, id and sha256 of each member; a member without an index line
                                            (a stop in the middle of a write) is not read
OWNER 2026-12-18 18:09 「市場の1行」と「地合いで消える前の候補」: every pass leaves the counts of the market ("market"), also with no
candidate at all (kind MARKET_ONLY, no stock rows); raw_direction keeps the direction a stock had before the market line
took its signal away, and a pass with such a stock is written in full like one with a signal.
A failure here never reaches the Brain: record() returns a word and does not raise. Slow writes or a full disk stop this record only.
"""
from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
from pathlib import Path
import queue
import shutil
import threading
import time
import uuid

SCHEMA = "BRAIN-DECISION-v1"
CONFIG_SCHEMA = "100b-v10-brain-decision-log-config-v1"
CONFIG_FILE = "brain_decision_log_v1.json"
STATUS_FILE = "brain_decision_log_status_v1.json"
DATA_FILE = "brain_decisions_v1.jsonl.gz"
INDEX_FILE = "brain_decisions_v1.idx.csv"
INDEX_FIELDS = ["offset", "length", "decision_id", "kind", "live_updated_at", "decision_at", "rows", "lit", "selected", "sha256"]
JST = timezone(timedelta(hours=9))
SESSION = ("09:00", "15:30")
HEARTBEAT_SECONDS = 60
SLOW_MS, SLOW_TIMES, ERROR_TIMES = 200.0, 5, 5
MIN_FREE_BYTES = 20 * 1024 ** 3
QUEUE_MAX = 8
MAX_SILENCE_SECONDS, MAX_PASS_GAP_SECONDS = 75, 20
# what a reason means, kept apart: a safety exclusion, too low a score, a rule that is only recorded, and what could not be judged
STATUS = {"SELECTED": "SELECTED", "OUTSIDE_TOP3": "NON_SELECTED", "BELOW_MIN_SCORE": "BELOW_SCORE", "STALE_ROW": "EXCLUDED_SAFETY",
          "NO_ENTRY": "EXCLUDED_SAFETY", "SQUEEZE_RISK": "EXCLUDED_SAFETY", "RECORD_ONLY_RULE": "EXCLUDED_RECORD_ONLY",
          "DUPLICATE_TICKER": "EXCLUDED_DUPLICATE", "NO_EVIDENCE": "UNKNOWN", "NO_SIGNAL": "NO_SIGNAL"}
SIGNALS = ("買いサイン", "空売りサイン")
RAW = ("BUY", "SELL")
# what the Collector writes instead of the signal when its market line (market state, sector) did not support the direction
MARKET_STOPS = ("OR5上抜け・地合待ち", "OR15利確警戒", "押し目・地合待ち", "OR5下抜け・地合待ち", "OR15戻り警戒", "戻り・地合待ち")
# column -> key of the Collector's row. The Collector writes 0 for a price it could not read, so 0 is "no value" for ZERO_IS_MISSING.
FEATURES = (("sector", "sector"), ("price", "price"), ("bid", "bid"), ("ask", "ask"), ("bid_qty", "bid_qty"), ("ask_qty", "ask_qty"),
            ("vwap", "vwap"), ("volume", "volume"), ("volume_burst", "volume_burst"), ("open", "open_price"),
            ("reference_price", "reference_price"), ("source_timestamp_at", "source_timestamp_at"), ("row_fresh", "aggregate_row_fresh"),
            ("sector_breadth_pct", "sector_breadth_pct"), ("change_pct", "change_pct"), ("under_ratio", "under_ratio"),
            ("flow_bias", "flow_bias"), ("raw_direction", "raw_direction"), ("signal", "signal"), ("strategy", "strategy"), ("signal_bar", "signal_bar_time"),
            ("entry", "entry_price"), ("stop", "stop_price"), ("target", "target1"))
ZERO_IS_MISSING = {"price", "bid", "ask", "vwap", "open", "reference_price"}
ZERO_IS_UNSURE = {"bid_qty", "ask_qty", "volume", "volume_burst", "flow_bias"}
ONLY_WITH_SIGNAL = {"entry", "stop", "target", "signal_bar"}
DECISION = ("input_order", "reason_code", "selected", "rank", "place", "tie_group", "rule", "matched_rules", "source", "ev_pct", "n_eff",
            "forward_n", "forward_ev", "score_raw", "score_4dp", "credit_ratio_used", "checks")
COLUMNS = ("ticker",) + tuple(c for c, _ in FEATURES) + DECISION + ("missing",)


def _sha(value) -> str:
    raw = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                                                            default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _sum(live_row: dict, *keys) -> float:
    return sum(v for v in (live_row.get(k) for k in keys) if isinstance(v, (int, float)))


def _row(live_row: dict, note: dict) -> list:
    missing, out = {}, [live_row.get("ticker")]
    lit = live_row.get("signal") in SIGNALS or live_row.get("raw_direction") in RAW
    for col, key in FEATURES:
        v = live_row.get(key)
        if v is None or v == "":
            v = None
            if col == "raw_direction" and key in live_row:
                pass   # empty = no direction, not a value that was not read
            elif col not in ONLY_WITH_SIGNAL or lit:
                missing[col] = "NOT_PROVIDED" if key in live_row else "NO_FIELD"
        elif col in ZERO_IS_MISSING and v == 0:
            v, missing[col] = None, "ZERO_MEANS_UNREAD"
        elif col in ZERO_IS_UNSURE and v == 0:
            if col != "flow_bias" or not _sum(live_row, "buy_flow", "sell_flow"):   # trades on both sides in balance are a real 0
                missing[col] = "ZERO_OR_UNREAD"   # the 0 is kept and marked: the source cannot tell the two apart
        elif col == "under_ratio" and v == 50 and not _sum(live_row, "over", "under"):
            missing[col] = "DEFAULT_OR_UNREAD"   # the Collector writes 50.0 when it read no board
        out.append(v)
    return out + [note.get(k) for k in DECISION] + [missing or None]


def market_row(live: dict) -> dict:
    """The market as the counts behind it. Counted over the fresh rows only, as the Collector does; what could not be counted has its own
    number and is never put on the side of "below" or "down". The watched stocks only, not the whole exchange."""
    rows = live.get("all_targets") or []
    num = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else None
    fresh = [r for r in rows if r.get("aggregate_row_fresh") is True]
    vwap = [r for r in fresh if (num(r.get("vwap")) or 0) > 0 and (num(r.get("price")) or 0) > 0]
    above = sum(r["price"] > r["vwap"] for r in vwap)
    change = [c for c in (num(r.get("change_pct")) for r in fresh) if c is not None]
    gone = len(live.get("missing_rows") or [])
    return {"scope": "WATCHED_STOCKS", "n_base": len(rows) + gone, "n_missing": gone, "n_not_fresh": len(rows) - len(fresh), "n_fresh": len(fresh),
            "n_vwap": len(vwap), "n_above": above, "n_at_vwap": sum(r["price"] == r["vwap"] for r in vwap), "n_vwap_unknown": len(fresh) - len(vwap),
            "above_pct": above / len(vwap) * 100 if vwap else None,
            "n_up": sum(c > 0 for c in change), "n_down": sum(c < 0 for c in change), "n_flat": sum(c == 0 for c in change),
            "n_change_unknown": len(fresh) - len(change),
            "n_special_quote": sum(r.get("special_quote") not in (None, "", "なし") for r in rows),
            "n_raw_buy": sum(r.get("raw_direction") == "BUY" for r in rows), "n_raw_sell": sum(r.get("raw_direction") == "SELL" for r in rows),
            "n_lit_buy": sum(r.get("signal") == SIGNALS[0] for r in rows), "n_lit_sell": sum(r.get("signal") == SIGNALS[1] for r in rows),
            "n_stopped_buy": sum(gate_of(r) == "STOPPED_BY_MARKET" and r["raw_direction"] == "BUY" for r in rows),
            "n_stopped_sell": sum(gate_of(r) == "STOPPED_BY_MARKET" and r["raw_direction"] == "SELL" for r in rows),
            "collector_state": live.get("market_state"), "collector_pct": live.get("breadth_pct")}


def gate_of(row: dict) -> str | None:
    """What became of a direction at the Collector's market line. None = the stock had no direction (or it was not recorded)."""
    if row.get("raw_direction") not in RAW:
        return None
    if row.get("signal") in SIGNALS:
        return "PASSED"
    return "STOPPED_BY_MARKET" if row.get("signal") in MARKET_STOPS else "STOPPED_FOR_SAFETY"   # few data, special quote, not fresh


def _ties(notes: list) -> None:
    """The scored rows with an equal 4-digit score share a number (None when a score is alone)."""
    by = {}
    for n in notes:
        if n.get("place") is not None:
            by.setdefault(n["score_4dp"], []).append(n)
    for i, score in enumerate(sorted((s for s, v in by.items() if len(v) > 1), reverse=True), 1):
        for n in by[score]:
            n["tie_group"] = i


def build(trace: dict, live: dict, view: dict, *, now: datetime, core_pin: str, seq_key: str = "", market_only: bool = False) -> dict:
    """One decision as a dict (pure; no file is touched)."""
    local = now.astimezone(JST)
    inputs = trace.get("inputs") or {}
    ev, rs, mg = (inputs.get(n) or {} for n in ("signal_ev_table_v1.json", "rule_shadow_v1.json", "jpx_margin_all_v1.json"))
    if trace.get("error"):
        raise ValueError("TRACE_" + str(trace["error"]))
    live_rows = live.get("all_targets") or []
    notes = trace.get("rows") or []
    rules = trace.get("rules") or {}
    today = local.date().isoformat()
    flags = [f for f, bad in (("EV_TABLE_NOT_BEFORE_TODAY", ev.get("last_day") is not None and str(ev["last_day"]) >= today),
                              ("RULE_SHADOW_NOT_BEFORE_TODAY", rs.get("last_day") is not None and str(rs["last_day"]) >= today),
                              ("EV_TABLE_DATES_UNREADABLE", "dates_unreadable" in ev),
                              ("RULE_SHADOW_DATES_UNREADABLE", "dates_unreadable" in rs),
                              ("EV_TABLE_MISSING", not ev), ("RULE_SHADOW_MISSING", not rs)) if bad]
    doc = {"schema": SCHEMA, "lane": "SHADOW", "real_submit_allowed": False, "trade_instruction": False, "decision_at": local.isoformat(),
           "live_updated_at": view.get("live_updated_at"), "state": view.get("state"), "not_live_reason": trace.get("not_live"),
           "market_state": live.get("market_state"), "breadth_pct": live.get("breadth_pct"), "flags": flags,
           "version": {"core_blob": core_pin, "rules_sha256": _sha(rules),
                       "rules_exit": {k: {x: r.get(x) for x in ("target_mult", "stop_mult", "max_hold_minutes")} for k, r in rules.items()},
                       "ev_table_sha256": ev.get("sha256"),
                       "ev_table_made_at": ev.get("generated_at"), "ev_table_last_day": ev.get("last_day"),
                       "rule_shadow_sha256": rs.get("sha256"), "rule_shadow_made_at": rs.get("generated_at"),
                       "rule_shadow_last_day": rs.get("last_day"), "margin_as_of": mg.get("as_of"), "thresholds": trace.get("thresholds"),
                       "watchlist_sha256": _sha([r.get("ticker") for r in live_rows])}}
    if view.get("state") == "NOT_LIVE":
        doc.update(kind="NOT_LIVE", complete=False, columns=[], rows=[], missing_tickers=[], market=None)   # the reason is not_live_reason
    elif market_only:
        doc.update(kind="MARKET_ONLY", complete=False, columns=[], rows=[], missing_tickers=[], market=market_row(live))
    else:
        if len(notes) != len(live_rows):
            raise ValueError("TRACE_ROWS_MISMATCH")
        _ties(notes)
        gone = [str((m or {}).get("ticker") or (m or {}).get("symbol") or "") if isinstance(m, dict) else str(m)
                for m in live.get("missing_rows") or []]
        doc.update(kind="FULL", market=market_row(live), columns=list(COLUMNS), rows=[_row(r, n) for r, n in zip(live_rows, notes)], missing_tickers=gone,
                   complete=not gone and len({r.get("ticker") for r in live_rows}) == len(live_rows))
    doc["content_sha256"] = _sha({k: doc[k] for k in doc if k not in ("decision_at",)})
    doc["decision_id"] = today.replace("-", "") + "-" + _sha([doc["live_updated_at"], doc["content_sha256"], seq_key])[:20]
    return doc


class DecisionLog:
    """One instance per observer process. clock / free_bytes are replaceable for the tests."""

    def __init__(self, runtime: Path, *, core_pin: str, clock=time.perf_counter, free_bytes=None, sync: bool = False,
                 background: bool = False):
        self.runtime, self.core_pin, self.clock, self.sync = Path(runtime), core_pin, clock, sync
        self.free_bytes = free_bytes or (lambda p: shutil.disk_usage(p).free)
        self.on, self.config_at, self.stopped = False, None, None
        self.day, self.last_content, self.last_full_at, self.last_not_live = None, None, None, None
        self.slow = self.errors = self.written = 0
        self.last_ms, self.background, self.queue = None, background, None
        self.session, self.seq, self.passes, self.max_gap, self.last_pass_at = uuid.uuid4().hex[:12], 0, 0, 0.0, None

    def enabled(self, now: datetime) -> bool:
        """The switch file, read at most once a minute. Anything unexpected in it means OFF."""
        if self.config_at is None or not timedelta(0) <= now - self.config_at < timedelta(seconds=60):
            self.config_at = now
            try:
                c = json.loads((self.runtime / CONFIG_FILE).read_text(encoding="utf-8-sig"))
                self.on = isinstance(c, dict) and c.get("schema") == CONFIG_SCHEMA and c.get("enabled") is True
            except Exception:
                self.on = False
        return self.on and self.stopped is None

    def wants(self, now: datetime) -> bool:
        local = now.astimezone(JST)
        return self.enabled(now) and local.weekday() < 5 and SESSION[0] <= local.strftime("%H:%M") < SESSION[1]

    def _stop(self, why: str, now: datetime) -> str:
        self.stopped = why
        try:
            (self.runtime / STATUS_FILE).write_text(json.dumps(
                {"schema": "100b-v10-brain-decision-log-status-v1", "state": "STOPPED", "reason": why, "at": now.astimezone(JST).isoformat(),
                 "written": self.written, "real_submit_allowed": False}), encoding="utf-8")
        except OSError:
            pass
        return "STOPPED:" + why

    def _open_day(self, day: str) -> Path:
        folder = self.runtime / "records" / day
        if self.day != day:
            self.day, self.last_content, self.last_full_at, self.last_not_live = day, None, None, None
            self.last_market = None
            self.seq, self.passes, self.max_gap, self.last_pass_at = 0, 0, 0.0, None
            last = None
            for last in read_index(folder):
                pass
            if last:   # a restart goes on from the last decision on the disk
                got = read_member(folder, last)
                if got:
                    self.last_content = got["content_sha256"]
        return folder

    def record(self, trace: dict, live: dict, view: dict, *, now: datetime) -> str:
        """One pass of the Brain. With background=True the records are written by the writer thread only: a write that hangs fills the
        queue and stops this record, never the Brain. Still on the Brain's side, on the disk the Brain itself reads and writes at every
        pass: the switch, "is the day's folder there", the index once a day, and the status file after 5 errors."""
        try:
            if not self.wants(now):
                return "OFF" if self.stopped is None else "STOPPED:" + self.stopped
            local = now.astimezone(JST)
            if not (self.runtime / "records" / local.date().isoformat()).is_dir():
                return "NO_DAY_FOLDER"   # the Collector makes it; made here, another reader could take the day as begun
            self._open_day(local.date().isoformat())
            self.passes += 1
            if self.last_pass_at is not None:
                self.max_gap = max(self.max_gap, (now - self.last_pass_at).total_seconds())
            self.last_pass_at = now
            lit = sum(1 for r in live.get("all_targets") or [] if r.get("signal") in SIGNALS)
            before_market = any(r.get("raw_direction") in RAW for r in live.get("all_targets") or [])
            due = self.last_full_at is None or not timedelta(0) <= now - self.last_full_at < timedelta(seconds=HEARTBEAT_SECONDS)
            not_live = view.get("state") == "NOT_LIVE"
            if not_live:
                key = json.dumps(trace.get("not_live"))
                if self.last_not_live and self.last_not_live[0] == key and timedelta(0) <= now - self.last_not_live[1] < timedelta(
                        seconds=HEARTBEAT_SECONDS):
                    return "SAME"
            market_only = not not_live and not lit and not before_market and not due
            if market_only and view.get("live_updated_at") == self.last_market:
                return "SAME"   # the Collector has written nothing new since the last record
            doc = build(trace, live, view, now=now, core_pin=self.core_pin, seq_key=local.isoformat() if not_live else "",
                        market_only=market_only)
            if doc["content_sha256"] == self.last_content and not not_live:
                return "SAME"
            self.seq += 1
            doc["journal"] = {"session": self.session, "seq": self.seq, "passes_since_last": self.passes,
                              "max_pass_gap_s": round(self.max_gap, 3)}
            self.passes, self.max_gap = 0, 0.0
            self.last_content = doc["content_sha256"]
            if not_live:
                self.last_not_live = (key, now)
            else:
                self.last_market, self.last_not_live = view.get("live_updated_at"), None
                if not market_only:
                    self.last_full_at = now
            if not self.background:
                return self._work(doc, lit, now)
            if self.queue is None:
                self.queue = queue.Queue(QUEUE_MAX)
                threading.Thread(target=self._writer, name="brain-decision-log", daemon=True).start()
            try:
                self.queue.put_nowait((doc, lit, now))
            except queue.Full:
                self.stopped = "QUEUE_FULL"   # no status file here: the disk is what hangs
                return "STOPPED:QUEUE_FULL"
            return "QUEUED"
        except Exception as exc:   # the Brain goes on whatever happens here
            return self._error(exc, now)

    def _error(self, exc: Exception, now: datetime) -> str:
        self.errors += 1
        if self.errors >= ERROR_TIMES:
            return self._stop("ERRORS_" + type(exc).__name__, now)
        return "ERROR:" + type(exc).__name__

    def _writer(self) -> None:
        while True:
            item = self.queue.get()
            try:
                if self.stopped is None:
                    self._work(*item)
            except Exception:
                self.stopped = "WRITER_BROKEN"
            finally:
                self.queue.task_done()

    def drain(self, seconds: float = 10.0) -> bool:
        """Wait until the queue is written (tests and measurements only)."""
        end = time.monotonic() + seconds
        while self.queue is not None and self.queue.unfinished_tasks and time.monotonic() < end:
            time.sleep(0.002)
        return self.queue is None or not self.queue.unfinished_tasks

    def _work(self, doc: dict, lit: int, now: datetime) -> str:
        try:
            folder = self.runtime / "records" / doc["decision_at"][:10]
            if self.free_bytes(folder) < MIN_FREE_BYTES:
                return self._stop("DISK_LOW", now)
            start = self.clock()
            self._append(folder, doc, lit)
            self.last_ms = (self.clock() - start) * 1000
            self.written, self.errors = self.written + 1, 0
            self.slow = self.slow + 1 if self.last_ms > SLOW_MS else 0
            if self.slow >= SLOW_TIMES:
                return self._stop("SLOW_WRITES", now)
            return "WRITTEN"
        except Exception as exc:
            return self._error(exc, now)

    def _append(self, folder: Path, doc: dict, lit: int) -> None:
        packed = dict(doc, rows=[list(c) for c in zip(*doc["rows"])], layout="BY_COLUMN")   # the same values, smaller on the disk
        raw = (json.dumps(packed, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
        member = gzip.compress(raw, 9, mtime=0)
        with open(folder / DATA_FILE, "ab") as f:
            offset = f.seek(0, 2)
            f.write(member)
            f.flush()
            if self.sync:
                import os
                os.fsync(f.fileno())
        path = folder / INDEX_FILE
        line = ",".join(str(x) for x in (offset, len(member), doc["decision_id"], doc["kind"], doc["live_updated_at"] or "", doc["decision_at"],
                                         len(doc["rows"]), lit, sum(1 for r in doc["rows"] if r[COLUMNS.index("selected")]),
                                         hashlib.sha256(member).hexdigest())) + "\n"
        with open(path, "ab+") as f:
            size = f.seek(0, 2)
            head = ",".join(INDEX_FIELDS) + "\n" if not size else ""
            if size:
                f.seek(size - 1)
                if f.read(1) != b"\n":   # a torn last line of an earlier stop: closed, and dropped by read_index
                    head = "\n"
            f.seek(0, 2)
            f.write((head + line).encode("utf-8"))


def read_index(folder: Path):
    """The whole index lines only, in order, each decision once."""
    try:
        raw = (Path(folder) / INDEX_FILE).read_bytes()
    except OSError:
        return
    lines = raw.decode("utf-8", errors="replace").split("\n")[:-1]   # what follows the last line end is a torn line
    seen = set()
    for r in csv.DictReader(lines, fieldnames=INDEX_FIELDS):
        try:
            r["offset"], r["length"] = int(r["offset"]), int(r["length"])
        except (TypeError, ValueError):   # the header, or a torn line
            continue
        if len(str(r.get("sha256") or "")) != 64 or r["decision_id"] in seen:
            continue
        seen.add(r["decision_id"])
        yield r


def read_member(folder: Path, line: dict):
    """The decision of one index line, or None when its bytes are not the ones that were written."""
    try:
        with open(Path(folder) / DATA_FILE, "rb") as f:
            f.seek(line["offset"])
            member = f.read(line["length"])
        if hashlib.sha256(member).hexdigest() != line["sha256"]:
            return None
        doc = json.loads(gzip.decompress(member).decode("utf-8"))
        if doc.pop("layout", None) == "BY_COLUMN":
            doc["rows"] = [list(r) for r in zip(*doc["rows"])]
        return doc
    except (OSError, ValueError, EOFError):
        return None


def read_day(folder: Path):
    """(decisions in order, number of index lines whose bytes are broken)."""
    out, broken = [], 0
    for line in read_index(folder):
        doc = read_member(folder, line)
        if doc is None:
            broken += 1
        else:
            out.append(doc)
    return out, broken


def rows_of(doc: dict) -> list:
    """The rows as dicts, with the candidate's own id (decision id # its place in the list) and what its reason means."""
    out = [dict(zip(doc["columns"], r)) for r in doc["rows"]]
    for r in out:
        r["candidate_id"], r["status"] = f"{doc['decision_id']}#{r['input_order']}", STATUS[r["reason_code"]]
        r["gate"] = gate_of(r)
    return out


def market_series(docs: list) -> list:
    """The market rows of one day in time order. out_at = when the Collector had written it, read_at = when the Brain used it: a later
    study may use a row only from read_at on. A pass that was NOT_LIVE is a hole with its reason, never the row before it."""
    return [dict(d["market"] or {}, usable=d["market"] is not None, why=d["not_live_reason"], out_at=d["live_updated_at"],
                 read_at=d["decision_at"], decision_id=d["decision_id"]) for d in sorted(docs, key=lambda x: x["decision_at"])]


def _clock(text: str) -> float:
    t = datetime.fromisoformat(text).astimezone(JST)
    return t.hour * 3600 + t.minute * 60 + t.second + t.microsecond / 1e6


def missing(docs: list, *, start: str = SESSION[0], end: str = SESSION[1]) -> list:
    """Every hole of one day's record, however short: lost numbers, silences, slow passes, restarts, a late start, an early end."""
    out, last = [], None
    hm = lambda x: int(x[:2]) * 3600 + int(x[3:5]) * 60
    if not docs:
        return [{"kind": "NO_RECORD"}]
    if _clock(docs[0]["decision_at"]) - hm(start) > MAX_SILENCE_SECONDS:
        out.append({"kind": "LATE_START", "at": docs[0]["decision_at"]})
    for d in docs:
        j = d["journal"]
        if last is None or j["session"] != last["journal"]["session"]:
            if last is not None:
                out.append({"kind": "RESTART", "at": d["decision_at"], "seconds": round(_clock(d["decision_at"]) - _clock(last["decision_at"]), 1)})
            lost = j["seq"] - 1
        else:
            lost = j["seq"] - last["journal"]["seq"] - 1
        if lost:
            out.append({"kind": "LOST", "at": d["decision_at"], "n": lost})
        if last is not None and _clock(d["decision_at"]) - _clock(last["decision_at"]) > MAX_SILENCE_SECONDS:
            out.append({"kind": "SILENCE", "at": last["decision_at"], "seconds": round(_clock(d["decision_at"]) - _clock(last["decision_at"]), 1)})
        if j["max_pass_gap_s"] > MAX_PASS_GAP_SECONDS:
            out.append({"kind": "PASS_GAP", "at": d["decision_at"], "seconds": j["max_pass_gap_s"]})
        last = d
    if hm(end) - _clock(last["decision_at"]) > MAX_SILENCE_SECONDS:
        out.append({"kind": "EARLY_END", "at": last["decision_at"]})
    return out


def reconcile(docs: list, picks: list, rule_signals: list = ()) -> dict:
    """The Brain's own logs (brain_picks.csv, brain_rule_signals.csv) against the record: every line must have its candidate."""
    sel, matched = set(), set()
    for d in docs:
        at = datetime.fromisoformat(d["decision_at"]).strftime("%Y-%m-%d %H:%M:%S")
        for r in rows_of(d):
            if r["selected"]:
                sel.add((at, r["ticker"], r["signal"], r["strategy"]))
            for k in r["matched_rules"] or []:
                matched.add((at, r["ticker"], r["signal"], k))
    lost = [p for p in picks if (p["captured_at"], p["ticker"], p["signal"], p["strategy"]) not in sel]
    lost += [s for s in rule_signals if (s["captured_at"], s["ticker"], s["signal"], s["rule"]) not in matched]
    n = len(picks) + len(rule_signals)
    return {"lines": n, "found": n - len(lost), "lost": lost, "pct": None if not n else (n - len(lost)) / n * 100}


def replay_ranking(doc: dict) -> list:
    """The picks worked out again from the record alone: the rows that passed the safety conditions, by score, then input order."""
    th = doc["version"]["thresholds"]
    rows = [r for r in rows_of(doc) if r["checks"] and r["checks"]["row_fresh"] and r["checks"]["entry_ready"] and r["checks"]["not_record_only"]
            and r["checks"]["no_squeeze"] is not False and r["checks"]["evidence"]]
    rows.sort(key=lambda r: (-r["score_4dp"], r["input_order"]))
    out, seen = [], set()
    for r in rows:
        if r["ticker"] in seen:
            continue
        seen.add(r["ticker"])
        if r["score_4dp"] >= th["min_score_pct"] and len(out) < th["max_picks"]:
            out.append(r["ticker"])
    return out
