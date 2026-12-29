# -*- coding: utf-8 -*-
"""Audit 8179315963 (5): the hourly picks script, its fixed rules file and the past-day test, checked with made-up values only.

No market data, account data or PC places are used. Every file is written into a temporary folder.
What is checked: the rules file is the one fixed on 2026-12-29 (SHA-256) and the script follows it (times, 3 per side,
borrowable only for shorts, unknown kinds left out, the 8:30/9:00 and 9:30+ conditions, methods A-D), values from after
the run are not used, each slot is fixed once with a hash and never replaced, a stopped cockpit gives 記録なし, the
30-minute and close returns include the costs (and the lending fee for shorts), missing values stay missing, holidays
write nothing, and the past-day test's random comparison, halves and verdict.
Audit 8203014965: rules v2 (only the close sentence changed), an unreadable day file is never replaced, a close is a price
recorded at 15:30 or later, an unreadable 貸借 list is not 該当なし, the time is taken after the live file is read, the view
file is written again when replacing fails, and a day whose records start late has no opening price."""
import csv
import hashlib
import importlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
hp = importlib.import_module("v10_hourly_picks")
bt = importlib.import_module("v10_hourly_picks_backtest")
RULES_FILE = ROOT / "config" / "hourly_picks_rules_v2_20261230.json"
RULES_V1_FILE = ROOT / "config" / "hourly_picks_rules_v1_20261229.json"
RULES = json.loads(RULES_FILE.read_text(encoding="utf-8"))
K = {"1001": "貸借銘柄", "1002": "貸借銘柄", "1003": "制度信用銘柄", "1004": "貸借銘柄", "1005": "貸借銘柄", "1006": "貸借銘柄",
     "1007": "貸借銘柄", "1008": "貸借銘柄"}
FUT_HEAD = ["captured_at", "key", "code", "configured_month", "contract_code", "contract_month_seen", "status", "name", "price",
            "source_clock", "source_precision", "lag_seconds", "lag_min_seconds", "lag_max_seconds", "change_pct"]


def at(day, hms):
    return datetime.strptime(day + " " + hms, "%Y-%m-%d %H:%M:%S").replace(tzinfo=hp.JST)


