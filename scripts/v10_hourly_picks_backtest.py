# -*- coding: utf-8 -*-
"""OWNER 2026-12-29 (7): the past-day test of the hourly picks, pre-market and intraday apart; a fail is written on the tab.
It applies the same fixed rules (v10_hourly_picks.py) to the cockpit's past records. Heavy: only after the close.
  python -I v10_hourly_picks_backtest.py   -> HOME/過去の検証_v2.json and HOME/過去の検証_v2_YYYYMMDD.txt (the v1 files are kept)
Read only: records and the daily closes. It does not write to the heatmap cache (the usual turnover is built here in memory).
The daily closes come from a function given in hourly_picks_local.json ("closes_module_dir"; condition_bruteforce.daily)."""
import csv, json, random, sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import v10_hourly_picks as hp  # noqa: E402

TRIALS = 2000
LATE_START = "09:01:00"   # audit 8203014965 (7): a day whose records start after this has no opening price (値なし)


def rec_dir():
    return hp.MS2 / "records"


def day_data(day, codes):
    """1日の記録を1回だけ読む。銘柄ごとに 始値・最初の15分の高安・各時刻の値段/売買代金/VWAP・ヒートマップと同じ時刻ごとの売買代金・最後の値段"""
    f = rec_dir() / day / "market_snapshots.csv"
    if not f.is_file():
        return None
    cut = {s: s + ":05" for s in hp.SLOTS}
    D, first = {}, None
    with open(f, encoding="utf-8-sig", errors="replace", newline="") as fh:
        for r in csv.DictReader(fh):
            c = hp.code_of(r.get("ticker"))
            if c not in codes:
                continue
            t = str(r.get("captured_at") or "")[11:19]
            p, v, w = hp.num(r.get("price")), hp.num(r.get("volume")), hp.num(r.get("vwap"))
            if not t or not p or p <= 0:
                continue
            if t >= "09:00:00" and (first is None or t < first):
                first = t
            d = D.setdefault(c, {"open": None, "oh": None, "ol": None, "at": {}, "curve": {}, "last": None})
            if v and v > 0 and t >= "09:00:00":
                if d["open"] is None:
                    d["open"] = p
                if t < "09:15:00":
                    d["oh"] = p if d["oh"] is None else max(d["oh"], p)
                    d["ol"] = p if d["ol"] is None else min(d["ol"], p)
                if w and w > 0:
                    d["curve"][t[:5]] = v * w / 1e8
                if t >= hp.CLOSE_FROM:   # v2: only a price recorded at 15:30 or later
                    d["last"] = p
                for s in hp.SLOTS[2:]:
                    if t <= cut[s] and t >= "%02d:%02d:05" % divmod(hp.hm_min(s) - 5, 60):
                        d["at"][s] = {"price": p, "vwap": w if w and w > 0 else None, "yen": v * w / 1e8 if w and w > 0 else None, "time": t}
    late = first is None or first > LATE_START
    for c, d in D.items():
        if late:   # the first recorded price is not the opening price: nothing that needs the open is counted
            d["open"] = d["oh"] = d["ol"] = None
        d["late"] = late
        ks, i, last, row = sorted(d["curve"]), 0, None, []
        for s in hp.HM_SLOTS:
            while i < len(ks) and ks[i] < s:
                last = d["curve"][ks[i]]
                i += 1
            row.append(round(last, 3) if last else None)
        d["curve"] = row
    return D


def pre_data(day, codes):
    """寄り前：各回の時刻（＋5秒）までの最後の気配（5分以内）と、先物の前日比"""
    out = {s: {} for s in hp.PRE}
    f = rec_dir() / day / "preopen.csv"
    if f.is_file():
        with open(f, encoding="utf-8-sig", errors="replace", newline="") as fh:
            for r in csv.DictReader(fh):
                c, t = hp.code_of(r.get("ticker")), str(r.get("captured_at") or "")[11:19]
                q, ref, g = hp.num(r.get("quote_center")), hp.num(r.get("reference_price")), hp.num(r.get("gap_pct"))
                if c not in codes or not (q and q > 0 and ref and ref > 0 and g is not None):
                    continue
                for s in hp.PRE:
                    lo = "%02d:%02d:05" % divmod(hp.hm_min(s) - 5, 60)
                    if lo <= t <= s + ":05":
                        out[s][c] = {"quote": q, "gap": g, "ref": ref, "time": t}
    fut = {s: None for s in hp.PRE}
    f = rec_dir() / day / "futures_index.csv"
    if f.is_file():
        with open(f, encoding="utf-8-sig", errors="replace", newline="") as fh:
            for r in csv.DictReader(fh):
                if r.get("key") != "N225MF" or r.get("status") != "OK":
                    continue
                t = str(r.get("captured_at") or "")[11:19]
                if t > "09:00:05":
                    break
                for s in hp.PRE:
                    lo = "%02d:%02d:05" % divmod(hp.hm_min(s) - 5, 60)
                    if lo <= t <= s + ":05" and hp.num(r.get("change_pct")) is not None:
                        fut[s] = hp.num(r["change_pct"])
    return out, fut


