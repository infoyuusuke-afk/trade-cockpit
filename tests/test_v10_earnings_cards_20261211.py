"""OWNER 2026-12-11 「決算日程タブと決算ギャップタブを強くして（表示だけ。合図・声・注文カードは付けない）。①決算日程：1銘柄1枚の銘柄カード
（BNF候補と同じ形）…「今週／監視100／日経225」で絞れるようにし、決算の見どころを一行入れられる欄を作る。②決算ギャップ：銘柄カードに寄りの飛び幅・
寄りからの今の動き・TOPIXとの差・何日目・9:15時点でVWAPより上か下かを出し、上と下に分けた前向きの記録の成績（回数・平均・勝率・上位3日抜き）を並べる。
売買・注文・判定の中身は変えない」."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")


def _block():
    i = HTML.index("OWNER 2026-12-11 「決算日程タブと決算ギャップタブを強くして")
    return HTML[HTML.rindex("<script>", 0, i):HTML.index("</script>", i)]


class EarningsCards(unittest.TestCase):
    def test_reads_only_the_16_00_record_and_fails_closed(self):
        b = _block()
        self.assertIn('fetch("/earnings_gap.json?t="+Date.now(),{cache:"no-store"})', b)
        self.assertIn('j.schema_version==="100b-v10-earnings-gap-v1"&&j.real_submit_allowed===false&&j.trade_instruction===false', b)
        self.assertEqual(b.count("（0件とは扱いません）"), 2)
        self.assertEqual(len(re.findall(r"fetch\(", b)), 1)

    def test_earnings_card_has_the_asked_parts_in_the_bnf_card_shape(self):
        b = _block()
        self.assertIn("window.stockCard({symbol:String(x.code)", b)
        for label in ('label:"発表日"', 'label:"場中か引け後か"', 'label:"あと何日"', 'label:"翌日の寄りの飛び幅"', 'label:"寄りから引け"'):
            self.assertIn(label, b)
        self.assertIn("<th>過去の発表</th><th>寄りの飛び幅</th><th>寄り→引け</th>", b)
        self.assertIn("h.slice(0,4)", b)
        self.assertEqual(b.count("data-keep-table"), 2)   # the shared table-to-card adapter leaves these small tables as tables
        self.assertIn('"上"+v.filter(x=>x>0).length+"・下"+v.filter(x=>x<0).length', b)
        self.assertIn("・目安）", b)

    def test_filters_week_watch_n225(self):
        b = _block()
        self.assertIn('btn("week","今週"', b)
        self.assertIn('btn("watch","監視100"', b)
        self.assertIn('btn("n225","日経225"', b)
        self.assertIn('f==="watch"?x.w:f==="n225"?x.n:x.date<=wk', b)

    def test_one_line_note_stays_in_this_browser(self):
        b = _block()
        self.assertIn('class="ecc-note" type="text" maxlength="80"', b)
        self.assertIn('localStorage.setItem(NOTE_KEY+t.dataset.key,t.value)', b)
        self.assertNotIn("method:\"POST\"", b)
        self.assertNotIn("sendBeacon", b)

    def test_gap_card_and_results_by_side(self):
        b = _block()
        for label in ('label:"寄りの飛び幅"', 'label:"寄りからの今の動き"', 'label:"TOPIXとの差"', 'label:"何日目"', 'label:"9:15時点"'):
            self.assertIn(label, b)
        self.assertIn('"VWAPより上"', b)
        self.assertIn('"VWAPより下"', b)
        self.assertIn(':"記録なし";', b)          # audit 60e5277: not only the stocks outside the 監視100 have no record
        self.assertEqual(b.count("（今日の記録ではありません）"), 2)
        self.assertIn("<th>回数</th><th>平均</th><th>勝率</th><th>上位3日抜き</th>", b)
        self.assertIn('statLine("上（寄りで買った場合）",st.up)+statLine("下（寄りで空売りした場合）",st.down)', b)
        self.assertIn("s.wo_top3_mean_net_pct", b)
        self.assertIn("あとからさかのぼって記録した分", b)

    def test_display_only_no_colour_voice_or_order(self):
        b = _block()
        code = "\n".join(x for x in b.split("\n") if not x.lstrip().startswith("//")).replace("real_submit_allowed", "")
        self.assertEqual(code.count('direction:"wait"'), 3)   # 2026-12-12: + the 期待値TOP1 card (also wait)
        for bad in ('direction:"long"', 'direction:"short"', "speechSynthesis", "voice", "/order", "submit", "playSound"):
            self.assertNotIn(bad, code)
        self.assertIn("売買の合図ではありません", b)

    def test_buy_or_short_at_a_glance(self):
        # OWNER 2026-12-15 「買いか空売りのどちらが期待値が高いのか一目で分かるようにして」
        b = _block()
        self.assertEqual(b.count("withSide(window.stockCard("), 2)              # every earnings card and the TOP1 card, as the first line
        self.assertIn("if(n<3)return {n,buy,sell,key:\"few\"};", b)
        self.assertIn('key:Math.max(buy,sell)>0&&rest>0?(s>0?"buy":"sell"):"none"', b)   # not from one large day
        self.assertIn("・目安・未検証", b)
        self.assertIn("印のとおりに入ると良くなるとは、確かめられていません", b)

    @unittest.skipUnless(shutil.which("node"), "node is needed")
    def test_the_side_is_named_only_when_one_day_does_not_make_it(self):
        b = _block()
        fn = b[b.index("  function sideOf(h){"):b.index("  function sideBar(h){")]
        js = fn + """const k=a=>sideOf(a.map(x=>({oc_pct:x}))).key;
console.log(JSON.stringify([k([26.19,0,-2.33]),k([1.39,1.76,2.96,0.17]),k([-1,-2,-0.5]),k([1,2]),k([]),k([0,0,0]),k([null,1,1,1])]));"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=60)
        self.assertEqual(json.loads(r.stdout), ["none", "buy", "sell", "few", "few", "none", "buy"], r.stderr)

    def test_the_older_gap_tab_and_abcd_blocks_stay(self):
        self.assertIn('b.textContent="決算ギャップ"', HTML)
        self.assertIn("OWNER 2026-11-16 「決算日程タブをA＋B＋C＋Dで1つの版にして", HTML)


if __name__ == "__main__":
    unittest.main()