class Place:
    """a made-up PC: cockpit files, records, heatmap cache, holidays and the rules file, all in a temporary folder"""

    def __init__(self, holidays=()):
        self.tmp = Path(tempfile.mkdtemp(prefix="hp_test_"))
        self.ms2, self.home, self.cache = self.tmp / "ms2", self.tmp / "home", self.tmp / "cache"
        for p in (self.ms2, self.home, self.cache):
            p.mkdir()
        (self.tmp / "sched.py").write_text("HOLIDAYS = {%s}\n" % ", ".join('"%s"' % d for d in holidays), encoding="utf-8")
        shutil.copyfile(RULES_FILE, self.tmp / "rules.json")
        hp.configure(self.ms2, self.home, self.tmp / "rules.json", self.cache, self.tmp / "sched.py")
        (self.ms2 / "margin_kind_v1.json").write_text(json.dumps({"kinds": K}, ensure_ascii=False), encoding="utf-8")
        # usual turnover: 1 oku yen at every time, for 5 past days (the least the rules allow)
        for d in ("2030-01-01", "2030-01-02", "2030-01-03", "2030-01-04", "2030-01-05"):
            (self.cache / (d + ".json")).write_text(json.dumps({c: [1.0] * len(hp.HM_SLOTS) for c in K}), encoding="utf-8")

    def live(self, day, hms, rows, market_state="地合い普通", real_submit_allowed=False):
        t = day + " " + hms
        tg = []
        for c, p in rows.items():
            r = {"ticker": c + ".T", "name": "架空" + c, "reference_price": 100.0, "source_timestamp_at": day + "T" + hms + "+09:00"}
            r.update(p)
            tg.append(r)
        (self.ms2 / "live_ms2.json").write_text(json.dumps({"updated_at": t, "real_submit_allowed": real_submit_allowed, "market_state": market_state,
                                                            "all_targets": tg}, ensure_ascii=False), encoding="utf-8")

    def futures(self, day, rows):
        d = self.ms2 / "records" / day
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "futures_index.csv", "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh, quoting=csv.QUOTE_ALL)
            w.writerow(FUT_HEAD)
            for hms, chg in rows:
                w.writerow([day + "T" + hms + "+09:00", "N225MF", "N225MF", "", "", "", "OK", "mini", "100", hms, "second", "1", "1", "1", chg])

    def run(self, day, hm):
        with redirect_stdout(io.StringIO()):
            return hp.main(["x", "--now", day + " " + hm])

    def view(self):
        return json.loads((self.ms2 / "hourly_picks_v1.json").read_text(encoding="utf-8"))

    def day(self, day):
        return json.loads((self.home / "日" / (day + ".json")).read_text(encoding="utf-8"))

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class TheRulesFile(unittest.TestCase):
    def test_it_is_the_file_fixed_before_the_results(self):
        self.assertEqual(hashlib.sha256(RULES_FILE.read_bytes()).hexdigest(), hp.RULES_SHA)
        self.assertTrue(RULES["fixed_at"].startswith("2026-12-29 12:50"))
        # v2 has its own time and hash; v1 stays as it was
        side = (ROOT / "config" / "hourly_picks_rules_v2_20261230.sha256.txt").read_text(encoding="utf-8")
        self.assertTrue(side.startswith(hp.RULES_SHA + "  hourly_picks_rules_v2_20261230.json"))
        self.assertIn("fixed_at " + hp.RULES_FIXED_AT, side)
        self.assertEqual(hashlib.sha256(RULES_V1_FILE.read_bytes()).hexdigest(), hp.RULES_V1_SHA)
        self.assertEqual(hp.RULES_V1_SHA, "347889c8d56961e257dafaf49ce0ead51db9145018d9ae4aa7c66b854a11b82a")

    def test_v2_changes_only_the_close_sentence(self):
        v1, v2 = RULES_V1_FILE.read_bytes(), RULES_FILE.read_bytes()
        d1 = [l for l in v1.split(b"\n") if l not in v2.split(b"\n")]
        d2 = [l for l in v2.split(b"\n") if l not in v1.split(b"\n")]
        self.assertEqual(len(d1), 1)
        self.assertEqual(len(d2), 1)
        self.assertTrue(d2[0].strip().startswith('"close": '.encode()))
        self.assertIn("15:30以降に記録された値段だけ".encode(), d2[0])
        a, b = json.loads(v1), json.loads(v2)
        b1 = json.loads(v2)
        b1["results"]["close"] = a["results"]["close"]
        self.assertEqual(a, b1)
        self.assertEqual(hp.CLOSE_FROM, "15:30:00")

    def test_the_script_uses_the_same_numbers(self):
        self.assertEqual(hp.SLOTS, RULES["slots"])
        self.assertEqual(list(hp.PRE), RULES["premarket"]["slots"])
        self.assertEqual([s for s in hp.SLOTS if s not in hp.PRE], RULES["intraday"]["slots"])
        self.assertEqual(hp.MAX_N, RULES["max_per_side"])
        self.assertEqual(hp.FIX_WINDOW_MIN, 10)
        self.assertIn("10分以内", RULES["when_fixed"])
        self.assertIn("120秒", RULES["when_fixed"])
        self.assertEqual(hp.LIVE_MAX_AGE_S, 120)
        self.assertIn("5分以内", RULES["freshness"])
        self.assertEqual(hp.ROW_MAX_AGE_S, 300)
        self.assertEqual((hp.PRE_DIFF, hp.RATIO_MIN, hp.C_MOVE, hp.NEAR, hp.D_GAP), (1.0, 2.0, 0.5, 0.5, -1.0))
        self.assertIn("+1.0%以上", RULES["premarket"]["buy"])
        self.assertIn("2.0以上", RULES["intraday"]["buy"])
        self.assertIn("往復0.10%", RULES["results"]["cost"])
        self.assertIn("年1.15%", RULES["results"]["cost"])
        self.assertEqual(hp.AFTER30["11:30"], "12:30")
        self.assertEqual(hp.AFTER30["15:00"], "close")

    def test_the_script_stops_when_the_rules_file_changed(self):
        P = Place()
        try:
            (P.tmp / "rules.json").write_text(RULES_FILE.read_text(encoding="utf-8").replace("2.0以上", "1.5以上"), encoding="utf-8")
            self.assertEqual(P.run("2030-01-07", "09:30"), 2)
            self.assertFalse((P.ms2 / "hourly_picks_v1.json").exists())
        finally:
            P.close()


