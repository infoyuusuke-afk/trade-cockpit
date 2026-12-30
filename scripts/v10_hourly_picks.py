# -*- coding: utf-8 -*-
"""Hourly picks for the "今日の作戦" tab (OWNER 2026-12-29). Display and record only: no order, no voice, no signal.

It follows the rules file fixed before any result was seen (config/hourly_picks_rules_v2_20261230.json, SHA-256 below;
v2 = v1 with only the close sentence changed, audit 8203014965 item 2. v1 day records are not mixed into the v2 figures).
If the rules file differs from that hash it stops. Every slot is fixed once at its time with a SHA-256 and never rewritten.
  python -I v10_hourly_picks.py              fix the slot of this time, add the later prices (30 min / close), write the view
  python -I v10_hourly_picks.py --out DIR    write the view and the day records under DIR instead (for trials)
Where things are on the PC is read from hourly_picks_local.json next to this script (not in the repository).
Reads: live_ms2.json (the cockpit's values now), the tail of records/<day>/futures_index.csv, margin_kind_v1.json,
the heatmap cache (usual turnover) and the past-day test result. It never opens Excel and runs apart from the Collector."""
import csv, hashlib, io, json, os, re, statistics as st, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path

JST = timezone(timedelta(hours=9))
RULES_SHA = "796a618e335e75f82906b16b3f01c64d840bd5308f8b5601cf39132b98dc6ce6"   # v2（v1 は 347889c8…、記録は混ぜない）
RULES_FIXED_AT = "2026-12-30 08:32"
RULES_V1_SHA = "347889c8d56961e257dafaf49ce0ead51db9145018d9ae4aa7c66b854a11b82a"
CLOSE_FROM = "15:30:00"   # v2: 引けは15:30以降に記録された値段だけ
METHODS_NOTE = "手法A〜Dの印は、時刻と値段の位置だけで付けたおおまかな当てはめで、手法のサインではありません（手法A〜Dの成績として読まない）"
LOCAL = Path(__file__).resolve().with_name("hourly_picks_local.json")
# set by configure(): MS2 = the cockpit's files folder, HOME = where the day records and the past test live,
# RULES = the fixed rules file, CACHE = the heatmap cache folder, SCHED = the file that holds HOLIDAYS = {...}
MS2 = HOME = RULES = CACHE = SCHED = None


def configure(ms2, home, rules, cache, holidays_from):
    global MS2, HOME, RULES, CACHE, SCHED
    MS2, HOME, RULES, CACHE, SCHED = Path(ms2), Path(home), Path(rules), Path(cache), Path(holidays_from)


def configure_from_local():
    """True when hourly_picks_local.json gives every place"""
    try:
        c = json.loads(LOCAL.read_text(encoding="utf-8-sig"))
        configure(c["ms2_files"], c["home"], c["rules"], c["cache"], c["holidays_from"])
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


SLOTS = ["08:30", "09:00", "09:30", "10:00", "10:30", "11:00", "11:30", "12:30", "13:00", "13:30", "14:00", "14:30", "15:00"]
PRE = ("08:30", "09:00")
AFTER30 = {"08:30": "09:30", "09:00": "09:30", "09:30": "10:00", "10:00": "10:30", "10:30": "11:00", "11:00": "11:30",
           "11:30": "12:30", "12:30": "13:00", "13:00": "13:30", "13:30": "14:00", "14:00": "14:30", "14:30": "15:00", "15:00": "close"}
HM_SLOTS = ["%02d:%02d" % divmod(m, 60) for m in list(range(545, 691, 5)) + list(range(755, 931, 5))]   # ヒートマップと同じ
FIX_WINDOW_MIN, LIVE_MAX_AGE_S, ROW_MAX_AGE_S = 10, 120, 300
PRE_DIFF, RATIO_MIN, C_MOVE, NEAR, D_GAP = 1.0, 2.0, 0.5, 0.5, -1.0
MAX_N, MIN_N = 3, 30
COST_RT, LEND_DAY = 0.10, 1.15 / 365
TICKS = ((3000, 1), (5000, 5), (30000, 10), (50000, 50), (300000, 100), (500000, 500), (3000000, 1000), (5000000, 5000))
NOTE = "研究のみ。決まった計算で選んだ銘柄を、その時刻で固めたもの。売買の合図ではありません。"


def tick(p):
    for lim, t in TICKS:
        if p <= lim:
            return t
    return 10000


