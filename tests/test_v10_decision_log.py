"""BRAIN-DATA-005: the decision record and its after-close outcomes (synthetic data only; no orders).

A1..A8 are the acceptance lines of 03_検収基準; R1..R3 the points the OWNER added on 2026-12-18 16:56 JST.
"""
import copy
import csv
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
import threading
import time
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
         "under_ratio": 0.5, "flow_bias": 0, "buy_flow": 100, "sell_flow": 100,
         "raw_direction": {1: "BUY", -1: "SELL"}.get(side, ""), "special_quote": "なし", "signal": signal, "strategy": strategy, "signal_bar_time": bar, "credit_ratio": ratio,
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
    for f in ("signal_ev_table_v1.json", "rule_shadow_v1.json"):   # the pick shows this time: two folders made in different minutes must not differ
        os.utime(folder / f, (NOW.timestamp() - 3600,) * 2)


def logs(day):
    return [list(csv.DictReader((day / f).read_text(encoding="utf-8-sig").splitlines())) if (day / f).is_file() else []
            for f in ("brain_picks.csv", "brain_rule_signals.csv")]


class Base(unittest.TestCase):
    def folder(self):
        d = Path(tempfile.mkdtemp(prefix="v10-declog-"))
        self.addCleanup(shutil.rmtree, d, True)
        tables(d)
        return d

    def switch(self, folder, **kw):
        (folder / "records" / "2026-12-21").mkdir(parents=True, exist_ok=True)   # as the Collector does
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
            if on:
                self.assertTrue(state["decision_log"].drain())
            got[on] = {f: (p / f).read_bytes() for p, f in ((d, "brain_pick_v1.json"), (day, "brain_picks.csv"), (day, "brain_rule_signals.csv"))}
            self.assertEqual((day / dl.DATA_FILE).is_file(), on)
            if on:
                docs, broken = dl.read_day(day)
                self.assertEqual((len(docs), broken), (6, 0))
                picks, rules = logs(day)
                r = dl.reconcile(docs, picks, rules)
                self.assertEqual((r["pct"], r["lines"] > 5), (100.0, True))
        self.assertEqual(got[False], got[True])

    def test_odd_dates_in_an_input_do_not_change_the_pick(self):
        """The record reads the dates of the input files; a shape it does not know must not reach the Brain."""
        obs, got = self.observer(), {}
        for on in (False, True):
            d = self.folder()
            p = d / "signal_ev_table_v1.json"
            p.write_text(json.dumps(dict(json.loads(p.read_text(encoding="utf-8")), days={"a": 1}), ensure_ascii=False), encoding="utf-8")
            (d / "records" / "2026-12-21").mkdir(parents=True)
            if on:
                self.switch(d)
            (d / "live_ms2.json").write_text(json.dumps(live_of(rich()), ensure_ascii=False), encoding="utf-8")
            state = {}
            self.assertEqual(obs.brain_core_pass(state, d / "live_ms2.json", now=NOW)["brain_core"], "PICK")
            got[on] = (d / "brain_pick_v1.json").read_bytes()
        self.assertEqual(got[False], got[True])
        self.assertTrue(state["decision_log"].drain())
        doc = dl.read_day(d / "records" / "2026-12-21")[0][0]
        self.assertIn("EV_TABLE_DATES_UNREADABLE", oc.violations(doc))

    def test_on_but_not_recording_is_said_once(self):
        obs, d, state = self.observer(), self.folder(), {}
        self.switch(d)
        obs.DECISION_LOG_MODULE = ("v10_decision_log", "0" * 40)
        (d / "live_ms2.json").write_text(json.dumps(live_of(rich()), ensure_ascii=False), encoding="utf-8")
        with mock.patch("builtins.print") as said:
            for _ in range(3):
                obs.brain_core_pass(state, d / "live_ms2.json", now=NOW)
        self.assertEqual(sum('"decision_log": "BLOCKED:' in str(c) for c in said.call_args_list), 1)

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

    def test_a_number_the_collector_writes_for_nothing_is_marked(self):
        rows = rich()
        rows[50].update(volume_burst=0, flow_bias=0, buy_flow=0, sell_flow=0, under_ratio=50.0, over=0, under=0)
        rows[51].update(flow_bias=0, under_ratio=50.0, over=300, under=300)
        r = dl.rows_of(self.doc(live_of(rows))[0])
        self.assertEqual(r[50]["missing"], {"volume_burst": "ZERO_OR_UNREAD", "flow_bias": "ZERO_OR_UNREAD", "under_ratio": "DEFAULT_OR_UNREAD"})
        self.assertIsNone(r[51]["missing"])

    def test_a_pass_that_could_not_decide_is_kept_with_its_reason(self):
        doc, _ = self.doc(live_of(rich(), at="2026-12-21 09:20:00", stale=True))
        self.assertEqual((doc["kind"], doc["not_live_reason"], doc["rows"]), ("NOT_LIVE", ["STALE_FLAG", "LIVE_AGE"], []))


