"""OWNER 2026-12-15: the 今日の作戦 tab's first box by time of day with the figures by time of entry, the その後 line of the 急変 card, and the
テーマ別ヒートマップ tab (with the Collector's extra sheet for the stocks outside the 100). Display only."""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
GW = (ROOT / "downloads" / "AI_COCKPIT_GATEWAY_V10.ps1").read_text(encoding="utf-8-sig")
COL = (ROOT / "ms2_live" / "MS2_RSS_100_Collector.ps1").read_text(encoding="utf-8-sig")
NO_ACTION = ("speak(", "Speak(", "speechSynthesis", "/order", "submit(", '"POST"', "sendBeacon", "XMLHttpRequest", "new Audio", ".play(", "renderCockpitCard")


def part(text, start, end):
    a = text.index(start)
    return text[a:text.index(end, a)]


class PlanByTime(unittest.TestCase):
    W = part(HTML, "OWNER 2026-12-15 「今日の作戦タブは、一番上が時間帯ごとに変わり", "  function paint(){const box=document.getElementById(\"tp-body\")")

    def test_phases_cover_the_day_without_a_gap(self):
        ps = re.findall(r'\["(\d\d:\d\d)","(\d\d:\d\d)","([^"]+)","[^"]+"\]', self.W)
        self.assertEqual([p[2] for p in ps], ["寄り前", "寄り直後", "朝の手法の時間", "前場の後半", "昼休み", "後場", "手じまい", "引け後"])
        self.assertEqual((ps[0][0], ps[-1][1]), ("00:00", "24:00"))
        for a, b in zip(ps, ps[1:]):
            self.assertEqual(a[1], b[0])

    def test_first_box_and_figures(self):
        self.assertIn("box.innerHTML=head+phaseBox(day,main,u)+top+methods+rank+scen+raw+", HTML)
        self.assertEqual(HTML.count("+phaseBox(day,null,null)+rankBox(day);return;}"), 2)
        self.assertIn("cat.time_slots", self.W)
        self.assertIn("num(x.n)>0&&num(x.n)<MIN_N?' <span class=\"tp-tag tp-wip\">検証中</span>':''", self.W)
        self.assertIn("30回以上でも、合格の印や売買の合図ではありません", self.W)
        self.assertIn("phaseAt(n.hm)[2]!==phaseShown)paint();", HTML)

    def test_display_only_and_escaped(self):
        for bad in NO_ACTION + ("fetch(", "localStorage"):
            self.assertNotIn(bad, self.W)
        self.assertNotRegex(self.W, r"'\+[a-z]+\.[a-z_]+\+'")


class SpikeAfter(unittest.TestCase):
    W = part(HTML, "OWNER 2026-12-15 「急変カードに「その後」の行を足す」", "  function mount(){\n    if(sec)return sec;")

    def test_line(self):
        self.assertIn('const STEPS=[["5",5],["15",15],["30",30],["60",60]];', self.W)
        self.assertIn("if(a[k]===undefined&&p>0)a[k]=mv(p);", self.W)      # a value once read is not rewritten
        self.assertIn("const crosses=(at,h)=>(at<=690&&at+h>690)||at+h>930;", self.W)
        for word in ('"前引け"', '"後場寄り"', '"引け"', "その後（合図の値段から）"):
            self.assertIn(word, self.W)
        self.assertIn("+afterLine(c)+", HTML)
        self.assertIn("    after(st,rows,now);write(st);render(st);", HTML)

    def test_the_spike_rule_itself_is_unchanged(self):
        self.assertIn("MOVE=2.0,MOVE_V=1.0,VOLX=5,COOL=15*60000,KEEP=20", HTML)
        for bad in NO_ACTION + ("fetch(",):
            self.assertNotIn(bad, self.W)


class HeatmapTab(unittest.TestCase):
    W = part(HTML, "OWNER 2026-12-15 「テーマ別のヒートマップのタブを作って。", "</script>")

    def test_tab(self):
        self.assertIn('b.dataset.tab="theme-heatmap"', self.W)
        self.assertIn('pane.dataset.pane="theme-heatmap"', self.W)
        self.assertEqual(sorted(set(re.findall(r'get\("(/[a-z_]+\.json)"\)', self.W))), ["/theme_heatmap.json", "/theme_outside.json"])
        self.assertEqual(re.findall(r"localStorage\.setItem\(([^)]*)\)", self.W), ['"cockpitTabV5","theme-heatmap"'])
        for bad in NO_ACTION:
            self.assertNotIn(bad, self.W)

    def test_rules(self):
        self.assertIn("const HOT=3,", self.W)
        self.assertIn("hot=s.x>=HOT", self.W)
        self.assertIn(".sort((p,q)=>q.yen-p.yen)", self.W)                 # themes by turnover
        self.assertIn("v*w/1e8", self.W)
        self.assertIn("分前</i>", self.W)
        self.assertEqual(self.W.count("real_submit_allowed===false&&v.trade_instruction===false"), 2)
        self.assertIn('out.state==="READY"&&Date.now()-Date.parse(out.read_at)<90000', self.W)
        self.assertIn("if(now.min>=930)o.x=num(s.x_close)", self.W)
        for field in ("s.name", "s.code", "t.theme", "feed.day", "tip"):
            self.assertIn("esc(%s" % field, self.W)


