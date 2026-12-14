"""OWNER 2026-12-12 「次の5つをやって。画面は1つの版にまとめ、どれも表示だけ（合図・声・注文カードなし）、売買・注文・判定の中身は変えない。」
1【期待値TOP1】 2【BNFタブ】 5【ローテタブ】 — the screen part. The research parts live on the PC only."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
GW = (ROOT / "downloads" / "AI_COCKPIT_GATEWAY_V10.ps1").read_text(encoding="utf-8-sig")


def _block(marker):
    i = HTML.index(marker)
    return HTML[HTML.rindex("<script>", 0, i):HTML.index("</script>", i)]


def _code(b):
    return "\n".join(line for line in b.splitlines() if not line.lstrip().startswith("//"))


EARN = "OWNER 2026-12-12 「1【期待値TOP1】決算日程タブ"
BNF = "OWNER 2026-12-12 「BNF手法（下げ相場で効きそう）も専用タブつくって表示"
ROT = "OWNER 2026-12-12 「5【ローテタブと監視100の見直し】"
FORBIDDEN = ("speak", "Audio", "voice", "order", "submit", "method:\"POST\"", "sendBeacon")


class EvTop1(unittest.TestCase):
    def test_schedule_tab_puts_the_best_past_open_to_close_first(self):
        b = _block(EARN)
        self.assertIn("function avgOc(info)", b)
        self.assertIn(".slice(0,4).map(r=>r.oc_pct)", b)
        self.assertIn("v.length>=2?", b)                      # one result alone is not an average
        self.assertIn("if(a&&(!best||a.mean>best.a.mean))best={x,a};", b)
        self.assertIn('directionLabel:"期待値TOP1・目安"', b)
        self.assertIn("目安・未検証（", b)
        self.assertIn('pct(best.a.mean)+"（"+best.a.n+"回）"', b)
        self.assertIn("earnTop(all)+", b)                    # above the list of cards
        self.assertIn("一番よい銘柄でも平均はプラスではありません。", b)

    def test_gap_tab_puts_the_best_side_first_with_top3_removed(self):
        b = _block(EARN)
        self.assertIn("function gapTop(st,rows)", b)
        self.assertIn('Number(u.mean_net_pct)>=Number(d.mean_net_pct)', b)
        self.assertIn("上位3日抜き '+esc(pct(s.wo_top3_mean_net_pct)", b)
        self.assertIn("esc(s.n)+'回", b)
        self.assertIn("・目安・未検証）", b)
        self.assertIn("今、その側に並んでいる銘柄はありません。", b)
        self.assertIn("5日目まで終わった記録がまだありません。", b)
        self.assertIn("'</tbody></table></div>'+gapTop(st,rows)+", b)

    def test_top1_cards_are_display_only(self):
        code = _code(_block(EARN)).replace("real_submit_allowed", "")
        for word in FORBIDDEN:
            self.assertNotIn(word, code)
        self.assertNotIn('direction:"buy"', code)
        self.assertNotIn('direction:"sell"', code)


class BnfTabMore(unittest.TestCase):
    def test_first_is_a_big_card_at_the_top(self):
        b = _block(BNF)
        self.assertIn("'<h3>期待値1位</h3>'+(top?'<div class=\"bnf-top\">'+card(top,at,true)+'</div>'", b)
        self.assertIn("#bnf-pane .bnf-top{display:grid;grid-template-columns:minmax(260px,480px)", HTML)

    def test_forward_record_numbers_and_kenshochu(self):
        b = _block(BNF)
        self.assertIn("BNFの前向きの記録（−25%・急落の多い日は入らない）", b)
        self.assertIn("fwTable(d.forward)", b)
        for col in ("<th>手じまい</th>", "<th>平均</th>", "<th>勝率</th>", "<th>上位3日抜き</th>"):
            self.assertIn(col, b)
        self.assertIn("回の手じまいまで「検証中」（合格線は変えない）", b)
        self.assertIn("前向きの記録を読めません。", b)

    def test_catalyst_mark_moves_up_and_says_kiroku_nashi(self):
        b = _block(BNF)
        self.assertIn("good=rest.filter(x=>cat(x).mark===true),others=rest.filter(x=>cat(x).mark!==true)", b)
        self.assertLess(b.index("決算・材料が良いのに売られすぎ（"), b.index("ほかの候補（期待値の順・"))
        self.assertIn('記録なし（調べていない）', b)
        self.assertIn('記録なし（100日以内の決算・30日以内の上方修正/増配の開示なし）', b)
        self.assertIn('{label:"決算・材料",value:c.text}', b)

    def test_nikkei_25_line_on_top(self):
        b = _block(BNF)
        self.assertIn("日経225の25日線からの離れ：", b)
        self.assertLess(b.index("日経225の25日線からの離れ："), b.index("<h3>期待値1位</h3>"))

    def test_checked_zero_is_unreadable_not_empty(self):
        b = _block(BNF)
        self.assertIn("!(Number(d.checked)>0)", b)
        self.assertIn("const old=!d.close_day||!(Date.now()-Date.parse(", b)


class RotationTab(unittest.TestCase):
    def test_gateway_route_with_safe_flags(self):
        self.assertIn("function Get-RotationView([string]$RuntimeDir)", GW)
        self.assertIn("$file = Join-Path $RuntimeDir 'rotation_v1.json'", GW)
        self.assertIn("[string]$view.schema_version -cne '100b-v10-rotation-v1' -or $view.real_submit_allowed -ne $false -or", GW)
        self.assertIn("$view.trade_instruction -ne $false", GW)
        self.assertIn("$item.Length -gt 524288", GW)
        self.assertIn("if ($path -eq '/rotation.json') {", GW)
        self.assertIn("$rotView = Get-RotationView $RuntimeDir", GW)

    def test_own_tab_after_bnf(self):
        b = _block(ROT)
        self.assertIn('b.dataset.tab="rotation"', b)
        self.assertIn('b.textContent="ローテ"', b)
        self.assertIn("nav.querySelector('.cockpit-tab[data-tab=\"bnf\"]')", b)
        self.assertIn("document.querySelector('.cockpit-tab[data-tab=\"rotation\"]')", b)

    def test_reads_one_file_and_fails_closed(self):
        b = _block(ROT)
        self.assertEqual(len(re.findall(r"fetch\(", b)), 1)
        # 2026-12-14: the rotation file is now read with the EV sources through getJson (the same no-store fetch)
        self.assertIn('["/rotation.json","/bnf_candidates.json","/earnings_gap.json","/brain_pick.json"].map(getJson)', b)
        self.assertIn('fetch(u+"?t="+Date.now(),{cache:"no-store"})', b)
        # 2026-12-14: the same three flags, written as rotOk (the EV list still shows when the rotation file is unreadable)
        self.assertIn('const rotOk=!!d&&d.schema_version==="100b-v10-rotation-v1"&&d.real_submit_allowed===false&&d.trade_instruction===false;', b)
        self.assertIn("if(!rotOk||!d.market||!(Number(d.stocks_checked)>0)){", b)
        self.assertIn("ローテの記録を読めません", b)
        self.assertIn("古いデータ：", b)

    def test_three_levels_and_zenjitsu(self):
        b = _block(ROT)
        for s in ("① 地合（前日）", "② 業種（前日・TOPIX比の順位）", "③ 個別（前日・", "日経225の25日線から", "TOPIXの25日線から",
                  "25日線より上の銘柄", "グロース250−TOPIX", "半導体−それ以外", "33業種", "17業種ETF（1617〜1633）", "上位5の日数",
                  "<th>1日</th><th>5日</th><th>20日</th><th>60日</th>", "25日線から</th>", "前日：", "場中の値ではありません"):
            self.assertIn(s, b)
        self.assertIn('">↑\'+m+', b)
        self.assertIn('">↓\'+(-m)+', b)

    def test_rotation_is_display_only(self):
        code = _code(_block(ROT)).replace("real_submit_allowed", "")
        for word in FORBIDDEN:
            self.assertNotIn(word, code)
        self.assertIn("data-keep-table", code)


class AuditMinors873a1ba(unittest.TestCase):
    def test_stale_bnf_cards_are_grey_without_target(self):
        b = _block(BNF)
        self.assertIn('freshness:stale?"unknown":"fresh"', b)
        self.assertIn("target:stale||x.exit_line==null?null:", b)
        self.assertIn("stale=old;", b)

    def test_gap_top_says_when_the_best_side_is_not_plus(self):
        self.assertIn("よい側でも平均はプラスではありません。", _block(EARN))

    def test_no_empty_or_null_text(self):
        b = _block(BNF)
        self.assertIn('記録なし（中身が欠けている）', b)
        self.assertIn('(x.ev_raw_pct==null?"":', b)

    def test_null_rows_are_dropped_not_thrown(self):
        self.assertIn('d.hits.filter(x=>x&&typeof x==="object")', _block(BNF))
        r = _block(ROT)
        self.assertIn('rows=Array.isArray(rows)?rows.filter(r=>r&&typeof r==="object"):[];', r)
        self.assertIn('stocks:Array.isArray(x.stocks)?x.stocks.filter(', r)
        self.assertIn("rows.filter(r=>r&&r.side===side)", _block(EARN))


if __name__ == "__main__":
    unittest.main()
