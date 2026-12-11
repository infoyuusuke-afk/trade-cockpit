"""OWNER 2026-12-12 「BNF手法（下げ相場で効きそう）も専用タブつくって表示（期待値TOPいれる…）」「BNFタブの銘柄カードに5・25・75・200日線からの
乖離率を並べて表示（表示だけ）」."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")


def _block():
    i = HTML.index("OWNER 2026-12-12 「BNF手法（下げ相場で効きそう）も専用タブつくって表示")
    return HTML[HTML.rindex("<script>", 0, i):HTML.index("</script>", i)]


def _code(b):
    return "\n".join(line for line in b.splitlines() if not line.lstrip().startswith("//"))


class BnfTab(unittest.TestCase):
    def test_own_tab_next_to_the_earnings_tabs(self):
        b = _block()
        self.assertIn('b.dataset.tab="bnf"', b)
        self.assertIn('b.textContent="BNF"', b)
        self.assertIn('pane.dataset.pane="bnf"', b)
        self.assertIn('nav.querySelector(\'.cockpit-tab[data-tab="earnings-gap"]\')', b)
        self.assertIn("document.querySelector('.cockpit-tab[data-tab=\"bnf\"]')", b)   # mounted once

    def test_reads_only_the_bnf_list_and_fails_closed(self):
        b = _block()
        self.assertEqual(len(re.findall(r"fetch\(", b)), 1)
        self.assertIn('fetch("/bnf_candidates.json?t="+Date.now(),{cache:"no-store"})', b)
        self.assertIn('d.schema_version!=="100b-v10-bnf-candidates-v1"||d.real_submit_allowed!==false||d.trade_instruction!==false', b)
        self.assertIn("（0件とは扱いません）", b)
        self.assertIn("古いデータ：", b)

    def test_card_shows_the_four_line_deviations(self):
        b = _block()
        for label, key in (("5日線から", "dev5_pct"), ("25日線から", "dev_pct"), ("75日線から", "dev75_pct"), ("200日線から", "dev200_pct")):
            self.assertIn('{label:"%s",value:dv(x.%s)}' % (label, key), b)
        self.assertIn('"データ不足"', b)

    def test_expected_value_first_is_marked_only_when_above_zero(self):
        # rewritten 2026-12-12 (audit of 496c43c): the label goes to the first card whose past figure is above 0, not only card 0
        b = _block()
        self.assertIn('const evPlus=x=>x.ev_pct!=null&&!x.ev_minus&&Number(x.ev_pct)>0;', b)
        self.assertIn('const topI=hits.findIndex(evPlus),top=topI>=0?hits[topI]:null;', b)
        self.assertIn('directionLabel:top?"期待値1位":', b)
        self.assertIn("card(top,at,true)", b)
        self.assertIn("期待値がプラスの候補はありません。", b)

    def test_display_only(self):
        code = _code(_block()).replace("real_submit_allowed", "")
        self.assertIn('direction:"wait"', code)
        for word in ("speak", "Audio", "voice", "order", "submit", "method:\"POST\"", "sendBeacon", "localStorage.setItem(\"bnf"):
            self.assertNotIn(word, code)

    def test_old_bnf_cards_in_the_wick_tab_stay(self):
        self.assertIn("OWNER 2026-11-04 「BNF銘柄もカードタイプで」", HTML)
        self.assertIn('document.querySelector(\'.tab-pane[data-pane="wick"]\')', HTML)


if __name__ == "__main__":
    unittest.main()
