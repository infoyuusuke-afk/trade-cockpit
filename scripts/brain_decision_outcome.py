"""After the close: the outcome of every candidate of the decision record, selected or not, on the same terms (research, NO orders).

Rules fixed before any result: 04_検査の決まり_v2 (2026-12-18T16:57 JST) and 01_検査の決まり_v3 (17:12 JST). Reads records/ only; writes to a folder of its own.
P1 = the rule's own exits with v10_signal_ev_table.replay; P2 = the same fixed 30 minutes for everyone.
Selected rows are SHADOW; the others are what would have happened (lane BACKTEST, counterfactual) and are never added to them.
"""
from __future__ import annotations

import bisect
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import random
import statistics

JST = timezone(timedelta(hours=9))
CANDIDATE = ("SELECTED", "OUTSIDE_TOP3", "BELOW_MIN_SCORE")
SIDES = {"買いサイン": 1, "空売りサイン": -1}
AM_END, PM_START, LUNCH = 11 * 3600 + 1800, 12 * 3600 + 1800, 3600
ENTRY_DELAY, ENTRY_WINDOW, HOLD, MAX_AGE = 5, 60, 1800, 120
LAST_ENTRY, LAST_EXIT = 15 * 3600 + 1200, 15 * 3600 + 1500   # 15:20, and the end of the continuous session 15:25
VOL_DAYS, VOL_MIN_DAYS, VOL_MAX_AGE = 20, 10, 120
MIN_DAYS, MIN_TIMES, DRAWS, SEED, PASS_SHARE, TOP_DAYS = 30, 100, 2000, 20261218, 0.95, 3
RULES_FILE = "01_検査の決まり_v3.md"
EXPLORE = (60, 300, 900, 3600)   # 1, 5, 15, 60 minutes: looked at, never a pass line
FLIPS, ALPHA = 10000, 0.05


def sec(hms: str) -> float:
    return int(hms[:2]) * 3600 + int(hms[3:5]) * 60 + float(hms[6:] or 0)


def trading(t: float) -> float:
    """Clock seconds -> seconds without the lunch break."""
    return t if t <= AM_END else AM_END if t < PM_START else t - LUNCH


def clock(x: float) -> float:
    return x if x <= AM_END else x + LUNCH


def _time(text):
    try:
        t = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return t.replace(tzinfo=JST) if t.tzinfo is None else t.astimezone(JST)


def rows_of(doc):
    return [dict(zip(doc["columns"], r)) for r in doc["rows"]]


def violations(doc: dict) -> list:
    """Look-ahead checks of one decision. Anything here keeps the decision out of the test."""
    at, out = _time(doc["decision_at"]), [f for f in doc["flags"] if f.endswith(("NOT_BEFORE_TODAY", "DATES_UNREADABLE"))]
    live = _time(doc["live_updated_at"])
    if live is None or live > at:
        out.append("LIVE_TIME_AFTER_DECISION")
    for r in rows_of(doc):
        t = _time(r["source_timestamp_at"]) if r["source_timestamp_at"] else None
        if t is not None and t > at:
            out.append("SOURCE_AFTER_DECISION:" + str(r["ticker"]))
    return out


def lit_stocks(doc):
    return [r for r in rows_of(doc) if r["reason_code"] in CANDIDATE]


def events(docs: list) -> list:
    """The decisions at which the set of candidates changed (the same lit signal seconds later is not a new sample)."""
    out, before, day = [], None, None
    for d in sorted(docs, key=lambda x: x["decision_at"]):
        if d["decision_at"][:10] != day:
            day, before = d["decision_at"][:10], None
        if d["kind"] != "FULL":
            continue
        now = {(r["ticker"], r["signal"], r["strategy"], r["signal_bar"]) for r in lit_stocks(d)}
        if now and now != before:
            out.append(d)
        before = now
    return out


def tie_at_cut(doc) -> bool:
    """The third and the fourth candidate have the same score: the order of the list decided, not the Brain."""
    rows = sorted(lit_stocks(doc), key=lambda r: r["place"])
    return len(rows) > 3 and rows[2]["score_4dp"] == rows[3]["score_4dp"]