def num(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def load(p, default=None):
    try:
        v = json.loads(Path(p).read_text(encoding="utf-8-sig"))
        return v
    except (OSError, ValueError):
        return default


def load_retry(p, tries=10, wait=0.3):
    """読めるまで0.3秒あけて10回まで。だめなら None（書き替えの一瞬・ほかの読み手と重なった時）"""
    for i in range(tries):
        v = load(p, None)
        if v is not None:
            return v
        if i + 1 < tries:
            time.sleep(wait)
    return None


def save(p, v, tries=10, wait=0.3):
    """一時ファイルに書いて置き換える。置き換えが失敗したら（Gateway が開いている間など）少し待ってやり直す。だめなら OSError"""
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    t = Path(str(p) + ".tmp")
    t.write_text(json.dumps(v, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    for i in range(tries):
        try:
            os.replace(t, p)
            return
        except OSError:
            if i + 1 == tries:
                raise
            time.sleep(wait)


def holidays():
    try:
        t = SCHED.read_text(encoding="utf-8")
        m = re.search(r"HOLIDAYS\s*=\s*\{([^}]*)\}", t)
        return set(re.findall(r"\d{4}-\d{2}-\d{2}", m.group(1))) if m else set()
    except OSError:
        return set()


def trading_day(day, hol=None):
    d = datetime.strptime(day, "%Y-%m-%d")
    return d.weekday() < 5 and day not in (hol if hol is not None else holidays())


def hm_min(hm):
    return int(hm[:2]) * 60 + int(hm[3:5])


def usual(base, minute):
    """ヒートマップの画面と同じ：その分までのふだんの売買代金（億円）。5分の間は直線、昼休みは除く"""
    if not isinstance(base, list) or minute < 545:
        return None
    m = minute if minute <= 690 else 690 if minute < 750 else min(minute, 930) - 60
    k = (m - 545) / 5
    i = int(k)
    a = num(base[i]) if i < len(base) else None
    b = num(base[min(i + 1, len(base) - 1)])
    return None if a is None else a if b is None else a + (b - a) * (k - i)


def median_base(curves):
    """過去の日（最大20日）の同じ時刻までの売買代金の真ん中。5日未満の時刻は None"""
    out = []
    for i in range(len(HM_SLOTS)):
        v = [r[i] for r in curves if isinstance(r, list) and i < len(r) and r[i]]
        out.append(round(st.median(v), 3) if len(v) >= 5 else None)
    return out


def bases_from_cache(today):
    ds = sorted(p.stem for p in CACHE.glob("20??-??-??.json") if p.stem < today)
    days = [load(CACHE / (d + ".json"), {}) for d in ds[-25:]]
    days = [d for d in days if isinstance(d, dict) and d][-20:]
    codes = set().union(*[set(d) for d in days]) if days else set()
    return {c: median_base([d.get(c) for d in days if d.get(c)]) for c in codes}


def code_of(t):
    return str(t or "").replace(".T", "")


def kind_map():
    """貸借の一覧 {code: 種類}。読めない・中身が無い時は None（「該当なし」とは分けて「貸借の一覧が読めない」と出す）"""
    k = load_retry(MS2 / "margin_kind_v1.json", tries=3)
    k = k.get("kinds") if isinstance(k, dict) else None
    return k if isinstance(k, dict) and k else None


KIND_UNREAD = "貸借の一覧が読めない（margin_kind_v1.json）ので、空売り側は選べていません（該当なしではありません）"


def future_chg(day, now):
    """今日の futures_index.csv の最後の N225MF（status OK・5分以内）の前日比。無ければ None"""
    f = MS2 / "records" / day / "futures_index.csv"
    try:
        with open(f, "rb") as fh:
            fh.seek(0, 2)
            n = fh.tell()
            fh.seek(max(0, n - 262144))
            tail = fh.read().decode("utf-8-sig", errors="replace")
    except OSError:
        return None, None
    head = "captured_at,key,code,configured_month,contract_code,contract_month_seen,status,name,price,source_clock,source_precision,lag_seconds,lag_min_seconds,lag_max_seconds,change_pct"
    lines = [l for l in tail.splitlines() if '"N225MF"' in l]
    for row in reversed(list(csv.reader(io.StringIO("\n".join(lines))))):
        r = dict(zip(head.split(","), row))
        try:
            at = datetime.fromisoformat(r["captured_at"])
        except (KeyError, ValueError):
            continue
        if r.get("status") == "OK" and num(r.get("change_pct")) is not None and timedelta(0) <= now - at <= timedelta(minutes=5):
            return num(r["change_pct"]), r["captured_at"][11:19]
        break
    return None, None


def row_fresh(r, day, now):
    at = str(r.get("source_timestamp_at") or "")
    if at[:10] != day:
        return False
    try:
        return 0 <= (now - datetime.fromisoformat(at)).total_seconds() <= ROW_MAX_AGE_S
    except ValueError:
        return False


def methods_for(side, slot, x, market_state):
    """決まりの methods（A〜D）。寄り前は なし"""
    if slot in PRE:
        return []
    out = []
    if side == "buy" and slot in ("09:30", "10:00"):
        out.append("A")
    if side == "short" and slot in ("09:30", "10:00") and "弱" in str(market_state or ""):
        out.append("B")
    p, oh, ol, op, ref = x.get("price"), x.get("or_high"), x.get("or_low"), x.get("open"), x.get("ref")
    if side == "buy" and x.get("move") is not None and x["move"] >= C_MOVE and oh and 0 <= (p / oh - 1) * 100 <= NEAR:
        out.append("C")
    if side == "short" and op and ref and (op / ref - 1) * 100 <= D_GAP and ol and -NEAR <= (p / ol - 1) * 100 <= 0:
        out.append("D")
    return out


def next_check(side, slot, vwap):
    if slot in PRE:
        return "寄り値が気配から大きく%sがらないか。9:30に始値とVWAPより%sか" % (("下", "上") if side == "buy" else ("上", "下"))
    v = "%s円" % (("%.1f" % vwap).rstrip("0").rstrip(".")) if vwap else "値なし"
    if side == "buy":
        return "VWAP（%s）を割ったら外れ。次の回にも寄りからの動きがプラスで倍率2倍以上か" % v
    return "VWAP（%s）を上に抜けたら外れ。次の回にも寄りからの動きがマイナスで倍率2倍以上か" % v


def select(slot, rows, kinds, fut, bases, minute, market_state):
    """決まりどおりに選ぶ。rows = [{code,name,price,time,quote,gap,open,ref,vwap,yen,or_high,or_low}]（新しい値だけ）。
    返り値 (status, note, buy, short)。status は OK / 値なし。kinds が None（貸借の一覧が読めない）なら空売り側は出さない"""
    buy, short = [], []
    kinds = kinds or {}
    if slot in PRE:
        q = [r for r in rows if r.get("quote") and r.get("gap") is not None]
        if not q:
            return "値なし", "気配のある銘柄がありません", [], []
        if fut is None:
            return "値なし", "日経225ミニ先物の値がありません（差が出せない）", [], []
        for r in q:
            d = round(r["gap"] - fut, 3)
            item = dict(r, diff=d)
            if d >= PRE_DIFF:
                buy.append(item)
            elif d <= -PRE_DIFF and kinds.get(r["code"]) == "貸借銘柄":
                short.append(item)
        buy.sort(key=lambda x: (-x["diff"], x["code"]))
        short.sort(key=lambda x: (x["diff"], x["code"]))
        mk = lambda x, side: {"code": x["code"], "name": x["name"], "price": x["quote"], "time": x["time"],
                              "reason": "気配 %+.2f%% − 先物 %+.2f%% = 差 %+.2f%%" % (x["gap"], fut, x["diff"]),
                              "methods": [], "next": next_check(side, slot, None), "diff": x["diff"]}
        return "OK", "", [mk(x, "buy") for x in buy[:MAX_N]], [mk(x, "short") for x in short[:MAX_N]]
    ok = []
    for r in rows:
        if not (r.get("price") and r.get("open") and r.get("vwap") and r.get("yen")):
            continue
        u = usual(bases.get(r["code"]), minute)
        if not u or u <= 0:
            continue
        x = dict(r, move=round((r["price"] / r["open"] - 1) * 100, 3), ratio=round(r["yen"] / u, 2))
        ok.append(x)
    if not ok:
        return "値なし", "寄りからの動き・VWAP・ふだんの売買代金のそろった銘柄がありません", [], []
    for x in ok:
        if x["ratio"] < RATIO_MIN:
            continue
        if x["price"] > x["vwap"] and x["move"] > 0:
            buy.append(x)
        elif x["price"] < x["vwap"] and x["move"] < 0 and kinds.get(x["code"]) == "貸借銘柄":
            short.append(x)
    buy.sort(key=lambda x: (-x["move"], x["code"]))
    short.sort(key=lambda x: (x["move"], x["code"]))

    def mk(x, side):
        return {"code": x["code"], "name": x["name"], "price": x["price"], "time": x["time"],
                "reason": "寄りから %+.2f%%・VWAPより%s・出来高の倍率 %.1f倍" % (x["move"], "上" if side == "buy" else "下", x["ratio"]),
                "methods": methods_for(side, slot, x, market_state), "next": next_check(side, slot, x["vwap"]),
                "move": x["move"], "ratio": x["ratio"], "vwap": x["vwap"]}
    return "OK", "", [mk(x, "buy") for x in buy[:MAX_N]], [mk(x, "short") for x in short[:MAX_N]]


def sha_of(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def live_rows(live, day, now):
    out = []
    for r in live.get("all_targets") or []:
        if not isinstance(r, dict):
            continue
        c = code_of(r.get("ticker"))
        name = re.sub(r"（[^）]*）$", "", str(r.get("name") or c))
        q, ref = num(r.get("preopen_quote")), num(r.get("reference_price"))
        o = {"code": c, "name": name, "ref": ref if ref and ref > 0 else None}
        if q and q > 0 and ref and ref > 0:
            o.update(quote=q, gap=num(r.get("preopen_gap_pct")), time=str(live.get("updated_at") or "")[11:19])
        if row_fresh(r, day, now):
            p, v, w = num(r.get("price")), num(r.get("volume")), num(r.get("vwap"))
            o.update(price=p if p and p > 0 else None, open=num(r.get("open_price")) or None, vwap=w if w and w > 0 else None,
                     yen=(v * w / 1e8) if v and w and v > 0 and w > 0 else None, or_high=num(r.get("or_high")) or None,
                     or_low=num(r.get("or_low")) or None, time=str(r.get("source_timestamp_at"))[11:19])
        out.append(o)
    return out


def ret(side, p_in, p_out):
    """費用込みの変化率（%）。値が無ければ None"""
    if not p_in or not p_out:
        return None
    g = (p_out / p_in - 1) * 100 if side == "buy" else (1 - p_out / p_in) * 100
    c = COST_RT + 2 * tick(p_in) / p_in * 100 + (LEND_DAY if side == "short" else 0)
    return round(g - c, 3)


def results_of(rec):
    """1日の記録から、選んだ銘柄ごとの 入り・30分後・引け と費用込みの変化率"""
    trail, close, opens = rec.get("trail") or {}, rec.get("close") or {}, rec.get("open") or {}
    out = []
    for slot, s in sorted((rec.get("slots") or {}).items()):
        if s.get("status") != "OK":
            continue
        for side in ("buy", "short"):
            for p in s.get(side) or []:
                c = p["code"]
                p_in = num(opens.get(c)) if slot in PRE else num(p.get("price"))
                t30 = AFTER30.get(slot)
                p30 = num(close.get(c)) if t30 == "close" else num((trail.get(t30) or {}).get(c))
                pc = num(close.get(c))
                out.append({"day": rec["day"], "slot": slot, "side": side, "code": c, "methods": p.get("methods") or [],
                            "in": p_in, "p30": p30, "close": pc, "r30": ret(side, p_in, p30), "rclose": ret(side, p_in, pc)})
    return out


def agg(rows, key):
    v = [r[key] for r in rows if r.get(key) is not None]
    if not v:
        return {"n": 0, "mean_pct": None, "win_pct": None, "state": "値なし"}
    return {"n": len(v), "mean_pct": round(sum(v) / len(v), 3), "win_pct": round(sum(1 for x in v if x > 0) / len(v) * 100, 1),
            "state": "検証中" if len(v) < MIN_N else "30回以上"}


def stats(all_rows):
    out = {"by_method": [], "by_slot": [], "by_day": []}
    for side in ("buy", "short"):
        rs = [r for r in all_rows if r["side"] == side]
        for m in ("A", "B", "C", "D", "なし"):
            g = [r for r in rs if (m in r["methods"]) or (m == "なし" and not r["methods"])]
            if g:
                out["by_method"].append({"side": side, "key": m, "after30": agg(g, "r30"), "close": agg(g, "rclose")})
        for s in SLOTS:
            g = [r for r in rs if r["slot"] == s]
            if g:
                out["by_slot"].append({"side": side, "key": s, "after30": agg(g, "r30"), "close": agg(g, "rclose")})
    for d in sorted({r["day"] for r in all_rows}, reverse=True)[:30]:
        for side in ("buy", "short"):
            g = [r for r in all_rows if r["day"] == d and r["side"] == side]
            if g:
                out["by_day"].append({"side": side, "key": d, "after30": agg(g, "r30"), "close": agg(g, "rclose")})
    return out


def close_from_records(day, codes):
    """コクピットが15:40に止まっていた時だけ：当日の market_snapshots.csv の、15:30以降に記録された各銘柄の最後の値段（v2）"""
    f, last = MS2 / "records" / day / "market_snapshots.csv", {}
    try:
        with open(f, encoding="utf-8-sig", errors="replace", newline="") as fh:
            for r in csv.DictReader(fh):
                c = code_of(r.get("ticker"))
                at = str(r.get("captured_at") or "")
                if c in codes and num(r.get("price")) and at[:10] == day and at[11:19] >= CLOSE_FROM:
                    last[c] = num(r["price"])
    except OSError:
        pass
    return last


def main(argv):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if MS2 is None and not configure_from_local():
        print("hourly_picks_local.json が無いか形が違うので止める（場所が分からない）")
        return 2
    out_dir = Path(argv[argv.index("--out") + 1]) if "--out" in argv else None
    # audit 8203014965 (5): the live file is read first and the time is taken after it, so a write in between is not "from the future"
    live = load_retry(MS2 / "live_ms2.json")   # Collector が書き替える一瞬は読めない（12/29 15:32 に別の定時で PermissionError）
    live = live if isinstance(live, dict) else {}
    now = datetime.now(JST).replace(microsecond=0)
    if "--now" in argv:   # 試し用
        now = datetime.strptime(argv[argv.index("--now") + 1], "%Y-%m-%d %H:%M").replace(tzinfo=JST)
    day, hm = now.strftime("%Y-%m-%d"), now.strftime("%H:%M")
    if not trading_day(day):
        print("休みの日なので何もしない", day)
        return 0
    rules_ok = RULES.is_file() and hashlib.sha256(RULES.read_bytes()).hexdigest() == RULES_SHA
    if not rules_ok:
        print("決まりのファイルが固めた時と違うので止める")
        return 2
    day_file = (out_dir or HOME) / "日" / (day + ".json")
    out_file = (out_dir / "hourly_picks_v1.json") if out_dir else (MS2 / "hourly_picks_v1.json")
    # audit 8203014965 (1): a day file that exists but cannot be read (or has another rules hash) is never replaced by an
    # empty day: read again, and if it still fails, stop without writing anything (the fixed slots stay as they are)
    if day_file.exists():
        rec = load_retry(day_file)
        if not isinstance(rec, dict) or not isinstance(rec.get("slots"), dict):
            print("今日の記録ファイルがあるのに読めないので、書かずに止める（固めた回は消さない）", day_file.name)
            return 3
        if rec.get("rules_sha256") != RULES_SHA:
            print("今日の記録ファイルの決まりのハッシュが違うので、書かずに止める", day_file.name)
            return 3
        for k in ("trail", "close", "open"):
            rec.setdefault(k, {})
    else:
        rec = {"day": day, "rules_sha256": RULES_SHA, "slots": {}, "trail": {}, "close": {}, "open": {}}
    try:
        upd = datetime.strptime(str(live.get("updated_at"))[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=JST)
        live_ok = upd.strftime("%Y-%m-%d") == day and 0 <= (now - upd).total_seconds() <= LIVE_MAX_AGE_S and live.get("real_submit_allowed") is False
    except ValueError:
        live_ok = False
    rows = live_rows(live, day, now) if live_ok else []
    by = {r["code"]: r for r in rows}
    # 1) 時刻の回を固める（10分以内・まだ固めていない回だけ）。過ぎた回で何も無いものは「記録なし」
    for slot in SLOTS:
        if slot in rec["slots"]:
            continue
        lag = hm_min(hm) - hm_min(slot)
        if lag < 0:
            continue
        if lag >= FIX_WINDOW_MIN or not live_ok:
            if lag >= FIX_WINDOW_MIN or slot == max(s for s in SLOTS if hm_min(s) <= hm_min(hm)):
                why = "時刻に固められなかった" if lag >= FIX_WINDOW_MIN else "コクピットの値が古い・止まっている"
                rec["slots"][slot] = {"status": "記録なし", "note": why, "fixed_at": now.strftime("%H:%M:%S")}
            continue
        fut, fut_at = future_chg(day, now) if slot in PRE else (None, None)
        kinds = kind_map()
        status, note, buy, short = select(slot, rows, kinds, fut, bases_from_cache(day) if slot not in PRE else {},
                                          hm_min(hm), live.get("market_state"))
        body = {"day": day, "slot": slot, "status": status, "note": note, "buy": buy, "short": short,
                "short_note": KIND_UNREAD if status == "OK" and kinds is None else "",
                "future": {"chg": fut, "at": fut_at} if slot in PRE else None, "market_state": live.get("market_state"),
                "fixed_at": now.strftime("%H:%M:%S"), "rules_sha256": RULES_SHA}
        body["sha256"] = sha_of(body)
        rec["slots"][slot] = body
    # 2) 前の回の銘柄の今の値段（30分後に使う）・始値・引け
    picked = {p["code"] for s in rec["slots"].values() if s.get("status") == "OK" for side in ("buy", "short") for p in s.get(side) or []}
    if live_ok and hm in SLOTS and hm not in rec["trail"]:
        rec["trail"][hm] = {c: by[c]["price"] for c in picked if c in by and by[c].get("price")}
    if live_ok and hm >= "09:30":
        for c in picked:
            if c not in rec["open"] and c in by and by[c].get("open"):
                rec["open"][c] = by[c]["open"]
    if hm >= "15:31" and not rec.get("close_done"):
        # v2: only a price recorded at 15:30 or later is a close (else 値なし)
        got = {c: by[c]["price"] for c in picked if c in by and by[c].get("price") and str(by[c].get("time") or "") >= CLOSE_FROM} if live_ok else {}
        miss = picked - set(got)
        if miss:
            got.update({c: v for c, v in close_from_records(day, miss).items()})
        rec["close"], rec["close_done"] = got, True
        rec["close_from"] = "コクピット（15:30以降の値）" if live_ok else "記録の15:30以降の最後の値段"
    try:
        save(day_file, rec)
    except OSError as e:
        print("今日の記録ファイルを書けないので止める（前のファイルはそのまま）", type(e).__name__)
        return 4
    # 3) 成績（全部の日）と画面のファイル
    # audit 8203014965 (1): a day that cannot be read is said on the screen, not dropped in silence; v1 days are counted apart
    all_rows, unread, other = [], [], []
    for f in sorted(((out_dir or HOME) / "日").glob("20??-??-??.json")):
        r = rec if f.stem == day else load_retry(f, tries=3)
        if not isinstance(r, dict) or not isinstance(r.get("slots"), dict):
            unread.append(f.stem)
        elif r.get("rules_sha256") != RULES_SHA:
            other.append(f.stem)
        else:
            all_rows += results_of(r)
    today_rows = {(r["slot"], r["side"], r["code"]): r for r in all_rows if r["day"] == day}
    slots_out = []
    for slot in SLOTS:
        s = rec["slots"].get(slot)
        if not s:
            slots_out.append({"slot": slot, "status": "まだ"})
            continue
        o = {k: s.get(k) for k in ("slot", "status", "note", "fixed_at", "sha256", "future", "market_state", "short_note")}
        o["slot"] = slot
        for side in ("buy", "short"):
            o[side] = [dict(p, **{k: (today_rows.get((slot, side, p["code"])) or {}).get(k) for k in ("in", "p30", "close", "r30", "rclose")})
                       for p in s.get(side) or []]
        slots_out.append(o)
    past = load(HOME / "過去の検証_v2.json", None)
    view = {"schema_version": "100b-v10-hourly-picks-v1", "day": day, "made_at": now.strftime("%Y-%m-%d %H:%M:%S"),
            "rules": {"sha256": RULES_SHA, "fixed_at": RULES_FIXED_AT, "file": RULES.name, "version": "v2"}, "slots": slots_out,
            "after30_of": AFTER30, "stats": stats(all_rows), "stats_days": len({r["day"] for r in all_rows}), "min_n": MIN_N,
            "stats_unread_days": unread, "stats_other_rules_days": other, "methods_note": METHODS_NOTE,
            "cost_note": "費用込み：往復0.10%＋片道1ティック×2、空売りは貸株料 年1.15%の1日分（逆日歩は入れていない）",
            "past": past if isinstance(past, dict) else None, "note": NOTE, "real_submit_allowed": False, "trade_instruction": False}
    try:
        save(out_file, view)
    except OSError as e:
        print("画面のファイルを書けなかった（やり直しても）。今日の記録は書けている", type(e).__name__)
        return 5
    print(day, hm, "回", {k: v.get("status") for k, v in rec["slots"].items()}, "→", out_file)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
