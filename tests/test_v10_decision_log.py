"""BRAIN-DATA-005: the decision record and its after-close outcomes (synthetic data only; no orders).

A1..A8 are the acceptance lines of 03_検収基準; R1..R3 the points the OWNER added on 2026-12-18 16:56 JST.
"""
import copy
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from scripts import brain_decision_outcome as oc
from scripts import v10_brain_core as brain
from scripts import v10_decision_log as dl
from scripts import v10_positions_live as pos
from scripts import v10_signal_ev_table as ev

ROOT = Path(__file__).resolve().parents[1]
JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 21, 9, 30, 2, 500000, tzinfo=JST)
SHORT = dict(signal="空売りサイン", strategy="OR15戻り")


def BIG(_path):
    return 10 ** 12


def row(i, signal="監視", strategy="条件待ち", *, price=1000.0, fresh=True, ratio=3.0, entry=True, market="地合い弱い", bar="2026-12-21 09:29"):
    side = {"買いサイン": 1, "空売りサイン": -1}.get(signal, 0)
    r = {"ticker": f"{1000 + i}.T", "name": f"作り物{i}", "sector": "作り物", "price": price, "bid": price - 1, "ask": price + 1, "bid_qty": 100,
         "ask_qty": 200, "vwap": price, "volume": 50000, "volume_burst": 1.2, "open_price": price * 0.99, "reference_price": price,
         "source_timestamp_at": "2026-12-21T09:30:00+09:00", "aggregate_row_fresh": fresh, "sector_breadth_pct": 40, "change_pct": 0.5,
         "under_ratio": 0.5, "flow_bias": 0, "signal": signal, "strategy": strategy, "signal_bar_time": bar, "credit_ratio": ratio,
         "market_state": market, "entry_price": None, "stop_price": None, "target1": None}
    if side and entry:
        r.update(entry_price=price, stop_price=price * (1 - side * 0.005), target1=price * (1 + side * 0.005))
    return r


def live_of(rows, at="2026-12-21 09:30:01", **kw):
    return dict({"updated_at": at, "valid": len(rows), "stale": False, "market_state": "地合い弱い", "breadth_pct": 40, "missing_rows": [],
                 "all_targets": rows}, **kw)


def rich(n=100):
    """Every kind of row at once (9:30, weak market: the shorts are rule R2, the unknown buys rule R1 = record only)."""
    kinds = [SHORT] * 6 + [dict(SHORT, fresh=False), dict(SHORT, ratio=0.5), dict(SHORT, entry=False),
                           dict(signal="買いサイン", strategy="OR15押し目"), dict(signal="買いサイン", strategy="VWAP反発"),
                           dict(signal="買いサイン", strategy="知らない型")]
    return [row(i, **(kinds[i] if i < len(kinds) else {})) for i in range(n)]


def shorts(k, **kw):
    return live_of([row(i, **SHORT) if i < k else row(i) for i in range(100)], **kw)


def stamp(now):
    return now.strftime("%Y-%m-%d %H:%M:%S")


def tables(folder, last="2026-12-18"):
    days = ["2026-12-01"] * 19 + [last]
    (folder / "signal_ev_table_v1.json").write_text(json.dumps(
        {"schema_version": ev.SCHEMA, "real_submit_allowed": False, "generated_at": "2026-12-18T06:35:00+00:00", "days": days,
         "by_strategy": {"OR15押し目|買いサイン": {"n": 100, "ev_pct": -0.1, "status": "OK"},
                         "VWAP反発|買いサイン": {"n": 100, "ev_pct": 0.3, "status": "OK"}},
         "by_strategy_ticker": {}}, ensure_ascii=False), encoding="utf-8")
    (folder / "rule_shadow_v1.json").write_text(json.dumps(
        {"schema_version": ev.RULES_SCHEMA, "real_submit_allowed": False, "generated_at": "2026-12-18T06:35:00+00:00", "days": days,
         "forward_from": "2026-10-22", "rules": ev.RULES, "forward": {"R2": {"n": 300, "ev_pct": 0.07}}}, ensure_ascii=False), encoding="utf-8")


class Base(unittest.TestCase):
    def folder(self):
        d = Path(tempfile.mkdtemp(prefix="v10-declog-"))
        self.addCleanup(shutil.rmtree, d, True)
        tables(d)
        return d

    def switch(self, folder, **kw):
        (folder / dl.CONFIG_FILE).write_text(json.dumps(dict({"schema": dl.CONFIG_SCHEMA, "enabled": True}, **kw)), encoding="utf-8")

    def decide(self, folder, live, now=NOW, log=None):
        trace = {}
        view = brain.write_pick(folder, live, now=now, logged=set(), logged_rules=set(), trace=trace)
        return trace, view, (log.record(trace, live, view, now=now) if log else None)

    def doc(self, live=None, now=NOW, folder=None):
        live = live or live_of(rich())
        trace, view, _ = self.decide(folder or self.folder(), live, now)
        return dl.build(trace, live, view, now=now, core_pin="x" * 40), view


