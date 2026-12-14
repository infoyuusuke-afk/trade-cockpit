"""OWNER 2026-12-14 ローテタブの期待値（A）と IPO タブ — the screen part. Display only: no signal, no voice, no order card.
「ローテタブの期待値はAで。BNF候補の期待値・決算ギャップの前向きの成績・決算の過去4回の寄り→引け平均・メルのrule_evの費用込み期待値を銘柄ごとに集め、
期待値の高い順に並べて一番上を期待値TOP1にする。手法名・回数・「検証中・目安」を書き、その銘柄の業種が旬の上位5なら印を付ける。業種の順位からは期待値を
作らない。」「「IPO」タブを上の段（ローテの右）に足して（表示だけ・合図・声・注文カードなし）。…自動で読めないものは「未取得」と出す。」
The data files are made on the PC only (never in this public repository)."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
GW = (ROOT / "downloads" / "AI_COCKPIT_GATEWAY_V10.ps1").read_text(encoding="utf-8-sig")
ROT = "OWNER 2026-12-12 「5【ローテタブと監視100の見直し】"
IPO = "OWNER 2026-12-14 「「IPO」タブを上の段（ローテの右）に足して"
FORBIDDEN = ("speak", "Audio", "voice", "order", "submit", "method:\"POST\"", "sendBeacon", "stockCard")


def _block(marker):
    i = HTML.index(marker)
    return HTML[HTML.rindex("<script>", 0, i):HTML.index("</script>", i)]


def _code(b):
    return "\n".join(line for line in b.splitlines() if not line.lstrip().startswith("//"))


class RotationEvList(unittest.TestCase):
    def test_the_four_sources_and_nothing_from_the_sector_ranks(self):
        b = _block(ROT)
        self.assertIn('["/rotation.json","/bnf_candidates.json","/earnings_gap.json","/brain_pick.json"].map(getJson)', b)
        # BNF: the screen's own expected value; a minus method (ev_minus) shows its raw value, the same rule as the BNF tab (audit 2026-12-14)
        self.assertIn("const ev=x.ev_minus?num(x.ev_raw_pct):num(x.ev_pct);", b)
        self.assertIn("const evPlus=x=>x.ev_pct!=null&&!x.ev_minus&&Number(x.ev_pct)>0;", HTML)
        self.assertIn('const s=r.side==="上"?st.up:st.down;const ev=s?num(s.mean_net_pct):null;', b)   # gap: the forward record of that side
        self.assertIn(".slice(0,4).map(r=>num(r&&r.oc_pct))", b)                  # past 4 open->close
        self.assertIn("if(v.length>=2)", b)
        self.assertIn("ev=re&&re.ev?num(re.ev[k]):null", b)                       # Mel's rule_ev (after cost)
        code = _code(b[b.index("function evItems"):b.index("function evHtml")])
        for word in ("sectors33", "etf17", "d20", "rank", "top5_days", "strong"):
            self.assertNotIn(word, code)                                        # no EV made from the sector ranks

    def test_sorted_with_top1_method_count_and_label(self):
        b = _block(ROT)
        self.assertIn("return out.sort((a,b)=>b.ev-a.ev);", b)
        self.assertIn("期待値TOP1", b)
        self.assertIn("const t=items[0];", b)
        self.assertIn("検証中・目安", b)
        self.assertIn("esc(x.method)", b)
        self.assertIn("esc(x.n)+'回'", b)
        self.assertIn("一番上でも期待値はプラスではありません", b)
        self.assertIn("手法ごとに費用の入れ方と持つ期間が違うので", b)
        self.assertIn("業種の順位からは期待値を作っていません", b)

    def test_shun_mark_only_from_the_top5_codes(self):
        b = _block(ROT)
        self.assertIn("function shunOf(code,top5)", b)
        self.assertIn("rev-shun", b)
        self.assertIn("d.top5_codes&&typeof d.top5_codes===\"object\"?d.top5_codes:{}", b)
        self.assertIn("旬の印は付けられません", b)                              # rotation unreadable -> list without marks

    def test_sources_are_checked_fail_closed(self):
        b = _block(ROT)
        self.assertIn('bnf.schema_version==="100b-v10-bnf-candidates-v1"&&bnf.real_submit_allowed===false&&bnf.trade_instruction===false', b)
        self.assertIn('gap.schema_version==="100b-v10-earnings-gap-v1"&&gap.real_submit_allowed===false&&gap.trade_instruction===false', b)
        self.assertIn("brain.real_submit_allowed===false", b)
        self.assertIn("cap.real_submit_allowed===false?cap.rule_ev:null", b)
        self.assertIn("今、期待値のある銘柄の記録はありません。", b)

    def test_display_only(self):
        code = _code(_block(ROT)).replace("real_submit_allowed", "")
        for word in FORBIDDEN:
            self.assertNotIn(word, code)


class IpoTab(unittest.TestCase):
    def test_tab_sits_right_of_rotation(self):
        b = _block(IPO)
        self.assertIn('b.dataset.tab="ipo"', b)
        self.assertIn('b.textContent="IPO"', b)
        self.assertIn("nav.querySelector('.cockpit-tab[data-tab=\"rotation\"]')", b)
        self.assertIn("setTimeout(mount,80)", b)                                # after the rotation tab (50)
        self.assertIn('pane.style.gridColumn="1/-1"', b)

    def test_three_sections_and_labels(self):
        b = _block(IPO)
        for s in ("① これから上場", "② 上場3か月以内（前日", "③ 前日によく動いた銘柄",
                  "<th>仮条件</th><th>公開価格</th><th>吸収金額（計算）</th><th>主幹事</th>",
                  "<th>初値</th><th>前日終値</th>", "<th>何日目</th><th>25日線から（前日）</th><th>前日の売買代金</th><th>ロックアップ解除の目安</th>",
                  "<th>公開価格から（前日）</th>", "<th>初値から（前日）</th>",
                  "前日比の大きい順", "前日の売買代金の多い順", "公開価格のない上場"):
            self.assertIn(s, b)
        self.assertIn("'の終値から（場中の値ではありません）", b)

    def test_unread_values_say_mitoku(self):
        b = _block(IPO)
        self.assertIn("const na=v=>v==null||v===\"\"?'<span class=\"na\">未取得</span>'", b)
        self.assertIn("'<span class=\"na\">未取得</span>'", b)
        self.assertIn("25日に足りない", b)
        self.assertIn("ロックアップはEDINETの届出書が要るので未取得です。", b)
        self.assertIn("(r.offer_note?'<small class=\"na\">（JPXの'+esc(r.offer_note)+'）</small>':'')", b)   # a price with a JPX footnote keeps the mark

    def test_one_column_so_no_side_scroll_at_1920(self):
        self.assertIn("#ipo-pane .ipo-two{display:grid;grid-template-columns:1fr;gap:12px}#ipo-pane .ipo-two>div{min-width:0}", HTML)
        self.assertNotIn("#ipo-pane .ipo-two{grid-template-columns:1fr 1fr}", HTML)
        self.assertIn("white-space:normal;min-width:260px\">'+esc(x.method)", HTML)   # the EV method column wraps at 1130px

    def test_fail_closed_and_old_data(self):
        b = _block(IPO)
        self.assertIn('d.schema_version!=="100b-v10-ipo-v1"||d.real_submit_allowed!==false||d.trade_instruction!==false', b)
        self.assertIn("IPOの記録を読めません（引け後に作ります）。0件とは扱いません。", b)
        self.assertIn("4*864e5", b)
        self.assertIn("古いデータ：", b)
        self.assertIn('.filter(r=>r&&typeof r==="object")', b)

    def test_everything_escaped(self):
        b = _code(_block(IPO))
        for field in ("r.name", "r.code", "r.lead", "r.band", "d.note"):
            for m in re.finditer(re.escape(field) + r"\b", b):
                before = b[max(0, m.start() - 6):m.start()]
                self.assertTrue(before.endswith("esc(") or before.endswith("na(") or "?" in b[m.start() - 2:m.start()] or b[m.end():m.end() + 1] in "?&)",
                                "unescaped " + field)

    def test_display_only(self):
        code = _code(_block(IPO)).replace("real_submit_allowed", "")
        for word in FORBIDDEN:
            self.assertNotIn(word, code)


class Gateway(unittest.TestCase):
    def test_ipo_route_serves_the_checked_file(self):
        self.assertIn("function Get-IpoView([string]$RuntimeDir)", GW)
        self.assertIn("$file = Join-Path $RuntimeDir 'ipo_v1.json'", GW)
        self.assertIn("[string]$view.schema_version -cne '100b-v10-ipo-v1' -or $view.real_submit_allowed -ne $false", GW)
        self.assertIn("$view.trade_instruction -ne $false", GW)
        self.assertIn("$item.Length -gt 524288", GW)
        self.assertIn("ReparsePoint", GW[GW.index("function Get-IpoView"):GW.index("function Get-IpoView") + 1500])
        self.assertIn("if ($path -eq '/ipo.json') {", GW)
        self.assertIn("$ipoView = Get-IpoView $RuntimeDir", GW)

    def test_no_market_data_in_the_repository(self):
        self.assertFalse(list(ROOT.rglob("ipo_v1.json")))
        self.assertFalse(list(ROOT.rglob("rotation_v1.json")))


if __name__ == "__main__":
    unittest.main()