class Choosing(unittest.TestCase):
    def test_before_the_open(self):
        rows = [{"code": "1001", "name": "a", "quote": 100, "gap": 3.0, "time": "08:30:00"},
                {"code": "1002", "name": "b", "quote": 100, "gap": -2.5, "time": "08:30:00"},
                {"code": "1003", "name": "c", "quote": 100, "gap": -3.0, "time": "08:30:00"},   # not borrowable: no short
                {"code": "1004", "name": "d", "quote": 100, "gap": 1.4, "time": "08:30:00"},    # diff +0.9: too small
                {"code": "1009", "name": "z", "quote": 100, "gap": -5.0, "time": "08:30:00"},   # kind unknown: no short
                {"code": "1005", "name": "e", "quote": 100, "gap": 2.0, "time": "08:30:00"},
                {"code": "1006", "name": "f", "quote": 100, "gap": 1.5, "time": "08:30:00"},
                {"code": "1007", "name": "g", "quote": 100, "gap": 1.6, "time": "08:30:00"}]
        s, _, b, sh = hp.select("08:30", rows, K, 0.5, {}, 510, None)
        self.assertEqual(s, "OK")
        self.assertEqual([x["code"] for x in b], ["1001", "1005", "1007"])     # biggest diff first, 3 at most
        self.assertEqual([x["code"] for x in sh], ["1002"])
        self.assertIn("差 +2.50%", b[0]["reason"])
        self.assertTrue(all(x["methods"] == [] for x in b + sh))
        self.assertEqual(hp.select("08:30", rows, K, None, {}, 510, None)[:2], ("値なし", "日経225ミニ先物の値がありません（差が出せない）"))
        self.assertEqual(hp.select("09:00", [{"code": "1001", "name": "a"}], K, 0.1, {}, 540, None)[0], "値なし")

    def test_during_the_session(self):
        base = {c: [1.0] * len(hp.HM_SLOTS) for c in list(K) + ["1009"]}

        def r(c, p, o, w, y, oh=None, ol=None, ref=100):
            return {"code": c, "name": c, "price": p, "open": o, "vwap": w, "yen": y, "or_high": oh, "or_low": ol, "time": "09:59:58", "ref": ref}
        rows = [r("1001", 105, 100, 103, 3.0, oh=104.8),     # +5%, above VWAP, x3, just above the first 15 min high: A and C
                r("1002", 95, 98, 96, 3.0, ol=95.2, ref=100),  # -3.06%, below VWAP, borrowable, gap -2%: B (weak day) and D
                r("1003", 90, 100, 95, 9.0),                   # not borrowable: no short
                r("1009", 90, 100, 95, 9.0),                   # kind unknown: no short
                r("1004", 110, 100, 105, 1.5),                 # x1.5 < 2: out
                r("1005", 101, 100, 102, 5.0),                 # below VWAP while up: out
                r("1006", 103, 100, 101, 2.0), r("1007", 102, 100, 101, 2.0), r("1008", 101, 100, 100.5, 2.0)]
        s, _, b, sh = hp.select("10:00", rows, K, None, base, 600, "地合い弱い")
        self.assertEqual(s, "OK")
        self.assertEqual([x["code"] for x in b], ["1001", "1006", "1007"])     # largest move first, 3 at most
        self.assertEqual([x["code"] for x in sh], ["1002"])
        self.assertEqual(b[0]["methods"], ["A", "C"])
        self.assertEqual(sh[0]["methods"], ["B", "D"])
        self.assertEqual(hp.select("13:00", rows, K, None, base, 780, "地合い弱い")[3][0]["methods"], ["D"])   # A and B only at 9:30 / 10:00
        self.assertEqual(hp.select("10:00", rows, K, None, base, 600, "地合い強い")[3][0]["methods"], ["D"])
        self.assertEqual(hp.select("10:00", rows, K, None, {}, 600, None)[0], "値なし")                       # no usual turnover

    def test_values_from_after_the_run_or_older_than_5_minutes_are_not_used(self):
        day, now = "2030-01-07", at("2030-01-07", "10:00:05")
        self.assertTrue(hp.row_fresh({"source_timestamp_at": "2030-01-07T09:59:58+09:00"}, day, now))
        self.assertTrue(hp.row_fresh({"source_timestamp_at": "2030-01-07T09:55:05+09:00"}, day, now))
        self.assertFalse(hp.row_fresh({"source_timestamp_at": "2030-01-07T09:55:04+09:00"}, day, now))
        self.assertFalse(hp.row_fresh({"source_timestamp_at": "2030-01-07T10:00:06+09:00"}, day, now))   # after the run
        self.assertFalse(hp.row_fresh({"source_timestamp_at": "2030-01-06T10:00:00+09:00"}, day, now))
        self.assertFalse(hp.row_fresh({}, day, now))

    def test_usual_turnover_is_the_heatmaps(self):
        self.assertIsNone(hp.median_base([[1.0] * 3] * 4)[0])                        # fewer than 5 days
        self.assertEqual(hp.median_base([[1.0], [2.0], [3.0], [4.0], [9.0]])[0], 3.0)
        base = [float(i) for i in range(len(hp.HM_SLOTS))]
        self.assertEqual(hp.usual(base, 545), 0.0)
        self.assertEqual(hp.usual(base, 547), 0.4)
        self.assertEqual(hp.usual(base, 700), hp.usual(base, 690))                     # lunch is left out
        self.assertIsNone(hp.usual(base, 540))


