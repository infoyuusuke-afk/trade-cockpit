"""BRAIN-DATA-006 addition: the way of a virtual entry (made-up data only; no orders)."""
import random
import unittest

from scripts import brain_decision_outcome as oc
from scripts import brain_path_outcome as bp
from scripts import v10_signal_ev_table as ev

T = "1000.T"


def hms(s):
    return "%02d:%02d:%02d" % (s // 3600, s // 60 % 60, s % 60)


def tape(points, other=True):
    """points = {clock second: price}; a second stock trades every 10 s so that the recorder is seen to be alive."""
    d = {T: [(hms(t), n, float(p)) for n, (t, p) in enumerate(sorted(points.items()))]}
    if other:
        d["9999.T"] = [(hms(t), 0, 500.0) for t in list(range(32400, 41401, 10)) + list(range(45000, 55501, 10))]
    return oc.Tape(d)


def board(times, bid=999, ask=1001, ticker=T):
    return bp.Quotes([{"captured_at": "2026-12-21 " + hms(t), "ticker": ticker, "bid": bid, "ask": ask, "bid_qty": 100, "ask_qty": 200} for t in times])


AT = 9 * 3600 + 1800
EVERY = {AT + s: 1000 for s in range(0, 4000, 10)}


class Path(unittest.TestCase):
    def run_path(self, points, side=1, quotes=None, at=AT, **kw):
        return bp.path(tape(points), quotes or board(range(AT - 60, AT + 4000, 13)), T, side, at, ev, **kw)

    def test_times_are_in_order_and_apart(self):
        r = self.run_path(EVERY)
        self.assertEqual((r["decision_s"], r["order_assumed_s"], r["fill_time"]), (AT, AT + 5, hms(AT + 10)))
        self.assertEqual([r["after"][k]["exit_time"] for k in ("1", "5", "15", "30", "60")], [hms(AT + 10 + h) for h in bp.HORIZONS])

    def test_best_and_worst_with_their_times_for_both_sides(self):
        p = dict(EVERY)
        p[AT + 100], p[AT + 200], p[AT + 2500] = 1030, 980, 1100
        up, down = self.run_path(p)["after"]["30"]["way"], self.run_path(p, side=-1)["after"]["30"]["way"]
        self.assertAlmostEqual(up["mfe_observed_pct"], 3)
        self.assertAlmostEqual(up["mae_observed_pct"], -2)
        self.assertEqual((up["mfe_time"], up["mfe_after_s"], up["mae_time"]), (hms(AT + 100), 90, hms(AT + 200)))
        self.assertAlmostEqual(down["mfe_observed_pct"], 2)
        self.assertAlmostEqual(down["mae_observed_pct"], -3)
        self.assertAlmostEqual(self.run_path(p)["after"]["60"]["way"]["mfe_observed_pct"], 10)

    def test_the_entry_itself_is_in_the_way(self):
        r = self.run_path({t: 1000 if t <= AT + 10 else 990 for t in EVERY})["after"]["5"]["way"]
        self.assertEqual((r["mfe_observed_pct"], r["mfe_after_s"]), (0, 0))

    def test_what_is_between_two_observations_is_never_claimed(self):
        """A true path seen only now and then: the observed best is never above the true one, and it is always named observed."""
        rng = random.Random(6)
        for _ in range(100):
            true, x = {}, 1000.0
            for s in range(0, 2000):
                x += rng.choice((-1, 0, 1))
                true[AT + s] = x
            seen = {t: v for t, v in true.items() if (t - AT) % 14 == 0}
            w = self.run_path(seen)["after"]["5"]["way"]
            f = AT + 14
            real = [(true[t] / true[f] - 1) * 100 for t in range(f, f + 301)]
            self.assertLessEqual(w["mfe_observed_pct"], max(real) + 1e-9)
            self.assertGreaterEqual(w["mae_observed_pct"], min(real) - 1e-9)
            self.assertEqual((w["basis"], w["true_path"]), ("OBSERVED_TRADES", "UNKNOWN"))
            self.assertEqual(w["longest_silence_s"], 14)

    def test_a_silence_up_to_the_end_is_counted(self):
        w = self.run_path({t: 1000 for t in EVERY if not AT + 250 < t < AT + 400})["after"]["5"]["way"]
        self.assertEqual(w["longest_silence_s"], 60)

    def test_later_prices_change_nothing_before(self):
        a = self.run_path(EVERY)
        b = self.run_path({t: (v if t <= AT + 910 else 5000) for t, v in EVERY.items()})
        for k in ("1", "5", "15"):
            self.assertEqual(a["after"][k], b["after"][k])

    def test_board_is_never_from_after_and_never_old(self):
        fill = AT + 10
        r = self.run_path(EVERY, quotes=board([fill + 1]))
        self.assertEqual(r["entry_board"]["why"], "NO_BOARD_WITHIN_15S")
        self.assertEqual(self.run_path(EVERY, quotes=board([fill - 16]))["entry_board"]["why"], "NO_BOARD_WITHIN_15S")
        got = self.run_path(EVERY, quotes=board([fill - 15]))["entry_board"]
        self.assertEqual((got["bid"], got["ask"], got["age_s"]), (999, 1001, 15))
        self.assertAlmostEqual(got["spread_pct"], 0.2)

    def test_a_missing_side_is_not_a_spread(self):
        r = self.run_path(EVERY, quotes=board(range(AT, AT + 100, 10), ask=0))["entry_board"]
        self.assertEqual((r["ask"], r["spread_pct"], r["why"]), (None, None, "NO_TWO_SIDED_QUOTE"))

    def test_cost_parts_are_the_cost(self):
        for side in (1, -1):
            c = self.run_path(EVERY, side=side)["after"]["30"]
            k = c["cost"]
            self.assertAlmostEqual(k["interest_pct"] + k["fee_pct"] + k["slip_in_pct"] + k["slip_out_pct"], k["total_pct"])
            self.assertAlmostEqual(c["gross_pct"] - k["total_pct"], c["net_pct"])
            self.assertIsNone(k["reverse_daily_fee_pct"])
            self.assertEqual(bool(k["not_included"]), side < 0)

    def test_the_fixed_thirty_minutes_are_the_locked_tool_s(self):
        rng = random.Random(1)
        for _ in range(60):
            p = {AT + s: 1000 + rng.randint(-9, 9) for s in range(0, 4000, 10) if rng.random() < 0.3}
            t = tape(p)
            for side in (1, -1):
                a, b = t.p2(T, side, AT, ev.strict_cost_pct), self.run_path(p, side=side)
                if a["state"] == "FILLED_CLOSED":
                    self.assertEqual((a["net_pct"], a["exit_time"]), (b["after"]["30"]["net_pct"], b["after"]["30"]["exit_time"]))
                    self.assertAlmostEqual(a["exploratory"]["observed_max_gain_pct"], b["after"]["30"]["way"]["mfe_observed_pct"])
                else:
                    self.assertNotEqual((b.get("after") or {}).get("30", {}).get("state"), "FILLED_CLOSED")

    def test_hole_no_trade_and_no_market_are_told_apart(self):
        late = {t: 1000 for t in EVERY if t > AT + 100}
        self.assertEqual(self.run_path(late)["why"], "ENTRY_NO_TRADE_SEEN")
        self.assertEqual(self.run_path(late, quotes=board(range(AT, AT + 100, 10), ask=0))["why"], "ENTRY_NOT_POSSIBLE_SUSPECTED")
        self.assertEqual(self.run_path(late, quotes=board([AT - 500]))["why"], "OBSERVATION_GAP")
        blind = bp.path(tape(late, other=False), board(range(AT, AT + 100, 10)), T, 1, AT, ev)
        self.assertEqual((blind["entry_state"], blind["why"]), ("UNKNOWN", "OBSERVATION_GAP"))
        stop = {t: 1000 for t in EVERY if t <= AT + 1000}
        e = self.run_path(stop)["after"]["30"]
        self.assertEqual((e["state"], e["why"]), ("UNKNOWN_EXIT", "EXIT_NO_TRADE_SEEN"))
        self.assertNotIn("net_pct", e)
        one = bp.Quotes([{"captured_at": "2026-12-21 " + hms(t), "ticker": T, "bid": 0 if t > AT + 1000 else 999, "ask": 1001, "bid_qty": 1,
                          "ask_qty": 1} for t in range(AT, AT + 4000, 10)])
        self.assertEqual(self.run_path(stop, quotes=one)["after"]["30"]["why"], "EXIT_NOT_POSSIBLE_SUSPECTED")

    def test_lunch_and_the_end_of_the_day(self):
        at = 11 * 3600 + 25 * 60
        p = {t: 1000 for t in list(range(at, 41401, 10)) + list(range(45000, 50000, 10))}
        r = self.run_path(p, at=at, quotes=board(range(at, 50000, 13)))["after"]
        self.assertEqual(r["15"]["exit_time"], hms(45000 + 610))
        self.assertLessEqual(r["15"]["way"]["longest_silence_s"], 10)
        late = 15 * 3600
        r = self.run_path({t: 1000 for t in range(late, 55500, 10)}, at=late)["after"]
        self.assertEqual((r["15"]["state"], r["30"]["state"]), ("FILLED_CLOSED", "NOT_APPLICABLE"))

    def test_short_is_never_called_possible(self):
        k = {"as_of": "2026年12月1日現在", "generated_at": "x", "kinds": {"1000": "貸借銘柄"}}
        s = self.run_path(EVERY, side=-1, kinds=k)["short"]
        self.assertEqual((s["margin_class"], s["could_borrow"], s["shortable_quantity"], s["checked_at"]), ("貸借銘柄", "UNKNOWN", None, None))
        self.assertEqual(self.run_path(EVERY, kinds=k)["short"], {"needed": False})

    def test_held_is_the_rule_s_own_trade(self):
        """The rule went in at 9:40 at 1010 and out at 9:50 at 1015: not counted from the 9:30:10 at 1000 of the fixed 30 minutes."""
        a, p = AT + 600, dict(EVERY)
        p.update({t: 1010 for t in EVERY if a <= t < a + 600})
        p[a], p[a + 100], p[a + 700] = 2000, 1005, 3000   # a trade of the very second of the fill, the worst, and one after the exit
        trade = {"state": "FILLED_CLOSED", "entry_time": hms(a), "exit_time": hms(a + 600), "entry_price": 1010.0, "exit_price": 1015.0}
        h = self.run_path(p, p1=trade)["held"]
        self.assertAlmostEqual(h["mfe_observed_pct"], 5 / 1010 * 100)
        self.assertAlmostEqual(h["mae_observed_pct"], -5 / 1010 * 100)
        self.assertEqual((h["mfe_after_s"], h["mae_after_s"], h["held_s"], h["true_path"]), (600, 100, 600, "UNKNOWN"))
        s = self.run_path(p, side=-1, p1=trade)["held"]
        self.assertAlmostEqual(s["mfe_observed_pct"], 5 / 1010 * 100)
        self.assertEqual(self.run_path(p, p1={"state": "NOT_FILLED"})["held"], {"state": "NOT_FILLED", "why": None})

    def test_a_blind_minute_right_after_the_fill_is_a_hole(self):
        t = {T: [(hms(AT + 10), 0, 1000.0), (hms(AT + 700), 1, 1000.0)],
             "9999.T": [(hms(s), 0, 500.0) for s in range(AT - 600, AT + 4000, 10) if not AT + 10 < s < AT + 610]}
        q = board([s for s in range(AT - 60, AT + 4000, 10) if not AT + 10 < s < AT + 610])
        got = bp.path(oc.Tape(t), q, T, 1, AT, ev)["after"]
        self.assertEqual((got["1"]["why"], got["5"]["why"]), ("OBSERVATION_GAP", "OBSERVATION_GAP"))

    def test_a_board_from_before_the_fill_says_nothing_about_the_exit(self):
        got = self.run_path({AT + 10: 1000, AT + 900: 1000}, quotes=board(range(AT - 60, AT + 10, 10)))["after"]["1"]
        self.assertEqual((got["state"], got["why"]), ("UNKNOWN_EXIT", "OBSERVATION_GAP"))

    def test_selected_and_not_selected_are_kept_apart(self):
        w = {"decision_id": "d", "candidate_id": "d#1", "selected": True}
        a, b = self.run_path(EVERY, who=w), self.run_path(EVERY, who=dict(w, selected=False))
        self.assertEqual([(x["lane"], x["counterfactual"], x["candidate_id"]) for x in (a, b)], [("SHADOW", False, "d#1"), ("BACKTEST", True, "d#1")])

    def test_nothing_is_real(self):
        r = self.run_path(EVERY)
        self.assertEqual((r["lane"], r["counterfactual"], r["real_submit_allowed"], r["full_size"]), ("BACKTEST", True, False, "UNKNOWN"))


if __name__ == "__main__":
    unittest.main()