class A1SameOutput(Base):
    def test_view_is_the_same_with_and_without_the_trace(self):
        rng, d, states = random.Random(5), self.folder(), set()
        t = json.loads((d / "signal_ev_table_v1.json").read_text(encoding="utf-8"))
        s = json.loads((d / "rule_shadow_v1.json").read_text(encoding="utf-8"))
        for _ in range(150):
            rows = [row(i, **rng.choice([{}, dict(SHORT, ratio=rng.choice([None, 0.4, 2]), fresh=rng.random() > .2),
                                         dict(signal="買いサイン", strategy=rng.choice(["OR15押し目", "VWAP反発"]), entry=rng.random() > .2)]))
                    for i in range(100)]
            now = NOW.replace(hour=rng.choice([9, 10, 13]))
            live = live_of(rows, at=stamp(now - timedelta(seconds=rng.choice([1, 1, 90]))))
            before = copy.deepcopy(live)
            a = brain.pick(live, ev_table=t, rule_shadow=s, now=now)
            b = brain.pick(live, ev_table=t, rule_shadow=s, now=now, trace={})
            self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True))
            self.assertEqual(live, before)
            states.add(a["state"])
        self.assertTrue({"PICK", "NOT_LIVE"} <= states)

    def observer(self):
        spec = importlib.util.spec_from_file_location("obs_declog", ROOT / "scripts" / "ai_brain_observer.py")
        obs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(obs)
        return obs

    def test_observer_on_off_writes_the_same_files(self):
        obs = self.observer()
        for name, pin in (obs.BRAIN_CORE_MODULE, obs.DECISION_LOG_MODULE):
            self.assertEqual(obs.git_blob_sha1((ROOT / "scripts" / (name + ".py")).read_bytes()), pin)
        got = {}
        for on in (False, True):
            d, state = self.folder(), {}
            if on:
                self.switch(d)
            path = d / "live_ms2.json"
            for k in range(6):
                now, rows = NOW + timedelta(seconds=6 * k), rich()
                if k >= 3:
                    rows[20] = row(20, **SHORT)
                path.write_text(json.dumps(live_of(rows, at=stamp(now - timedelta(seconds=1))), ensure_ascii=False), encoding="utf-8")
                self.assertEqual(obs.brain_core_pass(state, path, now=now)["brain_core"], "PICK")
            day = d / "records" / "2026-12-21"
            got[on] = {f: (p / f).read_bytes() for p, f in ((d, "brain_pick_v1.json"), (day, "brain_picks.csv"), (day, "brain_rule_signals.csv"))}
            self.assertEqual((day / dl.DATA_FILE).is_file(), on)
            if on:
                docs, broken = dl.read_day(day)
                self.assertEqual((len(docs), broken), (6, 0))
        self.assertEqual(got[False], got[True])

    def test_observer_goes_on_when_the_writer_is_not_the_pinned_one(self):
        obs, d = self.observer(), self.folder()
        self.switch(d)
        obs.DECISION_LOG_MODULE = ("v10_decision_log", "0" * 40)
        (d / "live_ms2.json").write_text(json.dumps(live_of(rich()), ensure_ascii=False), encoding="utf-8")
        self.assertEqual(obs.brain_core_pass({}, d / "live_ms2.json", now=NOW)["brain_core"], "PICK")
        self.assertFalse((d / "records" / "2026-12-21" / dl.DATA_FILE).exists())


class A2Counts(Base):
    def test_every_row_has_one_reason(self):
        live = live_of(rich(98), missing_rows=[{"ticker": "9998.T", "reason": "PRICE_MISSING"}, {"ticker": "9999.T", "reason": "PRICE_MISSING"}])
        doc, view = self.doc(live)
        rows, n = dl.rows_of(doc), {}
        self.assertEqual((len(rows) + len(doc["missing_tickers"]), doc["complete"]), (100, False))
        for r in rows:
            n[r["reason_code"]] = n.get(r["reason_code"], 0) + 1
        self.assertEqual(n, {"SELECTED": 3, "OUTSIDE_TOP3": 3, "BELOW_MIN_SCORE": 1, "STALE_ROW": 1, "SQUEEZE_RISK": 1, "NO_ENTRY": 1,
                             "RECORD_ONLY_RULE": 2, "NO_SIGNAL": 86})
        self.assertEqual(len(view["picks"]), 3)

    def test_missing_values_are_named_and_never_filled(self):
        rows = rich()
        rows[50].update(bid=0, vwap=0, bid_qty=0, under_ratio=None)
        del rows[50]["sector_breadth_pct"]
        r = dl.rows_of(self.doc(live_of(rows))[0])[50]
        self.assertEqual((r["bid"], r["vwap"], r["bid_qty"], r["under_ratio"]), (None, None, 0, None))
        self.assertEqual(r["missing"], {"bid": "ZERO_MEANS_UNREAD", "vwap": "ZERO_MEANS_UNREAD", "bid_qty": "ZERO_OR_UNREAD",
                                        "sector_breadth_pct": "NO_FIELD", "under_ratio": "NOT_PROVIDED"})

    def test_a_pass_that_could_not_decide_is_kept_with_its_reason(self):
        doc, _ = self.doc(live_of(rich(), at="2026-12-21 09:20:00", stale=True))
        self.assertEqual((doc["kind"], doc["not_live_reason"], doc["rows"]), ("NOT_LIVE", ["STALE_FLAG", "LIVE_AGE"], []))


