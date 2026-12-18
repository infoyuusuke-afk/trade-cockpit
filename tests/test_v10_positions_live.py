"""Virtual holdings (OWNER 2026-10-23): rule positions replayed on today's ticks, the 15:25
carry-over held until the next day's 15:30, swing/value reported as unknown. Synthetic only."""
from datetime import datetime, timedelta, timezone
import csv
import importlib.util
import json
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest

from scripts import v10_positions_live as pos
from scripts import v10_signal_ev_table as ev
from tests.test_v10_brain_core import SHADOW, TABLE, live, target

ROOT = Path(__file__).resolve().parents[1]
JST = timezone(timedelta(hours=9))


def at(day, hm):
    h, m = map(int, hm.split(":"))
    return datetime(2026, 10, day, h, m, tzinfo=JST)


def write_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


class Positions(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v10-pos-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        rec = self.tmp / "records"
        # rule ② short at 09:16, entry 1171.5, target 1137, stop 1194.5, longest hold 60 min
        write_csv(rec / "2026-10-23" / pos.RULE_SIGNALS_FILE,
                  ["captured_at", "ticker", "name", "signal", "strategy", "signal_bar", "rule", "entry", "target", "stop"],
                  [{"captured_at": "2026-10-23 09:16:34", "ticker": "A.T", "name": "名A", "signal": "空売りサイン",
                    "strategy": "OR15戻り", "signal_bar": "2026-10-23 09:15", "rule": "R2", "entry": "1171.5",
                    "target": "1137.0", "stop": "1194.5"}])
        self.ticks = rec / "2026-10-23" / pos.TICKS_FILE
        write_csv(self.ticks, ["captured_at", "ticker", "name", "exchange_time", "price"],
                  [{"captured_at": "x", "ticker": "A.T", "name": "n", "exchange_time": "09:17:05", "price": "1170"},
                   {"captured_at": "x", "ticker": "B.T", "name": "n", "exchange_time": "09:17:06", "price": "999"}])
        write_csv(rec / "2026-10-22" / pos.OVERNIGHT_FILE, ["finalized_at", "rank", "ticker", "name", "hold_signal",
                                                             "reference_price_1525"],
                  [{"finalized_at": "2026-10-22 15:25:02", "rank": "1", "ticker": "9434.T", "name": "ソフトバンク（9434）",
                    "hold_signal": "持ち越しショート確定", "reference_price_1525": "245.5"}])

    def test_open_then_stopped_and_carry_over(self):
        state = {}
        v = pos.build(self.tmp, now=at(23, "09:20"), ev=ev, rules=ev.RULES, state=state)
        self.assertEqual(v["rule_positions"][0]["status"], "OPEN")         # filled at 1170, no stop/target yet
        self.assertEqual(v["counts"], {"rule_open": 1, "overnight": 1})
        self.assertEqual(v["overnight"][0]["side"], "SHORT")
        self.assertEqual((v["swing"], v["value"], v["real_submit_allowed"]), (None, None, False))
        with open(self.ticks, "a", newline="", encoding="utf-8") as f:   # appended ticks are read incrementally
            f.write("x,A.T,n,09:18:01,1199.5\n")
        v = pos.build(self.tmp, now=at(23, "09:21"), ev=ev, rules=ev.RULES, state=state)
        p = v["rule_positions"][0]
        self.assertEqual((p["status"], p["exit"], p["exit_price"]), ("CLOSED", "STOP", 1199.5))
        self.assertEqual(set(state["ticks_state"]["ticks"]), {"A.T"})       # only issues with a signal today
        self.assertEqual(json.loads((self.tmp / pos.OUT_FILE).read_text("utf-8"))["counts"]["rule_open"], 0)

    def test_time_exit_after_the_longest_hold_and_carry_over_until_1530(self):
        with open(self.ticks, "a", newline="", encoding="utf-8") as f:   # a recorded price inside the hold: a known time exit
            f.write("x,A.T,n,10:05:00,1169\n")
        v = pos.build(self.tmp, now=at(23, "10:30"), ev=ev, rules=ev.RULES, state={})
        self.assertEqual((v["rule_positions"][0]["status"], v["rule_positions"][0]["exit"]), ("CLOSED", "TIME_EXIT"))
        self.assertEqual(len(pos.build(self.tmp, now=at(23, "15:31"), ev=ev, rules=ev.RULES, state={})["overnight"]), 0)

    def test_no_price_after_the_fill_is_open_then_unknown_and_never_closed(self):
        # OWNER 2026-12-18: filled 09:17:05 (longest hold 60 min) and no price since
        state = {}
        v = pos.build(self.tmp, now=at(23, "10:16"), ev=ev, rules=ev.RULES, state=state)
        self.assertEqual((v["rule_positions"][0]["status"], v["owner_rules"]["unknown"], v["owner_rules"]["counted"]["open"]), ("OPEN", 0, 1))
        for hm in ("10:30", "15:31"):
            v = pos.build(self.tmp, now=at(23, hm), ev=ev, rules=ev.RULES, state=state)
            p = v["rule_positions"][0]
            self.assertEqual((p["status"], p["fill_price"], p["exit"], p["exit_price"], p["return_pct"]), ("UNKNOWN", 1170, None, None, None))
            self.assertEqual((v["owner_rules"]["unknown"], v["owner_rules"]["counted"]["n"], v["owner_rules"]["counted"]["yen"]), (1, 0, 0))
            self.assertEqual(v["counts"]["rule_open"], 0)
            self.assertNotIn("UNAVAILABLE", str(v["capital"].get("status")))

    def test_friday_holds_stay_over_the_weekend(self):
        # OWNER 2026-10-24 「持ち越しているはず」: Friday's 15:25 holds are held on Saturday and Sunday and scored
        # at Monday's close
        write_csv(self.tmp / "records" / "2026-10-23" / pos.OVERNIGHT_FILE,
                  ["finalized_at", "rank", "ticker", "name", "hold_signal", "reference_price_1525"],
                  [{"finalized_at": "2026-10-23 15:25:00", "rank": "1", "ticker": "5713.T", "name": "住友金属鉱山（5713）",
                    "hold_signal": "持ち越しロング確定", "reference_price_1525": "7981"}])
        for day, hm in ((24, "03:40"), (24, "16:00"), (25, "20:00"), (26, "10:00")):
            got = pos.build(self.tmp, now=at(day, hm), ev=ev, rules=ev.RULES, state={})["overnight"]
            self.assertEqual([(x["ticker"], x["valid_until"]) for x in got], [("5713.T", "2026-10-26 14:00")], (day, hm))
        self.assertEqual(pos.build(self.tmp, now=at(26, "15:31"), ev=ev, rules=ev.RULES, state={})["overnight"], [])

    def test_header_only_weekend_file_does_not_hide_friday_holds(self):
        # OWNER 2026-10-26 「持ち越し銘柄きえてる」: Saturday 00:00 and Monday 08:03 wrote header-only files
        fields = ["finalized_at", "rank", "ticker", "name", "hold_signal", "reference_price_1525"]
        write_csv(self.tmp / "records" / "2026-10-23" / pos.OVERNIGHT_FILE, fields,
                  [{"finalized_at": "2026-10-23 15:25:00", "rank": "1", "ticker": "9432.T", "name": "NTT（9432）",
                    "hold_signal": "持ち越しショート確定", "reference_price_1525": "174.4"}])
        write_csv(self.tmp / "records" / "2026-10-24" / pos.OVERNIGHT_FILE, fields, [])
        write_csv(self.tmp / "records" / "2026-10-26" / pos.OVERNIGHT_FILE, fields, [])
        got = pos.build(self.tmp, now=at(26, "08:20"), ev=ev, rules=ev.RULES, state={})["overnight"]
        self.assertEqual([(x["ticker"], x["side"], x["valid_until"]) for x in got], [("9432.T", "SHORT", "2026-10-26 14:00")])
        # only Saturday / Sunday folders are skipped: a weekday with a header-only file means no holds
        write_csv(self.tmp / "records" / "2026-10-27" / pos.OVERNIGHT_FILE, fields, [])
        self.assertEqual(pos.build(self.tmp, now=at(28, "08:20"), ev=ev, rules=ev.RULES, state={})["overnight"], [])

    def test_rule_one_once_per_stock_per_day(self):
        # OWNER 2026-10-26 「1銘柄1日1回」: a second rule ① signal on a stock already traded today is skipped
        rec = self.tmp / "records" / "2026-10-27"
        fields = ["captured_at", "ticker", "name", "signal", "strategy", "signal_bar", "rule", "entry", "target", "stop"]
        sig = {"ticker": "D.T", "name": "名D", "signal": "買いサイン", "strategy": "OR15押し目", "rule": "R1",
               "entry": "1000", "target": "1020", "stop": "980"}
        write_csv(rec / pos.RULE_SIGNALS_FILE, fields,
                  [dict(sig, captured_at="2026-10-27 09:16:00", signal_bar="2026-10-27 09:15"),
                   dict(sig, captured_at="2026-10-27 09:30:00", signal_bar="2026-10-27 09:29")])
        write_csv(rec / pos.TICKS_FILE, ["captured_at", "ticker", "name", "exchange_time", "price"],
                  [{"captured_at": "x", "ticker": "D.T", "name": "n", "exchange_time": t, "price": p}
                   for t, p in (("09:16:30", "1000"), ("09:20:00", "975"), ("09:31:00", "1000"), ("09:40:00", "1025"))])
        got = pos.build(self.tmp, now=at(27, "15:31"), ev=ev, rules=ev.RULES, state={})["rule_positions"]
        self.assertEqual([(p["signal_at"][11:16], p["status"]) for p in got], [("09:16", "CLOSED")])

    def test_waiting_inside_the_fill_window(self):
        self.ticks.write_text("captured_at,ticker,name,exchange_time,price\nx,A.T,n,09:17:05,1180\n", encoding="utf-8-sig")
        self.assertEqual(pos.build(self.tmp, now=at(23, "09:20"), ev=ev, rules=ev.RULES, state={})["rule_positions"][0]["status"],
                         "WAITING")
        self.assertEqual(pos.build(self.tmp, now=at(23, "09:50"), ev=ev, rules=ev.RULES, state={})["rule_positions"][0]["status"],
                         "NOT_FILLED")

    def test_observer_pins_and_passes_positions_to_the_brain(self):
        spec = importlib.util.spec_from_file_location("obs_pos_under_test", ROOT / "scripts" / "ai_brain_observer.py")
        obs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(obs)
        name, pin = obs.POSITIONS_MODULE
        self.assertEqual(obs.git_blob_sha1((ROOT / "scripts" / (name + ".py")).read_bytes()), pin)
        (self.tmp / "signal_ev_table_v1.json").write_text(json.dumps(TABLE), encoding="utf-8")
        (self.tmp / "rule_shadow_v1.json").write_text(json.dumps(SHADOW, ensure_ascii=False), encoding="utf-8")
        path = self.tmp / "live_ms2.json"
        path.write_text(json.dumps(live([target("A.T")], at="2026-10-23 09:19:55"), ensure_ascii=False), encoding="utf-8")
        obs.brain_core_pass({}, path, now=at(23, "09:20").astimezone(timezone.utc))
        view = json.loads((self.tmp / "brain_pick_v1.json").read_text("utf-8"))
        self.assertEqual(view["positions"]["counts"], {"rule_open": 1, "overnight": 1})
        self.assertFalse(view["real_submit_allowed"])


class OvernightExit(unittest.TestCase):
    def test_the_14_00_price_closes_the_hold(self):
        # OWNER 2026-11-05 「持ち越しは翌日14:00の値段を仮想の手じまいとして確定に入れて」
        d = Path(tempfile.mkdtemp(prefix="v10-on-"))
        self.addCleanup(shutil.rmtree, d, True)
        (d / pos.OVERNIGHT_EXIT_FILE).write_text(json.dumps({"at": "14:00:04", "prices": {"A.T": 1100.0, "B.T": 900.0}}), encoding="utf-8")
        got = pos._overnight_closed(d, [{"ticker": "A.T", "side": "LONG", "reference_price": "1000"}, {"ticker": "B.T", "side": "SHORT", "reference_price": "1000"},
                                        {"ticker": "C.T", "side": "LONG", "reference_price": "1000"}])
        self.assertEqual([(x["ticker"], x["yen"], x["pct"]) for x in got], [("A.T", 10000, 10.0), ("B.T", 10000, 10.0)])


class UnknownApart(unittest.TestCase):
    """OWNER 2026-12-18 「買った後の値段の記録が無い取引は決済済みにせず、UNKNOWNとして別に数える」: the sizes, Mel, the overnight rows."""
    H = "decision_date,ticker,side,reference_price_1525,entry_close_price,status,evaluation_date,next_close,return_close_pct\n"

    def _trades(self, first):
        base = {"rule": "R2", "signal": "買いサイン", "fill_price": 1000.0}
        rows = [dict(base, ticker="A.T", name="A", fill_time="09:30:00", **first)]
        rows += [dict(base, ticker=t, name=t, fill_time=at, status="OPEN") for t, at in (("B.T", "09:31:00"), ("C.T", "09:32:00"), ("D.T", "09:33:00"))]
        return pos.trades_of(rows, [], [], "2026-12-18", {}, "10:30")

    def test_size_keeps_the_room_until_the_exit_time(self):
        tr = self._trades({"status": "UNKNOWN", "exit_limit": "10:00:00"})
        s = pos.size(tr, 3_000_000, "10:30")
        self.assertEqual([t["ticker"] for t in s["_taken"]], ["A.T", "B.T", "C.T"])   # D does not come in afterwards
        self.assertEqual(s["skipped_room"], 1)
        day = s["rows"]["day"]
        self.assertEqual((day["unknown"], day["closed"], day["wins"], day["done"], day["open"]), (1, 0, 0, 0, 0))
        self.assertEqual(day["open_missing"], 2)   # B and C only

    def test_unknown_with_an_earlier_price_is_not_a_holding(self):
        rows = [{"rule": "R2", "signal": "買いサイン", "fill_price": 1000.0, "ticker": "A.T", "name": "A", "fill_time": "09:30:00",
                 "status": "UNKNOWN", "exit_limit": "10:00:00"}]
        tr = pos.trades_of(rows, [], [], "2026-12-18", {"A.T": [("09:30:00", 1, 1000.0)]}, "10:30")
        s = pos.size(tr, None, "10:30")
        self.assertEqual((s["held"], s["rows"]["day"]["unknown"], s["rows"]["day"]["open"]), ([], 1, 0))

    def test_overnight_scored_without_a_market_is_apart(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            rec = root / "records" / "2026-12-18"
            rec.mkdir(parents=True)
            (root / pos.HISTORY_FILE).write_text(
                self.H + "2026-11-06,A.T,LONG,1000,1000,検証済み,2026-11-08,1000,0\n"      # Sunday
                + "2026-11-20,B.T,LONG,1000,1000,検証済み,2026-11-23,1000,0\n"             # exchange holiday
                + "2026-11-25,E.T,LONG,1000,1000,決済不明,2026-11-26,,\n"
                + "2026-11-24,C.T,LONG,1000,1000,検証済み,2026-11-25,1020,2\n", encoding="utf-8-sig")
            ev = pos.rule_ev(root, rec, "2026-12-18")
            self.assertEqual((ev["n"]["ON_LONG"], ev["on_unknown"]), (1, {"ON_LONG": 3, "ON_SHORT": 0}))
            self.assertEqual(pos.method_days(root / "records", root, "2026-12-18")["ON_LONG"], [["2026-11-25", 2000]])

    def test_the_next_day_replay_keeps_the_same_trades(self):
        # the day's own figures and the later replay take the same stocks: the UNKNOWN trade keeps its room in both
        sig = {"rule": "R2", "signal": "買いサイン", "entry": "1000"}
        base = {"rule": "R2", "signal": "買いサイン", "fill_price": 1000.0, "stop": 900}
        ps = [dict(base, ticker="A.T", name="A", fill_time="09:30:00", status="UNKNOWN", exit_limit="10:00:00")]
        ps += [dict(base, ticker=t, name=t[0], fill_time=at_, status="CLOSED", exit_time="10:10:00", return_pct=1.0)
               for t, at_ in (("B.T", "09:31:00"), ("C.T", "09:32:00"), ("D.T", "09:33:00"))]
        own = pos.owner_rules(ps, "2026-12-17")
        self.assertEqual(([t["ticker"] for t in own["unknown_trades"]], own["counted"]["n"]), (["A.T"], 3))
        with tempfile.TemporaryDirectory() as d:
            rec = Path(d) / "records"
            day = rec / "2026-12-17"
            day.mkdir(parents=True)
            (day / pos.OWNER_RULES_FILE).write_text(json.dumps(own), encoding="utf-8")
            write_csv(day / pos.RULE_SIGNALS_FILE, ["ticker", "rule", "signal", "entry", "captured_at"],
                      [dict(sig, ticker=t, captured_at="2026-12-17 09:29:00") for t in ("B.T", "C.T", "D.T")])
            trades, _ = pos._air_trades(rec, Path(d), "2026-12-18")
        got = trades["2026-12-17"]
        self.assertEqual([(t["name"], t["in"], t["out"]) for t in got if t.get("unknown")], [("A", "09:30", "10:00")])
        live_ = pos.trades_of(ps, [], [], "2026-12-17", {}, "15:30")
        plan = {"size_pct": 100, "max_mult": 3.3, "methods": ["R2"], "overnight": False}
        nk = [("%02d:%02d" % divmod(540 + i, 60), 100 - i * 0.05) for i in range(60)]   # falling: R2 allowed
        a = pos.mel_new_day(live_, plan, lambda _d: plan, 3_000_000, None, False, nk, "15:30", True)
        b = pos.mel_new_day(got, plan, lambda _d: plan, 3_000_000, None, False, nk, "23:59", False)
        for r in (a, b):
            self.assertEqual(([x["name"] for x in r["rows"]], r["n"], r["done"]), (["A", "B", "C"], 2, 60000))

    def test_collector_does_not_score_without_a_market(self):
        col = (Path(__file__).resolve().parents[1] / "ms2_live" / "MS2_RSS_100_Collector.ps1").read_text(encoding="utf-8-sig")
        self.assertIn('if($now.TimeOfDay -ge [TimeSpan]::Parse("15:30:00") -and (Test-ExchangeDay $activeDay)){', col)
        self.assertIn('-lt [TimeSpan]::Parse("14:10:00") -and (Test-ExchangeDay $activeDay) -and', col)
        self.assertIn("$staleTodayTickers.ContainsKey([string]$record.ticker)", col)
        self.assertIn("if ($staleToday) { $staleTodayTickers[$ticker] = $true }", col)
        self.assertIn('-lt [TimeSpan]::Parse("15:25:00")) { $pricedTodayTickers[$ticker] = $true }', col)
        self.assertIn('$pricedTodayTickers.ContainsKey([string]$record.ticker)){$record.status="決済不明"', col)
        self.assertEqual(col.count("$pricedTodayTickers=@{}") + col.count("$pricedTodayTickers = @{}"), 2)   # start and day change

    @unittest.skipUnless(os.name == "nt" and shutil.which("powershell"), "PowerShell only")
    def test_collector_functions(self):
        col = (Path(__file__).resolve().parents[1] / "ms2_live" / "MS2_RSS_100_Collector.ps1").read_text(encoding="utf-8-sig").replace("\r\n", "\n")

        def part(a):
            i = col.index(a)
            return col[i:col.index("\n}\n", i) + 3]
        i = col.index("$TickWatchHolidays = @(")
        body = [col[i:col.index("\n", i)], part("function Test-ExchangeDay("), part("function Get-OvernightHoldStats("),
                "$r = @('2026-11-08','2026-11-23','2026-11-25') | ForEach-Object { [pscustomobject]@{status='検証済み';result='勝ち';side='LONG';return_close_pct=2;evaluation_date=$_;rank=1} }",
                "$r += [pscustomobject]@{status='決済不明';result='';side='LONG';return_close_pct='';evaluation_date='2026-11-26';rank=1}",
                "$s = Get-OvernightHoldStats $r",
                "[Console]::WriteLine(('{0} {1} {2} {3}' -f $s.samples, $s.unknown, $s.wins, $s.recent.Count))"]
        with tempfile.TemporaryDirectory() as d:
            h = Path(d) / "h.ps1"
            h.write_text("\n".join(body), encoding="utf-8-sig")
            got = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(h)], capture_output=True, text=True, timeout=60)
        self.assertEqual(got.stdout.split(), ["1", "3", "1", "1"], got.stderr)


if __name__ == "__main__":
    unittest.main()