def stopped(i, side="BUY", signal=None, **kw):
    """A stock whose direction was there and whose signal the Collector's market line took away."""
    r = row(i, signal or {"BUY": "押し目・地合待ち", "SELL": "戻り・地合待ち"}[side], {"BUY": "OR15押し目", "SELL": "OR15戻り"}[side])
    return dict(r, raw_direction=side, entry_price=1001.0, stop_price=995.0, target1=1007.0, **kw)


class C1Market(Base):
    """OWNER 2026-12-18 18:09: the market row of every pass and the candidates the market line took away."""

    def test_the_counts(self):
        rows = [row(i) for i in range(100)]
        for r in rows[:50]:
            r["price"], r["change_pct"] = 1010.0, 1.0
        for r in rows[50:80]:
            r["price"], r["change_pct"] = 990.0, -1.0
        rows[80]["change_pct"], rows[81]["change_pct"], rows[82]["vwap"], rows[83]["aggregate_row_fresh"] = 0, None, 0, False
        rows[84]["special_quote"] = "特売り"
        m = self.doc(live_of(rows, missing_rows=["9999.T"]))[0]["market"]
        self.assertEqual({k: m[k] for k in ("n_base", "n_missing", "n_not_fresh", "n_fresh", "n_vwap", "n_above", "n_at_vwap", "n_vwap_unknown",
                                            "n_up", "n_down", "n_flat", "n_change_unknown", "n_special_quote")},
                         {"n_base": 101, "n_missing": 1, "n_not_fresh": 1, "n_fresh": 99, "n_vwap": 98, "n_above": 50, "n_at_vwap": 18,
                          "n_vwap_unknown": 1, "n_up": 67, "n_down": 30, "n_flat": 1, "n_change_unknown": 1, "n_special_quote": 1})
        self.assertAlmostEqual(m["above_pct"], 50 / 98 * 100)
        self.assertEqual((m["collector_state"], m["collector_pct"], m["scope"]), ("地合い弱い", 40, "WATCHED_STOCKS"))

    def test_nothing_counted_is_unknown_not_zero(self):
        m = self.doc(live_of([row(i, fresh=False) for i in range(100)]))[0]["market"]
        self.assertEqual((m["n_vwap"], m["above_pct"], m["n_not_fresh"]), (0, None, 100))

    def test_every_count_adds_up_on_any_rows(self):
        rng = random.Random(9)
        for _ in range(200):
            rows = [dict(rng.choice((row(i), stopped(i), stopped(i, "SELL"), row(i, **SHORT), row(i, "鮮度不足・売買禁止"))),
                         aggregate_row_fresh=rng.random() > .2, change_pct=rng.choice((None, -1, 0, 2, "x")), vwap=rng.choice((0, 999, 1000, 1001, None)))
                    for i in range(100)]
            m = dl.market_row(live_of(rows))
            self.assertEqual(m["n_fresh"] + m["n_not_fresh"] + m["n_missing"], m["n_base"])
            self.assertEqual(m["n_vwap"] + m["n_vwap_unknown"], m["n_fresh"])
            self.assertEqual(m["n_up"] + m["n_down"] + m["n_flat"] + m["n_change_unknown"], m["n_fresh"])
            self.assertEqual((m["n_raw_buy"], m["n_raw_sell"]), (m["n_stopped_buy"] + m["n_lit_buy"], m["n_stopped_sell"] + m["n_lit_sell"]))

    def test_a_quiet_pass_leaves_the_market_and_no_stock(self):
        d = self.folder()
        self.switch(d)
        (d / "records" / "2026-12-21").mkdir(parents=True, exist_ok=True)
        log = dl.DecisionLog(d, core_pin="x" * 40)
        for k in range(3):
            now = NOW + timedelta(seconds=5 * k)
            self.assertEqual(self.decide(d, shorts(0, at=stamp(now)), now, log)[2], "WRITTEN")
        again = NOW + timedelta(seconds=15)   # the Collector has not written since: no second row of the same market
        self.assertEqual(self.decide(d, shorts(0, at=stamp(NOW + timedelta(seconds=10))), again, log)[2], "SAME")
        docs = dl.read_day(d / "records" / "2026-12-21")[0]
        self.assertEqual([(x["kind"], len(x["rows"]), x["market"]["n_base"]) for x in docs], [("FULL", 100, 100)] + [("MARKET_ONLY", 0, 100)] * 2)
        self.assertEqual(oc.events(docs), [])
        s = dl.market_series(docs)
        self.assertTrue(all(x["out_at"] and x["usable"] for x in s))
        self.assertEqual([x["read_at"] for x in s], sorted(x["read_at"] for x in s))

    def test_a_pass_that_is_not_live_is_a_hole(self):
        doc = self.doc(live_of(rich(), stale=True))[0]
        self.assertIsNone(doc["market"])
        s = dl.market_series([doc])[0]
        self.assertEqual((s["usable"], s["why"], "above_pct" in s), (False, ["STALE_FLAG"], False))

    def test_a_stock_the_market_line_stopped_is_kept_with_its_prices(self):
        d = self.folder()
        self.switch(d)
        (d / "records" / "2026-12-21").mkdir(parents=True, exist_ok=True)
        log = dl.DecisionLog(d, core_pin="x" * 40)
        self.decide(d, shorts(0, at=stamp(NOW)), NOW, log)
        now = NOW + timedelta(seconds=5)   # not the minute's turn and no signal lit: written in full all the same
        rows = [stopped(0), stopped(1, "SELL"), stopped(2, signal="鮮度不足・売買禁止"), row(3, **SHORT)] + [row(i) for i in range(4, 100)]
        for lit in (False, True):
            use = rows if lit else rows[:3] + [row(3)] + rows[4:]
            self.assertEqual(self.decide(d, live_of(use, at=stamp(now)), now, log)[2], "WRITTEN")
            doc = dl.read_day(d / "records" / "2026-12-21")[0][-1]
            r = dl.rows_of(doc)
            self.assertEqual((doc["kind"], [x["gate"] for x in r[:5]]),
                             ("FULL", ["STOPPED_BY_MARKET", "STOPPED_BY_MARKET", "STOPPED_FOR_SAFETY", "PASSED" if lit else None, None]))
            self.assertEqual((r[0]["raw_direction"], r[0]["entry"], r[0]["stop"], r[0]["target"], r[0]["selected"], r[0]["status"]),
                             ("BUY", 1001.0, 995.0, 1007.0, False, "NO_SIGNAL"))
            self.assertEqual((doc["market"]["n_stopped_buy"], doc["market"]["n_stopped_sell"], doc["market"]["n_raw_buy"]), (1, 1, 2))
            now += timedelta(seconds=5)

    def test_no_direction_is_not_a_hole_but_an_absent_field_is(self):
        rows = rich()
        del rows[60]["raw_direction"]
        r = dl.rows_of(self.doc(live_of(rows))[0])
        self.assertEqual((r[50]["raw_direction"], r[50]["missing"], r[50]["gate"]), (None, None, None))
        self.assertEqual((r[60]["missing"], r[60]["gate"]), ({"raw_direction": "NO_FIELD"}, None))

    def test_the_words_are_the_collector_s(self):
        """Every wait word of the Collector's market line is known here, so a stopped stock is never taken for a safety stop."""
        src = (ROOT / "ms2_live" / "MS2_RSS_100_Collector.ps1").read_text(encoding="utf-8-sig")
        part = src[src.index('if([string]$result.raw_direction -eq "BUY"){'):src.index('if($validCount -lt 90){$result.signal=')]
        import re
        words = set(re.findall(r'\{"([^"]+)"\}', part))
        self.assertEqual(words, set(dl.MARKET_STOPS) | set(dl.SIGNALS))

    def test_the_brain_does_the_same_with_and_without_it(self):
        obs, got = A1SameOutput.observer(self), {}
        for on in (False, True):
            d, state = self.folder(), {}
            (d / "records" / "2026-12-21").mkdir(parents=True, exist_ok=True)
            if on:
                self.switch(d)
            out = []
            for k in range(8):
                now = NOW + timedelta(seconds=6 * k)
                rows = [row(i) for i in range(100)]
                if k in (2, 5):
                    rows[0] = stopped(0)
                if k == 5:
                    rows[1] = row(1, **SHORT)
                (d / "live_ms2.json").write_text(json.dumps(live_of(rows, at=stamp(now - timedelta(seconds=1))), ensure_ascii=False), encoding="utf-8")
                obs.brain_core_pass(state, d / "live_ms2.json", now=now)
                out.append((d / "brain_pick_v1.json").read_bytes())
            if on:
                self.assertTrue(state["decision_log"].drain())
                docs = dl.read_day(d / "records" / "2026-12-21")[0]
                self.assertEqual([x["kind"] for x in docs], ["FULL", "MARKET_ONLY", "FULL", "MARKET_ONLY", "MARKET_ONLY", "FULL", "MARKET_ONLY", "MARKET_ONLY"])
            got[on] = out
        self.assertEqual(got[False], got[True])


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
            got = oc.outcomes([doc], {}, ev, ticks_day="2026-12-21")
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
        self.assertEqual(got, ["WRITTEN"] * 13)
        kinds = [x["kind"] for x in dl.read_day(d / "records" / "2026-12-21")[0]]
        self.assertEqual([i * 10 for i, x in enumerate(kinds) if x == "FULL"], [0, 60, 120])   # every stock once a minute, the market always
        self.assertEqual(set(kinds), {"FULL", "MARKET_ONLY"})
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

    def test_what_is_read_is_what_was_decided(self):
        d, now = self.folder(), NOW
        log, live = self.log(d), live_of(rich())
        trace, view, _ = self.decide(d, live, now, log)
        want = json.loads(json.dumps(dl.build(trace, live, view, now=now, core_pin="x" * 40)))
        got = dl.read_day(d / "records" / "2026-12-21")[0][0]
        self.assertEqual(got.pop("journal")["seq"], 1)
        self.assertEqual(got, want)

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
        got = oc.outcomes([self.doc()[0]], {"B.T": [("09:30:10", 0, 1.0)]}, ev, ticks_day="2026-12-21")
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
        r = {"source_timestamp_at": "2026-12-21T09:30:00+09:00", "bid": 999.0, "ask": 1001.0, "row_fresh": True}
        self.assertAlmostEqual(oc.spread(r, NOW)["value"], 0.2)
        self.assertEqual(oc.spread(dict(r, source_timestamp_at="2026-12-21T09:30:03+09:00"), NOW)["why"], "QUOTE_AFTER_DECISION")
        self.assertEqual(oc.spread(dict(r, source_timestamp_at=None), NOW)["why"], "NO_QUOTE_TIME")
        self.assertEqual(oc.spread(dict(r, bid=None), NOW)["why"], "NO_QUOTE")
        self.assertEqual(oc.spread(dict(r, row_fresh=False), NOW)["why"], "ROW_NOT_FRESH")
        self.assertEqual(oc.spread(dict(r, source_timestamp_at="2026-12-18T15:24:00+09:00"), NOW)["why"], "QUOTE_TOO_OLD")

    def test_another_day_is_refused(self):
        records, doc = self.records([(x, [("09:29:50", 100)]) for x in self.days(12)]), self.doc()[0]
        good = oc.Volumes(records, "2026-12-21", no_market=pos._no_market)
        self.assertEqual(len(oc.outcomes([doc], {}, ev, good, ticks_day="2026-12-21")["rows"]), 100)
        for volumes, day in ((oc.Volumes(records, "2026-12-25", no_market=pos._no_market), "2026-12-21"), (good, "2026-12-22"), (None, "2026-12-18")):
            with self.assertRaises(ValueError):
                oc.outcomes([doc], {}, ev, volumes, ticks_day=day)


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
        got = oc.compare([r for x in (tied, few) for r in oc.outcomes([x], ticks, ev, ticks_day="2026-12-21")["rows"]])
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