class A3Replay(Base):
    def test_ranking_is_rebuilt_from_the_record_alone(self):
        rng, folder, seen, scores = random.Random(9), self.folder(), 0, 0
        for _ in range(200):
            rows = [row(i, **rng.choice([{}, {}, dict(SHORT, ratio=rng.choice([None, 0.4, 2]), fresh=rng.random() > .3, entry=rng.random() > .2),
                                         dict(signal="買いサイン", strategy=rng.choice(["OR15押し目", "VWAP反発", "知らない型"]))])) for i in range(100)]
            if rng.random() < .5:
                rows = [r if r["signal"] == "監視" or rng.random() < .05 else row(i) for i, r in enumerate(rows)]
            now = NOW.replace(hour=rng.choice([9, 13]))
            doc, view = self.doc(live_of(rows, at=stamp(now)), now, folder)
            doc = json.loads(json.dumps(doc))
            want = [p["ticker"] for p in view["picks"]]
            self.assertEqual(dl.replay_ranking(doc), want)
            marked = sorted((r for r in dl.rows_of(doc) if r["selected"]), key=lambda r: r["rank"])
            self.assertEqual([r["ticker"] for r in marked], want)
            seen += bool(want)
            scores += len({p["score_pct"] for p in view["picks"]}) > 1
        self.assertGreater(seen, 100)
        print("A3: decisions with a pick", seen, "with different scores inside the picks", scores)

    def test_ties_are_marked(self):
        doc, _ = self.doc(shorts(5))
        rows = dl.rows_of(doc)
        self.assertEqual([r["tie_group"] for r in rows[:6]], [1] * 5 + [None])
        self.assertEqual([r["rank"] for r in rows[:4]], [1, 2, 3, None])   # the order of the list decided
        self.assertTrue(oc.tie_at_cut(doc))


class A4LookAhead(Base):
    def test_future_values_are_refused(self):
        self.assertEqual(oc.violations(self.doc()[0]), [])
        rows = rich()
        rows[0]["source_timestamp_at"] = "2026-12-21T09:30:03+09:00"
        self.assertEqual(oc.violations(self.doc(live_of(rows))[0]), ["SOURCE_AFTER_DECISION:1000.T"])
        self.assertEqual(oc.violations(self.doc(live_of(rich(), at="2026-12-21 09:30:04"))[0]), ["LIVE_TIME_AFTER_DECISION"])
        for last in ("2026-12-21", "2026-12-22"):
            d = self.folder()
            tables(d, last=last)
            doc = self.doc(folder=d)[0]
            self.assertEqual(oc.violations(doc), ["EV_TABLE_NOT_BEFORE_TODAY", "RULE_SHADOW_NOT_BEFORE_TODAY"])
            got = oc.outcomes([doc], {}, ev)
            self.assertEqual((got["rows"], len(got["refused"])), ([], 1))

    def test_entry_is_after_the_decision(self):
        ticks = {"1000.T": [("09:29:59", 0, 900.0), ("09:30:02", 1, 901.0), ("09:30:07", 2, 902.0), ("09:30:08", 3, 1000.0), ("10:00:00", 4, 990.0)]}
        got = oc.Tape(ticks).p2("1000.T", -1, 9 * 3600 + 1802.5, lambda *a: 0.0)
        self.assertEqual((got["state"], got["entry_time"], got["entry_price"], got["exit_time"]), ("FILLED_CLOSED", "09:30:08", 1000.0, "10:00:00"))
        self.assertAlmostEqual(got["net_pct"], 1.0)