class Costs(unittest.TestCase):
    def test_round_trip_ticks_and_the_lending_fee(self):
        self.assertAlmostEqual(hp.ret("buy", 1000, 1010), round(1.0 - 0.10 - 0.2, 3))
        self.assertAlmostEqual(hp.ret("short", 1000, 990), round(1.0 - 0.10 - 0.2 - 1.15 / 365, 3))
        self.assertAlmostEqual(hp.ret("buy", 4000, 4000), round(-0.10 - 2 * 5 / 4000 * 100, 3))
        self.assertIsNone(hp.ret("buy", None, 1000))
        self.assertIsNone(hp.ret("buy", 1000, None))
        self.assertEqual(hp.agg([{"r": None}], "r")["state"], "値なし")
        self.assertEqual(hp.agg([{"r": 1.0}] * 29, "r")["state"], "検証中")
        self.assertEqual(hp.agg([{"r": 1.0}] * 30, "r")["state"], "30回以上")


class ADay(unittest.TestCase):
    """one made-up day run as the scheduled task would: 8:30, 9:00, 9:30, 9:35 (again), 10:00 with a stopped cockpit, 15:40"""

    def setUp(self):
        self.P = Place()
        self.D = "2030-01-07"

    def tearDown(self):
        self.P.close()

    def test_the_day(self):
        P, D = self.P, self.D
        # 8:30: quotes, futures +0.5% at 08:29:30
        P.futures(D, [("08:29:30", "0.5")])
        P.live(D, "08:29:58", {"1001": {"preopen_quote": 103, "preopen_gap_pct": 3.0}, "1002": {"preopen_quote": 98, "preopen_gap_pct": -2.0}})
        self.assertEqual(P.run(D, "08:30"), 0)
        s830 = P.day(D)["slots"]["08:30"]
        self.assertEqual(s830["status"], "OK")
        self.assertEqual([x["code"] for x in s830["buy"]], ["1001"])
        self.assertEqual([x["code"] for x in s830["short"]], ["1002"])
        body = {k: v for k, v in s830.items() if k != "sha256"}
        self.assertEqual(s830["sha256"], hp.sha_of(body))
        # 9:00: the futures row is older than 5 minutes: 値なし (no diff), not made up
        P.live(D, "08:59:59", {"1001": {"preopen_quote": 103, "preopen_gap_pct": 3.0}})
        P.run(D, "09:00")
        self.assertEqual(P.day(D)["slots"]["09:00"]["status"], "値なし")
        # 9:30: trading values
        live930 = {"1001": {"price": 106, "open_price": 104, "vwap": 105, "volume": 30000000, "or_high": 107, "or_low": 103},
                   "1002": {"price": 96, "open_price": 98, "vwap": 97, "volume": 30000000, "or_high": 99, "or_low": 95}}
        P.live(D, "09:29:59", live930)
        P.run(D, "09:30")
        s930 = P.day(D)["slots"]["09:30"]
        self.assertEqual([x["code"] for x in s930["buy"]], ["1001"])
        self.assertEqual([x["code"] for x in s930["short"]], ["1002"])
        self.assertEqual(s930["buy"][0]["methods"], ["A"])
        self.assertEqual(P.day(D)["open"], {"1001": 104, "1002": 98})
        self.assertEqual(P.day(D)["trail"]["09:30"], {"1001": 106, "1002": 96})
        # 9:35 again with other values: nothing that was fixed is replaced
        P.live(D, "09:34:59", {"1003": {"price": 150, "open_price": 100, "vwap": 120, "volume": 90000000}})
        P.run(D, "09:35")
        self.assertEqual(P.day(D)["slots"]["09:30"], s930)
        self.assertEqual(P.day(D)["slots"]["08:30"], s830)
        # 10:00 with a stopped cockpit (values 3 minutes old): 記録なし, and no 10:00 price for the 30-minute return
        P.live(D, "09:57:00", live930)
        P.run(D, "10:00")
        s10 = P.day(D)["slots"]["10:00"]
        self.assertEqual((s10["status"], s10["note"]), ("記録なし", "コクピットの値が古い・止まっている"))
        self.assertNotIn("10:00", P.day(D)["trail"])
        # 15:40 with the cockpit stopped: the close comes from the day's records at 15:30 or later only (v2); 10:30..15:00 are 記録なし
        with open(P.ms2 / "records" / D / "market_snapshots.csv", "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["captured_at", "ticker", "price"])
            w.writerow([D + "T11:49:50+09:00", "1001.T", "120"])    # a price from the middle of the day is not a close
            w.writerow([D + "T15:29:50+09:00", "1002.T", "93"])     # nor one from just before 15:30
            w.writerow([D + "T15:30:01+09:00", "1001.T", "108"])
            w.writerow([D + "T15:30:01+09:00", "1002.T", "94"])
        P.run(D, "15:40")
        rec = P.day(D)
        self.assertEqual(rec["close"], {"1001": 108.0, "1002": 94.0})
        self.assertEqual(rec["close_from"], "記録の15:30以降の最後の値段")
        for s in hp.SLOTS[4:]:
            self.assertEqual(rec["slots"][s]["status"], "記録なし", s)
        v = P.view()
        self.assertEqual((v["schema_version"], v["real_submit_allowed"], v["trade_instruction"]), ("100b-v10-hourly-picks-v1", False, False))
        self.assertEqual(v["made_at"], D + " 15:40:00")
        got = {(s["slot"], k, p["code"]): p for s in v["slots"] for k in ("buy", "short") for p in s.get(k) or []}
        # 8:30 buy: in at the open 104, 30 minutes later = the 9:30 price 106, close 108
        p = got[("08:30", "buy", "1001")]
        self.assertEqual((p["in"], p["p30"], p["close"]), (104, 106, 108.0))
        self.assertAlmostEqual(p["r30"], hp.ret("buy", 104, 106))
        self.assertAlmostEqual(p["rclose"], hp.ret("buy", 104, 108))
        # 9:30 short: in 96, no 10:00 price -> 30-minute return missing (not 0); close 94 with the lending fee
        p = got[("09:30", "short", "1002")]
        self.assertIsNone(p["p30"])
        self.assertIsNone(p["r30"])
        self.assertAlmostEqual(p["rclose"], round((1 - 94 / 96) * 100 - 0.10 - 2 * 1 / 96 * 100 - 1.15 / 365, 3))
        self.assertEqual(v["stats_days"], 1)
        self.assertTrue(all(x["after30"]["state"] in ("検証中", "値なし") for x in v["stats"]["by_slot"]))

    def test_a_close_before_1530_is_no_value(self):
        """audit 8203014965 (2) reproduced: records ending 11:49:50 gave a close and a +4.754% return. Now 値なし."""
        P, D = self.P, self.D
        P.live(D, "09:29:59", {"1001": {"price": 106, "open_price": 104, "vwap": 105, "volume": 30000000}})
        P.run(D, "09:30")
        (P.ms2 / "records" / D).mkdir(parents=True)
        with open(P.ms2 / "records" / D / "market_snapshots.csv", "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["captured_at", "ticker", "price"])
            w.writerow([D + "T11:49:50+09:00", "1001.T", "111.5"])
        P.run(D, "15:40")
        self.assertEqual(P.day(D)["close"], {})
        p = P.view()["slots"][2]["buy"][0]
        self.assertEqual(p["code"], "1001")
        self.assertIsNone(p["close"])
        self.assertIsNone(p["rclose"])
        # the cockpit running at 15:40 with a value stamped before 15:30 (an issue that stopped trading): no close either
        P2 = Place()
        try:
            P2.live(D, "09:29:59", {"1001": {"price": 106, "open_price": 104, "vwap": 105, "volume": 30000000}})
            P2.run(D, "09:30")
            P2.live(D, "15:30:58", {"1001": {"price": 109, "open_price": 104, "vwap": 105, "volume": 30000000}})
            (P2.ms2 / "live_ms2.json").write_text((P2.ms2 / "live_ms2.json").read_text(encoding="utf-8").replace(D + "T15:30:58", D + "T15:29:59"), encoding="utf-8")
            P2.run(D, "15:31")                                   # fresh (61 s) but stamped before 15:30
            self.assertEqual(P2.day(D)["close"], {})
            P2.live(D, "15:31:58", {"1001": {"price": 109, "open_price": 104, "vwap": 105, "volume": 30000000}})
            (P2.home / "日" / (D + ".json")).write_text(json.dumps(dict(P2.day(D), close_done=False), ensure_ascii=False), encoding="utf-8")
            P2.run(D, "15:32")
            self.assertEqual(P2.day(D)["close"], {"1001": 109})
        finally:
            P2.close()

    def test_an_unreadable_day_file_is_never_replaced(self):
        """audit 8203014965 (1) reproduced: one failed read at 10:00 turned the fixed 9:30 into 記録なし. Now it stops without writing."""
        P, D = self.P, self.D
        P.live(D, "09:29:59", {"1001": {"price": 106, "open_price": 104, "vwap": 105, "volume": 30000000}})
        P.run(D, "09:30")
        f = P.home / "日" / (D + ".json")
        good = f.read_bytes()
        s930 = P.day(D)["slots"]["09:30"]
        self.assertEqual(s930["status"], "OK")
        f.write_bytes(good[:40])                                     # cut in the middle (being written / broken)
        P.live(D, "09:59:59", {"1001": {"price": 107, "open_price": 104, "vwap": 105, "volume": 30000000}})
        with mock.patch.object(hp.time, "sleep") as sl:
            self.assertEqual(P.run(D, "10:00"), 3)
        self.assertEqual(sl.call_count, 9)                           # read again 10 times before giving up
        self.assertEqual(f.read_bytes(), good[:40])                  # not written
        f.write_bytes(good)
        self.assertEqual(P.day(D)["slots"]["09:30"], s930)
        # a read that fails once and then works: the run goes on and 9:30 stays fixed
        real, calls = hp.load, []

        def flaky(path, default=None):
            if Path(path) == f and not calls:
                calls.append(1)
                return default
            return real(path, default)
        with mock.patch.object(hp, "load", flaky), mock.patch.object(hp.time, "sleep"):
            self.assertEqual(P.run(D, "10:00"), 0)
        self.assertEqual(P.day(D)["slots"]["09:30"], s930)
        self.assertEqual(P.day(D)["slots"]["10:00"]["status"], "OK")
        # another rules hash in today's file: stop without writing
        f.write_text(json.dumps(dict(P.day(D), rules_sha256=hp.RULES_V1_SHA), ensure_ascii=False), encoding="utf-8")
        before = f.read_bytes()
        self.assertEqual(P.run(D, "10:30"), 3)
        self.assertEqual(f.read_bytes(), before)

    def test_an_unreadable_older_day_is_said(self):
        P, D = self.P, self.D
        (P.home / "日").mkdir(parents=True)
        (P.home / "日" / "2030-01-04.json").write_text("{broken", encoding="utf-8")
        (P.home / "日" / "2030-01-03.json").write_text(json.dumps({"day": "2030-01-03", "rules_sha256": hp.RULES_V1_SHA, "slots": {}}), encoding="utf-8")
        P.live(D, "09:29:59", {"1001": {"price": 106, "open_price": 104, "vwap": 105, "volume": 30000000}})
        with mock.patch.object(hp.time, "sleep"):
            self.assertEqual(P.run(D, "09:30"), 0)
        v = P.view()
        self.assertEqual(v["stats_unread_days"], ["2030-01-04"])
        self.assertEqual(v["stats_other_rules_days"], ["2030-01-03"])
        self.assertEqual(v["stats_days"], 1)
        self.assertIn("手法のサインではありません", v["methods_note"])
        self.assertEqual((v["rules"]["sha256"], v["rules"]["version"]), (hp.RULES_SHA, "v2"))

    def test_an_unreadable_margin_list_is_not_no_candidates(self):
        """audit 8203014965 (3) reproduced: without margin_kind_v1.json the slot was OK with no shorts (該当なし)."""
        P, D = self.P, self.D
        (P.ms2 / "margin_kind_v1.json").unlink()
        P.live(D, "09:29:59", {"1001": {"price": 106, "open_price": 104, "vwap": 105, "volume": 30000000},
                               "1002": {"price": 96, "open_price": 98, "vwap": 97, "volume": 30000000}})
        with mock.patch.object(hp.time, "sleep"):
            P.run(D, "09:30")
        s = P.day(D)["slots"]["09:30"]
        self.assertEqual((s["status"], s["short"]), ("OK", []))
        self.assertTrue(s["short_note"].startswith("貸借の一覧が読めない"))
        self.assertEqual(P.view()["slots"][2]["short_note"], s["short_note"])
        self.assertEqual([x["code"] for x in s["buy"]], ["1001"])   # the buy side is chosen as before
        # readable but empty is the same; readable with kinds gives no note
        (P.ms2 / "margin_kind_v1.json").write_text(json.dumps({"kinds": {}}), encoding="utf-8")
        with mock.patch.object(hp.time, "sleep"):
            self.assertIsNone(hp.kind_map())
        (P.ms2 / "margin_kind_v1.json").write_text(json.dumps({"kinds": K}, ensure_ascii=False), encoding="utf-8")
        P.live(D, "09:59:59", {"1002": {"price": 96, "open_price": 98, "vwap": 97, "volume": 30000000}})
        P.run(D, "10:00")
        s = P.day(D)["slots"]["10:00"]
        self.assertEqual(([x["code"] for x in s["short"]], s["short_note"]), (["1002"], ""))

    def test_the_time_is_taken_after_the_live_file_is_read(self):
        """audit 8203014965 (5) reproduced: the Collector wrote 1 s after the time was taken, so the slot became 記録なし."""
        P, D = self.P, self.D
        clock = [at(D, "09:30:00")]

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock[0]
        real = hp.load_retry

        def read(path, *a, **k):
            if Path(path).name == "live_ms2.json":   # the Collector writes a new file while it is being read
                clock[0] = at(D, "09:30:01")
                P.live(D, "09:30:01", {"1001": {"price": 106, "open_price": 104, "vwap": 105, "volume": 30000000}})
            return real(path, *a, **k)
        with mock.patch.object(hp, "datetime", Clock), mock.patch.object(hp, "load_retry", read):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(hp.main(["x"]), 0)
        s = P.day(D)["slots"]["09:30"]
        self.assertEqual((s["status"], s["fixed_at"]), ("OK", "09:30:01"))

    def test_the_view_file_is_written_again_when_replacing_fails(self):
        P = self.P
        real, n = hp.os.replace, []

        def busy(a, b):
            n.append(1)
            if len(n) <= 2:
                raise PermissionError("in use")
            return real(a, b)
        with mock.patch.object(hp.os, "replace", busy), mock.patch.object(hp.time, "sleep") as sl:
            hp.save(P.tmp / "v.json", {"a": 1})
        self.assertEqual((len(n), sl.call_count), (3, 2))
        self.assertEqual(json.loads((P.tmp / "v.json").read_text(encoding="utf-8")), {"a": 1})
        with mock.patch.object(hp.os, "replace", side_effect=PermissionError("in use")), mock.patch.object(hp.time, "sleep"):
            with self.assertRaises(OSError):
                hp.save(P.tmp / "w.json", {"a": 1})
        # in a run: the day record is written, the view could not be: exit 5, the old view stays
        D = self.D
        P.live(D, "09:29:59", {"1001": {"price": 106, "open_price": 104, "vwap": 105, "volume": 30000000}})
        real_save = hp.save

        def save(path, v, *a, **k):
            if Path(path).name == "hourly_picks_v1.json":
                raise PermissionError("in use")
            return real_save(path, v, *a, **k)
        with mock.patch.object(hp, "save", save):
            self.assertEqual(P.run(D, "09:30"), 5)
        self.assertEqual(P.day(D)["slots"]["09:30"]["status"], "OK")
        self.assertFalse((P.ms2 / "hourly_picks_v1.json").exists())

    def test_an_unsafe_cockpit_file_is_not_used(self):
        P, D = self.P, self.D
        P.live(D, "09:29:59", {"1001": {"price": 106, "open_price": 104, "vwap": 105, "volume": 30000000}}, real_submit_allowed=None)
        P.run(D, "09:30")
        self.assertEqual(P.day(D)["slots"]["09:30"]["status"], "記録なし")

    def test_a_slot_run_too_late_is_not_made_afterwards(self):
        P, D = self.P, self.D
        P.live(D, "09:40:59", {"1001": {"price": 106, "open_price": 104, "vwap": 105, "volume": 30000000}})
        P.run(D, "09:41")
        self.assertEqual((P.day(D)["slots"]["09:30"]["status"], P.day(D)["slots"]["09:30"]["note"]), ("記録なし", "時刻に固められなかった"))

    def test_holidays_write_nothing(self):
        self.P.close()
        self.P = Place(holidays=("2030-01-07",))
        self.assertEqual(self.P.run("2030-01-07", "09:30"), 0)
        self.assertEqual(self.P.run("2030-01-05", "09:30"), 0)        # a Saturday
        self.assertFalse((self.P.ms2 / "hourly_picks_v1.json").exists())
        self.assertFalse((self.P.home / "日").exists())

    def test_the_futures_value_must_be_ok_and_recent(self):
        P, D = self.P, self.D
        P.futures(D, [("08:20:00", "0.7"), ("08:29:00", "0.4")])
        self.assertEqual(hp.future_chg(D, at(D, "08:30:02")), (0.4, "08:29:00"))
        self.assertEqual(hp.future_chg(D, at(D, "08:40:00")), (None, None))
        self.assertEqual(hp.future_chg("2030-01-08", at(D, "08:30:02")), (None, None))


class ThePastDayTest(unittest.TestCase):
    def setUp(self):
        self.old = bt.TRIALS
        bt.TRIALS = 300

    def tearDown(self):
        bt.TRIALS = self.old

    def rows(self, days, val):
        return [{"day": d, "slot": "10:00", "side": "buy", "code": "1001", "r30": val, "rclose": val} for d in days]

    def test_a_clear_win_passes_and_everything_else_fails(self):
        days = ["2030-01-%02d" % i for i in range(1, 31)]
        rows = self.rows(days, 1.0)
        pools = {(d, "10:00", "buy"): [dict(r, r30=v) for r, v in zip(self.rows([d] * 5, 0), (1.0, -1.0, -1.0, -1.0, -1.0))] for d in days}
        s = bt.summary(rows, "r30", pools)
        self.assertEqual((s["n"], s["verdict"]), (30, "合格"))
        self.assertGreaterEqual(s["random_pct"], 95)
        self.assertEqual((s["first_pct"], s["second_pct"]), (1.0, 1.0))
        # 29 times: too few
        self.assertIn("回数30未満", bt.summary(rows[:29], "r30", pools)["verdict"])
        # the later half loses
        mixed = self.rows(days[:15], 3.0) + self.rows(days[15:], -1.0)
        v = bt.summary(mixed, "r30", pools)["verdict"]
        self.assertIn("後半がマイナス", v)
        self.assertTrue(v.startswith("不合格"))
        # no better than random picks of the same day, time and side
        same = {k: [dict(x, r30=1.0) for x in p] for k, p in pools.items()}
        self.assertIn("ランダムに95%勝てない", bt.summary(rows, "r30", same)["verdict"])
        self.assertEqual(bt.summary(self.rows(days, None), "r30", pools)["verdict"], "値なし")

    def test_the_records_are_read_only_up_to_each_time(self):
        P = Place()
        try:
            d = P.ms2 / "records" / "2030-01-07"
            d.mkdir(parents=True)
            with open(d / "market_snapshots.csv", "w", encoding="utf-8-sig", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["captured_at", "ticker", "price", "volume", "vwap"])
                for t, p in (("09:00:10", 100), ("09:14:50", 103), ("09:25:00", 101), ("09:30:04", 102), ("09:30:06", 150), ("15:29:50", 99)):
                    w.writerow(["2030-01-07T" + t + "+09:00", "1001.T", p, 1000, 101])
            D = bt.day_data("2030-01-07", {"1001"})["1001"]
            # v2: 15:29:50 is not a close
            self.assertEqual((D["open"], D["oh"], D["ol"], D["last"], D["late"]), (100, 103, 100, None, False))
            with open(d / "market_snapshots.csv", "a", encoding="utf-8", newline="") as fh:
                csv.writer(fh).writerow(["2030-01-07T15:30:02+09:00", "1001.T", 98, 1000, 101])
            D = bt.day_data("2030-01-07", {"1001"})["1001"]
            self.assertEqual((D["open"], D["last"]), (100, 98))
            self.assertEqual(D["at"]["09:30"]["price"], 102)          # 09:30:06 is after the time + 5 s: not used
            self.assertNotIn("10:00", D["at"])                         # nothing near 10:00: missing, not carried
            with open(d / "preopen.csv", "w", encoding="utf-8-sig", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["captured_at", "ticker", "quote_center", "reference_price", "gap_pct"])
                w.writerow(["2030-01-07T08:29:00+09:00", "1001.T", 103, 100, 3.0])
                w.writerow(["2030-01-07T08:31:00+09:00", "1001.T", 110, 100, 10.0])
            P.futures("2030-01-07", [("08:29:30", "0.5"), ("08:30:30", "0.9")])
            pre, fut = bt.pre_data("2030-01-07", {"1001"})
            self.assertEqual(pre["08:30"]["1001"]["gap"], 3.0)
            self.assertEqual(fut["08:30"], 0.5)
            self.assertEqual(pre["09:00"], {})
            self.assertIsNone(fut["09:00"])
        finally:
            P.close()

    def test_a_day_whose_records_start_late_has_no_open(self):
        """audit 8203014965 (7): the first recorded price after 9:00 is not the opening price when the records start late"""
        P = Place()
        try:
            d = P.ms2 / "records" / "2030-01-07"
            d.mkdir(parents=True)
            with open(d / "market_snapshots.csv", "w", encoding="utf-8-sig", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["captured_at", "ticker", "price", "volume", "vwap"])
                for t, p in (("08:59:00", 99), ("09:11:30", 104), ("09:14:50", 105), ("09:30:04", 106), ("15:30:02", 107)):
                    w.writerow(["2030-01-07T" + t + "+09:00", "1001.T", p, 1000, 101])
            D = bt.day_data("2030-01-07", {"1001"})["1001"]
            self.assertEqual((D["open"], D["oh"], D["ol"], D["late"]), (None, None, None, True))
            self.assertEqual((D["at"]["09:30"]["price"], D["last"]), (106, 107))   # the 9:30 price and the close stay
            # a 9:30 row with no open is not chosen
            base = {"1001": [1.0] * len(hp.HM_SLOTS)}
            r = {"code": "1001", "name": "x", "price": 106, "open": D["open"], "vwap": 101, "yen": 5.0, "time": "09:30:04"}
            self.assertEqual(hp.select("09:30", [r], K, None, base, 570, None)[0], "値なし")
            self.assertIsNone(hp.ret("buy", D["open"], 107))
            self.assertEqual(bt.LATE_START, "09:01:00")
        finally:
            P.close()


if __name__ == "__main__":
    unittest.main()
