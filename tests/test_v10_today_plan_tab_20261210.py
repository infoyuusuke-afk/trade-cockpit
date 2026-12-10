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

    def test_reads_only_the_two_safe_files(self):
        w = block()
        self.assertEqual(sorted(set(re.findall(r'get\("(/[a-z_]+\.json)"\)', w))), ["/methods_catalog.json", "/today_scenario.json"])
        self.assertIn("s&&s.real_submit_allowed===false&&s.trade_instruction===false&&Array.isArray(s.items)", w)
        self.assertIn('c.schema_version==="100b-v10-methods-catalog-v1"&&c.real_submit_allowed===false&&c.trade_instruction===false', w)

    def test_display_only(self):
        w = block()
        for bad in ("speak(", "Speak(", "speechSynthesis", "/order", "submit(", "\"POST\"", "method:"):
            self.assertNotIn(bad, w)
        stores = re.findall(r"localStorage\.setItem\(([^)]*)\)", w)
        self.assertEqual(stores, ['"cockpitTabV5","today-plan"'])

    def test_text_is_escaped(self):
        w = block()
        for field in ("s.what", "s.sign", "s.change", "s.raw", "s.label", "u.miss", "main.who", "main.verdict", "o.verdict", "scn.note", "r.name", "r.stance"):
            self.assertRegex(w, r"esc\(%s(\)|\|\|)" % re.escape(field))
        self.assertNotRegex(w, r"'\+(s|u|main|o|r)\.[a-z]+\+'")
        self.assertIn("esc(l)", w)

    def test_sentence_is_split_only_on_fixed_words(self):
        w = block()
        for word in ('s.indexOf("・起こりやすさ")', 's.indexOf("・合図：")', 's.indexOf("・違ってくる手法：")', "if(i<0||j<i||k<j||l<k)return {raw:s};",
                     "/向いている手法\\s*([^、。]*)、\\s*止める手法\\s*([^。]*)。\\s*外れる合図：(.*)$/"):
            self.assertIn(word, w)

    def test_the_old_box_stays(self):
        self.assertIn('box.id="today-scenario"', HTML)
        self.assertIn("OWNER 2026-11-18 「上部に今日の予測シナリオかいて」", HTML)


if __name__ == "__main__":
    unittest.main()