class A5Twice(Base):
    def log(self, d, **kw):
        self.switch(d)
        return dl.DecisionLog(d, core_pin="x" * 40, free_bytes=BIG, **kw)

    def test_same_moment_once_also_after_a_restart(self):
        d = self.folder()
        log, live = self.log(d), live_of(rich())
        self.assertEqual([self.decide(d, live, NOW + timedelta(seconds=k), log)[2] for k in (0, 1, 2)], ["WRITTEN", "SAME", "SAME"])
        again = self.log(d)
        self.assertEqual(self.decide(d, live, NOW + timedelta(seconds=3), again)[2], "SAME")
        self.assertEqual(self.decide(d, live_of(rich(), at="2026-12-21 09:30:06"), NOW + timedelta(seconds=5), again)[2], "WRITTEN")
        docs, broken = dl.read_day(d / "records" / "2026-12-21")
        self.assertEqual((len(docs), len({x["decision_id"] for x in docs}), broken), (2, 2, 0))

    def test_quiet_market_once_a_minute_and_only_in_the_session(self):
        d = self.folder()
        log, got = self.log(d), []
        for k in range(0, 130, 10):
            now = NOW + timedelta(seconds=k)
            got.append(self.decide(d, shorts(0, at=stamp(now)), now, log)[2])
        self.assertEqual([i * 10 for i, x in enumerate(got) if x == "WRITTEN"], [0, 60, 120])
        for off in (NOW.replace(hour=8, minute=59), NOW.replace(hour=15), NOW.replace(day=20)):
            self.assertEqual(self.decide(d, live_of(rich()), off, log)[2], "OFF")

    def test_a_cut_at_any_byte_keeps_what_was_written(self):
        d = self.folder()
        log, day = self.log(d), d / "records" / "2026-12-21"
        for k in range(3):
            now = NOW + timedelta(seconds=6 * k)
            self.decide(d, live_of(rich(), at=stamp(now)), now, log)
        data, index = (day / dl.DATA_FILE).read_bytes(), (day / dl.INDEX_FILE).read_bytes()
        line3 = index.rstrip(b"\n").rfind(b"\n") + 1
        start3 = list(dl.read_index(day))[2]["offset"]
        later = NOW + timedelta(seconds=60)
        for a, b in [(len(data), n) for n in range(line3, len(index), 7)] + [(n, line3) for n in range(start3, len(data), 101)]:
            (day / dl.DATA_FILE).write_bytes(data[:a])
            (day / dl.INDEX_FILE).write_bytes(index[:b])
            docs, broken = dl.read_day(day)
            self.assertEqual((len(docs), broken), (2, 0), (a, b))
            self.assertEqual(self.decide(d, live_of(rich(), at=stamp(later)), later, self.log(d))[2], "WRITTEN")
            docs, broken = dl.read_day(day)
            self.assertEqual((len(docs), broken), (3, 0), (a, b))

    def test_killed_in_the_middle(self):
        d = self.folder()
        self.switch(d)
        code = ("import sys\nsys.path.insert(0," + repr(str(ROOT)) + ")\nfrom tests.test_v10_decision_log import *\n"
                "d=Path(" + repr(str(d)) + ");log=dl.DecisionLog(d,core_pin='x'*40,free_bytes=BIG);b=Base()\nfor k in range(100000):\n"
                "    now=NOW+timedelta(milliseconds=50*k)\n    r=rich();r[60]['volume']=k+1\n"
                "    b.decide(d,live_of(r,at=stamp(now)),now,log)\n    print(k,flush=True)\n")
        p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        for line in p.stdout:
            if int(line) >= 12:
                break
        p.kill()
        p.stdout.close()
        p.wait()
        docs, broken = dl.read_day(d / "records" / "2026-12-21")
        self.assertGreaterEqual(len(docs), 13)
        self.assertEqual(broken, 0)

    def test_changed_bytes_are_seen(self):
        d = self.folder()
        self.decide(d, live_of(rich()), NOW, self.log(d))
        f = d / "records" / "2026-12-21" / dl.DATA_FILE
        raw = bytearray(f.read_bytes())
        raw[len(raw) // 2] ^= 1
        f.write_bytes(bytes(raw))
        self.assertEqual(dl.read_day(f.parent), ([], 1))


class A6Unknown(Base):
    def states(self, ticks, at="09:30:02"):
        return oc.Tape(ticks).p2("A.T", 1, oc.sec(at), lambda *a: 0.0)["state"]

    def test_p2_states(self):
        other = [(f"{h:02d}:{m:02d}:{s:02d}", 0, 500.0) for h in (9, 10, 13) for m in range(60) for s in (0, 30)]
        self.assertEqual(self.states({"B.T": other}), "UNKNOWN_NO_FILL")
        self.assertEqual(self.states({"B.T": [("14:00:00", 0, 1.0)]}), "UNKNOWN_GAP")
        self.assertEqual(self.states({"A.T": [("09:30:08", 0, 1.0)], "B.T": other}), "UNKNOWN_EXIT")
        self.assertEqual(self.states({"A.T": [("09:30:08", 0, 1.0), ("09:50:00", 1, 2.0)], "B.T": other}), "UNKNOWN_EXIT")
        self.assertEqual(self.states({"A.T": [("09:30:08", 0, 1.0), ("09:50:00", 1, 2.0)]}), "UNKNOWN_GAP")
        self.assertEqual(self.states({"A.T": [("09:30:08", 0, 1.0), ("09:59:00", 1, 2.0)]}), "FILLED_CLOSED")
        self.assertEqual(self.states({}, at="15:21:00"), "NOT_APPLICABLE")
        self.assertEqual(self.states({"A.T": [("15:00:08", 0, 1.0)]}, at="15:00:02"), "NOT_APPLICABLE")

    def test_lunch_is_not_counted(self):
        t = {"A.T": [("11:20:00", 0, 100.0), ("11:29:59", 1, 101.0), ("12:30:05", 2, 102.0), ("12:49:30", 3, 103.0), ("12:51:00", 4, 999.0)]}
        got = oc.Tape(t).p2("A.T", 1, oc.sec("11:19:50"), lambda *a: 0.0)
        self.assertEqual((got["entry_time"], got["exit_time"]), ("11:20:00", "12:49:30"))

    def test_p1_states(self):
        doc, _ = self.doc()
        r = dl.rows_of(doc)[0]   # a short: entry 1000, rule R2, at most 60 minutes
        self.assertEqual(r["rule"], "R2")

        def st(ticks):
            return oc.Tape(ticks).p1(r, doc, ev)
        after = {"B.T": [("10:30:30", 0, 1.0)]}
        self.assertEqual(st({"1000.T": [("09:31:00", 0, 1005.0), ("09:40:00", 1, 1006.0)]})["state"], "NOT_FILLED")
        self.assertEqual(st({"B.T": [("09:40:00", 0, 1.0)]})["state"], "UNKNOWN_NO_FILL")
        self.assertEqual(st({})["state"], "UNKNOWN_GAP")
        self.assertEqual(st(dict(after, **{"1000.T": [("09:31:00", 0, 999.0)]}))["state"], "UNKNOWN_EXIT")
        self.assertEqual(st(dict(after, **{"1000.T": [("09:31:00", 0, 999.0), ("09:40:00", 1, 998.0)]}))["state"], "UNKNOWN_EXIT")
        path = [("09:31:00", 0, 1000.0), ("09:40:00", 1, 980.0)]
        done = st({"1000.T": path})
        self.assertEqual((done["state"], done["exit"]), ("FILLED_CLOSED", "TARGET"))
        same = ev.replay({"signal": r["signal"], "entry": 1000, "stop": 1005, "target1": 995, "ticker": "1000.T",
                          "captured_at": "2026-12-21 09:30:02", "signal_bar": "2026-12-21 09:29"}, path,
                         target_mult=3.0, stop_mult=2.0, max_hold_minutes=60)
        self.assertEqual(done["net_pct"], same["return_pct"])   # the cockpit's own cost and exits

    def test_unknown_has_no_result_and_is_counted_by_group(self):
        got = oc.outcomes([self.doc()[0]], {"B.T": [("09:30:10", 0, 1.0)]}, ev)
        self.assertEqual(len(got["rows"]), 100)
        self.assertTrue(all(r["p2"]["state"] == "UNKNOWN_NO_FILL" and "net_pct" not in r["p2"] for r in got["rows"]))
        self.assertEqual({r["lane"] for r in got["rows"] if r["group"] == "SELECTED"}, {"SHADOW"})
        self.assertEqual({(r["lane"], r["counterfactual"]) for r in got["rows"] if r["group"] != "SELECTED"}, {("BACKTEST", True)})
        c = oc.compare(got["rows"])
        self.assertEqual(c["groups"], [])
        self.assertEqual(c["unknown"], {"SELECTED": {"n": 3, "unknown": 3}, "NON_SELECTED": {"n": 4, "unknown": 4}})


class A7NeverStops(Base):
    def run_once(self, d, log, k=0):
        now = NOW + timedelta(seconds=6 * k)
        _, view, got = self.decide(d, live_of(rich(), at=stamp(now)), now, log)
        self.assertEqual(view["state"], "PICK")
        return got

    def test_off_by_default_and_on_any_broken_switch(self):
        d = self.folder()
        self.assertEqual(self.run_once(d, dl.DecisionLog(d, core_pin="x")), "OFF")
        for text in ("", "{", "[]", "null", '{"enabled": true}', json.dumps({"schema": dl.CONFIG_SCHEMA, "enabled": "true"}),
                     json.dumps({"schema": dl.CONFIG_SCHEMA, "enabled": 1}), json.dumps({"schema": dl.CONFIG_SCHEMA, "enabled": False})):
            (d / dl.CONFIG_FILE).write_text(text, encoding="utf-8")
            self.assertEqual(self.run_once(d, dl.DecisionLog(d, core_pin="x")), "OFF", text)
        self.assertFalse((d / "records" / "2026-12-21" / dl.DATA_FILE).exists())

    def test_write_errors_and_low_disk(self):
        d = self.folder()
        self.switch(d)
        log = dl.DecisionLog(d, core_pin="x", free_bytes=BIG)
        with mock.patch.object(dl.DecisionLog, "_append", side_effect=OSError("disk full")):
            self.assertEqual([self.run_once(d, log, k) for k in range(6)], ["ERROR:OSError"] * 4 + ["STOPPED:ERRORS_OSError"] * 2)
        self.assertEqual(json.loads((d / dl.STATUS_FILE).read_text(encoding="utf-8"))["reason"], "ERRORS_OSError")
        low = dl.DecisionLog(d, core_pin="x", free_bytes=lambda p: 20 * 1024 ** 3 - 1)
        self.assertEqual(self.run_once(d, low), "STOPPED:DISK_LOW")

    def test_slow_disk(self):
        for ms, want in ((201, ["WRITTEN"] * 4 + ["STOPPED:SLOW_WRITES"] * 2), (199, ["WRITTEN"] * 6)):
            t = iter([x for k in range(9) for x in (k, k + ms / 1000)])
            e = self.folder()
            self.switch(e)
            slow = dl.DecisionLog(e, core_pin="x", free_bytes=BIG, clock=lambda: next(t))
            self.assertEqual([self.run_once(e, slow, k) for k in range(6)], want)

    def test_a_failure_inside_the_trace_does_not_change_the_pick(self):
        d = self.folder()
        self.switch(d)
        log = dl.DecisionLog(d, core_pin="x", free_bytes=BIG)
        good = brain.write_pick(d, live_of(rich()), now=NOW, logged=set())
        with mock.patch.object(brain, "_trace_checks", side_effect=RuntimeError("x")):
            _, view, got = self.decide(d, live_of(rich()), NOW, log)
        self.assertEqual(got, "ERROR:ValueError")
        self.assertEqual(view["picks"], good["picks"])

    def test_a_value_json_cannot_hold_is_an_error_not_a_stop(self):
        d, rows = self.folder(), rich()
        self.switch(d)
        rows[40]["volume_burst"] = float("nan")
        self.assertEqual(self.decide(d, live_of(rows), NOW, dl.DecisionLog(d, core_pin="x", free_bytes=BIG))[2], "ERROR:ValueError")


class A8Boundaries(Base):
    def test_no_order_voice_screen_or_account_path(self):
        for name in ("v10_decision_log.py", "brain_decision_outcome.py"):
            text = (ROOT / "scripts" / name).read_text(encoding="utf-8").lower()
            for word in ("real_positions", "position_list", "subprocess", "socket", "urllib", "requests", "win32", "speech", "owner_live_order",
                         "real_submit_allowed\": true", "start-process"):
                self.assertNotIn(word, text, name)
        for path in ("index.html", "trade_control.js", "ms2_live/MS2_RSS_100_Collector.ps1", "downloads/AI_COCKPIT_GATEWAY_V10.ps1"):
            self.assertNotIn("brain_decision", (ROOT / path).read_text(encoding="utf-8-sig"))

    def test_outcomes_never_go_into_the_records(self):
        d, empty = self.folder(), {"rows": [], "refused": []}
        for out in (d / "records", d / "records" / "2026-12-21" / "x"):
            with self.assertRaises(ValueError):
                oc.save(empty, out, d / "records")
        self.assertTrue(oc.save(empty, d / "out", d / "records").is_file())


class R1AfterClose(Base):
    """Spread and relative volume: nothing after the decision, and the volume's base is the days before."""

    def records(self, past_days, today_rows=()):
        d = Path(tempfile.mkdtemp(prefix="v10-declog-vol-"))
        self.addCleanup(shutil.rmtree, d, True)
        for day, rows in list(past_days) + [("2026-12-21", today_rows), ("2026-12-22", [("09:30:00", 10 ** 9)])]:
            (d / day).mkdir()
            (d / day / "market_snapshots.csv").write_text("captured_at,ticker,volume\n" + "".join(f"{day} {t},A.T,{v}\n" for t, v in rows),
                                                          encoding="utf-8-sig")
        return d

    def days(self, n):
        """The last n exchange days before 2026-12-21."""
        back = [(datetime(2026, 12, 20) - timedelta(days=k)).strftime("%Y-%m-%d") for k in range(90)]
        return sorted([x for x in back if not pos._no_market(x)][:n])

    def relative(self, records, volume=200.0):
        return oc.Volumes(records, "2026-12-21", no_market=pos._no_market).relative("A.T", oc.sec("09:30:02"), volume)

    def test_base_is_the_days_before_at_the_same_time(self):
        past = [(x, [("09:29:50", 100 + k), ("09:30:10", 10 ** 8)]) for k, x in enumerate(self.days(25))]
        records = self.records(past, [("09:29:50", 10 ** 8)])
        self.assertEqual(oc.Volumes(records, "2026-12-21", no_market=pos._no_market).opened, self.days(25)[-20:])
        got = self.relative(records, 229.0)
        self.assertEqual((got["days"], got["value"]), (20, 2.0))   # median of 105..124 = 114.5; later values never used

    def test_today_and_later_days_change_nothing(self):
        past = [(x, [("09:29:50", 100)]) for x in self.days(12)]
        a = self.relative(self.records(past, []))
        b = self.relative(self.records(past, [("09:29:50", 1), ("10:00:00", 10 ** 9)]))
        self.assertEqual((a, a["value"]), (b, 2.0))

    def test_weekends_and_holidays_are_not_days(self):
        past = [(x, [("09:29:50", 100)]) for x in self.days(12)]
        off = [(x, [("09:29:50", 10 ** 7)]) for x in ("2026-11-21", "2026-11-22", "2026-11-23", "2026-12-12", "2026-12-13", "2026-12-19", "2026-12-20")]
        records = self.records(past + [x for x in off if x[0] not in self.days(12)])
        self.assertEqual(oc.Volumes(records, "2026-12-21", no_market=pos._no_market).opened, self.days(12))
        self.assertEqual(self.relative(records)["value"], 2.0)

    def test_the_day_before_s_total_at_the_open_is_not_used(self):
        past = [(x, [("09:29:50", 10 ** 7), ("09:31:00", 50), ("15:00:00", 900)]) for x in self.days(12)]
        self.assertEqual(self.relative(self.records(past))["why"], "FEWER_THAN_10_DAYS")

    def test_too_few_or_too_old(self):
        self.assertEqual(self.relative(self.records([(x, [("09:29:50", 100)]) for x in self.days(9)]))["why"], "FEWER_THAN_10_DAYS")
        self.assertIsNone(self.relative(self.records([(x, [("09:27:50", 100)]) for x in self.days(12)]))["value"])

    def test_spread(self):
        r = {"source_timestamp_at": "2026-12-21T09:30:00+09:00", "bid": 999.0, "ask": 1001.0}
        self.assertAlmostEqual(oc.spread(r, NOW)["value"], 0.2)
        self.assertEqual(oc.spread(dict(r, source_timestamp_at="2026-12-21T09:30:03+09:00"), NOW)["why"], "QUOTE_AFTER_DECISION")
        self.assertEqual(oc.spread(dict(r, source_timestamp_at=None), NOW)["why"], "NO_QUOTE_TIME")
        self.assertEqual(oc.spread(dict(r, bid=None), NOW)["why"], "NO_QUOTE")


def groups(diff, days=40, per=3, spread=0.1, seed=1):
    """diff(day index) = how much better the selected one is."""
    rng, out = random.Random(seed), []
    for d in range(days):
        day = (datetime(2027, 1, 4) + timedelta(days=d)).strftime("%Y-%m-%d")
        for k in range(per):
            base = rng.gauss(0, 1)
            out.append({"decision_id": f"{day}-{k}", "day": day, "side": 1, "same_method": True, "sel": [base + diff(d) + rng.gauss(0, spread)],
                        "non": [base + rng.gauss(0, spread) for _ in range(5)]})
    return out


class R2PassLines(Base):
    def test_real_skill_passes(self):
        got = oc.judge(groups(lambda d: 0.3), draws=300)
        self.assertEqual((got["verdict"], got["failed"], got["days"], got["times"]), ("合格", [], 40, 120))

    def test_three_good_days_do_not_pass(self):
        got = oc.judge(groups(lambda d: 30.0 if d in (5, 25, 30) else -0.1), draws=300)
        self.assertGreater(got["per_trade"], 0)
        self.assertGreater(got["per_day"], 0)
        self.assertEqual(got["verdict"], "不合格")
        self.assertTrue({"per_trade_ex_top3", "per_day_ex_top3"} <= set(got["failed"]))

    def test_both_means_are_needed(self):
        g = groups(lambda d: 0.2)
        for x in g:   # one crowded day with many losers: good per day, bad per trade
            if x["day"] == "2027-01-10":
                x["sel"] = [x["sel"][0] - 5] * 60
        got = oc.judge(g, draws=50)
        self.assertGreater(got["per_day"], 0)
        self.assertLess(got["per_trade"], 0)
        self.assertEqual(got["verdict"], "不合格")
        self.assertIn("per_trade", got["failed"])
        self.assertNotIn("per_day", got["failed"])

    def test_one_good_half_does_not_pass(self):
        self.assertIn("second_half_per_day", oc.judge(groups(lambda d: 1.0 if d < 20 else -0.1), draws=50)["failed"])

    def test_not_enough_shows_no_figure(self):
        for g in (groups(lambda d: 1, days=29, per=5), groups(lambda d: 1, days=33, per=3)):
            got = oc.judge(g)
            self.assertEqual(got["verdict"], "判定できない")
            self.assertNotIn("per_day", got)

    def test_lock(self):
        d = self.folder()
        rules, tool, target = d / oc.RULES_FILE, ROOT / "scripts" / "brain_decision_outcome.py", d / "lock.json"
        rules.write_text("決まり", encoding="utf-8")
        self.assertEqual(oc.locked_judge(target, [rules, tool], [])["verdict"], "計算しない")
        oc.lock(target, [rules, tool], now=datetime(2027, 1, 8, 16, 0, tzinfo=JST))
        with self.assertRaises(FileExistsError):
            oc.lock(target, [rules, tool], now=NOW)
        rows = [{"decision_id": g["decision_id"], "day": g["day"], "group": grp, "side": 1, "rule": "R", "strategy": "S", "candidates": 6,
                 "tie_at_cut": False, "p2": {"state": "FILLED_CLOSED", "net_pct": v}}
                for g in groups(lambda x: 0.3) for grp, vals in (("SELECTED", g["sel"]), ("NON_SELECTED", g["non"])) for v in vals]
        got = oc.locked_judge(target, [rules, tool], rows)
        self.assertEqual((got["days"], got["counted_after"]), (35, "2027-01-08"))   # the lock's own day and before are left out
        rules.write_text("決まりを変えた", encoding="utf-8")
        self.assertEqual(oc.locked_judge(target, [rules, tool], rows)["verdict"], "計算しない")


class R3Random(Base):
    def test_draws_stay_inside_the_time(self):
        # inside a time every stock has the same result: only a draw across times could ever make a difference
        g = [{"decision_id": f"{m}-{d}-{k}", "day": f"2027-{m}-{d:02d}", "side": 1, "same_method": True, "sel": [v] * 2, "non": [v] * 4}
             for m in ("02", "03") for d in range(1, 29) for k, v in enumerate((10.0, -10.0, 5.0, 0.0))]
        got = oc.judge(g, draws=50)
        self.assertEqual((got["per_day"], got["random_share"], got["verdict"]), (0.0, 0.0, "不合格"))

    def test_same_number_is_drawn(self):
        sizes, real = set(), random.Random.sample

        def spy(self, pop, k):
            sizes.add((len(pop), k))
            return real(self, pop, k)
        with mock.patch.object(random.Random, "sample", spy):
            oc.judge([dict(x, sel=x["sel"] * 2) for x in groups(lambda d: 0.1)], draws=2)
        self.assertEqual(sizes, {(7, 2)})

    def test_no_skill_rarely_passes(self):
        wins = sum(oc.judge(groups(lambda d: 0.0, seed=100 + s), draws=100)["verdict"] == "合格" for s in range(60))
        print("R3: no skill, passed", wins, "of 60")
        self.assertLessEqual(wins, 7)   # 5 % of 60 = 3 by the random line alone

    def test_ties_at_the_cut_and_small_sets_are_left_out(self):
        tied, few = self.doc(shorts(5))[0], self.doc(shorts(3, at="2026-12-21 09:30:00"))[0]
        ticks = {f"{1000 + i}.T": [("09:30:10", 0, 1000.0), ("10:00:00", 1, 990.0)] for i in range(100)}
        got = oc.compare([r for x in (tied, few) for r in oc.outcomes([x], ticks, ev)["rows"]])
        self.assertEqual((got["groups"], got["left_out"]["TIE_AT_CUT"], got["left_out"]["FEWER_THAN_4"]), ([], 1, 1))


class Events(Base):
    def test_the_same_candidates_later_are_not_a_new_sample(self):
        docs = []
        for k in range(4):
            rows, now = rich(), NOW + timedelta(seconds=6 * k)
            if k == 3:
                rows[20] = row(20, **SHORT)
            docs.append(self.doc(live_of(rows, at=stamp(now)), now)[0])
        self.assertEqual([d["decision_id"] for d in oc.events(docs)], [docs[0]["decision_id"], docs[3]["decision_id"]])


if __name__ == "__main__":
    unittest.main()
