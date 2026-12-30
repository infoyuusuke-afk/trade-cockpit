"""OWNER 2026-12-29 「今日の作戦タブに時間ごとの銘柄を足す版を作って」: the PC's hourly_picks.py (rules fixed beforehand with their SHA-256)
writes /hourly_picks.json; the 今日の作戦 tab shows, for 8:30, 9:00, 9:30 … 15:00, up to 3 buys and 3 shorts of the 100 fixed at that time
with a hash (該当なし / 値なし / 記録なし as they are), each with code, name, reason, price and time, method A〜D or なし, what to look at next,
and the change after cost 30 minutes later and at the close; a method the analyst's newest answer stops is grey 止める; the figures by method,
time and day are 検証中 under 30; the past test is split into before the open and in the session, and 不合格 is written on the tab.
No voice, no sign, no order card, no order. Made-up values only."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
GW = (ROOT / "downloads" / "AI_COCKPIT_GATEWAY_V10.ps1").read_text(encoding="utf-8")


def tab():
    a = HTML.index("OWNER 2026-12-10 「これを別のタブで作成して当日の手法・シナリオをもっとわかりやすくまとめて作成して」")
    return HTML[a:HTML.index("</script>", a)]


def part():
    w = tab()
    return w[w.index("  // OWNER 2026-12-29 「今日の作戦タブに時間ごとの銘柄を足す版を作って」"):w.index("  function paint(){")]


def helper(name):
    m = re.search(r"^  const %s=.*$" % re.escape(name), tab(), re.M)
    return m.group(0)


P = lambda code, name, price, t, methods, r30=None, rclose=None, reason="架空の理由": {
    "code": code, "name": name, "price": price, "time": t, "reason": reason, "methods": methods, "next": "架空の次に見る条件", "r30": r30, "rclose": rclose}
VIEW = {
    "schema_version": "100b-v10-hourly-picks-v1", "day": "2030-01-09", "made_at": "2030-01-09 10:31:00", "real_submit_allowed": False, "trade_instruction": False,
    "rules": {"sha256": "ab" * 32, "fixed_at": "2030-01-01 12:00", "file": "架空の決まり.json"}, "min_n": 30, "stats_days": 3,
    "after30_of": {"08:30": "09:30", "09:00": "09:30", "09:30": "10:00", "10:00": "10:30", "10:30": "11:00", "11:00": "11:30", "11:30": "12:30",
                   "12:30": "13:00", "13:00": "13:30", "13:30": "14:00", "14:00": "14:30", "14:30": "15:00", "15:00": "close"},
    "cost_note": "架空の費用", "note": "架空の注意",
    "slots": [
        {"slot": "08:30", "status": "記録なし", "note": "コクピットの値が古い・止まっている", "fixed_at": "08:30:02"},
        {"slot": "09:00", "status": "値なし", "note": "日経225ミニ先物の値がありません（差が出せない）", "fixed_at": "09:00:01"},
        {"slot": "09:30", "status": "OK", "fixed_at": "09:30:03", "sha256": "cd" * 32,
         "buy": [P("9001", "架空A<b>", 1000, "09:29:58", ["A", "C"], 0.5, -0.25)], "short": [P("9002", "架空B", 2000, "09:29:50", ["D"], -0.1, None)]},
        {"slot": "10:00", "status": "OK", "fixed_at": "10:00:02", "sha256": "ef" * 32, "buy": [], "short": [P("9003", "架空C", 3000, "09:59:40", [], None, None)]},
        {"slot": "10:30", "status": "OK", "fixed_at": "10:30:01", "sha256": "12" * 32, "buy": [], "short": []},
    ] + [{"slot": s, "status": "まだ"} for s in ("11:00", "11:30", "12:30", "13:00", "13:30", "14:00", "14:30", "15:00")],
    "stats": {"by_method": [{"side": "buy", "key": "A", "after30": {"n": 5, "mean_pct": 0.2, "win_pct": 60.0}, "close": {"n": 0}},
                            {"side": "short", "key": "なし", "after30": {"n": 31, "mean_pct": -0.3, "win_pct": 40.0}, "close": {"n": 31, "mean_pct": -0.1, "win_pct": 45.0}}],
              "by_slot": [{"side": "buy", "key": "09:30", "after30": {"n": 5, "mean_pct": 0.2, "win_pct": 60.0}, "close": {"n": 5, "mean_pct": -0.2, "win_pct": 40.0}}],
              "by_day": [{"side": "buy", "key": "2030-01-08", "after30": {"n": 2, "mean_pct": 0.1, "win_pct": 50.0}, "close": {"n": 2, "mean_pct": 0.3, "win_pct": 100.0}}]},
    "past": {"made_at": "2030-01-08 16:00", "days": "2029-10-01〜2030-01-08・60日", "verdict": "不合格", "verdict_note": "（架空の理由）", "note": "架空の偏り",
             "pre": {"after30": {"n": 40, "mean_pct": -0.2, "random_pct": 30.0, "first_pct": -0.1, "second_pct": -0.3, "verdict": "不合格（1回平均がマイナス）"},
                     "close": {"n": 0, "verdict": "値なし"}},
             "intra": {"after30": {"n": 120, "mean_pct": 0.01, "random_pct": 60.0, "first_pct": 0.1, "second_pct": -0.08, "verdict": "不合格（ランダムに95%勝てない・後半がマイナス）"},
                       "close": {"n": 120, "mean_pct": -0.05, "random_pct": 40.0, "first_pct": -0.02, "second_pct": -0.08, "verdict": "不合格（1回平均がマイナス）"}}},
}

RUN = r"""
const inp=JSON.parse(require("fs").readFileSync(0,"utf8")),cases=inp.cases,js=inp.js;   // on stdin: too long for a Windows command line
eval(js);
const out={};
for(const [k,c] of Object.entries(cases))out[k]=hourlyHtml(c.hp,c.day,c.stop,c.now,c.open);
console.log(JSON.stringify(out));
"""


class HourlyPicks(unittest.TestCase):
    def test_the_gateway_serves_the_file_as_is_when_safe(self):
        self.assertIn("function Get-HourlyPicksView([string]$RuntimeDir) {", GW)
        f = GW[GW.index("function Get-HourlyPicksView"):GW.index("# OWNER 2026-12-15: the prices of the theme stocks outside the 100")]
        self.assertIn("Join-Path $RuntimeDir 'hourly_picks_v1.json'", f)
        self.assertIn("[string]$view.schema_version -cne '100b-v10-hourly-picks-v1' -or $view.real_submit_allowed -ne $false -or", f)
        self.assertIn("$view.trade_instruction -ne $false", f)
        self.assertIn("ReparsePoint", f)
        self.assertIn("$item.Length -gt 524288", f)
        self.assertIn("if ($path -eq '/hourly_picks.json') {", GW)
        self.assertIn("$hourView = Get-HourlyPicksView $RuntimeDir", GW)

    def test_the_tab_reads_it_only_when_its_flags_are_safe(self):
        w = tab()
        self.assertIn('h=await get("/hourly_picks.json")', w)
        self.assertIn('hp=h&&h.schema_version==="100b-v10-hourly-picks-v1"&&h.real_submit_allowed===false&&h.trade_instruction===false&&Array.isArray(h.slots)?h:null;', w)
        self.assertIn("+scen+hourlyBox(day,main,u)+raw+", w)
        self.assertEqual(w.count("+rankBox(day)+hourlyBox(day,null,null);return;}"), 2)
        # audit 8179315963: an unreadable stop list is passed as null (not as "none stopped"); the open / closed choices are the reader's clicks
        self.assertIn("u.stop!==null&&u.stop!==undefined?codesIn(u.stop):null,jstNow(),hpOpen);", w)
        self.assertIn('if(d&&d.tagName==="DETAILS"&&d.dataset&&d.dataset.hpk&&d.closest(".tp-hp"))hpOpen[today()+"|"+d.dataset.hpk]=!d.open;', w)

    def test_display_only(self):
        w = part()
        for bad in ("speak(", "Speak(", "speechSynthesis", "/order", "submit(", "\"POST\"", "method:", "sendBeacon", "XMLHttpRequest", "new Audio", ".play(",
                    "localStorage", "cockpitVoice", "orderCard", "fetch("):
            self.assertNotIn(bad, w)
        self.assertNotRegex(w, r"'\+[a-z]+\.[a-z_0-9]+\+'")   # no field goes in raw

    def test_the_methods_are_the_fixed_four(self):
        self.assertIn('const HP_LET={A:"R1",B:"R2",C:"R4",D:"R5"};', part())

    @unittest.skipUnless(shutil.which("node"), "node is needed")
    def test_the_box(self):
        js = "\n".join(helper(n) for n in ("esc", "num", "cls", "codesIn")) + "\n" + part()
        holiday = dict(VIEW)
        other_day = dict(VIEW, day="2030-01-08")
        # audit 8203014965 (1)(3): an unreadable past day and an unreadable 貸借 list (made-up)
        unread = dict(VIEW, stats_unread_days=["2030-01-05"], stats_other_rules_days=["2030-01-02", "2030-01-03"],
                      slots=[dict(s, short_note="貸借の一覧が読めない（架空）") if s["slot"] == "10:30" else s for s in VIEW["slots"]])
        cases = {"now": {"hp": VIEW, "day": "2030-01-09", "stop": ["R4"], "now": {"hm": "10:40", "off": False}},
                 "after": {"hp": VIEW, "day": "2030-01-09", "stop": [], "now": {"hm": "16:00", "off": False}},
                 "off": {"hp": holiday, "day": "2030-01-11", "stop": [], "now": {"hm": "10:00", "off": True}},
                 "none": {"hp": None, "day": "2030-01-09", "stop": [], "now": {"hm": "10:00", "off": False}},
                 "old": {"hp": other_day, "day": "2030-01-09", "stop": [], "now": {"hm": "08:10", "off": False}},
                 "old_late": {"hp": other_day, "day": "2030-01-09", "stop": [], "now": {"hm": "09:45", "off": False}},
                 "unknown": {"hp": VIEW, "day": "2030-01-09", "stop": None, "now": {"hm": "10:40", "off": False}},
                 "unread": {"hp": unread, "day": "2030-01-09", "stop": [], "now": {"hm": "10:40", "off": False}},
                 "kept": {"hp": VIEW, "day": "2030-01-09", "stop": ["R4"], "now": {"hm": "10:40", "off": False},
                          "open": {"2030-01-09|09:30": True, "2030-01-09|10:30": False, "2030-01-09|figs": True, "2030-01-09|past": True,
                                   "2030-01-08|10:00": True}}}
        r = subprocess.run(["node", "-e", RUN], input=json.dumps({"cases": cases, "js": js}).encode("utf-8"), capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        o = json.loads(r.stdout.decode("utf-8"))
        n = o["now"]
        # each time with its state; the fixed ones with their hash; newest first
        for s in ("08:30", "09:00", "09:30", "10:00", "10:30", "11:00", "15:00"):
            self.assertIn("<b>%s</b>" % s, n)
        self.assertIn("記録なし（コクピットの値が古い・止まっている）", n)
        # a slot with no record is not shown as "fixed" (固めた); its time says when it was decided
        self.assertIn("08:30に記録なしと決めた", n)
        self.assertNotIn("08:30に固めた", n)
        # headers sit in <thead> so the card adapter does not turn them into a card of their own
        self.assertIn('<table class="tp-rank tp-hp-t"><thead><tr><th>銘柄</th>', n)
        self.assertIn("</tr></thead><tbody>", n)
        self.assertIn("値なし（日経225ミニ先物の値がありません（差が出せない））", n)
        self.assertIn("SHA-256 cdcdcdcdcdcd…", n)
        self.assertLess(n.index("<b>10:30</b><span"), n.index("<b>09:30</b><span"))
        self.assertIn("該当なし", n)
        self.assertEqual(re.findall(r'<details class="tp-hp-slot" data-hpk="([0-9:]+)" open>', n), ["10:30", "10:00"])
        # a stock: code, name (escaped), reason, price and time, methods, next, 30 minutes later and the close
        self.assertIn("<b>9001</b> 架空A&lt;b&gt;", n)
        self.assertNotIn("架空A<b>", n)
        self.assertIn("1,000円<small>（09:29）</small>", n)
        self.assertIn("架空の理由", n)
        self.assertIn("架空の次に見る条件", n)
        self.assertIn('<td class="hl-up">+0.50%</td><td class="hl-dn">-0.25%</td>', n)
        # the analyst stops R4 = C: grey 止める; A (R1) is not stopped
        self.assertIn('<span class="tp-hp-m tp-hp-stop">C（R4） 止める</span>', n)
        self.assertIn('<span class="tp-hp-m">A（R1）</span>', n)
        self.assertIn('<tr class="tp-hp-grey">', n)
        self.assertIn('<span class="tp-hp-m">D（R5）</span>', n)
        self.assertIn('<span class="tp-g">なし</span>', n)
        # not yet / no value: the 10:00 short's 30 minutes are at 10:30 (passed, no value), its close is not yet; never 0
        self.assertIn('<td class="tp-g">値なし</td><td class="tp-g">まだ</td>', n)
        self.assertNotIn("+0.00%", n)
        self.assertIn("空売り側（貸借だけ）", n)
        # figures: 検証中 under 30, by method, time and day
        self.assertIn("手法ごと", n)
        self.assertIn("時刻ごと", n)
        self.assertIn("日ごと", n)
        self.assertIn("A（R1）", n)
        self.assertEqual(n.count('<span class="tp-tag tp-wip">検証中</span>'), 5)
        # the past test split before the open / in the session, and the 不合格 written on the tab
        self.assertIn("寄り前（8:30・9:00）", n)
        self.assertIn("場中（9:30〜15:00）", n)
        self.assertIn('<div class="tp-hp-bad"><b>過去の記録で試した結果：不合格</b>（架空の理由）</div>', n)
        self.assertIn("不合格（ランダムに95%勝てない・後半がマイナス）", n)
        self.assertIn("SHA-256 abababababab…", n)
        # after the close nothing is まだ any more
        self.assertNotIn(">まだ</td>", o["after"])
        # audit 8179315963 (1): a time past its 10 minutes with no pick is 記録なし on the screen's clock, also in the chips;
        # the file's own time is shown, and 古い when a run due by now is not in it
        a = o["after"]
        self.assertNotIn(">まだ</span>", a)
        self.assertEqual(len(re.findall(r'<span class="tp-tl tp-hp-none"><b>[0-9:]+</b>記録なし</span>', a)), 9)
        self.assertEqual(a.count("記録なし（時刻を過ぎても選べていません（画面の時計で見た））"), 8)
        self.assertIn("ファイルを作った時刻：2030-01-09 10:31:00　<b>古い</b>（15:40の回のあとに作られていません。", a)
        self.assertIn("ファイルを作った時刻：2030-01-09 10:31:00</p>", n)
        self.assertNotIn("<b>古い</b>", n)
        self.assertIn('<span class="tp-tl tp-hp-wait"><b>11:00</b>まだ</span>', n)
        ol = o["old_late"]
        self.assertIn('<span class="tp-tl tp-hp-none"><b>09:30</b>記録なし</span>', ol)
        self.assertIn('<span class="tp-tl tp-hp-wait"><b>10:00</b>まだ</span>', ol)
        self.assertIn("<b>古い</b>（09:30の回のあとに作られていません。", ol)
        self.assertNotIn("9001", ol)
        # (3) a 値なし time does not say 記録なしと決めた
        self.assertIn("09:00に値なしと決めた", n)
        self.assertNotIn("09:00に記録なしと決めた", n)
        # (2) the stop list cannot be read: said so, and the methods are not drawn as "not stopped"
        u = o["unknown"]
        self.assertIn('<p class="tp-hp-unk">止める手法は読み取れない', u)
        self.assertIn('<span class="tp-hp-m tp-hp-unk">C（R4） 止めるか不明</span>', u)
        self.assertIn('<span class="tp-hp-m tp-hp-unk">A（R1） 止めるか不明</span>', u)
        self.assertNotIn('<span class="tp-hp-m">', u)
        self.assertNotIn('tp-hp-grey', u)
        self.assertNotIn("止める手法は読み取れない", n)
        # (4) the reader's own open / closed choices are kept over the redraws (other days' choices are not used)
        k = o["kept"]
        self.assertEqual(re.findall(r'<details class="tp-hp-slot" data-hpk="([0-9:]+)" open>', k), ["10:00", "09:30"])
        self.assertIn('<details class="tp-raw tp-hp-figs" data-hpk="figs" open>', k)
        self.assertIn('<details class="tp-raw tp-hp-past" data-hpk="past" open>', k)
        self.assertIn('<details class="tp-raw tp-hp-figs" data-hpk="figs"><summary>', n)
        # audit 8203014965 (4): the A〜D marks are said to be a rough match, not the methods' signs, on the screen and by the figures
        note = "手法A〜Dの印は、おおまかな当てはめで、手法のサインではありません"
        self.assertEqual(n.count('<p class="tp-hp-unk tp-hp-mnote">' + note), 2)
        self.assertLess(n.index(note), n.index("<b>10:30</b><span"))
        self.assertIn("<div class=\"tp-ph-t\">手法ごと（おおまかな当てはめ・手法のサインではない）</div>", n)
        self.assertIn("手法（おおまか）</th>", n)
        # (1) an unreadable past day is said; v1 days are said to be kept apart
        x = o["unread"]
        self.assertIn('<p class="tp-hp-unk">記録ファイルが読めない日があります：2030-01-05（1日・成績に入っていません）</p>', x)
        self.assertIn("前の決まり（v1）の日 2日は混ぜていません。", x)
        self.assertNotIn("記録ファイルが読めない日", n)
        self.assertNotIn("前の決まり（v1）", n)
        self.assertIn("引けは15:30以降に記録された値段だけです。", n)
        # (3) an unreadable 貸借 list is not 該当なし: the 10:30 short side says so, its buy side is still 該当なし
        i = x.index('data-hpk="10:30"')
        s1030 = x[i:x.index("</details>", i)]
        self.assertIn('空売り側（貸借だけ）</div><p class="tp-hp-unk">貸借の一覧が読めない（架空）</p>', s1030)
        self.assertEqual(s1030.count("該当なし"), 1)
        i = n.index('data-hpk="10:30"')
        self.assertEqual(n[i:n.index("</details>", i)].count("該当なし"), 2)
        # a market holiday shows nothing; no file; another day's file is not today's
        self.assertIn("市場の休みの日は出しません。", o["off"])
        self.assertNotIn("9001", o["off"])
        self.assertIn("時間ごとの銘柄をまだ読めません", o["none"])
        self.assertIn("今日の分はまだありません（2030-01-08の分）", o["old"])
        self.assertNotIn("9001", o["old"])

    def test_nothing_else_changes(self):
        # the old today-plan parts are still drawn in the same order, the voice / order parts are not touched by this block
        self.assertIn("box.innerHTML=head+phaseBox(day,main,u)+top+methods+rank+scen+hourlyBox(day,main,u)+raw+", tab())


if __name__ == "__main__":
    unittest.main()