class Tape:
    """One day's ticks: {ticker: [(HH:MM:SS, order, price)]} sorted, as v10_signal_ev_table.load_ticks returns them."""

    def __init__(self, ticks: dict):
        self.ticks = ticks
        self.at = {k: [trading(sec(x[0])) for x in v] for k, v in ticks.items()}
        self.any = sorted(t for v in self.at.values() for t in v)

    def seen(self, a: float, b: float) -> bool:
        """Was anything at all recorded in [a, b]? If not, the recorder was blind, not the stock quiet."""
        i = bisect.bisect_left(self.any, a)
        return i < len(self.any) and self.any[i] <= b

    def p2(self, ticker: str, side: int, at: float, cost) -> dict:
        start = trading(at) + ENTRY_DELAY
        if clock(start) > LAST_ENTRY:
            return {"state": "NOT_APPLICABLE", "why": "ENTRY_AFTER_15:20"}
        times, rows = self.at.get(ticker, []), self.ticks.get(ticker, [])
        i = bisect.bisect_left(times, start)
        until = trading(at) + ENTRY_WINDOW
        if i == len(times) or times[i] > until:
            return {"state": "UNKNOWN_NO_FILL" if self.seen(start, until) else "UNKNOWN_GAP"}
        main = self._leave(ticker, side, i, HOLD, cost)
        main["exploratory"] = {str(h // 60): self._leave(ticker, side, i, h, cost) for h in EXPLORE}
        if main["state"] == "FILLED_CLOSED":   # the best and the worst trade SEEN on the way, before cost; the true ones are not known
            a, j = rows[i][2], bisect.bisect_right(times, times[i] + HOLD)
            way = [side * (x[2] / a - 1) * 100 for x in rows[i:j]]
            main["exploratory"].update(way_basis="OBSERVED_TRADES", true_path="UNKNOWN", observed_max_gain_pct=max(way),
                                       observed_max_loss_pct=min(way))
        return main

    def _leave(self, ticker: str, side: int, i: int, hold: int, cost) -> dict:
        times, rows = self.at[ticker], self.ticks[ticker]
        leave = times[i] + hold
        if clock(leave) > LAST_EXIT:
            return {"state": "NOT_APPLICABLE", "why": "SESSION_ENDS_FIRST"}
        j = bisect.bisect_right(times, leave) - 1
        if j <= i or leave - times[j] > MAX_AGE:
            return {"state": "UNKNOWN_EXIT" if self.seen(max(leave - MAX_AGE, times[i] + 1), leave) else "UNKNOWN_GAP", "entry_time": rows[i][0]}
        a, b = rows[i][2], rows[j][2]
        gross, c = side * (b / a - 1) * 100, cost(side, a, b, ticker)
        return {"state": "FILLED_CLOSED", "entry_time": rows[i][0], "exit_time": rows[j][0], "entry_price": a, "exit_price": b,
                "crosses_lunch": sec(rows[i][0]) <= AM_END and clock(leave) > AM_END, "gross_pct": gross, "net_pct": gross - c,
                "net_cost2_pct": gross - 2 * c}

    def p1(self, row: dict, doc: dict, ev) -> dict:
        if row["signal"] not in SIDES:
            return {"state": "NOT_APPLICABLE", "why": "NO_SIGNAL"}
        at = _time(doc["decision_at"])
        rule = (doc["version"].get("rules_exit") or {}).get(row["rule"]) or {}
        got = ev.replay({"signal": row["signal"], "entry": row["entry"], "stop": row["stop"], "target1": row["target"], "ticker": row["ticker"],
                         "captured_at": at.strftime("%Y-%m-%d %H:%M:%S"), "signal_bar": row["signal_bar"]}, self.ticks.get(row["ticker"], []),
                        target_mult=rule.get("target_mult") or 1.0, stop_mult=rule.get("stop_mult") or 1.0,
                        max_hold_minutes=rule.get("max_hold_minutes"))
        if got is None:
            return {"state": "NOT_APPLICABLE", "why": "NO_ENTRY"}
        if got["state"] == "NOT_FILLED":
            a = trading(sec(got["start"]))
            b = min(trading(sec(at.strftime("%H:%M:%S")) + 1800), trading(LAST_ENTRY))
            times = self.at.get(row["ticker"], [])
            i = bisect.bisect_left(times, a)
            if i < len(times) and times[i] <= b:
                return {"state": "NOT_FILLED"}   # it was watched and the price never came
            return {"state": "UNKNOWN_NO_FILL" if self.seen(a, b) else "UNKNOWN_GAP"}
        if got["state"] == "UNKNOWN":
            end = trading(sec(got["exit_limit"]))
            return {"state": "UNKNOWN_EXIT" if self.seen(end - MAX_AGE, end) else "UNKNOWN_GAP", "entry_time": got["fill_time"]}
        if got["exit"] == "TIME_EXIT":
            hold = rule.get("max_hold_minutes")
            limit = sec(ev.EXIT_TIME)
            if hold:
                limit = min(limit, sec(got["fill_time"]) + hold * 60)
            if trading(limit) - trading(sec(got["exit_time"])) > MAX_AGE:
                end = trading(limit)
                return {"state": "UNKNOWN_EXIT" if self.seen(end - MAX_AGE, end) else "UNKNOWN_GAP", "entry_time": got["fill_time"]}
        return {"state": "FILLED_CLOSED", "entry_time": got["fill_time"], "exit_time": got["exit_time"], "entry_price": got["fill_price"],
                "exit_price": got["exit_price"], "exit": got["exit"], "gross_pct": got["gross_pct"], "net_pct": got["return_pct"],
                "net_cost2_pct": 2 * got["return_pct"] - got["gross_pct"]}


class Volumes:
    """Same-time volume of the exchange's days BEFORE the decision's day only. A later day, or the day itself, is never opened."""

    def __init__(self, records: Path, day: str, *, no_market):
        """no_market(day): v10_positions_live._no_market, so the folders of weekends and holidays (the last day's values) are left out."""
        self.day = day
        self.days = [p for p in sorted(Path(records).iterdir()) if p.name < day and len(p.name) == 10 and not no_market(p.name)
                     and (p / "market_snapshots.csv").is_file()][-VOL_DAYS:]
        self.opened, self.data = [p.name for p in self.days], []
        for p in self.days:
            by = {}
            with open(p / "market_snapshots.csv", encoding="utf-8-sig", newline="") as f:
                for r in csv.DictReader(f):
                    try:
                        v = float(r["volume"])
                        if v > 0:
                            by.setdefault(r["ticker"], []).append((sec(r["captured_at"][11:19]), v))
                    except (KeyError, TypeError, ValueError):
                        continue
            self.data.append({k: self._own_day(sorted(v)) for k, v in by.items()})

    @staticmethod
    def _own_day(rows: list) -> list:
        """A day's volume never falls: a value above a later one is still the day before's (an issue not yet traded)."""
        out, low = [], float("inf")
        for t, v in reversed(rows):
            low = min(low, v)
            if v <= low:
                out.append((t, v))
        return out[::-1]

    def relative(self, ticker: str, at: float, volume) -> dict:
        past = []
        for by in self.data:
            rows = by.get(ticker, [])
            i = bisect.bisect_right(rows, (at, float("inf"))) - 1
            if i >= 0 and at - rows[i][0] <= VOL_MAX_AGE:
                past.append(rows[i][1])
        if not volume or len(past) < VOL_MIN_DAYS:
            return {"value": None, "days": len(past), "why": "NO_VOLUME" if not volume else "FEWER_THAN_10_DAYS"}
        return {"value": volume / statistics.median(past), "days": len(past)}


def spread(row: dict, at: datetime) -> dict:
    """From the record's own quote only; a quote after the decision, on a row that was not fresh, or older than MAX_AGE is not used."""
    t = _time(row["source_timestamp_at"]) if row["source_timestamp_at"] else None
    if t is None or t > at:
        return {"value": None, "why": "NO_QUOTE_TIME" if t is None else "QUOTE_AFTER_DECISION"}
    if row.get("row_fresh") is not True:
        return {"value": None, "why": "ROW_NOT_FRESH"}
    if (at - t).total_seconds() > MAX_AGE:
        return {"value": None, "why": "QUOTE_TOO_OLD"}
    a, b = row["ask"], row["bid"]
    if not a or not b or a < b:
        return {"value": None, "why": "NO_QUOTE"}
    return {"value": (a - b) / ((a + b) / 2) * 100, "quote_time": t.isoformat()}


def outcomes(docs: list, ticks: dict, ev, volumes: Volumes | None = None, *, ticks_day: str) -> dict:
    """Every stock of every event of ONE day, with P1 and P2. ticks_day = the day the ticks were read from; another day is refused."""
    if {d["decision_at"][:10] for d in docs} - {ticks_day} or (volumes is not None and volumes.day != ticks_day):
        raise ValueError("NOT_THE_SAME_DAY")
    tape, rows, refused = Tape(ticks), [], []
    for doc in events(docs):
        bad = violations(doc)
        if bad:
            refused.append({"decision_id": doc["decision_id"], "why": bad})
            continue
        at = _time(doc["decision_at"])
        t = at.hour * 3600 + at.minute * 60 + at.second + at.microsecond / 1e6
        for r in rows_of(doc):
            group = "SELECTED" if r["selected"] else "NON_SELECTED" if r["reason_code"] in CANDIDATE else \
                "NO_SIGNAL" if r["reason_code"] == "NO_SIGNAL" else "EXCLUDED"
            side = SIDES.get(r["signal"], 1)
            turnover = r["volume"] * r["vwap"] if r["volume"] and r["vwap"] else None
            rows.append({"lane": "SHADOW" if r["selected"] else "BACKTEST", "counterfactual": not r["selected"], "real_submit_allowed": False,
                         "decision_id": doc["decision_id"], "candidate_id": f"{doc['decision_id']}#{r['input_order']}", "day": at.date().isoformat(), "time": at.strftime("%H:%M:%S"), "ticker": r["ticker"],
                         "group": group, "reason_code": r["reason_code"], "side": side, "rule": r["rule"], "strategy": r["strategy"],
                         "score": r["score_4dp"], "tie_at_cut": tie_at_cut(doc), "candidates": len(lit_stocks(doc)),
                         "computed_after_close": ["spread_pct", "turnover_approx", "relative_volume", "p1", "p2"],
                         "spread_pct": spread(r, at), "turnover_approx": turnover,
                         "relative_volume": volumes.relative(r["ticker"], t, r["volume"] if r["row_fresh"] else None) if volumes else None,
                         "p1": tape.p1(r, doc, ev), "p2": tape.p2(r["ticker"], side, t, ev.strict_cost_pct)})
    return {"rows": rows, "refused": refused}


def compare(rows: list, lane: str = "p2") -> dict:
    """Question A, the selection: {(decision, side): sel, non}. groups = what the pass lines use; a decision settled by a tie or with
    fewer than four candidates is never dropped but kept apart in tie_groups / small_groups."""
    by, left_out, unknown = {}, {"FEWER_THAN_4": 0, "TIE_AT_CUT": 0, "ONE_SIDE_EMPTY": 0}, {}
    for r in rows:
        if r["group"] not in ("SELECTED", "NON_SELECTED"):
            continue
        by.setdefault(r["decision_id"], []).append(r)
        u = unknown.setdefault(r["group"], {"n": 0, "unknown": 0})
        u["n"] += 1
        u["unknown"] += r[lane]["state"].startswith("UNKNOWN")
    main, ties, small = [], [], []
    for did, rs in by.items():
        out = main
        if rs[0]["candidates"] < 4:
            left_out["FEWER_THAN_4"] += 1
            out = small
        elif rs[0]["tie_at_cut"]:
            left_out["TIE_AT_CUT"] += 1
            out = ties
        used = False
        for side in (1, -1):
            ok = [r for r in rs if r["side"] == side and r[lane]["state"] == "FILLED_CLOSED"]
            sel, non = [r for r in ok if r["group"] == "SELECTED"], [r for r in ok if r["group"] == "NON_SELECTED"]
            if sel and non:
                used = True
                same = bool({(r["rule"], r["strategy"]) for r in sel} & {(r["rule"], r["strategy"]) for r in non})
                out.append({"decision_id": did, "day": rs[0]["day"], "side": side, "sel": [r[lane]["net_pct"] for r in sel],
                            "non": [r[lane]["net_pct"] for r in non], "same_method": same,
                            "sel2": [r[lane].get("net_cost2_pct") for r in sel]})
        left_out["ONE_SIDE_EMPTY"] += not used
    return {"groups": main, "tie_groups": ties, "small_groups": small, "left_out": left_out, "unknown": unknown}


def champion_identity(rows: list, lane: str = "p2") -> dict:
    """Question A inside one method: does the Brain tell one stock from another? Only a method whose stocks had different scores was
    told apart; the others are counted as NOT_TOLD_APART (the list order chose)."""
    by, groups, same = {}, [], 0
    for r in rows:
        if r["group"] in ("SELECTED", "NON_SELECTED"):
            by.setdefault((r["decision_id"], r["side"], r["rule"] or "", r["strategy"]), []).append(r)
    for (did, side, _, _), rs in sorted(by.items()):
        if {r["group"] for r in rs} != {"SELECTED", "NON_SELECTED"}:
            continue
        worst_in, best_out = min(r["score"] for r in rs if r["group"] == "SELECTED"), max(r["score"] for r in rs if r["group"] != "SELECTED")
        if worst_in == best_out:
            same += 1
            continue
        ok = [r for r in rs if r[lane]["state"] == "FILLED_CLOSED"]
        sel, non = [r for r in ok if r["group"] == "SELECTED"], [r for r in ok if r["group"] != "SELECTED"]
        if sel and non:
            groups.append({"decision_id": did, "day": rs[0]["day"], "side": side, "sel": [r[lane]["net_pct"] for r in sel],
                           "non": [r[lane]["net_pct"] for r in non], "same_method": True, "sel2": [r[lane].get("net_cost2_pct") for r in sel]})
    return {"groups": groups, "NOT_TOLD_APART": same}


def improvement(rows: list, choice: dict, lane: str = "p2") -> dict:
    """Question B: the Challenger against the Champion on the same decisions, the same candidates and the same number of picks.
    choice = {decision_id: [candidate_id, ...]} of the Challenger (virtual only)."""
    by, diffs, apart = {}, {}, {"CHAMPION_PICKED_NONE": 0, "NOT_THE_SAME_NUMBER": 0, "NOT_A_CANDIDATE": 0, "UNKNOWN_RESULT": 0, "NO_CHOICE": 0}
    for r in rows:
        if r["group"] in ("SELECTED", "NON_SELECTED"):
            by.setdefault(r["decision_id"], {})[r["candidate_id"]] = r
    for did, rs in by.items():
        champion, mine = [r for r in rs.values() if r["group"] == "SELECTED"], choice.get(did)
        if not champion:
            apart["CHAMPION_PICKED_NONE"] += 1
        elif mine is None:
            apart["NO_CHOICE"] += 1
        elif any(c not in rs for c in mine):
            apart["NOT_A_CANDIDATE"] += 1
        elif len(set(mine)) != len(champion) or len(mine) != len(champion):
            apart["NOT_THE_SAME_NUMBER"] += 1
        elif any(r[lane]["state"] != "FILLED_CLOSED" for r in champion + [rs[c] for c in mine]):
            apart["UNKNOWN_RESULT"] += 1
        else:
            diffs.setdefault(champion[0]["day"], []).append(
                sum(rs[c][lane]["net_pct"] for c in mine) / len(mine) - sum(r[lane]["net_pct"] for r in champion) / len(champion))
    return {"by_day": diffs, "apart": apart, "times": sum(len(v) for v in diffs.values())}


def day_test(by_day: dict, *, flips: int = FLIPS, seed: int = SEED) -> float | None:
    """One-sided p of "the mean of the days is above zero": each day's mean is one value, its sign turned at random."""
    v = [sum(x) / len(x) for x in by_day.values()]
    if len(v) < MIN_DAYS:
        return None
    actual, rng, hits = sum(v), random.Random(seed), 0
    for _ in range(flips):
        hits += sum(x if rng.random() < 0.5 else -x for x in v) >= actual
    return (hits + 1) / (flips + 1)


def holm(p: dict) -> dict:
    """Holm's correction over the tests named beforehand; a test without a p (too few days) still counts as one of them."""
    out, worst, left = {}, 0.0, len(p)
    for name in sorted(p, key=lambda k: (p[k] is None, p[k] if p[k] is not None else 0, k)):
        if p[name] is None:
            out[name] = None
            continue
        worst = max(worst, min(1.0, p[name] * left))
        out[name], left = worst, left - 1
    return out


def _diffs(groups) -> dict:
    by = {}
    for g in groups:
        m = sum(g["non"]) / len(g["non"])
        by.setdefault(g["day"], []).extend(x - m for x in g["sel"])
    return by


def _trade_mean(by):
    v = [x for d in by.values() for x in d]
    return sum(v) / len(v) if v else None


def _day_mean(by):
    return sum(sum(d) / len(d) for d in by.values()) / len(by) if by else None


def _mean2(groups):
    v = [x for g in groups for x in g.get("sel2") or []]
    return None if not v or None in v else sum(v) / len(v)


def judge(groups: list, *, draws: int = DRAWS, seed: int = SEED) -> dict:
    """The locked pass lines of the selection skill. Every line must hold; too few days or times = cannot be judged."""
    by = _diffs(groups)
    days, times = sorted(by), len({g["decision_id"] for g in groups})
    out = {"days": len(days), "times": times, "trades": sum(len(v) for v in by.values()),
           "same_method_times": len({g["decision_id"] for g in groups if g["same_method"]}),
           "selected_net_mean_cost2": _mean2(groups),
           "selected_net_mean": None if not groups else sum(x for g in groups for x in g["sel"]) / sum(len(g["sel"]) for g in groups)}
    if len(days) < MIN_DAYS or times < MIN_TIMES:
        return dict(out, verdict="判定できない", why="30営業日または100時点に届かない")   # no figure is shown on the way
    worst_for_trades = sorted(days, key=lambda d: (-sum(by[d]), d))[:TOP_DAYS]
    worst_for_days = sorted(days, key=lambda d: (-sum(by[d]) / len(by[d]), d))[:TOP_DAYS]
    half = len(days) // 2
    first, second = {d: by[d] for d in days[:half]}, {d: by[d] for d in days[half:]}
    actual = _day_mean(by)
    rng, wins = random.Random(seed), 0
    for _ in range(draws):
        fake = []
        for g in groups:   # the same time, the same side, the same number
            pool = g["sel"] + g["non"]
            pick = set(rng.sample(range(len(pool)), len(g["sel"])))
            fake.append({"day": g["day"], "sel": [pool[i] for i in sorted(pick)], "non": [x for i, x in enumerate(pool) if i not in pick]})
        wins += actual > _day_mean(_diffs(fake))
    lines = {"per_trade": _trade_mean(by), "per_day": actual,
             "per_trade_ex_top3": _trade_mean({d: v for d, v in by.items() if d not in worst_for_trades}),
             "per_day_ex_top3": _day_mean({d: v for d, v in by.items() if d not in worst_for_days}),
             "first_half_per_trade": _trade_mean(first), "first_half_per_day": _day_mean(first),
             "second_half_per_trade": _trade_mean(second), "second_half_per_day": _day_mean(second)}
    failed = [k for k, v in lines.items() if v is None or not v > 0]
    share = wins / draws
    if share < PASS_SHARE:
        failed.append("random_share")
    return dict(out, **lines, p_day=day_test(by), holds_at_double_cost=None if out["selected_net_mean_cost2"] is None
                else out["selected_net_mean_cost2"] > 0, random_share=share, failed=failed, verdict="合格" if not failed else "不合格")


def _file_sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def lock(target: Path, files: list, *, now: datetime) -> dict:
    """Fix the rules and the tools before the count starts. An existing lock is never overwritten."""
    doc = {"schema": "BRAIN-SELECTION-LOCK-v1", "locked_at": now.astimezone(JST).isoformat(), "files": {Path(f).name: _file_sha(f) for f in files},
           "counts_days_after": now.astimezone(JST).date().isoformat()}
    with open(target, "x", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    return doc


def locked_judge(target: Path, files: list, rows: list) -> dict:
    """judge() only with an unchanged lock, and only on the days after it."""
    try:
        doc = json.loads(Path(target).read_text(encoding="utf-8"))
        same = doc["files"] == {Path(f).name: _file_sha(f) for f in files} and RULES_FILE in doc["files"] and Path(__file__).name in doc["files"]
        after = _time(doc["locked_at"]).date().isoformat()
    except (OSError, ValueError, KeyError, AttributeError):
        return {"verdict": "計算しない", "why": "決まりの固定が無い"}
    if not same:
        return {"verdict": "計算しない", "why": "固定した後に決まりか道具が変わった"}
    c = compare([r for r in rows if r["day"] > after])
    return dict(judge(c["groups"]), left_out=c["left_out"], unknown=c["unknown"], counted_after=after, tie_groups=len(c["tie_groups"]),
                small_groups=len(c["small_groups"]))


def save(result: dict, out: Path, records: Path) -> Path:
    """Never inside the cockpit's records."""
    out, records = Path(out).resolve(), Path(records).resolve()
    if out == records or records in out.parents:
        raise ValueError("OUTPUT_INSIDE_RECORDS")
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "outcomes.jsonl", "x", encoding="utf-8", newline="\n") as f:
        for r in result["rows"]:
            f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
    (out / "refused.json").write_text(json.dumps(result["refused"], ensure_ascii=False), encoding="utf-8")
    return out / "outcomes.jsonl"
