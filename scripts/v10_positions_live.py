"""Virtual holdings during the session (display and voice only; no orders).

OWNER 2026-10-23:
- 「仮想売買するならその銘柄は次の朝まで表示」: the carry-over candidates fixed at 15:25
  (records/<day>/overnight_hold_final.csv) are held from 15:25 until the next trading
  day's 15:30 scoring, and are listed until then.
- 「保有中は枠青」: each rule ①②④⑤ signal of today (records/<day>/brain_rule_signals.csv)
  is replayed on today's recorded ticks with the rule Shadow's own replay (fill window,
  stop, target, longest hold, 15:20 exit): WAITING (not yet filled, fill window open),
  OPEN (filled, not yet stopped, targeted or timed out) or CLOSED / NOT_FILLED.
- 8:50 and 15:30 voice: the Collector reads the counts written here.

Swing and value have no holdings record yet (their tabs list candidates only), so they
are reported as None, never as zero holdings.

Ticks are read incrementally from records/<day>/ticks.csv (the byte offset is kept in
the caller's state), only for issues that have a rule signal today. The replay function
is the pinned v10_signal_ev_table module passed in by the observer. Virtual only:
real_submit_allowed is always false.
"""
from __future__ import annotations

import csv
import hashlib
from datetime import date, datetime, timedelta, timezone
import io
import json
import math
import os
from pathlib import Path

SCHEMA = "100b-v10-positions-live-v1"
JST = timezone(timedelta(hours=9))
OUT_FILE = "positions_live_v1.json"
RULE_SIGNALS_FILE = "brain_rule_signals.csv"
OVERNIGHT_FILE = "overnight_hold_final.csv"
TICKS_FILE = "ticks.csv"
OVERNIGHT_SCORED_AT = "14:00"   # OWNER 2026-11-05 「13時から14時とし一番良い時間を記録し続ける」 (was 15:30)
OVERNIGHT_EXIT_FILE = "overnight_hold_1400.json"   # the Collector's 14:00 prices
MAX_READ_BYTES = 64 * 1024 * 1024
# OWNER 2026-10-27 「1回の損切り、1日の負けの上限3万円、6146・6920・285Aは仮想だけ、の決まりをブレインの仮想売買に入れて、
# おれの実際の成績と毎日並べて」: the OWNER's rules are applied to today's rule trades as a second, virtual tally
# (100 shares each, cost included). A trade without a stop is not counted; after the closed loss of the day reaches
# 30,000 yen no new trade is counted; 6146 / 6920 / 285A are tallied apart as virtual only. Kept per day in
# records/<day>/owner_rules_virtual.json. The real account side is added on the screen only (never read here).
OWNER_RULES_FILE = "owner_rules_virtual.json"
OWNER_SHARES = 100
OWNER_DAILY_LIMIT_YEN = -30000
OWNER_VIRTUAL_ONLY = ("6146", "6920", "285A")
OWNER_HISTORY_DAYS = 20
# OWNER 2026-10-27 「ショートリバの初動検知（大きく下げた銘柄で、大きい買いの約定・売り板が薄くなる・安値を割らない）を記録と
# 表示と声だけで作って、その後の戻りを毎日集計して」「あがりきったところで、ショートINする」: read from
# records/<day>/market_snapshots.csv (every ~12 s, 100 stocks). A first move is a snapshot where
#   - the price is 4 % or more under the day's high and under VWAP           (大きく下げた)
#   - the volume traded since the last snapshot is 5x the median of the previous 20 and the price is at or
#     above the previous ask                                                  (大きい買いの約定, estimated)
#   - the best ask quantity is half or less of its previous 10-snapshot average, or the total ask (OVER) is
#     20 % or more lower than 10 snapshots before                             (売り板が薄くなる)
#   - the day's low is 3 minutes old or more and not broken                   (安値を割らない)
# One per stock per 60 minutes, 09:30-15:00. Each is followed until 15:20: the highest price (the top of the
# rebound and when), the lowest, and the fall from the top to 15:20 (what a short at the top would have got).
# OWNER 2026-10-27 「ショートリバの2段の合図（初動＝まだ売るな、上がり切り＝ショート候補と損切りの目安）」: the first move says
# "not yet"; the second, 上がり切り, comes when the rebound has risen TOP_MIN_RISE_PCT or more from the first move, has
# made no new high for TOP_STALL_MIN minutes, and the price is TOP_PULLBACK_PCT under that high (before 15:00). Its
# stop guide is the rebound high. Each 上がり切り is followed as a virtual short to 15:20 or the stop.
# Record, screen and voice only; no order.
REBOUND_SIGNALS_FILE = "short_rebound_signals.csv"
REBOUND_OUTCOMES_FILE = "short_rebound_outcomes.json"
REBOUND_TOPS_FILE = "short_rebound_tops.csv"
SNAPSHOTS_FILE = "market_snapshots.csv"
REBOUND_FIELDS = ["detected_at", "ticker", "name", "price", "day_high", "day_low", "drop_from_high_pct", "vwap",
                  "volume_x", "ask_qty_ratio", "over_ratio", "low_age_min"]
TOP_FIELDS = ["top_at", "ticker", "name", "price", "stop", "first_move_at", "first_move_price", "rise_pct", "stall_min"]


def _rows(path: Path) -> list[dict]:
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))
    except OSError:
        return []