class B1Missing(Base):
    """006: a lost decision is found however short the hole."""

    def day(self, skip=(), seconds=5, n=40, restart=None):
        d = self.folder()
        self.switch(d)
        log, real = dl.DecisionLog(d, core_pin="x", free_bytes=BIG), dl.DecisionLog._append
        for k in range(n):
            if k == restart:
                log = dl.DecisionLog(d, core_pin="x", free_bytes=BIG)
            now = NOW + timedelta(seconds=seconds * k)
            with mock.patch.object(dl.DecisionLog, "_append", (lambda *a: None) if k in skip else real):
                self.decide(d, live_of(rich(), at=stamp(now)), now, log)
        return d / "records" / "2026-12-21"

    def holes(self, day):
        docs = dl.read_day(day)[0]
        return [(x["kind"], x.get("n")) for x in dl.missing(docs, start="09:30", end="09:33")]

    def test_complete_day(self):
        day = self.day()
        self.assertEqual(self.holes(day), [])
        self.assertEqual(dl.reconcile(dl.read_day(day)[0], *logs(day))["pct"], 100.0)

    def test_one_lost_decision_of_five_seconds(self):
        self.assertEqual(self.holes(self.day(skip=(20,))), [("LOST", 1)])
        self.assertEqual(self.holes(self.day(skip=(0,))), [("LOST", 1)])
        day = self.day(skip=(0,))   # the first one had the picks of the day: the Brain's own log has no partner
        got = dl.reconcile(dl.read_day(day)[0], *logs(day))
        self.assertLess(got["pct"], 100)
        self.assertEqual(got["lines"] - got["found"], len(got["lost"]))
        docs, (picks, rules) = dl.read_day(self.day())[0], logs(day)
        self.assertEqual([len(dl.reconcile(docs, x, y)["lost"]) for x, y in (([dict(picks[0], ticker="9999.T")], []), ([], [dict(rules[0], rule="R9")]),
                                                                             ([dict(picks[0], captured_at="2026-12-21 09:30:03")], []))], [1, 1, 1])

    def test_a_deleted_line_a_restart_and_a_silence(self):
        day = self.day()
        lines = (day / dl.INDEX_FILE).read_bytes().split(b"\n")
        (day / dl.INDEX_FILE).write_bytes(b"\n".join(lines[:10] + lines[12:]))
        self.assertEqual(self.holes(day), [("LOST", 2)])
        self.assertEqual(self.holes(self.day(restart=15)), [("RESTART", None)])
        self.assertEqual({k for k, _ in self.holes(self.day(seconds=80, n=3))}, {"SILENCE", "PASS_GAP"})
        self.assertEqual(dl.missing([]), [{"kind": "NO_RECORD"}])

    def test_slow_passes_and_the_ends_of_the_day(self):
        docs = dl.read_day(self.day(seconds=25, n=8))[0]
        self.assertEqual({x["kind"] for x in dl.missing(docs, start="09:30", end="09:33")}, {"PASS_GAP"})
        self.assertEqual({x["kind"] for x in dl.missing(docs)}, {"PASS_GAP", "LATE_START", "EARLY_END"})

    def test_ids_and_status(self):
        doc = self.doc(live_of(rich()))[0]
        rows = dl.rows_of(doc)
        self.assertEqual(len({r["candidate_id"] for r in rows}), 100)
        self.assertEqual({r["status"] for r in rows}, {"SELECTED", "NON_SELECTED", "BELOW_SCORE", "EXCLUDED_SAFETY", "EXCLUDED_RECORD_ONLY", "NO_SIGNAL"})
        noon = NOW.replace(hour=13)
        unknown = dl.rows_of(self.doc(live_of(rich(), at=stamp(noon)), noon)[0])
        self.assertIn("UNKNOWN", {r["status"] for r in unknown})


