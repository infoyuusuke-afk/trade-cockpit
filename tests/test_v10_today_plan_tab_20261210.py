"""OWNER 2026-12-10 「これを別のタブで作成して当日の手法・シナリオをもっとわかりやすくまとめて作成して」: a 今日の作戦 tab that
re-lays the analysts' answers (/today_scenario.json) with the method names and figures (/methods_catalog.json). Display only."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")


def block():
    a = HTML.index("OWNER 2026-12-10 「これを別のタブで作成して当日の手法・シナリオをもっとわかりやすくまとめて作成して」")
    return HTML[a:HTML.index("</script>", a)]


class TodayPlanTab(unittest.TestCase):
    def test_tab_place(self):
        self.assertIn('const ROW1=["scalp","methods","today-plan","board",', HTML)
        w = block()
        self.assertIn('b.dataset.tab="today-plan"', w)
        self.assertIn('pane.dataset.pane="today-plan"', w)
        self.assertIn('b.textContent="今日の作戦"', w)
        self.assertIn("nav.querySelector('.cockpit-tab[data-tab=\"methods\"]')", w)

    def test_reads_only_the_safe_files(self):
        # OWNER 2026-12-29 「今日の作戦タブに時間ごとの銘柄を足す版を作って」: the third file is /hourly_picks.json (its own test checks its flags)
        w = block()
        self.assertEqual(sorted(set(re.findall(r'get\("(/[a-z_]+\.json)"\)', w))), ["/hourly_picks.json", "/methods_catalog.json", "/today_scenario.json"])
        self.assertIn("s&&s.real_submit_allowed===false&&s.trade_instruction===false&&Array.isArray(s.items)", w)
        self.assertIn('c.schema_version==="100b-v10-methods-catalog-v1"&&c.real_submit_allowed===false&&c.trade_instruction===false', w)

    def test_display_only(self):
        w = block()
        for bad in ("speak(", "Speak(", "speechSynthesis", "/order", "submit(", "\"POST\"", "method:", "sendBeacon", "XMLHttpRequest", "new Audio", ".play("):
            self.assertNotIn(bad, w)
        stores = re.findall(r"localStorage\.setItem\(([^)]*)\)", w)
        self.assertEqual(stores, ['"cockpitTabV5","today-plan"'])

    def test_text_is_escaped(self):
        w = block()
        for field in ("s.what", "s.sign", "s.change", "s.raw", "s.label", "u.miss", "main.who", "main.verdict", "o.verdict", "scn.note", "r.name", "r.stance"):
            self.assertRegex(w, r"esc\(%s(\)|\|\|)" % re.escape(field))
        # audit bcdca23: no field of any object goes in raw (wd. an. tp. h. m. and names with _ too)
        self.assertNotRegex(w, r"'\+[a-z]+\.[a-z_]+\+'")
        self.assertIn("esc(l)", w)

    def test_sentence_is_split_only_on_fixed_words(self):
        w = block()
        for word in ('s.indexOf("・起こりやすさ")', 's.indexOf("・合図：")', 's.indexOf("・違ってくる手法：")', "if(i<0||j<i||k<j||l<k)return {raw:s};",
                     # audit bcdca23: each part of 「向いている手法 …、止める手法 …。外れる合図：…」 is read on its own
                     "/向いている手法\\s*(.*?)(?:[、，]?\\s*止める手法|[。]|外れる合図|$)/", "/止める手法\\s*(.*?)(?:[。]|外れる合図|$)/", "/外れる合図：\\s*(.*)$/"):
            self.assertIn(word, w)

    def test_audit_fixes(self):
        w = block()
        # a scenario's method chips are coloured by the words after the code, not all as 止める
        self.assertNotIn('mchip(c,"tp-stop")', w)
        self.assertIn('codesIn(s.change).map(c=>mchip(c,kindAfter(s.change,c)))', w)
        self.assertIn('?"tp-stop":', w)
        self.assertIn('?"tp-good":"tp-ref"', w)
        # re-audit 0be9d54: R1 is not found inside R10; 止めない・外さず are neutral
        self.assertIn('new RegExp(code+"(?!\\\\d)")', w)
        self.assertIn('(止め|外)(な|さ)/.test(after))return "tp-ref"', w)
        # the メル plan only when the catalog is today's; the next-day answer is labelled as the next day
        self.assertIn('const planToday=!!cat&&String(cat.date||"")===day', w)
        self.assertIn("今日の分はまだありません", w)
        self.assertIn("次の営業日（", w)
        self.assertIn('items.filter(t=>(t===pre||t.kind==="tech")&&String(t.target_day||day)===day)', w)   # re-audit: in time order, 前日 marked
        # a part not read says so, and a broken file does not leave the tab half drawn
        self.assertIn("読み取れません（下の元の文を見てください）", w)
        self.assertIn("try{draw(box);}catch(_){", w)
        self.assertIn("cat.methods.find(x=>x&&x.code===code)", w)
        self.assertIn("an.rows.filter(Boolean)", w)

    def test_method_ranking(self):
        # OWNER 2026-12-10 「今日の作戦タブに手法の一覧を足して。合格していない手法も全部、前向きの記録から。各手法に回数・勝率・費用込み1回平均・
        # 上位3日抜きの平均・最近20回の平均・検証中の札。並べ替えボタンは1回平均順（最初）・勝率順・最近20回順。30回未満は回数不足として下にまとめる」
        w = block()
        self.assertIn("「今日の作戦タブに手法の一覧を足して。合格していない手法も全部、前向きの記録から。", w)
        self.assertIn('const fwd=m=>m&&m.kind==="research"?(m.forward||null):(m&&m.figures||null);', w)
        self.assertIn('let rankBy="mean";', w)
        self.assertIn('const RANKS={mean:"1回平均順",win:"勝率順",r20:"最近20回順"};', w)
        self.assertIn("const MIN_N=30;", w)
        self.assertIn('const key=rankBy==="win"?num(f.win_pct):rankBy==="r20"?num(r.mean_pct):num(f.mean_pct);', w)
        self.assertIn("few:n===null||n<MIN_N", w)
        self.assertIn("const byKey=(x,y)=>x.key===null?(y.key===null?0:1):y.key===null?-1:y.key-x.key;", w)
        self.assertIn("const main=rows.filter(x=>!x.few).sort(byKey),few=rows.filter(x=>x.few).sort(byKey);", w)
        self.assertIn("<th>回数</th><th>勝率</th><th>1回平均</th><th>上位3日抜き</th><th>最近20回</th><th>記録</th><th>札・検証の結果（一覧の文のまま）</th>", w)
        self.assertIn('<span class="tp-tag tp-wip">検証中</span>', w)
        self.assertIn("回数不足（'+esc(MIN_N)+'回未満）・参考", w)
        self.assertIn("m.ex_top3||{}", w)
        # audit 88754e8: the days of the last 20 are shown; the cockpit and research records differ; not a pass mark
        self.assertIn("'・'+esc(num(r.days))+'日'", w)
        self.assertIn("コクピットの記録と研究の前向きの記録は、期間も決まりも違うので、そのまま比べられません", w)
        self.assertIn("並べただけで、合格の印でも売買の合図でもありません", w)
        # the order is kept on the screen only; the list shows even before the answers come
        self.assertIn("if(t&&Object.prototype.hasOwnProperty.call(RANKS,t.dataset.rk)){rankBy=t.dataset.rk;paint();}", w)
        self.assertEqual(w.count("+rankBox(day)+hourlyBox(day,null,null);return;}"), 2)   # 2026-12-29: the stocks by time after the list
        self.assertIn("box.innerHTML=head+phaseBox(day,main,u)+top+methods+rank+scen+hourlyBox(day,main,u)+raw+", w)

    def test_analyst_totals(self):
        # OWNER 2026-12-10 「アナリストの向きには通算の当たりも並べる」
        w = block()
        self.assertIn("'<small class=\"tp-hit\">通算 '+esc(num(r.hits)??0)+'/'+esc(num(r.calls))+'当たり（'", w)
        self.assertIn("(num(r.calls)<20?'・検証中':'')", w)
        self.assertIn("esc(an.record_note)", w)

    def test_body_spans_the_whole_width(self):
        # OWNER 2026-12-11 「カードサイズが画面にあってない」: on the live screen the active tab is a 2-column grid,
        # so the body must span both columns (like #mt-body of the methods tab)
        self.assertIn("'#tp-body{grid-column:1/-1;width:100%;display:flex;", block())

    def test_the_old_box_stays(self):
        self.assertIn('box.id="today-scenario"', HTML)
        self.assertIn("OWNER 2026-11-18 「上部に今日の予測シナリオかいて」", HTML)


if __name__ == "__main__":
    unittest.main()