def _tick_from_today(exchange_time: str, captured_at: str) -> bool:
    """OWNER 2026-11-10 「OR15とサインにきのうの値の繰り返しを使わない」 / later 「ー678355なのか 意味がよくわからない」:
    on 11/10 MS2 stopped until about 09:30 and the file began with yesterday's 15:24:59 trades captured at 09:00; price_at() stops at
    the first later time, so the overnight line found no price all day. A trade before 08:00, or later than its capture clock plus
    two minutes, is not today's (the same rule as the Collector's Test-QuoteFromToday). No capture time: kept as before."""
    clock = captured_at[11:19]
    parts = clock.split(":")
    if len(clock) != 8 or len(parts) != 3 or not all(x.isdigit() for x in parts):
        return True
    if exchange_time < "08:00:00":
        return False
    h, m, s = (int(x) for x in parts)
    sec = min(h * 3600 + m * 60 + s + 120, 24 * 3600 - 1)
    return exchange_time <= "%02d:%02d:%02d" % (sec // 3600, sec % 3600 // 60, sec % 60)


def _read_new_ticks(path: Path, state: dict, wanted: set) -> None:
    """Append new rows of the wanted tickers to state['ticks'] (ticker -> [(time, seq, price)])."""
    if state.get("wanted") != sorted(wanted) or state.get("path") != str(path):
        state.update(path=str(path), wanted=sorted(wanted), offset=0, header=None, seq=0, ticks={})
    try:
        size = path.stat().st_size
    except OSError:
        return
    if size < state["offset"]:  # a new or truncated file: start over
        state.update(offset=0, header=None, seq=0, ticks={})
    if size == state["offset"] or not wanted:
        return
    with open(path, "rb") as f:
        f.seek(state["offset"])
        raw = f.read(min(size - state["offset"], MAX_READ_BYTES))
    end = raw.rfind(b"\n")
    if end < 0:
        return
    chunk = raw[:end + 1]
    state["offset"] += len(chunk)
    text = chunk.decode("utf-8-sig", errors="replace")
    lines = text.splitlines()
    if state["header"] is None and lines:
        state["header"] = next(csv.reader([lines[0]]))
        lines = lines[1:]
    header = state["header"]
    for rec in csv.reader(io.StringIO("\n".join(lines))):
        state["seq"] += 1
        if len(rec) != len(header):
            continue
        row = dict(zip(header, rec))
        ticker = row.get("ticker", "")
        if ticker not in wanted:
            continue
        try:
            price = float(str(row.get("price", "")).replace(",", ""))
        except ValueError:
            continue
        t = (row.get("exchange_time") or "").strip()
        if price <= 0 or len(t) != 8:
            continue
        if not _tick_from_today(t, str(row.get("captured_at") or "")):
            continue
        state["ticks"].setdefault(ticker, []).append((t, state["seq"], price))


def _previous_day_dir(records: Path, today: str):
    try:
        days = sorted(p.name for p in Path(records).iterdir() if p.is_dir() and p.name < today and len(p.name) == 10)
    except OSError:
        return None
    # OWNER 2026-10-26 「持ち越しは、空のファイルを飛ばすのではなく、土日の日付のフォルダだけ飛ばして」:
    # Saturday 00:00 wrote a header-only file into the Saturday folder; Saturday and Sunday folders are never
    # the previous trading day. A weekday file with no rows still means "no holds that day".
    for name in reversed(days):
        try:
            if datetime.strptime(name, "%Y-%m-%d").weekday() >= 5:
                continue
        except ValueError:
            continue
        if (Path(records) / name / OVERNIGHT_FILE).is_file():
            return Path(records) / name
    return None


def _overnight_closed(day_dir: Path, holds: list[dict]) -> list[dict]:
    """OWNER 2026-11-05 「持ち越しは翌日14:00の値段を仮想の手じまいとして確定に入れて」: the previous day's holds at the Collector's 14:00 price (100 shares, no cost). Virtual only."""
    try:
        prices = json.loads((day_dir / OVERNIGHT_EXIT_FILE).read_text(encoding="utf-8-sig")).get("prices") or {}
    except (OSError, ValueError):
        return []
    out = []
    for h in holds:
        entry, leave = _num(h.get("reference_price")), _num(prices.get(h.get("ticker")))
        if not entry or not leave:
            continue
        sign = 1 if h.get("side") == "LONG" else -1
        out.append(dict(h, exit_price=leave, exit_time="14:00", pct=round(sign * (leave / entry - 1) * 100, 2), yen=round(sign * (leave - entry) * OWNER_SHARES)))
    return out


def _overnight(day_dir: Path, *, valid_until: str) -> list[dict]:
    out = []
    for r in _rows(day_dir / OVERNIGHT_FILE):
        label = str(r.get("hold_signal") or "")
        side = "LONG" if "ロング" in label else "SHORT" if "ショート" in label else None
        if side is None:
            continue
        out.append({"ticker": r.get("ticker"), "name": r.get("name"), "side": side,
                    "decided_at": r.get("finalized_at"), "reference_price": r.get("reference_price_1525"),
                    "valid_until": valid_until})
    return out


def _num(v):
    try:
        x = float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def _hms_sec(t) -> int:
    try:
        h, m, sec = str(t).split(":")
        return int(h) * 3600 + int(m) * 60 + int(float(sec))
    except ValueError:
        return -1


class ReboundDetector:
    """Per-stock state over the day's snapshots (fed oldest first); pure, so research can replay past days."""

    DROP_PCT = -4.0       # under the day's high
    VOLUME_X = 5.0        # traded since the last snapshot vs the median of the previous 20
    ASK_RATIO = 0.5       # best ask quantity vs its previous 10-snapshot average
    OVER_RATIO = 0.8      # total ask (OVER) vs 10 snapshots before
    LOW_AGE_MIN = 3.0
    TOP_MIN_RISE_PCT = 0.8   # the rebound from the first move's price
    TOP_STALL_MIN = 3.0      # minutes without a new rebound high
    TOP_PULLBACK_PCT = 0.3   # the price under the rebound high

    def __init__(self, **kw):
        self.s = {}
        self.signals = []
        self.tops = []
        for k, v in kw.items():
            setattr(self, k, v)

    def feed(self, row: dict):
        ticker = row.get("ticker") or ""
        t = str(row.get("captured_at") or "")[11:19]
        price, vol, vwap = _num(row.get("price")), _num(row.get("volume")), _num(row.get("vwap"))
        ask, ask_qty, over = _num(row.get("ask")), _num(row.get("ask_qty")), _num(row.get("over"))
        if not ticker or len(t) != 8 or not price or price <= 0 or t < "09:00:00" or t > "15:30:00":
            return None
        st = self.s.setdefault(ticker, {"hist": [], "high": price, "low": price, "low_t": t, "last_sig": -10 ** 9,
                                        "name": row.get("name") or "", "follow": []})
        if price > st["high"]:
            st["high"] = price
        if price < st["low"]:
            st["low"], st["low_t"] = price, t
        if t <= "15:20:00":
            for f in st["follow"]:
                if price > f["peak"]:
                    f["peak"], f["peak_at"] = price, t
                f["trough"] = min(f["trough"], price)
                f["last"], f["last_at"] = price, t
                top = f.get("top")
                if top is None:
                    p0 = f["sig"]["price"]
                    stall = (_hms_sec(t) - _hms_sec(f["peak_at"])) / 60
                    if (t <= "15:00:00" and (f["peak"] / p0 - 1) * 100 >= self.TOP_MIN_RISE_PCT and stall >= self.TOP_STALL_MIN
                            and price <= f["peak"] * (1 - self.TOP_PULLBACK_PCT / 100)):
                        f["top"] = top = {"top_at": str(row.get("captured_at"))[:19], "ticker": ticker, "name": st["name"],
                                          "price": price, "stop": f["peak"], "first_move_at": f["sig"]["detected_at"],
                                          "first_move_price": p0, "rise_pct": round((f["peak"] / p0 - 1) * 100, 2),
                                          "stall_min": round(stall, 1)}
                        f["short"] = {"best": price, "last": price, "last_at": t, "stopped_at": None}
                        self.tops.append(top)
                elif f["short"]["stopped_at"] is None:
                    sh = f["short"]
                    if price >= top["stop"]:
                        sh["stopped_at"], sh["last"] = t, top["stop"]
                    else:
                        sh["best"] = min(sh["best"], price)
                        sh["last"] = price
                    sh["last_at"] = t
        hist = st["hist"]
        prev = hist[-1] if hist else None
        dvol = (vol - prev["vol"]) if (prev and vol is not None and prev["vol"] is not None) else None
        sig = None
        # 11:30-12:35 is skipped: the first afternoon snapshot carries the whole lunch-break volume
        if (prev and len(hist) >= 20 and dvol is not None and dvol > 0 and "09:30:00" <= t <= "15:00:00"
                and not ("11:30:00" <= t <= "12:35:00")):
            past = sorted(h["dvol"] for h in hist[-20:] if h["dvol"] is not None and h["dvol"] >= 0)
            med = past[len(past) // 2] if past else None
            asks = [h["ask_qty"] for h in hist[-10:] if h["ask_qty"]]
            avg_ask = sum(asks) / len(asks) if asks else None
            over10 = hist[-10]["over"]
            drop = (price / st["high"] - 1) * 100
            vol_x = dvol / med if med else None
            ask_ratio = ask_qty / avg_ask if (ask_qty is not None and avg_ask) else None
            over_ratio = over / over10 if (over is not None and over10) else None
            low_age = (_hms_sec(t) - _hms_sec(st["low_t"])) / 60
            if (drop <= self.DROP_PCT and vwap and price < vwap
                    and vol_x is not None and vol_x >= self.VOLUME_X and prev["ask"] and price >= prev["ask"]
                    and ((ask_ratio is not None and ask_ratio <= self.ASK_RATIO)
                         or (over_ratio is not None and over_ratio <= self.OVER_RATIO))
                    and low_age >= self.LOW_AGE_MIN and _hms_sec(t) - st["last_sig"] >= 3600):
                st["last_sig"] = _hms_sec(t)
                sig = {"detected_at": str(row.get("captured_at"))[:19], "ticker": ticker, "name": st["name"],
                       "price": price, "day_high": st["high"], "day_low": st["low"], "drop_from_high_pct": round(drop, 2),
                       "vwap": round(vwap, 2), "volume_x": round(vol_x, 1),
                       "ask_qty_ratio": None if ask_ratio is None else round(ask_ratio, 2),
                       "over_ratio": None if over_ratio is None else round(over_ratio, 2), "low_age_min": round(low_age, 1)}
                st["follow"].append({"sig": sig, "peak": price, "peak_at": t, "trough": price, "last": price, "last_at": t})
                self.signals.append(sig)
        hist.append({"vol": vol, "dvol": dvol, "ask": ask, "ask_qty": ask_qty, "over": over})
        if len(hist) > 40:
            del hist[0]
        return sig

    def outcomes(self) -> list:
        out = []
        for st in self.s.values():
            for f in st["follow"]:
                p0 = f["sig"]["price"]
                out.append({"detected_at": f["sig"]["detected_at"], "ticker": f["sig"]["ticker"], "name": f["sig"]["name"],
                            "price": p0, "peak": f["peak"], "peak_at": f["peak_at"],
                            "rebound_pct": round((f["peak"] / p0 - 1) * 100, 3),
                            "minutes_to_peak": round((_hms_sec(f["peak_at"]) - _hms_sec(f["sig"]["detected_at"][11:19])) / 60, 1),
                            "worst_pct": round((f["trough"] / p0 - 1) * 100, 3),
                            "low_broken": f["trough"] < f["sig"]["day_low"],
                            "last_at": f["last_at"], "end_pct": round((f["last"] / p0 - 1) * 100, 3),
                            "fall_from_peak_pct": round((f["last"] / f["peak"] - 1) * 100, 3),
                            "final": f["last_at"] >= "15:19:00", "top": self._top_outcome(f)})
        return sorted(out, key=lambda x: x["detected_at"])

    @staticmethod
    def _top_outcome(f):
        top = f.get("top")
        if not top:
            return None
        sh, e = f["short"], top["price"]
        return dict(top, short_pct=round((1 - sh["last"] / e) * 100, 3), best_pct=round((1 - sh["best"] / e) * 100, 3),
                    stopped_at=sh["stopped_at"], last_at=sh["last_at"],
                    minutes_from_first_move=round((_hms_sec(top["top_at"][11:19]) - _hms_sec(top["first_move_at"][11:19])) / 60, 1),
                    final=sh["stopped_at"] is not None or f["last_at"] >= "15:19:00")


def rebound_summary(rows: list) -> dict:
    done = [r for r in rows if r.get("final")]
    if not done:
        return {"n": 0}

    def avg(k):
        return round(sum(float(r[k]) for r in done) / len(done), 3)
    out = {"n": len(done), "avg_rebound_pct": avg("rebound_pct"), "avg_minutes_to_peak": avg("minutes_to_peak"),
           "avg_fall_from_peak_pct": avg("fall_from_peak_pct"), "avg_end_pct": avg("end_pct"),
           "low_broken_pct": round(sum(1 for r in done if r["low_broken"]) / len(done) * 100, 1),
           "rebound_1pct_or_more": sum(1 for r in done if r["rebound_pct"] >= 1)}
    tops = [r["top"] for r in done if r.get("top") and r["top"].get("final")]
    if tops:
        wins = [x["short_pct"] for x in tops if x["short_pct"] > 0]
        loss = -sum(x["short_pct"] for x in tops if x["short_pct"] < 0)
        out["tops"] = {"n": len(tops), "avg_short_pct": round(sum(x["short_pct"] for x in tops) / len(tops), 3),
                       "win_pct": round(len(wins) / len(tops) * 100, 1),
                       "pf": round(sum(wins) / loss, 2) if loss else None,
                       "stopped_pct": round(sum(1 for x in tops if x["stopped_at"]) / len(tops) * 100, 1),
                       "avg_best_pct": round(sum(x["best_pct"] for x in tops) / len(tops), 3),
                       "avg_minutes_from_first_move": round(sum(x["minutes_from_first_move"] for x in tops) / len(tops), 1)}
    else:
        out["tops"] = {"n": 0}
    return out


def _short_rebound(day_dir: Path, records: Path, today: str, state: dict) -> dict:
    """Feed new snapshot rows, append new first moves to the day's CSV, write the outcomes and the history."""
    path = day_dir / SNAPSHOTS_FILE
    if state.get("day") != today:
        state.clear()
        state.update(day=today, offset=0, header=None, det=ReboundDetector())
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    if size < state["offset"]:
        state.update(offset=0, header=None, det=ReboundDetector())
    if size > state["offset"]:
        with open(path, "rb") as f:
            f.seek(state["offset"])
            raw = f.read(min(size - state["offset"], MAX_READ_BYTES))
        end = raw.rfind(b"\n")
        if end >= 0:
            state["offset"] += end + 1
            lines = raw[:end + 1].decode("utf-8-sig", errors="replace").splitlines()
            if state["header"] is None and lines:
                state["header"] = next(csv.reader([lines[0]]))
                lines = lines[1:]
            for rec in csv.reader(io.StringIO("\n".join(lines))):
                if len(rec) == len(state["header"]):
                    state["det"].feed(dict(zip(state["header"], rec)))
    det = state["det"]
    today_out = det.outcomes()
    if day_dir.is_dir():
        sig_path = day_dir / REBOUND_SIGNALS_FILE
        have = {(r.get("ticker"), r.get("detected_at")) for r in _rows(sig_path)}
        new = [x for x in det.signals if (x["ticker"], x["detected_at"]) not in have]
        if new:
            first = not sig_path.is_file()
            with open(sig_path, "a", newline="", encoding="utf-8-sig" if first else "utf-8") as f:
                w = csv.DictWriter(f, fieldnames=REBOUND_FIELDS)
                if first:
                    w.writeheader()
                w.writerows(new)
        top_path = day_dir / REBOUND_TOPS_FILE
        have_tops = {(r.get("ticker"), r.get("top_at")) for r in _rows(top_path)}
        new_tops = [x for x in det.tops if (x["ticker"], x["top_at"]) not in have_tops]
        if new_tops:
            first = not top_path.is_file()
            with open(top_path, "a", newline="", encoding="utf-8-sig" if first else "utf-8") as f:
                w = csv.DictWriter(f, fieldnames=TOP_FIELDS)
                if first:
                    w.writeheader()
                w.writerows(new_tops)
        tmp = day_dir / (REBOUND_OUTCOMES_FILE + ".tmp")
        tmp.write_text(json.dumps({"date": today, "outcomes": today_out}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, day_dir / REBOUND_OUTCOMES_FILE)
    past = []
    try:
        names = sorted((p.name for p in Path(records).iterdir() if p.is_dir() and len(p.name) == 10 and p.name < today),
                       reverse=True)
    except OSError:
        names = []
    for name in names[:60]:
        try:
            past.extend(json.loads((Path(records) / name / REBOUND_OUTCOMES_FILE).read_text(encoding="utf-8")).get("outcomes") or [])
        except (OSError, ValueError):
            continue
    return {"date": today, "today": today_out[-12:], "today_count": len(today_out),
            "tops_today": [r["top"] for r in today_out if r.get("top")][-8:],
            "summary_today": rebound_summary(today_out), "summary_past": rebound_summary(past),
            "past_days": len({str(r.get("detected_at"))[:10] for r in past})}


def _first_hit(rows: list[dict], limit: float, upto: str | None = None) -> str | None:
    """The exit time at which the closed trades of rows first add up to limit or less (trades closing in the same second count together)."""
    total, last = 0, None
    done = sorted((str(r["exit_time"]), r["yen"]) for r in rows if r.get("yen") is not None and r.get("exit_time"))
    for i, (t, y) in enumerate(done):
        if upto is not None and t > upto:
            return None
        total += y
        if (i + 1 == len(done) or done[i + 1][0] != t) and total <= limit:
            return t
    return last


def owner_rules(rule_positions: list[dict], day: str) -> dict:
    """Today's rule trades under the OWNER's rules (virtual, 100 shares, yen after the replay's cost).
    OWNER 2026-11-05 「仮想売買の−3万で新規を見送る仕組みは外して、制限なしで記録する」: every trade is counted. limit_reference is what the day would have
    been if nothing was entered after the first time the closed loss reached the limit (the same count as the 対決 / diary material). Virtual only."""
    filled = sorted((p for p in rule_positions if p.get("status") in ("OPEN", "CLOSED") and p.get("fill_time")),
                    key=lambda p: str(p.get("fill_time")))
    counted, apart = [], []
    no_stop = 0
    for p in filled:
        code = str(p.get("ticker") or "").replace(".T", "")
        stop, fill = _num(p.get("stop")), _num(p.get("fill_price"))
        yen = None
        if p.get("status") == "CLOSED" and p.get("return_pct") is not None and fill:
            yen = round(float(p["return_pct"]) / 100 * fill * OWNER_SHARES)
        row = {"ticker": p.get("ticker"), "name": p.get("name"), "rule": p.get("rule"), "fill_time": p.get("fill_time"),
               "exit_time": p.get("exit_time"), "status": p.get("status"), "yen": yen}
        if stop is None or stop <= 0:
            no_stop += 1
            continue
        if code in OWNER_VIRTUAL_ONLY:
            apart.append(row)
            continue
        counted.append(row)

    def tally(rows):
        closed = [r["yen"] for r in rows if r["yen"] is not None]
        return {"n": len(rows), "closed": len(closed), "open": sum(1 for r in rows if r["status"] == "OPEN"),
                "wins": sum(1 for y in closed if y > 0), "losses": sum(1 for y in closed if y < 0), "yen": sum(closed)}
    kept, skipped = [], 0
    for r in counted:
        if _first_hit(kept, OWNER_DAILY_LIMIT_YEN, str(r.get("fill_time"))) is not None:
            skipped += 1
        else:
            kept.append(r)
    limit_hit_at = _first_hit(kept, OWNER_DAILY_LIMIT_YEN)
    return {"date": day, "shares": OWNER_SHARES, "daily_limit_yen": OWNER_DAILY_LIMIT_YEN,
            "virtual_only_codes": list(OWNER_VIRTUAL_ONLY), "counted": tally(counted), "virtual_only": tally(apart),
            "limit_reference": dict(tally(kept), hit_at=limit_hit_at, skipped=skipped),
            "no_stop": no_stop, "skipped_after_limit": skipped, "limit_hit_at": limit_hit_at,
            "unknown": sum(1 for p in rule_positions if p.get("status") == "UNKNOWN"),   # filled, exit not known: in none of the figures
            # OWNER 2026-12-18: kept apart from "trades" (no result); the replays of the later days keep their room until exit_limit
            "unknown_trades": [{k: p.get(k) for k in ("ticker", "name", "rule", "fill_time", "exit_limit", "fill_price")}
                               | {"side": -1 if "空売り" in str(p.get("signal") or "") else 1}
                               for p in rule_positions if p.get("status") == "UNKNOWN"],
            "trades": counted + [dict(r, virtual_only=True) for r in apart]}


def _owner_history(records: Path, today: str) -> list[dict]:
    out = []
    try:
        days = sorted((p.name for p in Path(records).iterdir() if p.is_dir() and len(p.name) == 10 and p.name < today),
                      reverse=True)
    except OSError:
        return out
    for name in days:
        try:
            v = json.loads((Path(records) / name / OWNER_RULES_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({k: v.get(k) for k in ("date", "counted", "unknown", "virtual_only", "skipped_after_limit", "limit_hit_at", "limit_reference")})
        if len(out) >= OWNER_HISTORY_DAYS:
            break
    return out


# ---- capital sizes and earnings marks ----------------------------------------
# Virtual trades of the day at three sizes, and the earnings marks for the overnight cards (display only; no orders).
# 
# OWNER 2026-11-09:
# - 「メルの仮想トレードだけど、資金５００万、３００万のパターンも別につくって、信用取引つける設定で」
#   「資金別の仮想は、1回に資金と同じ額まで入る形で作って」「オーバーナイト銘柄に入る場合も資金別作成」
#   The same virtual trades as the 100-share line (rule ①②④⑤ trades and the overnight holds) are sized three ways:
#   100 shares each (as today), and capital 3,000,000 / 5,000,000 yen on margin. With capital, one trade buys at most
#   the capital's worth (floored to 100 shares); positions open at the same time (day trades and overnight holds) may
#   not exceed MARGIN_MULT x capital (制度信用, 委託保証金率30%). A trade that does not fit is not entered and counted.
# - 「1日の損益の線グラフ（9:00〜15:30、確定と含み）」「オーバーナイト銘柄の１４時まで（決済するまでの）の損益チャート」:
#   5-minute points of closed and closed + open yen for each size.
# - 「決算またぎは…Bと研究にする」: overnight candidates whose earnings fall between today's close and the next trading
#   day's 14:00 exit get a mark (今夜決算 / 明日決算, 時刻未確認 when the time is not known). Dates come from the file this PC
#   writes from JPX's schedule (earnings_dates_pc_v1.json), never from the cloud copy. Results are counted apart.
# 
# Costs: day trades use the replay's return after cost (it already holds one day of margin interest). Overnight holds pay
# margin interest (long 2.80 %/year, short lending fee 1.10 %/year) for the calendar days held. Open positions are shown
# before cost. Virtual only: real_submit_allowed is always false.
# OWNER 2026-11-19 「500万・信用」の列　削除」: the 500万 size is taken out of the 資金別 table
SIZES = (("100株", None), ("300万", 3_000_000))
MARGIN_MULT = 3.3
LONG_RATE, SHORT_RATE = 0.028, 0.011
DAILY_LIMIT_YEN = -30000
DAY_FILE = "capital_sim_v1.json"
EARN_FILE = "earnings_dates_pc_v1.json"
EARN_MARK_FILE = "overnight_earnings_v1.json"
HISTORY_FILE = "overnight_hold_history.csv"
DECIDE_AT = "15:25"
EXIT_AT = "14:00"


def marks(start="09:00", end="15:30", step=5):
    t = datetime.strptime(start, "%H:%M")
    out = []
    while t.strftime("%H:%M") <= end:
        out.append(t.strftime("%H:%M"))
        t += timedelta(minutes=step)
    return out


def _pnum(v):
    try:
        x = float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) and x > 0 else None


def price_at(ticks: list, hm: str):
    """The last tick price at or before hm:59 (ticks: [(HH:MM:SS, seq, price)] in time order)."""
    lim, last = hm + ":59", None
    for t, _, p in ticks:
        if t > lim:
            break
        last = p
    return last


def _shares(price, capital):
    if capital is None:
        return 100
    return int(capital // (price * 100)) * 100


def _no_market(day: str) -> bool:
    """Saturday, Sunday or an exchange holiday: a hold "scored" on such a day has no price after its entry (the Collector used the
    entry day's close again). OWNER 2026-12-18 「買った後の値段の記録が無い取引は決済済みにせず、UNKNOWNとして別に数える」."""
    try:
        return date.fromisoformat(day).weekday() >= 5 or day in EXCHANGE_HOLIDAYS
    except ValueError:
        return False


def _days_between(a: str, b: str) -> int:
    try:
        return max(1, (date.fromisoformat(b) - date.fromisoformat(a)).days)
    except ValueError:
        return 1


def trades_of(rule_positions: list, carry: list, closed_overnight: list, today: str, ticks: dict, now_hm: str,
              runtime: Path | None = None) -> list:
    """One list of virtual trades for the sizing: day trades filled today and the overnight holds that end today at 14:00.
    The 14:00 price is the Collector's (overnight_hold_1400.json) or, when that file is missing, the last recorded tick at 14:00."""
    out = []
    for p in rule_positions:
        unknown = p.get("status") == "UNKNOWN"   # OWNER 2026-12-18: no price since the fill; it keeps its room until its exit time, no result
        if p.get("status") not in ("OPEN", "CLOSED", "UNKNOWN") or not p.get("fill_time"):
            continue
        fill = _pnum(p.get("fill_price"))
        if fill is None:
            continue
        side = -1 if "空売り" in str(p.get("signal") or "") else 1
        tk = ticks.get(p.get("ticker", ""), [])
        out.append({"kind": "day", "rule": p.get("rule"), "ticker": p.get("ticker"), "name": p.get("name"), "side": side, "fill": fill,
                    "in": str(p.get("fill_time"))[:5], "out": str((p.get("exit_limit") if unknown else p.get("exit_time")) or "")[:5] or None,
                    "unknown": unknown, "ret": None if unknown or p.get("return_pct") is None else float(p["return_pct"]),
                    "exit": _pnum(p.get("exit_price")), "last": tk[-1][2] if tk else None, "ticks": tk})
    closed = {c.get("ticker"): c for c in closed_overnight}
    for h in carry:
        decided = str(h.get("decided_at") or "")[:10]
        fill = _pnum(h.get("reference_price"))
        if len(decided) != 10 or decided >= today or fill is None:   # today's 15:25 picks start tomorrow's chart
            continue
        side = 1 if h.get("side") == "LONG" else -1
        tk = ticks.get(h.get("ticker", ""), [])
        leave = _pnum((closed.get(h.get("ticker")) or {}).get("exit_price"))
        if leave is None and now_hm >= EXIT_AT:
            leave = price_at(tk, EXIT_AT)
        out.append({"kind": "overnight", "rule": "ON_LONG" if side > 0 else "ON_SHORT", "ticker": h.get("ticker"), "name": h.get("name"), "side": side, "fill": fill,
                    "in": "09:00", "out": EXIT_AT if leave is not None else None, "ret": None, "exit": leave,
                    "last": price_at(tk, min(now_hm, EXIT_AT)) if tk else None, "ticks": tk,
                    "days": _days_between(decided, today), "decided": decided,
                    "risk": hold_events(runtime, decided, today) if runtime is not None else [],
                    "mel": mel_plan(runtime, decided).get(str(h.get("ticker") or "").replace(".T", ""))})
    return out


# OWNER 2026-11-16 「オーバーナイト銘柄に、翌朝の注意予定（海外大型決算・米指標・休場前）の印と予定名を出して、半導体銘柄はエヌビディア決算の
# 夜に特に印を付けて。株数は通常と半分の両方を仮想で記録して比べる…表示と仮想の記録だけで、注文はしない」: an overnight hold is held from the
# 15:25 decision to 14:00 of the next trading day. The events of impact 「高」 and 「中」 inside that window (the event calendar the screen
# shows, public_feed\event_calendar.json: US figures, FOMC, SQ, the exchange holidays; and the US results that move the Tokyo
# semiconductors, with the date the company itself announced) are the hold's marks. A semiconductor stock on an NVIDIA results night
# gets its own mark. The virtual 300万 / 500万 sizes are kept as before (通常) and are also counted with half the shares on a marked
# night (半分, 100-share units; one unit stays one unit), side by side. The 100-share line is unchanged. Virtual only: no order.
OVERSEAS_EVENTS = (("2026-11-18", "06:20", "NVIDIAの決算（米11/17引け後）"), ("2026-12-10", "06:00", "Broadcomの決算（米12/9引け後）"))
EVENT_FEED = Path("public_feed") / "event_calendar.json"
RISK_CUT = 0.5
SEMI_CODES = ("285A", "6857", "8035", "6920", "6146", "6525", "7735", "3436", "6526", "4062", "6963", "6723", "4063", "6254",
              "7729", "6323", "6315", "6266", "3132", "5803")


def _event_hm(t) -> str | None:
    t = str(t or "").strip()
    if len(t) == 5 and t[2] == ":" and t.replace(":", "").isdigit():
        return t
    return {"寄り付き": "09:00", "前場": "09:00", "大引け": "15:30", "引け": "15:30"}.get(t)


def hold_events(runtime: Path, decided: str, exit_day: str) -> list[dict]:
    """Impact 高・中 events from the decision (decided, 15:25) to the exit (exit_day, 14:00). An event without a clock time on a day
    between them is inside (a holiday); on the exit day it counts unless its time is 14:00 or later."""
    found = []
    try:
        doc = json.loads((Path(runtime) / EVENT_FEED).read_text(encoding="utf-8-sig"))
        events = [(str(e.get("date") or ""), e.get("time_jst"), str(e.get("title") or ""), e.get("impact"))
                  for e in (doc.get("events") or []) if isinstance(e, dict) and e.get("impact") in ("高", "中")]
    except (OSError, ValueError, AttributeError):
        events = []
    for d, t, what, imp in events + [(d, t, w, "高") for d, t, w in OVERSEAS_EVENTS]:
        hm = _event_hm(t)
        inside = ((d == decided and hm is not None and hm >= "15:30") or decided < d < exit_day
                  or (d == exit_day and (hm is None or hm < EXIT_AT)))
        if inside and what:
            found.append({"date": d, "time": str(t or ""), "what": what[:80], "impact": imp, "nvidia": what.startswith("NVIDIA")})
    return sorted({(x["date"], x["time"], x["what"]): x for x in found}.values(), key=lambda x: (x["date"], x["time"]))


# OWNER 2026-11-16 「オーバーナイトの株数を、毎日15:20にメルが翌朝の注意予定と過去の値動きの幅を見て、銘柄ごとに0・半分・通常から決めて
# 理由を一言書く。15:25より前に固めて後から変えない。翌日14:00の結果を通常・半分・AIの判断の3つ並べてオーバーナイトのタブに出す。仮想だけで
# 注文はしない」: Mel (the Claude of the virtual メル account) writes mel300\overnight_size_<day>.json once, through the fixed script
# mel_overnight_size.py (it refuses a second write and any write at or after 15:25). Only a file decided before 15:25 of its day
# is used; a stock with no decision counts as 通常 and says so. The width table below is what Mel reads (as 過去の値動きの幅).
MEL_DIR = "mel300"
MEL_SIZES = ("0", "半分", "通常")


MEL_CANDIDATES_FROM = "2026-11-19"


def mel_plan(runtime: Path | None, day: str) -> dict:
    """{code: {"size", "reason"}} of Mel's overnight sizes for the holds decided on day, or {} (missing, late, broken)."""
    if runtime is None:
        return {}
    f = Path(runtime) / MEL_DIR / ("overnight_size_%s.json" % day)
    try:
        # audit a8c6473: the file itself must also be last written before 15:25 of its day (a later change is not used)
        written = datetime.fromtimestamp(f.stat().st_mtime, JST).strftime("%Y-%m-%d %H:%M:%S")
        doc = json.loads(f.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    if not (day + " 00:00" <= written < day + " 15:25"):
        return {}
    at = str(doc.get("decided_at") or "")
    if doc.get("schema_version") != "100b-v10-mel-overnight-size-v1" or doc.get("day") != day or not (day + " 00:00" <= at < day + " 15:25"):
        return {}
    # OWNER 2026-11-18 「メル今日は無効にして、日付の直しを次の版に」: on 11/18 the day's file was locked with the day before's decisions.
    # From 2026-11-19 the file must carry the day's candidates (written by the lock from the same list Mel read) and every decision
    # must be one of them; otherwise the whole day is not used (counted as 通常). Days before keep their old rule.
    if day >= MEL_CANDIDATES_FROM:
        cands = {str(c).replace(".T", "") for c in (doc.get("candidates") or []) if c}
        codes = [str((x or {}).get("code") or "").replace(".T", "") for x in doc.get("decisions") or []]
        if not cands or not codes or any(c not in cands for c in codes):
            return {}
    out = {}
    for x in doc.get("decisions") or []:
        code = str((x or {}).get("code") or "").replace(".T", "")
        if code and x.get("size") in MEL_SIZES:
            out[code] = {"size": x["size"], "reason": str(x.get("reason") or "")[:60]}
    return out


# The night's expected width over an ordinary weeknight (the overnight gap, 2016-11 to 2026-11 daily bars, research file
# 研究結果\持ち越しの夜\予定のある夜_20261116.txt) scales the shares down so one night carries about the risk of an ordinary night:
# shares = the normal shares / the largest width ratio of the night's events (100-share units, at least one unit).
# Semiconductors use the mean of the five measured ones (8035 6857 6920 6146 7735), the others the Nikkei average's ratio.
# Events without a measured ratio (US CPI, GDP, Broadcom ...) count as 1.0 (not measured, not guessed). Virtual only.
WIDTH_RATIO = (   # (words in the event name, the ratio for a semiconductor, the ratio for the others)
    ("休場", 1.4, 1.4),
    ("NVIDIA", 1.2, 1.0),
    ("FOMC", 1.1, 1.2),
    ("雇用統計", 1.25, 1.3),
    ("SQ", 1.1, 1.3),
)
WIDTH_RATIO_CODE = {("FOMC", "6857"): 2.2}


def ai_ratio(events: list, ticker: str) -> float:
    code = str(ticker or "").replace(".T", "")
    semi = code in SEMI_CODES
    best = 1.0
    for e in events or []:
        what = str(e.get("what") or "")
        for word, r_semi, r_other in WIDTH_RATIO:
            if word in what:
                best = max(best, WIDTH_RATIO_CODE.get((word, code), r_semi if semi else r_other))
    return best


def risk_view(runtime: Path, decided: str, exit_day: str) -> dict:
    ev = hold_events(runtime, decided, exit_day)
    return {"decided": decided, "exit_day": exit_day, "events": ev,
            "level": "高" if any(e["impact"] == "高" for e in ev) else "中" if ev else "",
            "nvidia_night": any(e["nvidia"] for e in ev), "semi_codes": list(SEMI_CODES),
            "width_table": [list(x) for x in WIDTH_RATIO], "width_code": {k[0] + "|" + k[1]: v for k, v in WIDTH_RATIO_CODE.items()}}


def _closed_yen(t, shares):
    if t["kind"] == "day":
        return None if t["ret"] is None else t["ret"] / 100 * t["fill"] * shares
    if t["exit"] is None:
        return None
    rate = LONG_RATE if t["side"] > 0 else SHORT_RATE
    return t["side"] * (t["exit"] - t["fill"]) * shares - t["fill"] * shares * rate * t["days"] / 365


def size(trades: list, capital, now_hm: str, ev: dict | None = None, half_on_risk: bool = False, mel: bool = False,
         locked: dict | None = None) -> dict:
    """Shares for each trade at one size (overnight holds first: they were opened yesterday).
    ev=None: first come, first served (the reference figures).
    ev={rule: mean % after cost of the days before today}: OWNER 2026-11-09 「枠が足りない時に期待値の高いルールを優先する形にして。
    後のサインを知っているように選ばない。…成績がマイナスのルールのサインは、入った後に1回分の枠が残る時だけ入る（最後の1回分は
    成績がプラスのルール用に取っておく）。持ち越しも同じ」: signals of the same minute are taken highest rule first (nothing later is
    looked at), and a signal whose rule is negative or unknown enters only when one more full trade (the capital) still fits after it."""
    limit = None if capital is None else capital * MARGIN_MULT
    rank = (lambda t: -(ev.get(t.get("rule")) if ev.get(t.get("rule")) is not None else -1e9)) if ev is not None else (lambda t: 0)
    order = sorted(trades, key=lambda t: (0 if t["kind"] == "overnight" else 1, t["in"], rank(t)))
    taken, skipped_room, skipped_price, peak = [], 0, 0, 0.0
    # OWNER 2026-11-09 「入れなかったサインも直近の数件を理由つきで出す」
    skipped = []
    for t in order:
        # OWNER 2026-11-20 「15:25に決めた株数をその場で記録に固めて、次の日はそれを使う版を作って」: a hold whose shares were fixed at
        # 15:25 of its deciding day (locked = {ticker: {"shares", "risk_cut", "skip"}} of this size and way) takes exactly those shares;
        # nothing figured later (the after-midnight rule figures, today's prices) changes them.
        lk = (locked or {}).get(t["ticker"]) if t["kind"] == "overnight" else None
        if lk is not None:
            if not lk.get("shares"):
                sk = dict(lk.get("skip") or {"reason": "15:25に0株と固めた"})
                skipped.append(dict(sk, at=t["in"], ticker=t["ticker"], name=t.get("name"), side="買い" if t["side"] > 0 else "空売り",
                                    kind=t["kind"], rule=t.get("rule"), locked=True))
                skipped_room += 1
                continue
            using = sum(x["fill"] * x["shares"] for x in taken if x["in"] <= t["in"] and (x["out"] is None or x["out"] > t["in"]))
            taken.append(dict(t, shares=int(lk["shares"]), risk_cut=bool(lk.get("risk_cut")), locked=True))
            peak = max(peak, using + t["fill"] * int(lk["shares"]))
            continue
        sh = _shares(t["fill"], capital)
        cut = False
        if half_on_risk and capital is not None and t["kind"] == "overnight" and t.get("risk") and sh >= 200:   # OWNER 2026-11-16 半分
            sh, cut = int(sh * RISK_CUT // 100) * 100, True
        elif mel and capital is not None and t["kind"] == "overnight":   # OWNER 2026-11-16 AIの判断 = Mel's locked 0・半分・通常
            d = (t.get("mel") or {}).get("size")
            if d == "0":
                skipped.append({"at": t["in"], "ticker": t["ticker"], "name": t.get("name"), "side": "買い" if t["side"] > 0 else "空売り",
                                "kind": t["kind"], "rule": t.get("rule"), "reason": "メルの判断で0（入らない）", "need": None, "room": None})
                continue
            if d == "半分" and sh >= 200:
                sh, cut = int(sh * RISK_CUT // 100) * 100, True
        if sh <= 0:
            skipped_price += 1
            skipped.append({"at": t["in"], "ticker": t["ticker"], "name": t.get("name"), "side": "買い" if t["side"] > 0 else "空売り",
                            "kind": t["kind"], "reason": "1単元（100株）が資金より高い", "need": round(t["fill"] * 100), "room": None})
            continue
        using = sum(x["fill"] * x["shares"] for x in taken
                    if x["in"] <= t["in"] and (x["out"] is None or x["out"] > t["in"]))
        weak = ev is not None and not ((ev.get(t.get("rule")) or 0) > 0)
        reserve = capital if (weak and limit is not None) else 0
        if limit is not None and using + t["fill"] * sh + reserve > limit:
            skipped_room += 1
            why = "枠が足りない" if using + t["fill"] * sh > limit else "成績がマイナスの手法なので、最後の1回分の枠を残した"
            skipped.append({"at": t["in"], "ticker": t["ticker"], "name": t.get("name"), "side": "買い" if t["side"] > 0 else "空売り",
                            "kind": t["kind"], "rule": t.get("rule"), "reason": why, "need": round(t["fill"] * sh), "room": round(max(0.0, limit - using))})
            continue
        taken.append(dict(t, shares=sh, risk_cut=cut))
        peak = max(peak, using + t["fill"] * sh)
    rows = {"day": {"done": 0.0, "open": 0.0, "n": 0, "closed": 0, "wins": 0, "open_missing": 0, "unknown": 0},
            "overnight": {"done": 0.0, "open": 0.0, "n": 0, "closed": 0, "wins": 0, "open_missing": 0, "unknown": 0}}
    held = []
    for t in taken:
        r = rows[t["kind"]]
        r["n"] += 1
        y = _closed_yen(t, t["shares"]) if t["out"] is not None and t["out"] <= now_hm else None
        if y is not None:
            r["done"] += y
            r["closed"] += 1
            r["wins"] += y > 0
        elif t.get("unknown") and t["out"] is not None and t["out"] <= now_hm:
            r["unknown"] += 1   # its exit time has passed without a price: neither a result nor a holding
        elif t["last"] is not None:
            u = t["side"] * (t["last"] - t["fill"]) * t["shares"]
            r["open"] += u
            # OWNER 2026-11-09 「フルレバで３００万　５００万も表示…その場合のポジションはわかりやすく表示して」: name, side and entry for the screen
            held.append({"ticker": t["ticker"], "name": t.get("name"), "side": "買い" if t["side"] > 0 else "空売り", "fill": t["fill"], "last": t["last"],
                         "kind": t["kind"], "shares": t["shares"], "amount": round(t["fill"] * t["shares"]),
                         "open_yen": round(u), "risk": [e["what"] for e in (t.get("risk") or [])][:3], "risk_cut": bool(t.get("risk_cut"))})
        elif t["out"] is None or t["out"] > now_hm:
            # OWNER 2026-11-12 「値段がない時は合計に『含み一部なし』と書く」: a hold without a price counts 0, and is counted here
            r["open_missing"] += 1
    using_now = sum(h["amount"] for h in held)
    done_rows = sorted(((t["out"], _closed_yen(t, t["shares"])) for t in taken
                        if t["kind"] == "day" and t["out"] is not None and t["out"] <= now_hm), key=lambda x: x[0])
    total, hit, after = 0.0, None, 0.0
    for at, y in done_rows:
        if y is None:
            continue
        if hit is None:
            total += y
            if total <= DAILY_LIMIT_YEN:
                hit = at
        else:
            after += y
    return {"rows": {k: {kk: (round(vv) if isinstance(vv, float) else vv) for kk, vv in v.items()} for k, v in rows.items()},
            "skipped_room": skipped_room, "skipped_price": skipped_price, "peak_amount": round(peak),
            "using_amount": using_now, "limit_amount": None if limit is None else round(limit),
            "limit_hit_at": hit, "limit_stop_yen": round(total) if hit else None, "held": held, "_taken": taken,
            "skipped_recent": sorted(skipped, key=lambda x: x["at"])[-5:][::-1],
            "_skipped_overnight": [x for x in skipped if x.get("kind") == "overnight"]}


def curve(taken: list, kinds: tuple, points: list, now_hm: str) -> list:
    """[(HH:MM, closed yen, closed + open yen)] up to now."""
    out = []
    for hm in points:
        if hm > now_hm:
            break
        done = opn = 0.0
        for t in taken:
            if t["kind"] not in kinds or t["in"] > hm:
                continue
            if t["out"] is not None and t["out"] <= hm:
                y = _closed_yen(t, t["shares"])
                done += y or 0.0
            else:
                p = price_at(t["ticks"], hm)
                if p is not None:
                    opn += t["side"] * (p - t["fill"]) * t["shares"]
        out.append([hm, round(done), round(done + opn)])
    return out


def _past(records: Path, today: str) -> list:
    out = []
    try:
        days = sorted(p.name for p in Path(records).iterdir() if p.is_dir() and len(p.name) == 10 and p.name < today)
    except OSError:
        return out
    for name in days:
        try:
            out.append(json.loads((Path(records) / name / DAY_FILE).read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return out


RULE_EV_FILE = "capital_rule_ev_v1.json"
ON_RATE_DAY = {"ON_LONG": LONG_RATE / 365 * 100, "ON_SHORT": SHORT_RATE / 365 * 100}
# OWNER 2026-12-11 「直すのは、rule_evの持ち越しの数字に手数料・ティック・貸株料を入れることだけ」: the overnight figure is after the
# strict cost, as the day rules' figure already is: 0.10 % round trip + one tick at the 15:25 reference price and one tick at the
# next close (TSE standard tick table, the coarser one, so never smaller than the real tick) + interest (long) or the lending fee
# (short) for the calendar days held (Friday -> Monday = 3). A row without both prices cannot be costed and is left out (counted).
ON_ROUND_TRIP_PCT = 0.10
ON_TICK_TABLE = ((3000, 1), (5000, 5), (30000, 10), (50000, 50), (300000, 100), (500000, 500), (3000000, 1000),
                 (5000000, 5000), (30000000, 10000), (50000000, 50000))


def _on_tick(price: float) -> float:
    for upper, t in ON_TICK_TABLE:
        if price <= upper:
            return t
    return 100000


def overnight_cost_pct(rule: str, entry: float, exit_price: float, days: int) -> float:
    """The strict cost in % of one overnight hold (see ON_ROUND_TRIP_PCT)."""
    return (ON_ROUND_TRIP_PCT + _on_tick(entry) / entry * 100 + _on_tick(exit_price) / exit_price * 100
            + ON_RATE_DAY[rule] * max(1, int(days)))


DAY_RULE_KEYS = ("R1", "R2", "R4", "R5", "BRAIN")


def rule_ev(runtime: Path, day_dir: Path, today: str) -> dict:
    """{rule: mean % after cost} from the records before today, fixed in records/<day>/capital_rule_ev_v1.json at the first
    pass of the day (so a figure built after today's close is never used for today). Day rules: rule_shadow_v1.json forward
    ev_pct (cost = the replay's). Overnight: overnight_hold_history.csv 検証済み rows evaluated before today, return_close_pct
    minus the strict overnight cost (overnight_cost_pct: round trip, a tick in and out, interest / lending fee for the calendar
    days held), apart for long and short; rows without both prices are left out and counted in on_no_price. A rule with no
    record is None (treated as not positive)."""
    f = day_dir / RULE_EV_FILE
    try:
        got = json.loads(f.read_text(encoding="utf-8"))
        if got.get("date") == today:
            return got
    except (OSError, ValueError):
        pass
    out = {"date": today, "made_at": datetime.now(JST).strftime("%H:%M"), "ev": {}, "n": {}, "win": {}, "pf": {}}
    try:
        rs = json.loads((Path(runtime) / "rule_shadow_v1.json").read_text(encoding="utf-8-sig"))
        if rs.get("real_submit_allowed") is False and today not in (rs.get("days") or []):
            for k, v in (rs.get("forward") or {}).items():
                if k in DAY_RULE_KEYS and v.get("ev_pct") is not None:
                    out["ev"][k], out["n"][k] = float(v["ev_pct"]), int(v.get("n") or 0)
                    out["win"][k] = v.get("win_rate_pct")
                    out["pf"][k] = v.get("pf")
    except (OSError, ValueError, TypeError):
        pass
    # OWNER 2026-11-10 「すべてなおして」(資金別の「ルールの成績」が、初回の計算が15:35より後の日は空になる件): when the shadow file
    # already holds today (first pass after the close), the day rules come from the latest earlier day's fixed file — built
    # before that day, so nothing of today is used. The overnight part below is unchanged.
    if not any(k in out["ev"] for k in DAY_RULE_KEYS):
        try:
            prev = sorted(d for d in Path(day_dir).parent.iterdir()
                          if d.is_dir() and d.name < today and (d / RULE_EV_FILE).is_file())
        except OSError:
            prev = []
        for d in reversed(prev[-10:]):
            try:
                old = json.loads((d / RULE_EV_FILE).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            keys = [k for k in DAY_RULE_KEYS if k in (old.get("ev") or {})]
            if not keys:
                continue
            for k in keys:
                for part in ("ev", "n", "win", "pf"):
                    if k in (old.get(part) or {}):
                        out[part][k] = old[part][k]
            out["day_rules_from"] = d.name
            break
    acc = {"ON_LONG": [], "ON_SHORT": []}
    no_price = {"ON_LONG": 0, "ON_SHORT": 0}
    unknown = {"ON_LONG": 0, "ON_SHORT": 0}   # OWNER 2026-12-18: scored on a day without a market, counted apart
    for r in _rows(Path(runtime) / HISTORY_FILE):
        if r.get("status") not in ("検証済み", "決済不明") or not str(r.get("evaluation_date") or "") or str(r.get("evaluation_date")) >= today:
            continue
        k = "ON_LONG" if r.get("side") == "LONG" else "ON_SHORT"
        if r.get("status") == "決済不明" or _no_market(str(r.get("evaluation_date"))):
            unknown[k] += 1
            continue
        try:
            ret = float(r.get("return_close_pct"))
        except (TypeError, ValueError):
            continue
        try:
            entry = float(r.get("entry_close_price") or r.get("reference_price_1525"))
            exit_price = float(r.get("next_close"))
        except (TypeError, ValueError):
            no_price[k] += 1
            continue
        if not (math.isfinite(ret) and math.isfinite(entry) and math.isfinite(exit_price)) or entry <= 0 or exit_price <= 0:
            no_price[k] += 1
            continue
        days = _days_between(str(r.get("decision_date") or ""), str(r.get("evaluation_date")))
        acc[k].append(ret - overnight_cost_pct(k, entry, exit_price, days))
    out["on_cost"] = "strict: 0.10% round trip + 1 tick in + 1 tick out + interest/lending fee x calendar days"
    out["on_no_price"] = no_price
    out["on_unknown"] = unknown
    for k, xs in acc.items():
        if xs:
            net = xs
            out["ev"][k], out["n"][k] = round(sum(net) / len(net), 4), len(net)
            out["win"][k] = round(sum(1 for x in net if x > 0) / len(net) * 100, 1)
            gain, loss = sum(x for x in net if x > 0), -sum(x for x in net if x < 0)
            out["pf"][k] = round(gain / loss, 2) if loss > 0 else None
    if day_dir.is_dir():
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        tmp.replace(f)
    return out


def method_days(records: Path, runtime: Path, today: str) -> dict:
    """{method: [[day, yen]]} for the days before today, 100 shares, from the records as they are:
    records/<day>/owner_rules_virtual.json (closed rule trades, ①②④⑤) and overnight_hold_history.csv 検証済み rows
    (return_close_pct x reference price x 100, by evaluation day). The Brain has no per-day record, so it has no line."""
    by = {}
    try:
        days = sorted(p.name for p in Path(records).iterdir() if p.is_dir() and len(p.name) == 10 and p.name < today)
    except OSError:
        days = []
    for d in days:
        try:
            if datetime.strptime(d, "%Y-%m-%d").weekday() >= 5:
                continue
            v = json.loads((Path(records) / d / OWNER_RULES_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for t in v.get("trades") or []:
            if t.get("status") == "CLOSED" and t.get("yen") is not None and t.get("rule"):
                by.setdefault(t["rule"], {}).setdefault(d, 0)
                by[t["rule"]][d] += t["yen"]
    for r in _rows(Path(runtime) / HISTORY_FILE):
        d = str(r.get("evaluation_date") or "")
        if r.get("status") != "検証済み" or not d or d >= today or _no_market(d):   # no market that day: UNKNOWN, no result
            continue
        try:
            y = float(r.get("return_close_pct")) / 100 * float(r.get("reference_price_1525")) * 100
        except (TypeError, ValueError):
            continue
        k = "ON_LONG" if r.get("side") == "LONG" else "ON_SHORT"
        by.setdefault(k, {}).setdefault(d, 0)
        by[k][d] += y
    return {k: [[d, round(y)] for d, y in sorted(v.items())] for k, v in by.items()}


FOCUS_ANALYST_FILE = "focus_analyst_v1.json"


def focus_analyst(runtime: Path, today: str, now_hm: str) -> dict:
    """OWNER 2026-11-09 「FOCUSの空いた枠に、8:50と12:20にアナリストの今日の8銘柄から自信の高い順でMS2の100銘柄に入っているものを
    自動で入れて」: the list a PC script writes (RuntimeDir/focus_analyst_v1.json, slots 0850 and 1220 of today), the later slot
    once it exists and its time has come. Only fields for the screen are passed; analyst text is data only. No orders."""
    try:
        doc = json.loads((Path(runtime) / FOCUS_ANALYST_FILE).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {"state": "NO_FILE", "items": []}
    if not isinstance(doc, dict) or not isinstance(doc.get("slots") or {}, dict):
        return {"state": "FORMAT_UNKNOWN", "items": []}
    if doc.get("schema_version") != "100b-v10-focus-analyst-v1" or doc.get("real_submit_allowed") is not False:
        return {"state": "FORMAT_UNKNOWN", "items": []}
    if doc.get("date") != today:
        return {"state": "OLD", "items": []}
    slots = doc.get("slots") or {}
    key = "1220" if "1220" in slots and now_hm >= "12:20" else "0850" if "0850" in slots else None
    if key is None:
        return {"state": "NOT_YET", "items": []}
    slot = slots[key] if isinstance(slots[key], dict) else {}
    items = []
    raw = slot.get("items") if isinstance(slot.get("items"), list) else []
    for x in raw[:8]:
        if not isinstance(x, dict):
            continue
        t = str(x.get("ticker") or "")
        if len(t) != 6 or not t.endswith(".T"):
            continue
        items.append({k: str(x.get(k) or "")[:80] for k in ("ticker", "code", "name", "side", "conf", "who", "entry")})
    return {"state": "OK", "slot": key, "made_at": str(slot.get("made_at") or "")[:5], "items": items}


AIR_FILE = "air300_v1.json"
AIR_START = 3_000_000
_AIR_MEMO: dict = {}


def _day_closes(path: Path) -> dict:
    """{ticker: the day's last fresh trade price up to 15:30} from one ticks.csv (stale ticks of an earlier day dropped)."""
    out, at = {}, {}
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                t = str(row.get("exchange_time") or "")[:8]
                p = _num(row.get("price"))
                if not p or p <= 0 or t > "15:30:59" or not _tick_from_today(t, str(row.get("captured_at") or "")):
                    continue
                k = str(row.get("ticker") or "")
                if t >= at.get(k, ""):
                    at[k], out[k] = t, p
    except OSError:
        return {}
    return out


def _air_trades(records: Path, runtime: Path, today: str) -> tuple:
    """The virtual trades of the days before today for the replays (air300 and the メル account): ({day: [trade]}, unpriced)."""
    try:
        names = sorted(p.name for p in Path(records).iterdir() if p.is_dir() and len(p.name) == 10 and p.name < today)
    except OSError:
        names = []
    trades = {}
    for d in names:
        try:
            if datetime.strptime(d, "%Y-%m-%d").weekday() >= 5:
                continue
            v = json.loads((Path(records) / d / OWNER_RULES_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        sig = {}
        for r in _rows(Path(records) / d / RULE_SIGNALS_FILE):
            e = _num(r.get("entry"))
            if e and e > 0:
                sig.setdefault((r.get("ticker"), r.get("rule")), []).append((str(r.get("captured_at") or "")[11:19], e,
                                                                            -1 if "空売り" in str(r.get("signal") or "") else 1))
        for t in (v.get("trades") if isinstance(v, dict) else None) or []:
            yv = _num(t.get("yen")) if isinstance(t, dict) else None
            if yv is None or not math.isfinite(yv) or t.get("status") != "CLOSED" or not t.get("rule"):   # audit bcfb9de: no inf
                continue
            ft = str(t.get("fill_time") or "")[:8]
            cand = [(e, sd) for at, e, sd in sig.get((t.get("ticker"), t.get("rule")), []) if at <= ft]
            if not cand:
                continue
            y100 = float(yv)
            fill, sd = cand[-1]
            trades.setdefault(d, []).append({"kind": "day", "rule": t["rule"], "in": ft[:5], "out": str(t.get("exit_time") or "")[:5],
                                             "fill": fill, "y100": y100, "pct": y100 / (fill * 100) * 100,
                                             "name": str(t.get("name") or t.get("ticker") or ""), "side": sd})
        for t in (v.get("unknown_trades") if isinstance(v, dict) else None) or []:
            fill = _num(t.get("fill_price")) if isinstance(t, dict) else None
            if fill is None or not math.isfinite(fill) or fill <= 0 or not t.get("rule") or not t.get("fill_time") or not t.get("exit_limit"):
                continue
            trades.setdefault(d, []).append({"kind": "day", "rule": t["rule"], "in": str(t["fill_time"])[:5], "out": str(t["exit_limit"])[:5],
                                             "fill": fill, "y100": None, "pct": None, "unknown": True,
                                             "name": str(t.get("name") or t.get("ticker") or ""), "side": -1 if t.get("side") == -1 else 1})
    # OWNER 2026-11-11 「300万の検証が2回で数字が違う…正しい方に1本化」: a Friday pick is stamped 検証済み on the Saturday/Sunday with the
    # Friday close as the "next close" (no market), so its return is not the trade's. It is moved to the next weekday and priced
    # at that day's last recorded trade (ticks.csv, stale ticks dropped); without a price there it is left out and counted.
    weekend, bad = {}, 0
    for r in _rows(Path(runtime) / HISTORY_FILE):
        d = str(r.get("evaluation_date") or "")
        if r.get("status") != "検証済み" or len(d) != 10 or d >= today:
            continue
        try:
            wd = datetime.strptime(d, "%Y-%m-%d").weekday()
            ref = float(r.get("reference_price_1525"))
            if not (math.isfinite(ref) and ref > 0):   # audit eedf17d: no division by 0
                continue
            if wd >= 5:
                nd = date.fromisoformat(d) + timedelta(days=7 - wd)
                while nd.weekday() >= 5 or nd.isoformat() in EXCHANGE_HOLIDAYS:
                    nd += timedelta(days=1)
                d = nd.isoformat()
                if d >= today:
                    continue
                if d not in weekend:
                    weekend[d] = _day_closes(Path(records) / d / TICKS_FILE)
                close = weekend[d].get(str(r.get("ticker") or ""))
                if close is None:
                    bad += 1
                    continue
                ret = (close / ref - 1) * 100 * (1 if r.get("side") == "LONG" else -1)
            else:
                ret = float(r.get("return_close_pct"))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(ref) and math.isfinite(ret)):
            continue
        if ref <= 0:
            continue
        side = 1 if r.get("side") == "LONG" else -1
        pct = ret - (LONG_RATE if side > 0 else SHORT_RATE) * _days_between(str(r.get("decision_date") or ""), d) / 365 * 100
        trades.setdefault(d, []).append({"kind": "overnight", "rule": "ON_LONG" if side > 0 else "ON_SHORT", "in": "09:00", "out": EXIT_AT,
                                         "fill": ref, "y100": pct / 100 * ref * 100, "pct": pct,
                                         "name": str(r.get("name") or r.get("ticker") or ""), "side": side,
                                         "decided": str(r.get("decision_date") or "")})
    return trades, bad


def air300(records: Path, runtime: Path, day_dir: Path, today: str) -> dict:
    """OWNER 2026-11-11 「AIコクピットはかえない　AIトレード日記タブに資金３００万からスタートした場合のエアトレードを追加」:
    the days before today replayed with 300万 that grows with the results (virtual, display only, no order, nothing on the
    trading side changes). The same rules as the 300万 size: one trade up to the balance (100-share units), held total up
    to the balance x MARGIN_MULT, the overnight first, same-minute signals by the rule's mean % of the earlier days, a rule not
    above 0 only when one more full trade still fits. Day trades: owner_rules_virtual.json yen (100 shares, after cost)
    scaled by shares; the entry price is the matching signal's entry (the record has no fill price). Overnight:
    overnight_hold_history.csv 検証済み return_close_pct (to the next close) minus interest per day, held 09:00-14:00 for the
    room. The Brain has no per-day record, so it is not in. Fixed once a day in records/<today>/air300_v1.json."""
    f = day_dir / AIR_FILE
    if _AIR_MEMO.get("date") == today:   # also when the day folder is not made yet (early morning): once per day
        return dict(_AIR_MEMO)
    try:
        got = json.loads(f.read_text(encoding="utf-8"))
        if got.get("date") == today:
            return got
    except (OSError, ValueError):
        pass
    trades, bad = _air_trades(records, runtime, today)
    bal, peak, dd, past, rows, by, hist = float(AIR_START), float(AIR_START), 0.0, {}, [], {}, []
    for d in sorted(trades):
        cap, ev = bal, {k: sum(v) / len(v) for k, v in past.items() if v}
        limit = cap * MARGIN_MULT
        rank = lambda t: -(ev.get(t["rule"]) if ev.get(t["rule"]) is not None else -1e9)
        taken, pnl, skipped = [], 0.0, 0
        for t in sorted(trades[d], key=lambda t: (0 if t["kind"] == "overnight" else 1, t["in"], rank(t))):
            sh = _shares(t["fill"], cap)
            using = sum(x["fill"] * x["sh"] for x in taken if x["in"] <= t["in"] and x["out"] > t["in"])
            reserve = cap if not ((ev.get(t["rule"]) or 0) > 0) else 0
            if sh <= 0 or using + t["fill"] * sh + reserve > limit:
                skipped += 1
                continue
            taken.append(dict(t, sh=sh))
            if t.get("unknown"):   # keeps its room, no result
                continue
            y = t["y100"] * sh / 100
            pnl += y
            # OWNER 2026-11-11 「AIトレード日記タブにメルが資金３００万からはじめたトレード履歴を追加」: one row per trade taken
            hist.append([d, t.get("decided", "") if t["kind"] == "overnight" else "", t["in"], t["out"], t.get("name", ""),
                         t.get("side", 1), t["rule"], sh, round(t["fill"] * sh), round(y)])
            b = by.setdefault(t["rule"], [0.0, 0, 0])
            b[0] += y
            b[1] += 1
            b[2] += y > 0
        for t in (x for x in trades[d] if not x.get("unknown")):
            past.setdefault(t["rule"], []).append(t["pct"])
        bal += pnl
        peak = max(peak, bal)
        dd = min(dd, bal - peak)
        rows.append([d, round(pnl), round(bal), sum(1 for x in taken if not x.get("unknown")), skipped])
    out = {"date": today, "start": AIR_START, "from": rows[0][0] if rows else None, "days": rows,
           "by_rule": {k: [round(v[0]), v[1], v[2]] for k, v in by.items()}, "max_dd": round(dd), "peak": round(peak),
           "trades": [t for t in hist if t[0] >= (rows[-30][0] if len(rows) >= 30 else "")],   # audit 1c38e0b: the last 30 days
           "weekend_moved_unpriced": bad,
           "real_submit_allowed": False}
    _AIR_MEMO.clear()
    _AIR_MEMO.update(out)
    if day_dir.is_dir():
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        tmp.replace(f)
    return out


# OWNER 2026-11-11 「メルに任せる300万を、今の300万とは別の仮想口座で作って。決めた内容は寄り前に記録、後から変えない」「メル口座 OK」:
# every weekday at 8:30 Claude, as メル, looks back at the results and writes files/mel300/plan_<day>.json (MEL_PLAN_V1). The
# first read before 9:00 is fixed in records/<day>/mel_plan_lock.json with its sha256; a plan written or changed later is
# never used (the day is 休み and the change is noted). Virtual only, no order: the plan only filters and sizes the same
# signals as the 300万 replay.
MEL_DIR = "mel300"
MEL_LOCK = "mel_plan_lock.json"
MEL_SCHEMA = "MEL_PLAN_V1"
MEL_METHODS = ("R1", "R2", "R4", "R5", "ON_LONG", "ON_SHORT")
MEL_LOCK_BY = "09:00"
_MEL_MEMO: dict = {}
# OWNER 2026-11-19 「メル300万・500万は1日−1.5%に届いたらその日は新しく入らない。持ち越しの利益が入っても戻さない。100株換算の研究用メルは
# 止めずに大引けまで続ける。どのメルも、場中は日経の向き（寄り±0.3%と直近15分±0.15%）で、下げは空売りの手法、上げは買いの手法、どちらでも
# ない時は様子見。手法Dは1銘柄1日1回。今のメルと新しいメルを両方記録して比べて」: the current メル (mel300) keeps its own rules; three new
# accounts are played from MEL_NEW_FROM beside it (mel_new). The market at each entry comes from the cockpit's own Nikkei 225 record
# (records/<day>/futures_index.csv, key N225, values up to the entry minute only).
MEL_NEW_FROM = "2026-11-20"
# OWNER 2026-11-19 「５００万メルは削除して」: the new 500万 account is taken out
# OWNER 2026-11-20 「アナリスト入りのメルと入れていないメルの両方の成績を記録」: a third account takes the same trades as the 300万 one
# only when they also go the way of the analysts' majority of the morning (analyst_direction); the 4th value says so.
MEL_NEW_ACCOUNTS = (("300万", 3_000_000, 1.5, False), ("100株", None, None, False), ("アナリスト入り300万", 3_000_000, 1.5, True))
ANALYST_FILE = "analyst_consensus_v1.json"
ANALYST_LOCK = "analyst_consensus_lock.json"


def analyst_direction(records: Path, runtime: Path, day: str, now_hm: str, live: bool):
    """the analysts' market direction of the day (強気 / 弱気 / 中立, or None). Fixed once: records/<day>/analyst_consensus_lock.json; on
    the first live pass at 09:00 or later it is made from the PC's analyst_consensus_v1.json, used only when it is today's, was made
    before 09:00 and has safe flags (otherwise the lock says None). The days before are read from their locks only."""
    f = Path(records) / day / ANALYST_LOCK
    try:
        got = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(got, dict) and got.get("date") == day:
            return got.get("direction")
    except (OSError, ValueError):
        pass
    if not live or now_hm < "09:00":
        return None
    try:
        v = json.loads((Path(runtime) / ANALYST_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        v = None
    ok = (isinstance(v, dict) and v.get("schema_version") == "100b-v10-analyst-consensus-v1" and v.get("date") == day
          and str(v.get("made_at") or "99:99") < "09:00" and v.get("real_submit_allowed") is False and v.get("trade_instruction") is False
          and v.get("direction") in ("強気", "弱気", "中立"))
    lock = {"date": day, "locked_at": now_hm, "direction": v["direction"] if ok else None, "from_file": bool(ok),
            "bulls": v.get("bulls") if ok else None, "bears": v.get("bears") if ok else None}
    if f.parent.is_dir():
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_text(json.dumps(lock, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, f)
    return lock["direction"]
MEL_LONG_RULES, MEL_SHORT_RULES = ("R1", "R4"), ("R2", "R5")
MEL_UP_FROM_OPEN, MEL_UP_15MIN = 0.3, 0.15
_NK_MEMO: dict = {}


def _nk_series(records: Path, day: str) -> list:
    """[(HH:MM, N225)] of the day from 09:00, status OK and above 0; kept while the file does not change."""
    f = Path(records) / day / "futures_index.csv"
    try:
        st = f.stat()
    except OSError:
        return []
    key = (str(f), st.st_mtime, st.st_size)
    if _NK_MEMO.get(day, (None,))[0] == key:
        return _NK_MEMO[day][1]
    xs = []
    for r in _rows(f):
        hm = str(r.get("captured_at") or "")[11:16]
        if r.get("key") != "N225" or r.get("status") != "OK" or hm < "09:00":
            continue
        p = _num(r.get("price"))
        if p and p > 0:
            xs.append((hm, p))
    xs.sort()
    _NK_MEMO[day] = (key, xs)
    return xs


def mel_regime(series: list, hm: str) -> str | None:
    """"上げ" / "下げ" at the minute hm from the Nikkei series (values at or before hm only), else None."""
    if not series or not hm:
        return None
    now = before = None
    h, m = int(hm[:2]), int(hm[3:5])
    b15 = "%02d:%02d" % divmod(h * 60 + m - 15, 60)
    for t_, p in series:
        if t_ > hm:
            break
        now = p
        if t_ <= b15:
            before = p
    if now is None or before is None:
        return None
    mv, tr = (now / series[0][1] - 1) * 100, (now / before - 1) * 100
    if mv >= MEL_UP_FROM_OPEN and tr >= MEL_UP_15MIN:
        return "上げ"
    if mv <= -MEL_UP_FROM_OPEN and tr <= -MEL_UP_15MIN:
        return "下げ"
    return None


def mel_new_methods(series: list, hm: str) -> tuple:
    """the day methods of the new メル accounts at hm: up → buy methods, down → short methods, neither → none (様子見)"""
    r = mel_regime(series, hm)
    return MEL_LONG_RULES if r == "上げ" else MEL_SHORT_RULES if r == "下げ" else ()


def _mel_breach(taken: list, limit: float, upto: str):
    """audit 1c20526 ① (OWNER 「−1.5%は確定した時刻の順に見て、一度届いたらその時刻から入らない」): the closed results are added in the
    order of their closing times; the first closing time at which the running total is at or under −limit, else None."""
    run = 0.0
    for x in sorted((x for x in taken if x["y"] is not None and x["out"] and x["out"] <= upto), key=lambda x: x["out"]):
        run += x["y"]
        if run <= -limit:
            return x["out"]
    return None


def mel_new_day(trades: list, plan, plan_of, bal: float, stop_pct, hundred: bool, series: list, now_hm: str, live: bool,
                stopped_days=frozenset(), consensus=None) -> dict:
    """one day of one new メル account. plan = today's fixed plan (size and limit; None = no day trade for the 300万 account);
    plan_of(day) = the fixed plan of the day an overnight hold was decided. The loss line: the closed results in the order of their
    closing times; from the first time the total reaches −stop_pct of the morning balance, no new day trade for the rest of the day (a
    later gain, an overnight one included, does not lift it). stopped_days = the days this account stopped: an overnight hold decided at
    15:25 of such a day is not entered (audit 1c20526 ②)."""
    out, taken, stopped_at, d_seen = [], [], None, set()
    limit = bal * stop_pct / 100 if stop_pct and not hundred else None
    for t in sorted(trades, key=lambda t: (0 if t["kind"] == "overnight" else 1, t["in"])):
        if t["kind"] == "overnight":
            # OWNER 2026-11-20 「メル300万のきのう15:25からの持ち越しは、切り替え前であとから計算したものなので、成績から外して。
            # メル300万の成績は、今日の場中の取引から数える」: a hold decided before the accounts start is not counted
            if str(t.get("decided", "")) < MEL_NEW_FROM:
                continue
            dp = plan_of(t.get("decided", ""))
            if not dp or not dp.get("overnight") or t.get("rule") not in dp["methods"]:
                continue
            if limit is not None and t.get("decided", "") in stopped_days:
                continue                                                   # the deciding day had stopped: no 15:25 hold
            size, mult = dp["size_pct"], dp["max_mult"]
        else:
            allowed = mel_new_methods(series, t["in"])
            if consensus == "強気":       # the analysts' majority: only the trades that go its way
                allowed = tuple(m for m in allowed if m in MEL_LONG_RULES)
            elif consensus == "弱気":
                allowed = tuple(m for m in allowed if m in MEL_SHORT_RULES)
            if t.get("rule") not in allowed:
                continue                                                   # 様子見, or a method against the market
            if t.get("rule") == "R5" and (t.get("ticker") or t.get("name")) in d_seen:
                continue                                                   # 手法D: one per stock per day
            if not hundred and not plan:
                continue
            size, mult = (plan["size_pct"], plan["max_mult"]) if plan else (0, 0)
            if limit is not None:
                if stopped_at is None:
                    stopped_at = _mel_breach(taken, limit, t["in"])
                if stopped_at is not None and t["in"] >= stopped_at:
                    continue
        if hundred:
            sh = 100
        else:
            sh = _shares(t["fill"], bal * size / 100)
            using = sum(x["fill"] * x["sh"] for x in taken if x["in"] <= t["in"] and (x["out"] is None or x["out"] > t["in"]))
            if sh <= 0 or using + t["fill"] * sh > bal * mult:
                continue
        if live:
            closed = t["out"] is not None and t["out"] <= now_hm
            y = _closed_yen(t, sh) if closed else None
            u = None if closed or t.get("last") is None else t["side"] * (t["last"] - t["fill"]) * sh
        else:
            closed, y, u = True, None if t.get("unknown") else t["y100"] * sh / 100, None
        if t["kind"] != "overnight" and t.get("rule") == "R5":
            d_seen.add(t.get("ticker") or t.get("name"))
        taken.append(dict(t, sh=sh, y=y))
        out.append({"in": t["in"], "out": t["out"] if closed else None, "name": t.get("name"), "side": t["side"], "rule": t.get("rule"),
                    "kind": t["kind"], "unknown": bool(closed and t.get("unknown")), "shares": sh, "amount": round(t["fill"] * sh), "done_yen": None if y is None else round(y),
                    "open_yen": None if u is None else round(u)})
    if limit is not None and stopped_at is None:
        stopped_at = _mel_breach(taken, limit, now_hm if live else "23:59")   # a line reached after the last entry still counts
    return {"done": round(sum(r["done_yen"] or 0 for r in out)), "open": round(sum(r["open_yen"] or 0 for r in out)),
            "stopped_at": stopped_at, "n": sum(1 for r in out if not r["unknown"]), "rows": out[-60:]}


_MEL_NEW_MEMO: dict = {}


def mel_new(records: Path, runtime: Path, today: str, now_hm: str, live_trades: list | None = None) -> dict:
    """the new メル accounts (300万 and the 100-share research one) from MEL_NEW_FROM: the days before today replayed, and today live. Virtual only."""
    locks = {}

    def plan_of(day):
        if day not in locks:
            try:
                got = json.loads((Path(records) / day / MEL_LOCK).read_text(encoding="utf-8"))
                locks[day] = got.get("plan") if isinstance(got, dict) and got.get("date") == day else None
            except (OSError, ValueError):
                locks[day] = None
        return locks[day]
    if _MEL_NEW_MEMO.get("date") != today:
        names = []
        try:
            names = sorted(p.name for p in Path(records).iterdir() if p.is_dir() and len(p.name) == 10 and MEL_NEW_FROM <= p.name < today
                           and datetime.strptime(p.name, "%Y-%m-%d").weekday() < 5 and p.name not in EXCHANGE_HOLIDAYS)
        except OSError:
            names = []
        trades = _air_trades(records, runtime, today)[0] if names else {}
        acc = {}
        for label, start, stop, analyst in MEL_NEW_ACCOUNTS:
            bal, rows, stopped = float(start or 0), [], set()
            for d in names:
                cons = analyst_direction(records, runtime, d, "23:59", False) if analyst else None
                got = mel_new_day(trades.get(d, []), plan_of(d), plan_of, bal if start else 0.0, stop, start is None,
                                  _nk_series(records, d), "23:59", False, frozenset(stopped), cons)
                bal += got["done"]
                if got["stopped_at"]:
                    stopped.add(d)
                rows.append([d, got["done"], round(bal) if start else None, got["n"], got["stopped_at"]])
            acc[label] = {"start": start, "stop_pct": stop, "days": rows, "balance": round(bal) if start else None,
                          "stopped_days": sorted(stopped)}
        _MEL_NEW_MEMO.clear()
        _MEL_NEW_MEMO.update({"date": today, "acc": acc})
    acc = {k: dict(v) for k, v in _MEL_NEW_MEMO["acc"].items()}
    if today >= MEL_NEW_FROM:
        series = _nk_series(records, today)
        for label, start, stop, analyst in MEL_NEW_ACCOUNTS:
            cons = analyst_direction(records, runtime, today, now_hm, True) if analyst else None
            acc[label]["today"] = mel_new_day(live_trades or [], plan_of(today), plan_of, float(acc[label]["balance"] or 0) if start else 0.0,
                                              stop, start is None, series, now_hm, True, frozenset(acc[label].get("stopped_days") or ()), cons)
            if analyst:
                acc[label]["today"]["analyst_direction"] = cons
    return {"from": MEL_NEW_FROM, "date": today, "accounts": acc, "real_submit_allowed": False}


def _mel_new_safe(records: Path, runtime: Path, today: str, now_hm: str, live_trades: list | None = None) -> dict:
    try:
        return mel_new(records, runtime, today, now_hm, live_trades)
    except Exception as exc:  # noqa: BLE001 - display only
        return {"state": "UNAVAILABLE", "reason": type(exc).__name__, "accounts": {}, "real_submit_allowed": False}


def mel_plan_check(plan, day: str):
    """(plan in a fixed shape, None) or (None, why it is not usable)."""
    if not isinstance(plan, dict) or plan.get("schema") != MEL_SCHEMA or plan.get("date") != day:
        return None, "形か日付が違う"
    methods = plan.get("methods")
    if not isinstance(methods, list) or any(m not in MEL_METHODS for m in methods) or len(set(methods)) != len(methods):
        return None, "手法が違う"
    size, mult = _num(plan.get("size_pct")), _num(plan.get("max_mult"))
    if size is None or not 10 <= size <= 100 or mult is None or not 0 < mult <= MARGIN_MULT:
        return None, "額か上限が範囲の外"
    stop = None
    if plan.get("daily_stop_pct") is not None:
        stop = _num(plan.get("daily_stop_pct"))
        if stop is None or not 0.5 <= stop <= 10:
            return None, "負けの上限が範囲の外"
    if not isinstance(plan.get("overnight"), bool):
        return None, "持ち越しの答えが無い"
    return {"methods": list(methods), "size_pct": round(size), "max_mult": round(mult, 2), "daily_stop_pct": stop,
            "overnight": plan["overnight"], "reason": str(plan.get("reason") or "")[:400]}, None


def mel_lock(runtime: Path, day_dir: Path, today: str, now_hm: str):
    """The day's fixed plan: read once before 9:00 and kept; after 9:00 without a lock the day is 休み."""
    lock = day_dir / MEL_LOCK
    try:
        got = json.loads(lock.read_text(encoding="utf-8"))
        if got.get("date") == today:
            return got
    except (OSError, ValueError):
        pass
    if datetime.strptime(today, "%Y-%m-%d").weekday() >= 5 or today in EXCHANGE_HOLIDAYS or not day_dir.parent.is_dir():
        return None
    src = Path(runtime) / MEL_DIR / ("plan_%s.json" % today)
    out = {"date": today, "locked_at": now_hm, "plan": None, "sha256": None, "state": "休み", "why": None}
    if now_hm < MEL_LOCK_BY:
        try:
            raw = src.read_bytes()
        except OSError:
            return None   # not written yet: look again on the next pass
        try:
            got = json.loads(raw.decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError):
            return None   # audit 8a6127a: maybe half written; read again on the next pass (from 9:00 the day is 休み)
        out["sha256"] = hashlib.sha256(raw).hexdigest()
        plan, why = mel_plan_check(got, today)
        out.update(plan=plan, state="決定" if plan else "休み", why=why)
    else:
        out["why"] = "9:00までに決めた記録が無い"
    day_dir.mkdir(exist_ok=True)   # the Collector makes it too; before 9:00 it may not be there yet
    tmp = lock.with_name(lock.name + ".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    tmp.replace(lock)
    return out


def mel300(records: Path, runtime: Path, day_dir: Path, today: str, now_hm: str, live_trades: list | None = None) -> dict:
    """The メル account: 300万 from the first day with a fixed plan, the days before today replayed under each day's plan
    (the same trades as air300; only the plan's methods; one trade = balance x size_pct; held total up to balance x max_mult;
    overnight entered only when the deciding day's plan said so; once the day's closed loss reaches daily_stop_pct of the
    balance no new day trade). Today: the fixed plan only (its trades come in tomorrow)."""
    lock_today = mel_lock(runtime, day_dir, today, now_hm)
    changed = None
    if lock_today and lock_today.get("sha256"):
        try:
            cur = hashlib.sha256((Path(runtime) / MEL_DIR / ("plan_%s.json" % today)).read_bytes()).hexdigest()
            changed = cur != lock_today["sha256"]
        except OSError:
            changed = None
    if _MEL_MEMO.get("date") == today:
        return dict(_MEL_MEMO, today_plan=lock_today, changed_after_lock=changed,
                    today_live=mel_today(records, live_trades or [], lock_today, _MEL_MEMO, now_hm))
    try:
        names = sorted(p.name for p in Path(records).iterdir() if p.is_dir() and len(p.name) == 10 and p.name < today)
    except OSError:
        names = []
    locks = {}
    for d in names:
        try:
            got = json.loads((Path(records) / d / MEL_LOCK).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(got, dict) and got.get("date") == d:
            locks[d] = got
    first = next((d for d in sorted(locks) if locks[d].get("plan")), None)
    rows, hist, by, plans = [], [], {}, []
    bal = peak = float(AIR_START)
    dd = 0.0
    if first:
        trades, _bad = _air_trades(records, runtime, today)
        for d in [x for x in names if x >= first and datetime.strptime(x, "%Y-%m-%d").weekday() < 5 and x not in EXCHANGE_HOLIDAYS]:
            lk = locks.get(d) or {"state": "休み", "why": "決めた記録が無い"}
            plan = lk.get("plan")
            plans.append([d, lk.get("state"), plan, lk.get("why")])
            cap, pnl, taken, skipped, stopped_at = bal, 0.0, [], 0, None
            for t in sorted(trades.get(d, []), key=lambda t: (0 if t["kind"] == "overnight" else 1, t["in"])):
                if t["kind"] == "overnight":
                    dp = (locks.get(t.get("decided", "")) or {}).get("plan")
                    if not dp or not dp.get("overnight") or t["rule"] not in dp["methods"]:
                        continue
                    size, mult = dp["size_pct"], dp["max_mult"]
                else:
                    if not plan or t["rule"] not in plan["methods"]:
                        continue
                    size, mult = plan["size_pct"], plan["max_mult"]
                    if plan.get("daily_stop_pct"):
                        done = sum(x["y"] for x in taken if x["out"] and x["out"] <= t["in"])
                        if done <= -cap * plan["daily_stop_pct"] / 100:
                            stopped_at = stopped_at or t["in"]
                            skipped += 1
                            continue
                sh = _shares(t["fill"], cap * size / 100)
                using = sum(x["fill"] * x["sh"] for x in taken if x["in"] <= t["in"] and x["out"] > t["in"])
                if sh <= 0 or using + t["fill"] * sh > cap * mult:
                    skipped += 1
                    continue
                if t.get("unknown"):   # keeps its room, no result
                    taken.append(dict(t, sh=sh, y=0.0))
                    continue
                y = t["y100"] * sh / 100
                taken.append(dict(t, sh=sh, y=y))
                pnl += y
                hist.append([d, t.get("decided", "") if t["kind"] == "overnight" else "", t["in"], t["out"], t.get("name", ""),
                             t.get("side", 1), t["rule"], sh, round(t["fill"] * sh), round(y)])
                b = by.setdefault(t["rule"], [0.0, 0, 0])
                b[0] += y
                b[1] += 1
                b[2] += y > 0
            bal += pnl
            peak = max(peak, bal)
            dd = min(dd, bal - peak)
            rows.append([d, round(pnl), round(bal), sum(1 for x in taken if not x.get("unknown")), skipped, stopped_at])
    out = {"date": today, "start": AIR_START, "from": first, "days": rows, "plans": plans[-30:],
           "by_rule": {k: [round(v[0]), v[1], v[2]] for k, v in by.items()}, "max_dd": round(dd), "peak": round(peak),
           "trades": [t for t in hist if t[0] >= (rows[-30][0] if len(rows) >= 30 else "")], "real_submit_allowed": False}
    _MEL_MEMO.clear()
    _MEL_MEMO.update(out)
    return dict(out, today_plan=lock_today, changed_after_lock=changed,
                today_live=mel_today(records, live_trades or [], lock_today, out, now_hm))


def mel_today(records: Path, trades: list, lock_today, acct: dict, now_hm: str) -> dict:
    """OWNER 2026-11-11 「売買銘柄、タイミングはリアルタイム監視できる形にしてほしい」: today's メル account trades as they happen,
    from the same live virtual trades as the 300万 size (trades_of), filtered and sized by today's fixed plan; the overnight
    holds that end today by the plan of the day they were decided. Balance = the account's last replayed balance."""
    plan = (lock_today or {}).get("plan")
    rows = acct.get("days") or []
    bal = float(rows[-1][2]) if rows else float(AIR_START)
    if not acct.get("from") and not plan:
        return {"state": "まだ始まっていません", "rows": []}
    prev_plans = {}
    out, taken = [], []
    stopped_at = None
    for t in sorted(trades, key=lambda t: (0 if t["kind"] == "overnight" else 1, t["in"])):
        if t["kind"] == "overnight":
            dec = t.get("decided", "")
            if dec not in prev_plans:
                try:
                    prev_plans[dec] = (json.loads((Path(records) / dec / MEL_LOCK).read_text(encoding="utf-8")) or {}).get("plan")
                except (OSError, ValueError, AttributeError):
                    prev_plans[dec] = None
            dp = prev_plans[dec]
            if not dp or not dp.get("overnight") or t.get("rule") not in dp["methods"]:
                continue
            size, mult = dp["size_pct"], dp["max_mult"]
        else:
            if not plan or t.get("rule") not in plan["methods"]:
                continue
            size, mult = plan["size_pct"], plan["max_mult"]
            if plan.get("daily_stop_pct"):
                done = sum(x["y"] for x in taken if x["y"] is not None and x["out"] and x["out"] <= t["in"])
                if done <= -bal * plan["daily_stop_pct"] / 100:
                    stopped_at = stopped_at or t["in"]
                    continue
        sh = _shares(t["fill"], bal * size / 100)
        using = sum(x["fill"] * x["sh"] for x in taken if x["in"] <= t["in"] and (x["out"] is None or x["out"] > t["in"]))
        if sh <= 0 or using + t["fill"] * sh > bal * mult:
            continue
        closed = t["out"] is not None and t["out"] <= now_hm
        y = _closed_yen(t, sh) if closed else None
        u = None if closed or t.get("last") is None else t["side"] * (t["last"] - t["fill"]) * sh
        taken.append(dict(t, sh=sh, y=y))
        out.append({"in": t["in"], "out": t["out"] if closed else None, "name": t.get("name"), "side": t["side"], "rule": t.get("rule"),
                    "kind": t["kind"], "unknown": bool(closed and t.get("unknown")), "shares": sh, "amount": round(t["fill"] * sh), "fill": t["fill"], "last": t.get("last"),
                    "done_yen": None if y is None else round(y), "open_yen": None if u is None else round(u)})
    done = sum(r["done_yen"] or 0 for r in out)
    opn = sum(r["open_yen"] or 0 for r in out)
    return {"state": "OK", "at": now_hm, "balance_start": round(bal), "done": round(done), "open": round(opn),
            "open_missing": sum(1 for r in out if r["out"] is None and r["open_yen"] is None),
            "stopped_at": stopped_at, "rows": out[-60:]}


def _mel300_safe(records: Path, runtime: Path, day_dir: Path, today: str, now_hm: str, live_trades: list | None = None) -> dict:
    try:
        return mel300(records, runtime, day_dir, today, now_hm, live_trades)
    except Exception as exc:  # noqa: BLE001 - display only
        return {"state": "UNAVAILABLE", "reason": type(exc).__name__, "days": [], "real_submit_allowed": False}


def _air300_safe(records: Path, runtime: Path, day_dir: Path, today: str) -> dict:
    """audit 0f33e32: a broken record file must never take the capital view down; the screen then says 「まだ記録がありません」."""
    try:
        return air300(records, runtime, day_dir, today)
    except Exception as exc:  # noqa: BLE001 - display only
        return {"state": "UNAVAILABLE", "reason": type(exc).__name__, "days": [], "real_submit_allowed": False}


def zero_reason(skip: dict | None) -> dict | None:
    """OWNER 2026-11-18 「枠が足りない銘柄は『枠が足りず0株（要る金額・残りの枠）』…『見送り』ではなく同じ言葉にする」: why a confirmed
    hold has 0 shares in one way (通常・半分・AI). The words come from the sizing itself (size()), nothing is guessed."""
    if not skip:
        return None
    why = str(skip.get("reason") or "")
    if why.startswith("メルの判断"):
        return {"words": "メルの判断で0株", "need": None, "room": None}
    if why.startswith("1単元"):
        return {"words": "1単元が資金より高く0株", "need": skip.get("need"), "room": None}
    return {"words": "枠が足りず0株", "need": skip.get("need"), "room": skip.get("room"),
            "reserve": why.startswith("成績がマイナス")}


def overnight_compare(trades: list, normal: list, half: list, ai: list, now_hm: str, skips: dict | None = None) -> list:
    """The overnight holds of the day: the marks, Mel's decision and, for each way, the shares and the yen (closed at 14:00, else open).
    skips = {"通常" | "半分" | "AI": size()["_skipped_overnight"]}: a 0-share way carries its reason (zero_reason)."""
    def by(ts):
        return {t["ticker"]: t for t in ts if t["kind"] == "overnight"}
    n, h, a = by(normal), by(half), by(ai)
    sk = {k: {x.get("ticker"): x for x in (v or [])} for k, v in (skips or {}).items()}

    def yen(t):
        if t is None:
            return 0, 0
        y = _closed_yen(t, t["shares"]) if t["out"] is not None and t["out"] <= now_hm else None
        if y is None and t["last"] is not None:
            y = t["side"] * (t["last"] - t["fill"]) * t["shares"]
        return t["shares"], None if y is None else round(y)
    rows = []
    for t in trades:
        if t["kind"] != "overnight":
            continue
        row = {"ticker": t["ticker"], "name": t.get("name"), "side": "買い" if t["side"] > 0 else "空売り", "decided": t.get("decided"),
               "events": [e.get("what") for e in (t.get("risk") or [])][:3], "mel": t.get("mel") or {"size": "通常", "reason": "メルの判断なし（通常で数える）"},
               "closed": t["out"] is not None and t["out"] <= now_hm}
        for k, src in (("通常", n), ("半分", h), ("AI", a)):
            sh, y = yen(src.get(t["ticker"]))
            row[k] = {"shares": sh, "yen": y}
            if not sh:
                row[k]["zero"] = zero_reason((sk.get(k) or {}).get(t["ticker"]))
        rows.append(row)
    return rows


SIZE_LOCK_FILE = "overnight_size_lock_v1.json"
SIZE_WAYS = ("通常", "半分", "AI")


def lock_overnight_sizes(runtime: Path, day_dir: Path, today: str, next_day: str, ev_doc: dict | None, hm: str) -> dict | None:
    """OWNER 2026-11-20 「15:25に決めた株数をその場で記録に固めて、次の日はそれを使う版を作って」: right after 15:25, the shares of each
    hold for every capital size and way (通常・半分・AI), from the same sizing the next day used to do at 09:00 (today's rule figures,
    the 15:25 prices, tonight's marks, Mel's locked decision), are written once to records/<today>/overnight_size_lock_v1.json.
    An existing file is never rewritten (exclusive create). Virtual and display only: no order."""
    f = day_dir / SIZE_LOCK_FILE
    if f.is_file():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
    picks = _overnight(day_dir, valid_until="")
    if not picks:
        return None
    trades = trades_of([], picks, [], next_day, {}, "09:00", runtime)
    ev = (ev_doc or {}).get("ev") or {}
    doc = {"schema_version": "100b-v10-overnight-size-lock-v1", "date": today, "exit_day": next_day, "locked_at": hm,
           "rule_ev_date": (ev_doc or {}).get("date"), "rule_ev": ev, "sizes": {}, "real_submit_allowed": False}
    for label, capital in SIZES:
        if capital is None:
            continue
        ways = {"通常": size(trades, capital, "09:00", ev), "半分": size(trades, capital, "09:00", ev, half_on_risk=True),
                "AI": size(trades, capital, "09:00", ev, mel=True)}
        doc["sizes"][label] = {}
        for k, v in ways.items():
            got = {x["ticker"]: x for x in v["_taken"]}
            sk = {x.get("ticker"): x for x in v["_skipped_overnight"]}
            doc["sizes"][label][k] = {
                x["ticker"]: ({"shares": int(got[x["ticker"]]["shares"]), "risk_cut": bool(got[x["ticker"]].get("risk_cut"))} if x["ticker"] in got
                              else {"shares": 0, "skip": {kk: sk.get(x["ticker"], {}).get(kk) for kk in ("reason", "need", "room")}})
                for x in trades}
    try:
        with open(f, "x", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False)
    except FileExistsError:
        pass
    except OSError:
        return None
    return doc


def size_locks(records: Path, trades: list) -> dict:
    """{decided day: lock doc} for the overnight holds in trades (only the days that have a lock file)."""
    out = {}
    for d in {str(t.get("decided") or "") for t in trades if t.get("kind") == "overnight"}:
        if not d:
            continue
        try:
            out[d] = json.loads((Path(records) / d / SIZE_LOCK_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return out


def locked_for(locks: dict, trades: list, label: str, way: str) -> dict | None:
    """{ticker: locked entry} of this size and way for the holds in trades, or None when no hold has a lock."""
    out = {}
    for t in trades:
        if t.get("kind") != "overnight":
            continue
        e = (((locks.get(str(t.get("decided") or "")) or {}).get("sizes") or {}).get(label) or {}).get(way) or {}
        if t["ticker"] in e:
            out[t["ticker"]] = e[t["ticker"]]
    return out or None


def overnight_tonight(runtime: Path, day_dir: Path, today: str, next_day: str, ev_doc: dict | None) -> dict:
    """OWNER 2026-11-18 「OVERNIGHT 5で15:25に持ち越しが決まった時に、5銘柄それぞれ通常・半分・AIの株数と、枠が足りない銘柄は
    『枠が足りず0株（要る金額・残りの枠）』をその場で出す」: the same sizing the next day uses (size(): the holds are taken first, at their
    15:25 price, in their order; the marks of tonight; Mel's decision of today) for the 300万 virtual account, right after 15:25.
    Only the holds take part, as they do the next morning at 09:00. The rule figures are today's (the next day's are fixed after
    midnight), so a rule whose figure is not positive is marked. Virtual and display only: no order."""
    picks = _overnight(day_dir, valid_until="")
    if not picks:
        return {"state": "NONE", "rows": []}
    trades = trades_of([], picks, [], next_day, {}, "09:00", runtime)
    ev = (ev_doc or {}).get("ev") or {}
    capital = dict(SIZES)["300万"]
    ways = {"通常": size(trades, capital, "09:00", ev), "半分": size(trades, capital, "09:00", ev, half_on_risk=True),
            "AI": size(trades, capital, "09:00", ev, mel=True)}
    taken = {k: {t["ticker"]: t for t in v["_taken"]} for k, v in ways.items()}
    skips = {k: {x.get("ticker"): x for x in v["_skipped_overnight"]} for k, v in ways.items()}
    rows = []
    for t in trades:
        row = {"ticker": t["ticker"], "name": t.get("name"), "side": "買い" if t["side"] > 0 else "空売り", "price": t["fill"],
               "events": [e.get("what") for e in (t.get("risk") or [])][:3],
               "mel": t.get("mel") or {"size": "通常", "reason": "メルの判断なし（通常で数える）"},
               "rule": t.get("rule"), "rule_ev": ev.get(t.get("rule"))}
        for k in ("通常", "半分", "AI"):
            got = taken[k].get(t["ticker"])
            sh = got["shares"] if got else 0
            row[k] = {"shares": sh, "amount": round(t["fill"] * sh)}
            if not sh:
                row[k]["zero"] = zero_reason(skips[k].get(t["ticker"]))
        rows.append(row)
    return {"state": "OK", "decided": today, "exit_day": next_day, "label": "300万", "limit": round(capital * MARGIN_MULT),
            "rows": rows, "real_submit_allowed": False}


def capital_view(records: Path, day_dir: Path, today: str, now_hm: str, trades: list, ev_doc: dict | None = None) -> dict:
    points = marks()
    past = _past(records, today)
    sizes = []
    keep = {"date": today, "sizes": {}}
    ev = (ev_doc or {}).get("ev") or {}
    locks = size_locks(records, trades)   # OWNER 2026-11-20: the shares fixed at 15:25 of the deciding day
    for label, capital in SIZES:
        lk = (lambda way: locked_for(locks, trades, label, way)) if capital is not None else (lambda way: None)
        s = size(trades, capital, now_hm, ev if capital is not None else None, locked=lk("通常"))
        # OWNER 2026-11-16 「株数は通常と半分の両方を仮想で記録して比べる」: the same trades with half the shares on a marked night
        if capital is not None:
            h = size(trades, capital, now_hm, ev, half_on_risk=True, locked=lk("半分"))
            h.pop("_taken")
            s["risk_half"] = {"done": h["rows"]["day"]["done"] + h["rows"]["overnight"]["done"],
                              "open": h["rows"]["day"]["open"] + h["rows"]["overnight"]["open"],
                              "overnight_done": h["rows"]["overnight"]["done"], "overnight_open": h["rows"]["overnight"]["open"]}
            a = size(trades, capital, now_hm, ev, mel=True, locked=lk("AI"))
            a_taken = a.pop("_taken")
            s["risk_ai"] = {"done": a["rows"]["day"]["done"] + a["rows"]["overnight"]["done"],
                            "open": a["rows"]["day"]["open"] + a["rows"]["overnight"]["open"],
                            "overnight_done": a["rows"]["overnight"]["done"], "overnight_open": a["rows"]["overnight"]["open"]}
            hh = size(trades, capital, now_hm, ev, half_on_risk=True, locked=lk("半分"))
            h_taken, h_skip, a_skip = hh["_taken"], hh["_skipped_overnight"], a.pop("_skipped_overnight")
            h.pop("_skipped_overnight", None)
        # OWNER 2026-11-09 「先着順の数字も参考に残す」
        if capital is not None:
            f = size(trades, capital, now_hm)
            f.pop("_taken")
            s["fifo"] = {"done": f["rows"]["day"]["done"] + f["rows"]["overnight"]["done"],
                         "open": f["rows"]["day"]["open"] + f["rows"]["overnight"]["open"],
                         "skipped": f["skipped_room"] + f["skipped_price"]}
        taken = s.pop("_taken")
        n_skip = s.pop("_skipped_overnight", [])
        if capital is not None:   # OWNER 2026-11-16: the holds out today, 通常・半分・AIの判断 side by side (shares and yen at 14:00)
            s["overnight_compare"] = overnight_compare(trades, taken, h_taken, a_taken, now_hm,
                                                       {"通常": n_skip, "半分": h_skip, "AI": a_skip})
            s["overnight_locked"] = sorted({str(t.get("decided")) for t in trades if t.get("kind") == "overnight" and str(t.get("decided") or "") in locks})
        day_done = s["rows"]["day"]["done"] + s["rows"]["overnight"]["done"]
        day_open = s["rows"]["day"]["open"] + s["rows"]["overnight"]["open"]
        closed = s["rows"]["day"]["closed"] + s["rows"]["overnight"]["closed"]
        wins = s["rows"]["day"]["wins"] + s["rows"]["overnight"]["wins"]
        prev = [(p.get("sizes") or {}).get(label) or {} for p in past]
        total_done = sum(int(x.get("done") or 0) for x in prev) + day_done
        total_closed = sum(int(x.get("closed") or 0) for x in prev) + closed
        total_wins = sum(int(x.get("wins") or 0) for x in prev) + wins
        keep["sizes"][label] = {"done": day_done, "closed": closed, "wins": wins}
        if "risk_half" in s:   # OWNER 2026-11-16: 通常 and 半分 summed from the first day both were kept
            keep["sizes"][label]["half_done"] = s["risk_half"]["done"]
            kept = [x for x in prev if "half_done" in x]
            s["risk_half"]["since"] = next((p.get("date") for p in past if "half_done" in ((p.get("sizes") or {}).get(label) or {})), today)
            s["risk_half"]["total_done"] = sum(int(x.get("half_done") or 0) for x in kept) + s["risk_half"]["done"]
            s["risk_half"]["total_done_normal"] = sum(int(x.get("done") or 0) for x in kept) + day_done
        if "risk_ai" in s:   # OWNER 2026-11-16 AIの判断 (Mel): summed from the first day it was kept; the overnight part apart too
            keep["sizes"][label]["ai_done"] = s["risk_ai"]["done"]
            keep["sizes"][label]["on_done"] = {"通常": s["rows"]["overnight"]["done"], "半分": s["risk_half"]["overnight_done"],
                                              "AI": s["risk_ai"]["overnight_done"]}
            kept_on = [x for x in prev if isinstance(x.get("on_done"), dict)]
            s["overnight_total"] = {k: round(sum(float((x["on_done"] or {}).get(k) or 0) for x in kept_on) + keep["sizes"][label]["on_done"][k])
                                    for k in ("通常", "半分", "AI")}
            s["overnight_total"]["since"] = next((p.get("date") for p in past
                                                  if isinstance(((p.get("sizes") or {}).get(label) or {}).get("on_done"), dict)), today)
            kept_ai = [x for x in prev if "ai_done" in x]
            s["risk_ai"]["since"] = next((p.get("date") for p in past if "ai_done" in ((p.get("sizes") or {}).get(label) or {})), today)
            s["risk_ai"]["total_done"] = sum(int(x.get("ai_done") or 0) for x in kept_ai) + s["risk_ai"]["done"]
            s["risk_ai"]["total_done_normal"] = sum(int(x.get("done") or 0) for x in kept_ai) + day_done
            s["risk_ai"]["total_done_half"] = sum(int(x.get("half_done") or 0) for x in kept_ai) + s.get("risk_half", {}).get("done", 0)
        sizes.append(dict(s, label=label, capital=capital, done=day_done, open=day_open, closed=closed, wins=wins,
                          open_missing=s["rows"]["day"]["open_missing"] + s["rows"]["overnight"]["open_missing"],
                          unknown=s["rows"]["day"]["unknown"],
                          total_done=total_done, total_closed=total_closed, total_wins=total_wins,
                          total_pct=None if capital is None else round(total_done / capital * 100, 2),
                          day_curve=curve(taken, ("day",), points, now_hm),
                          overnight_curve=curve(taken, ("overnight",), [p for p in points if p <= EXIT_AT], now_hm)))
    # OWNER 2026-11-09 「手法の勝率など結果については、グラフで比較、一目でわかる形にしてほしい」: today's per-method figures (100 shares)
    today_by = {}
    base = size(trades, None, now_hm)["_taken"]
    for t in base:
        y = _closed_yen(t, t["shares"]) if t["out"] is not None and t["out"] <= now_hm else None
        r = today_by.setdefault(t.get("rule") or "?", {"n": 0, "closed": 0, "wins": 0, "yen": 0.0, "pcts": []})
        r["n"] += 1
        if y is not None:
            r["closed"] += 1
            r["wins"] += y > 0
            r["yen"] += y
            r["pcts"].append(y / (t["fill"] * t["shares"]) * 100)
    def _fig(v):
        xs = v.pop("pcts")
        gain, loss = sum(x for x in xs if x > 0), -sum(x for x in xs if x < 0)
        return dict(v, yen=round(v["yen"]), win=round(v["wins"] / len(xs) * 100, 1) if xs else None,
                    mean=round(sum(xs) / len(xs), 4) if xs else None, pf=round(gain / loss, 2) if loss > 0 else None)
    today_by = {k: _fig(v) for k, v in today_by.items()}
    if day_dir.is_dir():
        tmp = day_dir / (DAY_FILE + ".tmp")
        tmp.write_text(json.dumps(keep, ensure_ascii=False), encoding="utf-8")
        tmp.replace(day_dir / DAY_FILE)
    return {"from": (past[0].get("date") if past else today), "margin_mult": MARGIN_MULT, "sizes": sizes,
            "rule_ev": ev_doc or {}, "methods_today": today_by, "method_days": method_days(records, day_dir.parent.parent, today),
            "air300": _air300_safe(records, day_dir.parent.parent, day_dir, today),
            "mel300": _mel300_safe(records, day_dir.parent.parent, day_dir, today, now_hm, trades),
            "mel_new": _mel_new_safe(records, day_dir.parent.parent, today, now_hm, trades),
            "note": "仮想・注文なし。1回は資金と同じ額まで（100株単位）、同時に持つ合計は資金の3.3倍まで。枠が足りない時は、同じ時刻のサインの中で成績（前の日までの平均・費用込み）の高い手法を先に。成績がマイナスの手法は、入った後に1回分の枠が残る時だけ入る。デイは費用込み、持ち越しは日数分の金利込み、含みは費用前",
            "real_submit_allowed": False}


# TSE holidays that fall on weekdays (only the ones known here; extend when a year is added)
# OWNER 2026-11-10 「すべてなおして」: the rest of 2027 from the Cabinet Office list (syukujitsu.csv, weekday ones) + the
# exchange's year-end and new-year closures (12/31, 1/1–1/3).
EXCHANGE_HOLIDAYS = {"2026-11-23", "2026-12-31", "2027-01-01", "2027-01-11", "2027-02-11", "2027-02-23",
                     "2027-03-22", "2027-04-29", "2027-05-03", "2027-05-04", "2027-05-05", "2027-07-19", "2027-08-11",
                     "2027-09-20", "2027-09-23", "2027-10-11", "2027-11-03", "2027-11-23", "2027-12-31", "2028-01-03"}


def _next_weekday(d: date) -> date:
    d += timedelta(days=1)
    while d.weekday() >= 5 or d.isoformat() in EXCHANGE_HOLIDAYS:
        d += timedelta(days=1)
    return d


def earnings_soon(runtime: Path, today: str, now_hm: str = "15:30") -> dict:
    """{code: {"label": 今夜決算|明日決算, "date", "time"}} for earnings between today's close and the next trading day's 14:00.
    An announcement already made in today's session (a known time before 15:25) is not marked; a next-day time at or
    after 14:00 is after the exit and not marked. Unknown times are marked with time ""."""
    try:
        doc = json.loads((Path(runtime) / EARN_FILE).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {"state": "NO_FILE", "items": {}}
    if doc.get("schema_version") != "100b-v10-earnings-dates-pc-v1":
        return {"state": "FORMAT_UNKNOWN", "items": {}}
    d0 = date.fromisoformat(today)
    d1 = _next_weekday(d0)
    morning = now_hm < "15:00"   # until 15:00 the cards are yesterday's picks, held until 14:00 today
    times = doc.get("times") or {}
    items = {}
    try:   # only the cockpit's 100 stocks (the overnight picks come from them); all when the list is not readable
        w = json.loads((Path(runtime) / "watchlist_100.json").read_text(encoding="utf-8-sig"))
        universe = {str(v.get("ticker") or "").replace(".T", "") for v in (w.get("stocks") or {}).values()} - {""}
    except (OSError, ValueError, AttributeError):
        universe = set()
    for code, days in (doc.get("dates") or {}).items():
        if universe and code not in universe:
            continue
        for ds in days or []:
            try:
                d = date.fromisoformat(ds)
            except ValueError:
                continue
            hm = str((times.get(code) or {}).get(ds) or "")
            if morning:
                if d != d0 or (hm and hm >= EXIT_AT):
                    continue
                items[code] = {"label": "今日決算", "date": ds, "time": hm}
                continue
            if not d0 <= d <= d1:
                continue
            if d == d0 and hm and hm < DECIDE_AT:
                continue
            if d == d1 and hm and hm >= EXIT_AT:
                continue
            label = "今夜決算" if d == d0 else "明日決算" if d == d1 else "休みの日に決算"
            items[code] = {"label": label, "date": ds, "time": hm}
    gen = str(doc.get("generated_at") or "")[:10]
    # OWNER 2026-11-12 「予定が読めていない時は『決算予定 未確認』と出す」: the cockpit's stocks with no date at all in the list
    no_date = sorted(universe - {str(c) for c in (doc.get("dates") or {})}) if universe else []
    return {"state": "OK" if gen == today else "OLD", "generated_on": gen, "items": items, "no_date": no_date}


def keep_marks(day_dir: Path, holds: list, soon: dict) -> None:
    """Write today's marks for the fixed 15:25 picks once, so the results can be counted apart later."""
    target = day_dir / EARN_MARK_FILE
    if target.is_file() or not holds or soon.get("state") not in ("OK", "OLD"):
        return
    rows = {str(h.get("ticker") or "").replace(".T", ""): (soon["items"].get(str(h.get("ticker") or "").replace(".T", "")) or None)
            for h in holds}
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps({"date": day_dir.name, "marks": rows}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(target)


def earnings_split(runtime: Path) -> dict:
    """Overnight results (the Collector's history, 検証済み rows) counted apart: earnings inside the hold or not.
    Only days with a kept mark file are counted (from 2026-11-09)."""
    records = Path(runtime) / "records"
    marks_by_day = {}
    try:
        for p in records.iterdir():
            f = p / EARN_MARK_FILE
            if f.is_file():
                try:
                    marks_by_day[p.name] = json.loads(f.read_text(encoding="utf-8")).get("marks") or {}
                except (OSError, ValueError):
                    continue
    except OSError:
        pass
    groups = {"earnings": [], "other": []}
    # OWNER 2026-11-12 「決算またいだ銘柄がわからない」: the earnings holds are listed by name, day, side and result
    items = []
    try:
        with open(Path(runtime) / HISTORY_FILE, newline="", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                m = marks_by_day.get(str(r.get("decision_date") or ""))
                if m is None or r.get("status") != "検証済み" or _no_market(str(r.get("evaluation_date") or "")):
                    continue
                code = str(r.get("ticker") or "").replace(".T", "")
                if code not in m:
                    continue
                try:
                    v = float(r.get("return_close_pct"))
                except (TypeError, ValueError):
                    continue
                groups["earnings" if m.get(code) else "other"].append(v)
                if m.get(code):
                    items.append({"day": str(r.get("decision_date") or ""), "code": code, "name": r.get("name"),
                                  "side": r.get("side"), "pct": round(v, 2), "label": (m.get(code) or {}).get("label")})
    except OSError:
        pass

    def tally(xs):
        return {"n": len(xs), "win_pct": round(sum(1 for x in xs if x > 0) / len(xs) * 100, 1) if xs else None,
                "avg_pct": round(sum(xs) / len(xs), 2) if xs else None}
    return {"from": min(marks_by_day) if marks_by_day else None, "earnings": tally(groups["earnings"]),
            "other": tally(groups["other"]), "earnings_items": sorted(items, key=lambda x: x["day"])[-10:]}


def build(runtime: Path, *, now: datetime, ev, rules: dict, state: dict) -> dict:
    """Write RuntimeDir/positions_live_v1.json and return it."""
    runtime = Path(runtime)
    local = now.astimezone(JST)
    today = local.date().isoformat()
    hm = local.strftime("%H:%M")
    records = runtime / "records"
    day_dir = records / today
    signals = _rows(day_dir / RULE_SIGNALS_FILE)
    prev0 = _previous_day_dir(records, today)
    carry = _overnight(prev0, valid_until="") if prev0 is not None else []   # their prices for the capital view
    wanted = {s.get("ticker", "") for s in signals} | {h.get("ticker", "") for h in carry}
    _read_new_ticks(day_dir / TICKS_FILE, state.setdefault("ticks_state", {}), wanted)
    ticks = state["ticks_state"].get("ticks", {})
    now_t = local.strftime("%H:%M:%S")
    rule_positions = []
    traded = set()   # OWNER 2026-10-26 「1銘柄1日1回」: (rule, ticker) already filled today
    for s in signals:
        rule = rules.get(s.get("rule") or "") or {}
        if rule.get("once_per_ticker_day") and (s.get("rule"), s.get("ticker")) in traded:
            continue
        sig = {"signal": s.get("signal"), "entry": s.get("entry"), "stop": s.get("stop"), "target1": s.get("target"),
               "captured_at": s.get("captured_at"), "signal_bar": s.get("signal_bar")}
        got = ev.replay(sig, ticks.get(s.get("ticker", ""), []), max_hold_minutes=rule.get("max_hold_minutes")) or {}
        status = "INVALID"
        if got.get("state") == "NOT_FILLED":
            try:
                at = datetime.strptime(str(s.get("captured_at")), "%Y-%m-%d %H:%M:%S")
                status = "WAITING" if now_t <= (at + ev.FILL_WINDOW).strftime("%H:%M:%S") and now_t <= ev.EXIT_TIME else "NOT_FILLED"
            except ValueError:
                status = "INVALID"
        elif got.get("state") == "FILLED":
            limit = ev.EXIT_TIME
            if rule.get("max_hold_minutes"):
                limit = min(limit, (datetime.strptime(got["fill_time"], "%H:%M:%S")
                                    + timedelta(minutes=rule["max_hold_minutes"])).strftime("%H:%M:%S"))
            status = "OPEN" if got.get("exit") == "TIME_EXIT" and now_t < limit else "CLOSED"
            traded.add((s.get("rule"), s.get("ticker")))
        elif got.get("state") == "UNKNOWN":   # OWNER 2026-12-18: filled, no price since: held until its exit time, then UNKNOWN (never CLOSED)
            status = "OPEN" if now_t < got["exit_limit"] else "UNKNOWN"
            traded.add((s.get("rule"), s.get("ticker")))
        rule_positions.append({"ticker": s.get("ticker"), "name": s.get("name"), "rule": s.get("rule"),
                               "signal": s.get("signal"), "signal_at": s.get("captured_at"), "entry": s.get("entry"),
                               "target": s.get("target"), "stop": s.get("stop"), "status": status,
                               "fill_price": got.get("fill_price"), "fill_time": got.get("fill_time"),
                               "exit_limit": got.get("exit_limit") if status == "UNKNOWN" else None,
                               "exit": got.get("exit") if status == "CLOSED" else None,
                               "exit_price": got.get("exit_price") if status == "CLOSED" else None,
                               "exit_time": got.get("exit_time") if status == "CLOSED" else None,
                               "return_pct": round(got["return_pct"], 3) if status == "CLOSED" and got.get("return_pct") is not None else None})
    overnight, overnight_closed = [], []
    prev = _previous_day_dir(records, today)
    # OWNER 2026-10-24 「持ち越しているはず」: on Saturday and Sunday Friday's holds are still held; they are
    # scored at Monday's close (exchange holidays are not known here).
    weekend = local.weekday() >= 5
    if prev is not None and not weekend and hm >= OVERNIGHT_SCORED_AT:
        overnight_closed = _overnight_closed(day_dir, _overnight(prev, valid_until=today + " " + OVERNIGHT_SCORED_AT))
    if prev is not None and (hm < OVERNIGHT_SCORED_AT or weekend):   # carry-over, out at 14:00 the next session
        scored_on = today if not weekend else (local.date() + timedelta(days=7 - local.weekday())).isoformat()
        overnight = _overnight(prev, valid_until=scored_on + " " + OVERNIGHT_SCORED_AT)
    if (day_dir / OVERNIGHT_FILE).is_file():               # fixed at 15:25 today, held into the next day
        overnight = overnight + _overnight(day_dir, valid_until="next trading day " + OVERNIGHT_SCORED_AT)
    try:
        rebound = _short_rebound(day_dir, records, today, state.setdefault("rebound_state", {}))
    except Exception as exc:   # the recorder never stops the holdings view
        rebound = {"date": today, "status": "UNAVAILABLE", "reason": type(exc).__name__}
    owner = owner_rules(rule_positions, today)
    if day_dir.is_dir():
        tmp = day_dir / (OWNER_RULES_FILE + ".tmp")
        tmp.write_text(json.dumps(owner, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        os.replace(tmp, day_dir / OWNER_RULES_FILE)
    owner = dict(owner, history=_owner_history(records, today))
    # OWNER 2026-11-09 資金別（100株・300万・500万）と1日の損益の線グラフ、決算またぎの印. A failure here never stops the holdings view.
    try:
        capital = capital_view(records, day_dir, today, hm,
                               trades_of(rule_positions, carry if not weekend else [], overnight_closed, today, ticks, hm, runtime),
                               rule_ev(runtime, day_dir, today))
    except Exception as exc:
        capital = {"status": "UNAVAILABLE", "reason": type(exc).__name__}
    if isinstance(capital, dict) and capital.get("sizes") is not None and hm >= DECIDE_AT and not weekend and (day_dir / OVERNIGHT_FILE).is_file():
        try:   # OWNER 2026-11-18: tonight's 通常・半分・AI shares for the 300万 account, right after 15:25
            capital["overnight_tonight"] = overnight_tonight(runtime, day_dir, today, _next_weekday(local.date()).isoformat(),
                                                             capital.get("rule_ev"))
        except Exception as exc:
            capital["overnight_tonight"] = {"state": "UNAVAILABLE", "reason": type(exc).__name__, "rows": []}
        try:   # OWNER 2026-11-20: fix the shares of tonight's holds now (once); the next day uses them
            lock_overnight_sizes(runtime, day_dir, today, _next_weekday(local.date()).isoformat(), capital.get("rule_ev"), hm)
        except Exception:
            pass
    try:
        soon = earnings_soon(runtime, today, hm)
        if hm >= DECIDE_AT:
            keep_marks(day_dir, _overnight(day_dir, valid_until=""), soon)
        soon = dict(soon, split=earnings_split(runtime))
    except Exception as exc:
        soon = {"state": "UNAVAILABLE", "reason": type(exc).__name__, "items": {}}
    # OWNER 2026-11-16: the marks of today's 15:25 picks (until the next trading day's 14:00) and of the holds out today at 14:00
    try:
        prev_day = _previous_day_dir(records, today)
        event_risk = {"tonight": risk_view(runtime, today, _next_weekday(local.date()).isoformat()), "mel_tonight": mel_plan(runtime, today),
                      "held": risk_view(runtime, prev_day.name, today) if prev_day is not None else None,
                      "rule": "資金別（300万）の仮想は、印のある夜の持ち越しを「通常」と「半分」の両方で数えて比べる（100株は1単元のまま）"}
    except Exception as exc:
        event_risk = {"state": "UNAVAILABLE", "reason": type(exc).__name__}
    try:
        focus = focus_analyst(runtime, today, hm)
    except Exception as exc:
        focus = {"state": "UNAVAILABLE", "reason": type(exc).__name__, "items": []}
    view = {"schema_version": SCHEMA, "generated_at": now.astimezone(timezone.utc).isoformat(), "date": today,
            "rule_positions": rule_positions, "overnight": overnight, "swing": None, "value": None,
            "owner_rules": owner, "short_rebound": rebound, "overnight_closed": overnight_closed,
            "capital": capital, "earnings_soon": soon, "focus_analyst": focus, "event_risk": event_risk,
            "counts": {"rule_open": sum(1 for p in rule_positions if p["status"] == "OPEN"),
                       "overnight": len(overnight)},
            "status": "VIRTUAL_DISPLAY_ONLY", "real_submit_allowed": False, "trade_instruction": False}
    target = runtime / OUT_FILE
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(view, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    os.replace(temp, target)
    return view