class GatewayRoutes(unittest.TestCase):
    def test_views(self):
        for fn, file, schema, route, limit in (
                ("Get-ThemeHeatmapView", "theme_heatmap_v1.json", "100b-v10-theme-heatmap-v1", "/theme_heatmap.json", "524288"),
                ("Get-ThemeOutsideView", "theme_outside_v1.json", "100b-v10-theme-outside-v1", "/theme_outside.json", "131072")):
            w = part(GW, "function %s(" % fn, "\n}\n")
            for word in (file, schema, limit, "real_submit_allowed -ne $false", "trade_instruction -ne $false", "ReparsePoint"):
                self.assertIn(word, w)
            self.assertIn("if ($path -eq '%s') {" % route, GW)


class CollectorExtraSheet(unittest.TestCase):
    W = part(COL, "# OWNER 2026-12-15 「テーマ別のヒートマップ", "# OWNER 2026-10-23 夜 「コントロールに保有株")

    def test_bounded_and_separate(self):
        self.assertIn("$themeOutMax = 120", self.W)
        self.assertIn('$hm -lt "08:50" -or $hm -gt "15:40"', self.W)
        self.assertIn("-First 10)", self.W)
        self.assertIn("-gt 8000) { Stop-ThemeOutside $Dir $at \"COLLECTOR_SLOW\"; return }", self.W)
        self.assertIn("if ($o.Fails -ge 5) { Stop-ThemeOutside", self.W)
        self.assertNotIn("100銘柄RSS", self.W)
        self.assertNotIn("$sheet.Cells", self.W)
        for n in re.findall(r"-Retries (\d+)", self.W):
            self.assertLessEqual(int(n), 4)
        self.assertEqual(self.W.count("Invoke-ExcelCom "), self.W.count("Invoke-ExcelCom -Retries "))
        for bad in ("RssOrder", "Speak", "Invoke-WebRequest", "New-Object -ComObject", "Workbooks"):
            self.assertNotIn(bad, self.W)

    def test_called_only_in_the_wait(self):
        calls = [m.start() for m in re.finditer(r"Invoke-ThemeOutsideStep \$PSScriptRoot", COL)]
        self.assertEqual(len(calls), 1)
        before = COL[calls[0] - 600:calls[0]]
        self.assertIn("$waitUntil = $waitStarted.AddSeconds($IntervalSeconds)", before)
        self.assertIn("try { Invoke-ThemeOutsideStep $PSScriptRoot $dayDir $loopBusyMs } catch { }", COL)

    def test_config_is_not_in_the_repo(self):
        for name in ("theme_outside_config.json", "theme_heatmap_v1.json", "theme_outside_v1.json"):
            self.assertFalse((ROOT / "ms2_live" / name).exists())

    @unittest.skipUnless(shutil.which("powershell") or shutil.which("pwsh"), "PowerShell is needed")
    def test_functions(self):
        with tempfile.TemporaryDirectory() as d:
            feed = {"schema_version": "100b-v10-theme-heatmap-v1", "real_submit_allowed": False, "trade_instruction": False, "day": "2026-12-16",
                    "stocks": {"1111": {"in100": True}, "222A": {"in100": False}, "3333": {"in100": False}, "bad;1": {"in100": False}}}
            Path(d, "theme_heatmap_v1.json").write_text(json.dumps(feed), encoding="utf-8")
            Path(d, "theme_outside_config.json").write_text('{"schema":"100b-theme-outside-config-v1","enabled":true}', encoding="utf-8")
            script = Path(d, "t.ps1")
            script.write_text("""$ErrorActionPreference='Stop'
$ast=[Management.Automation.Language.Parser]::ParseFile('%s',[ref]$null,[ref]$null)
foreach($f in $ast.FindAll({$args[0] -is [Management.Automation.Language.FunctionDefinitionAst]},$true)){if(@('Test-Scalp8Code','Test-ThemeOutEnabled','Get-ThemeOutCodes','New-ThemeOutFormulas','ConvertTo-ThemeOutQuotes') -contains $f.Name){. ([scriptblock]::Create($f.Extent.Text))}}
$themeOutMax=120;$themeOutItems=@('a','b','c','d','e')
$codes=@(Get-ThemeOutCodes '%s' '2026-12-16')
$cells=New-ThemeOutFormulas $codes
$data=[Array]::CreateInstance([object],[int[]]@(2,6),[int[]]@(1,1))
$data.SetValue('222A.T',1,1);$data.SetValue(100.5,1,2);$data.SetValue('10:00:00',1,3);$data.SetValue(99.0,1,4);$data.SetValue(1000.0,1,5);$data.SetValue(100.1,1,6)
$data.SetValue('3333.T',2,1);$data.SetValue(-2146826246,2,2)
$q=ConvertTo-ThemeOutQuotes $data $codes
[ordered]@{codes=$codes;other=@(Get-ThemeOutCodes '%s' '2026-12-15').Count;on=(Test-ThemeOutEnabled '%s');off=(Test-ThemeOutEnabled '%s');a1=$cells[0,0];f2=$cells[1,5];quotes=$q}|ConvertTo-Json -Depth 4 -Compress
""" % (str(ROOT / "ms2_live" / "MS2_RSS_100_Collector.ps1"), d, d, d, str(Path(d, "none"))), encoding="utf-8-sig")
            exe = shutil.which("powershell") or shutil.which("pwsh")
            r = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)], capture_output=True, timeout=120)
            out = json.loads(r.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
        self.assertEqual(out["codes"], ["222A", "3333"])
        self.assertEqual((out["other"], out["on"], out["off"]), (0, True, False))
        self.assertEqual((out["a1"], out["f2"]), ("222A.T", '=RssMarket("3333.T","e")'))
        self.assertEqual(list(out["quotes"]), ["222A"])
        self.assertEqual(out["quotes"]["222A"]["price"], 100.5)


if __name__ == "__main__":
    unittest.main()