def summary(rows, key, pools):
    v = [(r["day"], r[key]) for r in rows if r.get(key) is not None]
    if not v:
        return {"n": 0, "verdict": "値なし"}
    mean = sum(x for _, x in v) / len(v)
    days = sorted({d for d, _ in v})
    h = days[:len(days) // 2], days[len(days) // 2:]
    half = [[x for d, x in v if d in set(hh)] for hh in h]
    first, second = [(sum(x) / len(x)) if x else None for x in half]
    # ランダム：同じ日・同じ回・同じ向きで、同じ数の銘柄を、その回に値のそろった銘柄（空売りは貸借）から選ぶ
    groups = {}
    for r in rows:
        if r.get(key) is not None:
            groups.setdefault((r["day"], r["slot"], r["side"]), 0)
            groups[(r["day"], r["slot"], r["side"])] += 1
    rnd, wins = random.Random(20261229), 0
    for _ in range(TRIALS):
        tot, n = 0.0, 0
        for g, k in groups.items():
            pool = [x for x in pools.get(g, []) if x.get(key) is not None]
            if len(pool) < k:
                continue
            for x in rnd.sample(pool, k):
                tot += x[key]
                n += 1
        if n and tot / n < mean:
            wins += 1
    rp = round(wins / TRIALS * 100, 1)
    ok = len(v) >= 30 and mean > 0 and rp >= 95 and first is not None and first > 0 and second is not None and second > 0
    why = [w for w, bad in (("回数30未満", len(v) < 30), ("1回平均がマイナス", mean <= 0), ("ランダムに95%勝てない", rp < 95),
                            ("前半がマイナス", first is None or first <= 0), ("後半がマイナス", second is None or second <= 0)) if bad]
    return {"n": len(v), "mean_pct": round(mean, 3), "win_pct": round(sum(1 for _, x in v if x > 0) / len(v) * 100, 1),
            "random_pct": rp, "first_pct": None if first is None else round(first, 3), "second_pct": None if second is None else round(second, 3),
            "days": len(days), "verdict": "合格" if ok else "不合格（" + "・".join(why) + "）"}


def daily_closes(codes):
    """{code: {day: close}} from condition_bruteforce.daily (Yahoo daily bars) in the folder hourly_picks_local.json names"""
    d = json.loads(hp.LOCAL.read_text(encoding="utf-8-sig")).get("closes_module_dir")
    if not d:
        return {}
    sys.path.insert(0, str(d))
    import condition_bruteforce as cb
    out = {}
    for c in sorted(codes):
        try:
            out[c] = {k: v[3] for k, v in cb.daily(c + ".T", "1y").items()}
        except Exception:
            out[c] = {}
    return out


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hp.MS2 is None and not hp.configure_from_local():
        print("hourly_picks_local.json が無いか形が違うので止める（場所が分からない）")
        return 2
    now = datetime.now(hp.JST)
    if now.weekday() < 5 and "08:00" <= now.strftime("%H:%M") <= "15:35" and "--force" not in sys.argv:
        print("場中は動かさない（重い）")
        return 1
    hol, today = hp.holidays(), now.strftime("%Y-%m-%d")
    kinds = hp.kind_map()
    kinds_ok = kinds is not None
    live = hp.load(hp.MS2 / "live_ms2.json", {}) or {}
    names = {hp.code_of(r.get("ticker")): str(r.get("name") or "") for r in live.get("all_targets") or [] if isinstance(r, dict)}
    codes = set(names)
    days = [p.name for p in sorted(rec_dir().glob("20??-??-??")) if p.name < today and hp.trading_day(p.name, hol)]
    closes = daily_closes(codes)
    curves, rows, pools, used, late_days = [], [], {}, [], []
    for day in days:
        D = day_data(day, codes)
        if not D:
            continue
        base = {c: hp.median_base([cv.get(c) for cv in curves[-20:] if cv.get(c)]) for c in codes} if len(curves) >= 5 else {}
        curves.append({c: d["curve"] for c, d in D.items()})
        curves = curves[-25:]
        if any(d.get("late") for d in D.values()):
            late_days.append(day)
        P, F = pre_data(day, codes)
        close = {c: (closes.get(c) or {}).get(day) or (D.get(c) or {}).get("last") for c in codes}
        used.append(day)
        for slot in hp.SLOTS:
            if slot in hp.PRE:
                rws = [dict(P[slot][c], code=c, name=names[c]) for c in P[slot]]
                st_, _, buy, short = hp.select(slot, rws, kinds, F[slot], {}, hp.hm_min(slot), None)
            else:
                if not base:
                    continue
                rws = []
                for c, d in D.items():
                    a = d["at"].get(slot)
                    if a and d["open"]:
                        rws.append({"code": c, "name": names.get(c, c), "price": a["price"], "open": d["open"], "vwap": a["vwap"], "yen": a["yen"],
                                    "or_high": d["oh"], "or_low": d["ol"], "time": a["time"], "ref": None})
                st_, _, buy, short = hp.select(slot, rws, kinds, None, base, hp.hm_min(slot), None)
            if st_ != "OK":
                continue
            t30 = hp.AFTER30[slot]

            def res(c, side, p_in):
                p30 = close.get(c) if t30 == "close" else ((D.get(c) or {}).get("at", {}).get(t30) or {}).get("price")
                return {"day": day, "slot": slot, "side": side, "code": c, "r30": hp.ret(side, p_in, p30), "rclose": hp.ret(side, p_in, close.get(c))}
            pool_codes = [r["code"] for r in rws]
            for side, picks in (("buy", buy), ("short", short)):
                ent = lambda c: (D.get(c) or {}).get("open") if slot in hp.PRE else ((D.get(c) or {}).get("at", {}).get(slot) or {}).get("price")
                for p in picks:
                    rows.append(res(p["code"], side, ent(p["code"])))
                pools[(day, slot, side)] = [res(c, side, ent(c)) for c in pool_codes if side == "buy" or (kinds or {}).get(c) == "貸借銘柄"]
    pre = [r for r in rows if r["slot"] in hp.PRE]
    intra = [r for r in rows if r["slot"] not in hp.PRE]
    out = {"made_at": now.strftime("%Y-%m-%d %H:%M"), "rules_sha256": hp.RULES_SHA, "days": "%s〜%s・%d日" % (used[0], used[-1], len(used)) if used else "—",
           "pre": {"after30": summary(pre, "r30", pools), "close": summary(pre, "rclose", pools)},
           "intra": {"after30": summary(intra, "r30", pools), "close": summary(intra, "rclose", pools)}}
    v = [(l, e, out[k][ek]["verdict"]) for k, l in (("pre", "寄り前"), ("intra", "場中")) for ek, e in (("after30", "30分後"), ("close", "引け"))]
    good = ["%s・%s" % (l, e) for l, e, x in v if x == "合格"]
    out["verdict"] = "合格：" + "、".join(good) + ("（ほかは不合格）" if len(good) < 4 else "") if good else "不合格"
    out["verdict_note"] = "（寄り前・場中とも、30分後・引けのどちらも合格ライン（30回・費用込みプラス・ランダムに95%・前半後半プラス）を通っていません）" if not good else ""
    out["note"] = ("コクピットの記録の過去の日に、今日と同じ決まりを当てたもの。銘柄は今の監視100、貸借の種類は今の一覧、"
                   "場中のふだんの売買代金はその日より前の記録の日だけ（5日たまってから）。寄り前は始値で入る。引けは Yahoo の日足の終値。"
                   "地合いの「弱」は過去の分が無いので手法Bは数えていない（手法の印は成績の判定に使っていない）。"
                   "記録が9:01より後に始まった日（%d日：%s）は始値が分からないので、始値の要るもの（寄り前の入り・場中の寄りからの動き）を値なしにした。"
                   "引けは日足の終値、無ければ15:30以降に記録された値段だけ。%s研究のみ。" % (
                       len(late_days), "、".join(late_days) if late_days else "なし",
                       "" if kinds_ok else "貸借の一覧が読めなかったので、空売り側は数えていない（該当なしではない）。"))
    out["late_days"], out["kinds_readable"] = late_days, kinds_ok
    hp.save(hp.HOME / "過去の検証_v2.json", out)
    L = ["時間ごとの銘柄 過去の検証（決まり v2・SHA-256 %s）%s" % (hp.RULES_SHA[:12], out["made_at"]), "期間：" + out["days"], "判定：" + out["verdict"], ""]
    for k, l in (("pre", "寄り前（8:30・9:00）"), ("intra", "場中（9:30〜15:00）")):
        for ek, e in (("after30", "30分後"), ("close", "引け")):
            s = out[k][ek]
            L.append("%s・%s：回数 %s・費用込み1回平均 %s%%・勝率 %s%%・ランダムに勝つ %s%%・前半 %s%%・後半 %s%%・%s" % (
                l, e, s.get("n"), s.get("mean_pct"), s.get("win_pct"), s.get("random_pct"), s.get("first_pct"), s.get("second_pct"), s.get("verdict")))
    L += ["", out["note"]]
    (hp.HOME / ("過去の検証_v2_%s.txt" % now.strftime("%Y%m%d"))).write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))
    return 0


if __name__ == "__main__":
    sys.exit(main())