class B2Faults(Base):
    """006: no fault of the record reaches the Brain. The other programs never read it (A8)."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("obs_declog_f", ROOT / "scripts" / "ai_brain_observer.py")
        self.obs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.obs)

    def passes(self, d, n, state):
        out, slowest = [], 0.0
        for k in range(n):
            now = NOW + timedelta(seconds=6 * k)
            (d / "live_ms2.json").write_text(json.dumps(live_of(rich(), at=stamp(now)), ensure_ascii=False), encoding="utf-8")
            a = time.perf_counter()
            got = self.obs.brain_core_pass(state, d / "live_ms2.json", now=now)
            self.assertEqual(got["brain_core"], "PICK", got)   # the reason is shown if it ever is not
            slowest = max(slowest, time.perf_counter() - a)
            out.append((d / "brain_pick_v1.json").read_bytes())
        return out, slowest

    def good(self, first=0):
        """The same passes with the record off."""
        d, state = self.folder(), {}
        (d / "records" / "2026-12-21").mkdir(parents=True)
        if first:
            self.passes(d, first, state)
        return self.passes(d, 20, state)[0]

    def test_the_record_never_makes_the_day_folder(self):
        d = self.folder()
        self.switch(d)
        (d / "records" / "2026-12-21").rmdir()
        live, trace = shorts(0), {}
        view = brain.pick(live, ev_table=None, rule_shadow=None, now=NOW, trace=trace)
        self.assertEqual(dl.DecisionLog(d, core_pin="x", free_bytes=BIG).record(trace, live, view, now=NOW), "NO_DAY_FOLDER")
        self.assertFalse((d / "records" / "2026-12-21").exists())

    def test_a_disk_that_hangs_never_holds_the_brain(self):
        d, state, gate = self.folder(), {}, threading.Event()
        self.switch(d)
        self.passes(d, 1, state)
        state["decision_log"]._append = lambda *a: gate.wait(30)
        got, slowest = self.passes(d, 20, state)
        self.assertEqual(state["decision_log"].stopped, "QUEUE_FULL")
        gate.set()
        self.assertEqual(got, self.good(first=1))
        self.assertLess(slowest, 2.0)

    def test_faults_on_the_disk(self):
        good = self.good()

        def folder_is_a_file(d, day):
            (day / dl.DATA_FILE).mkdir()

        def index_is_a_folder(d, day):
            (day / dl.INDEX_FILE).mkdir()

        def rubbish(d, day):
            (day / dl.DATA_FILE).write_bytes(os.urandom(5000))
            (day / dl.INDEX_FILE).write_bytes(os.urandom(5000))

        def status_blocked(d, day):
            (day / dl.DATA_FILE).mkdir()
            (d / dl.STATUS_FILE).mkdir()
        for fault in (folder_is_a_file, index_is_a_folder, rubbish, status_blocked):
            d, state = self.folder(), {}
            self.switch(d)
            fault(d, d / "records" / "2026-12-21")
            self.assertEqual(self.passes(d, 20, state)[0], good, fault.__name__)

    def test_locked_by_another_program(self):
        d, state = self.folder(), {}
        self.switch(d)
        self.passes(d, 1, state)
        state["decision_log"].drain()
        f = d / "records" / "2026-12-21" / dl.DATA_FILE
        if os.name != "nt":
            self.skipTest("Windows lock")
        import msvcrt
        with open(f, "r+b") as h:
            msvcrt.locking(h.fileno(), msvcrt.LK_NBLCK, 10 ** 6)
            got = self.passes(d, 20, state)[0]
            state["decision_log"].drain()
            h.seek(0)
            msvcrt.locking(h.fileno(), msvcrt.LK_UNLCK, 10 ** 6)
        self.assertEqual(got, self.good(first=1))

    def test_every_call_of_the_writer_may_fail(self):
        good = self.good()
        for name in ("wants", "record", "_open_day", "_work", "_append", "_error", "_stop"):
            d, state = self.folder(), {}
            self.switch(d)
            with mock.patch.object(self.obs, "load_pinned_module", self.broken(name)):
                self.assertEqual(self.passes(d, 20, state)[0], good, name)

    def broken(self, name):
        real = self.obs.load_pinned_module

        def load(base, module, pin):
            m = real(base, module, pin)
            if module == "v10_decision_log":
                setattr(m.DecisionLog, name, mock.Mock(side_effect=RuntimeError("broken")))
            return m
        return load


class B3Horizons(Base):
    def tape(self, rows):
        return oc.Tape({"A.T": rows, "B.T": [(f"{h:02d}:{m:02d}:00", 0, 1.0) for h in (9, 10, 11, 13, 14) for m in range(60) if (h, m) < (11, 30) or h > 12]})

    def test_exploratory_prices_and_the_way(self):
        rows = [("09:30:08", 0, 100.0), ("09:31:00", 1, 101.0), ("09:35:00", 2, 97.0), ("09:45:00", 3, 104.0), ("10:00:00", 4, 102.0),
                ("10:01:00", 5, 150.0), ("10:30:00", 6, 103.0)]
        got = self.tape(rows).p2("A.T", 1, oc.sec("09:30:02"), lambda *a: 0.5)
        e = got["exploratory"]
        self.assertEqual([round(e[k]["gross_pct"], 6) for k in ("1", "5", "15", "60")], [1.0, -3.0, 4.0, 3.0])
        self.assertEqual((round(got["net_pct"], 6), round(got["net_cost2_pct"], 6)), (1.5, 1.0))
        self.assertEqual((e["way_basis"], e["true_path"]), ("OBSERVED_TRADES", "UNKNOWN"))
        self.assertEqual((round(e["observed_max_gain_pct"], 6), round(e["observed_max_loss_pct"], 6)), (4.0, -3.0))   # 10:01 is after the 30 minutes
        short = self.tape(rows).p2("A.T", -1, oc.sec("09:30:02"), lambda *a: 0.5)["exploratory"]
        self.assertEqual((round(short["observed_max_gain_pct"], 6), round(short["observed_max_loss_pct"], 6)), (3.0, -4.0))

    def test_each_time_is_judged_on_its_own(self):
        rows = [("14:40:08", 0, 100.0), ("14:41:00", 1, 101.0), ("14:45:00", 2, 97.0), ("14:54:30", 3, 99.0), ("15:09:30", 3, 99.0)]
        got = self.tape(rows).p2("A.T", 1, oc.sec("14:40:02"), lambda *a: 0.0)
        self.assertEqual((got["state"], got["exploratory"]["60"]["state"]), ("FILLED_CLOSED", "NOT_APPLICABLE"))

    def test_a_halt_is_unknown_and_the_price_after_it_is_not_used(self):
        got = self.tape([("09:30:08", 0, 100.0), ("09:40:00", 1, 101.0), ("10:20:00", 2, 70.0)]).p2("A.T", 1, oc.sec("09:30:02"), lambda *a: 0.0)
        self.assertEqual((got["state"], "observed_max_gain_pct" in got["exploratory"], got["exploratory"]["60"]["state"]), ("UNKNOWN_EXIT", False, "UNKNOWN_EXIT"))

    def test_lunch_is_marked(self):
        rows = [("11:20:08", 0, 100.0), ("12:49:30", 1, 101.0)]
        got = self.tape(rows).p2("A.T", 1, oc.sec("11:20:02"), lambda *a: 0.0)
        self.assertEqual((got["crosses_lunch"], got["exit_time"]), (True, "12:49:30"))


class B4TwoQuestions(Base):
    def rows(self, scores, nets, picked, did="D1", day="2027-01-05", rules=None):
        return [{"decision_id": did, "candidate_id": f"{did}#{i}", "day": day, "group": "SELECTED" if i in picked else "NON_SELECTED", "side": 1,
                 "rule": (rules or ["R"] * len(scores))[i], "strategy": "S", "score": s, "candidates": len(scores),
                 "tie_at_cut": len(scores) > 3 and sorted(scores, reverse=True)[2] == sorted(scores, reverse=True)[3],
                 "p2": {"state": "FILLED_CLOSED" if n is not None else "UNKNOWN_EXIT", **({} if n is None else {"net_pct": n, "net_cost2_pct": n - 1})}}
                for i, (s, n) in enumerate(zip(scores, nets))]

    def test_ties_are_kept_apart_not_deleted(self):
        got = oc.compare(self.rows([1, 1, 1, 1, 1], [1, 2, 3, 4, 5], {0, 1, 2}))
        self.assertEqual((got["groups"], len(got["tie_groups"]), got["tie_groups"][0]["sel"], got["tie_groups"][0]["non"]), ([], 1, [1, 2, 3], [4, 5]))
        self.assertEqual(len(oc.compare(self.rows([3, 2], [1, 2], {0}))["small_groups"]), 1)

    def test_question_a_needs_different_scores_inside_one_method(self):
        same = self.rows([1, 1, 1, 1], [1, 1, 1, 9], {0, 1, 2})
        told = self.rows([4, 3, 2, 1], [5, 5, 5, 1], {0, 1, 2}, did="D2")
        methods = self.rows([4, 4, 4, 1], [5, 5, 5, 1], {0, 1, 2}, did="D3", rules=["R", "R", "R", "Q"])   # methods differ: not this question
        got = oc.champion_identity(same + told + methods)
        self.assertEqual((got["NOT_TOLD_APART"], [g["decision_id"] for g in got["groups"]]), (1, ["D2"]))

    def test_question_b_same_decisions_same_number(self):
        rows = self.rows([1, 1, 1, 1], [1, 1, 1, 4], {0, 1, 2})
        good = oc.improvement(rows, {"D1": ["D1#1", "D1#2", "D1#3"]})
        self.assertEqual((good["by_day"], good["times"]), ({"2027-01-05": [1.0]}, 1))
        for choice, why in (({}, "NO_CHOICE"), ({"D1": ["D1#3"]}, "NOT_THE_SAME_NUMBER"), ({"D1": ["D1#3"] * 3}, "NOT_THE_SAME_NUMBER"),
                            ({"D1": ["D1#1", "D1#2", "D9#3"]}, "NOT_A_CANDIDATE")):
            got = oc.improvement(rows, choice)
            self.assertEqual((got["times"], got["apart"][why]), (0, 1))
        lost = self.rows([1, 1, 1, 1], [1, 1, 1, None], {0, 1, 2})
        self.assertEqual(oc.improvement(lost, {"D1": ["D1#1", "D1#2", "D1#3"]})["apart"]["UNKNOWN_RESULT"], 1)
        none = self.rows([1, 1, 1, 1], [1, 1, 1, 1], set())
        self.assertEqual(oc.improvement(none, {"D1": []})["apart"]["CHAMPION_PICKED_NONE"], 1)

    def test_double_cost_is_shown(self):
        g = [dict(x, sel2=[v - 5 for v in x["sel"]]) for x in groups(lambda d: 0.3)]
        self.assertIs(oc.judge(g, draws=20)["holds_at_double_cost"], False)
        g = [dict(x, sel2=[9.0 for v in x["sel"]]) for x in g]
        self.assertIs(oc.judge(g, draws=20)["holds_at_double_cost"], True)


class B5Statistics(Base):
    def test_the_day_is_the_unit(self):
        rng = random.Random(4)
        days = {f"d{i}": [rng.gauss(0.5, 1)] for i in range(40)}
        a = oc.day_test(days, flips=2000)
        self.assertLess(a, 0.05)
        self.assertEqual(a, oc.day_test({k: v * 50 for k, v in days.items()}, flips=2000))   # more trades in a day are not more proof
        self.assertIsNone(oc.day_test({f"d{i}": [1.0] for i in range(29)}))

    def test_no_effect_is_rarely_found(self):
        hits = 0
        for s in range(200):
            rng = random.Random(s)
            hits += oc.day_test({str(i): [rng.gauss(0, 1)] for i in range(40)}, flips=300) < 0.05
        print("B5: no effect, found", hits, "of 200")
        self.assertTrue(2 <= hits <= 20)   # 5 % = 10

    def test_holm(self):
        got = oc.holm({"a": 0.01, "b": 0.04, "c": 0.03, "d": 0.005})
        self.assertEqual({k: round(v, 6) for k, v in got.items()}, {"a": 0.03, "b": 0.06, "c": 0.06, "d": 0.02})
        self.assertEqual(oc.holm({"a": 0.03, "b": None}), {"a": 0.06, "b": None})   # the one without a result still counts


if __name__ == "__main__":
    unittest.main()
