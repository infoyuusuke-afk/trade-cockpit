"""After the close: what happened on the way of one virtual entry, and what the records cannot tell (research, NO orders).

CLAUDE-BRAIN-DATA-006 addition of 2026-12-18 (CURSOR-PROFIT-LAB-006). Uses the entry of brain_decision_outcome.Tape.p2, which stays unchanged.
Times are kept apart: decision, assumed order (decision + ENTRY_DELAY), fill and exit (exchange time of the recorded trade).
The records hold the last trades seen at each read, so a high or a low between two observations is NOT known. Best and worst are
therefore "observed" (basis OBSERVED_TRADES) and the true path is UNKNOWN: the true best is at least the observed best, never less.
Nothing missing is filled in: a value that was not recorded is None with its reason.
"""
from __future__ import annotations

import bisect

from scripts import brain_decision_outcome as oc

HORIZONS = (60, 300, 900, 1800, 3600)
QUOTE_AGE = 15   # seconds; the board is written every 12-14 s
NOT_RECORDED = "NOT_RECORDED"


class Quotes:
    """One day's board: {ticker: [(clock seconds, bid, ask, bid_qty, ask_qty)]}. A row without a usable quote stays, as a hole."""

    def __init__(self, rows):
        self.by = {}
        for r in rows:
            def num(k):
                try:
                    v = float(r.get(k) or 0)
                except (TypeError, ValueError):
                    return None
                return v if 0 < v < float("inf") else None
            self.by.setdefault(r["ticker"], []).append((oc.sec(r["captured_at"][11:19]), num("bid"), num("ask"), num("bid_qty"), num("ask_qty")))
        for v in self.by.values():
            v.sort(key=lambda x: x[0])
        self.at = {k: [oc.trading(x[0]) for x in v] for k, v in self.by.items()}

    def last(self, ticker: str, at: float) -> dict:
        """The last board read at or before `at` (trading seconds). A later one is never used."""
        times = self.at.get(ticker, [])
        i = bisect.bisect_right(times, at) - 1
        if i < 0 or at - times[i] > QUOTE_AGE:
            return {"bid": None, "ask": None, "spread_pct": None, "why": "NO_BOARD_WITHIN_15S"}
        _, bid, ask, bq, aq = self.by[ticker][i]
        out = {"bid": bid, "ask": ask, "bid_qty": bq, "ask_qty": aq, "age_s": round(at - times[i], 1)}
        if bid is None or ask is None or ask < bid:
            return dict(out, spread_pct=None, why="NO_TWO_SIDED_QUOTE")
        return dict(out, spread_pct=(ask - bid) / ((ask + bid) / 2) * 100)

    def seen(self, ticker: str, a: float, b: float) -> str:
        """Between a and b: NONE (no read), ONE_SIDED (read, but a side was missing every time) or TWO_SIDED."""
        times = self.at.get(ticker, [])
        rows = self.by.get(ticker, [])[bisect.bisect_left(times, a):bisect.bisect_right(times, b)]
        return "NONE" if not rows else "TWO_SIDED" if any(x[1] and x[2] and x[2] >= x[1] for x in rows) else "ONE_SIDED"


def why_unknown(state: str, quotes: Quotes, ticker: str, a: float, b: float) -> str:
    """A hole in the observation, a market that could not be traded, or just no trade. The last two are suspicions, not proof."""
    if state == "UNKNOWN_GAP":
        return "OBSERVATION_GAP"
    q = quotes.seen(ticker, a, b)
    if q == "NONE":
        return "OBSERVATION_GAP"
    kind = "EXIT" if state == "UNKNOWN_EXIT" else "ENTRY"
    return f"{kind}_{'NOT_POSSIBLE_SUSPECTED' if q == 'ONE_SIDED' else 'NO_TRADE_SEEN'}"


def costs(side: int, entry: float, leave: float, ticker: str, ev) -> dict:
    """The parts of ev.strict_cost_pct, one by one; their sum is the same cost. What is not in it is named, never 0."""
    return {"interest_pct": ev.cost_pct(side), "fee_pct": ev.STRICT_ROUND_TRIP_PCT, "slip_in_pct": ev.tick_size(entry, ticker) / entry * 100,
            "slip_out_pct": ev.tick_size(leave, ticker) / leave * 100, "total_pct": ev.strict_cost_pct(side, entry, leave, ticker),
            "borrow_fee_pct": None, "reverse_daily_fee_pct": None,
            "not_included": ["borrow_fee_pct", "reverse_daily_fee_pct"] if side < 0 else []}


def way(tape: oc.Tape, ticker: str, side: int, i: int, end: float) -> dict:
    """Best and worst OBSERVED trade from the entry (index i) to `end`, before cost, with their first times. No value is made up between two trades."""
    times, rows = tape.at[ticker], tape.ticks[ticker]
    j = bisect.bisect_right(times, end)
    a = rows[i][2]
    v = [side * (rows[k][2] / a - 1) * 100 for k in range(i, j)]
    marks = times[i:j] + [end]
    best, worst = v.index(max(v)), v.index(min(v))
    return {"basis": "OBSERVED_TRADES", "true_path": "UNKNOWN", "trades_seen": len(v), "longest_silence_s": max(b - a_ for a_, b in zip(marks, marks[1:])),
            "mfe_observed_pct": v[best], "mfe_time": rows[i + best][0], "mfe_after_s": times[i + best] - times[i],
            "mae_observed_pct": v[worst], "mae_time": rows[i + worst][0], "mae_after_s": times[i + worst] - times[i]}


def short_info(side: int, ticker: str, kinds: dict | None, quantity=None) -> dict:
    """Margin class by the exchange's list (monthly, with its date). Being lendable is not proof that a share could be borrowed then."""
    if side > 0:
        return {"needed": False}
    k = (kinds or {}).get("kinds", {}).get(ticker.replace(".T", ""))
    return {"needed": True, "margin_class": k, "class_as_of": (kinds or {}).get("as_of"), "class_read_at": (kinds or {}).get("generated_at"),
            "shortable_quantity": quantity, "checked_at": None, "could_borrow": "UNKNOWN", "price_restriction": "UNKNOWN",
            "why": NOT_RECORDED}


def path(tape: oc.Tape, quotes: Quotes, ticker: str, side: int, at: float, ev, *, kinds: dict | None = None, held_until: float | None = None) -> dict:
    """at = the decision in clock seconds; held_until = the exit of the rule itself (clock seconds), when there is one."""
    t0 = oc.trading(at)
    out = {"lane": "BACKTEST", "counterfactual": True, "real_submit_allowed": False, "ticker": ticker, "side": side, "decision_s": at,
           "order_assumed_s": oc.clock(t0 + oc.ENTRY_DELAY), "short": short_info(side, ticker, kinds)}
    main = tape.p2(ticker, side, at, ev.strict_cost_pct)
    if main["state"] == "NOT_APPLICABLE" and main.get("why") == "ENTRY_AFTER_15:20":
        return dict(out, entry_state="NOT_APPLICABLE", why=main["why"])
    if "entry_time" not in main and main["state"].startswith("UNKNOWN"):
        return dict(out, entry_state="UNKNOWN", why=why_unknown(main["state"], quotes, ticker, t0 + oc.ENTRY_DELAY, t0 + oc.ENTRY_WINDOW))
    i = bisect.bisect_left(tape.at[ticker], t0 + oc.ENTRY_DELAY)
    f, price = tape.at[ticker][i], tape.ticks[ticker][i][2]
    out.update(entry_state="FILLED", fill_time=tape.ticks[ticker][i][0], entry_price=price, entry_tick=ev.tick_size(price, ticker),
               entry_board=quotes.last(ticker, f), fill_basis="LAST_TRADE_SEEN", full_size="UNKNOWN", after={})
    for h in HORIZONS:
        g = tape._leave(ticker, side, i, h, ev.strict_cost_pct)
        end = f + h
        one = {"state": g["state"]}
        if g["state"] == "FILLED_CLOSED":
            one.update(exit_due_s=oc.clock(end), exit_time=g["exit_time"], exit_price=g["exit_price"],
                       exit_price_age_s=end - oc.trading(oc.sec(g["exit_time"])),
                       exit_tick=ev.tick_size(g["exit_price"], ticker), exit_board=quotes.last(ticker, end), gross_pct=g["gross_pct"],
                       net_pct=g["net_pct"], cost=costs(side, price, g["exit_price"], ticker, ev), way=way(tape, ticker, side, i, end))
        elif g["state"].startswith("UNKNOWN"):
            one["why"] = why_unknown(g["state"], quotes, ticker, end - oc.MAX_AGE, end)
        else:
            one["why"] = g.get("why")
        out["after"][str(h // 60)] = one
    if held_until is not None and oc.trading(held_until) >= f:
        out["held"] = way(tape, ticker, side, i, oc.trading(held_until))
    return out
