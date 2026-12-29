# -*- coding: utf-8 -*-
"""OWNER 2026-12-30 「コクピットが動いている間に別のExcelが起動したら、画面に赤い帯で『別のExcelが開いています』と出し、声で1回だけ
知らせる版を作って。別のExcelは閉じない、触らない、ファイル名も記録しない。損切りの声は消さない。Collectorの1周を遅くしない。」

The page reads only the gateway's count of other Excel processes (counted only while the V10 Excel is known). It shows a red band
while one is open, under the stop-loss band, and says it once per appearance; while the stop-loss band is on the voice waits.
Nothing reads, shows or keeps a name, a window title or a file name; nothing closes or touches the other Excel; the Collector is not
changed. Made-up values only."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8").replace("\r\n", "\n")
GW = (ROOT / "downloads" / "AI_COCKPIT_GATEWAY_V10.ps1").read_text(encoding="utf-8").replace("\r\n", "\n")


def block():
    i = HTML.index("「③8:00にMS2の値が動いていなければ声で知らせる")
    return HTML[i:HTML.index("</script>", i)]


def code():
    return "\n".join(line for line in block().splitlines() if not line.lstrip().startswith("//"))


def part():
    b = block()
    return b[b.index("  // what was said survives the 15-minute reload"):b.index("  async function excelCheck(){")]


RUN = r"""
const inp=JSON.parse(require("fs").readFileSync(0,"utf8"));
const load=k=>inp.store[k]===undefined?null:inp.store[k];
// a tiny made-up page: body, the stop-loss band (shown or not), elements with style / textContent only
const made=[];
function El(tag){this.tagName=tag;this.style={cssText:""};this.textContent="";this.id="";this.parentElement=null;this.previousElementSibling=null;
  this.attrs={};this.setAttribute=(k,v)=>{this.attrs[k]=v;};this.offsetHeight=40;
  this.insertAdjacentElement=(w,e)=>{e.parentElement=body;e.previousElementSibling=this;made.push("after:"+this.id);};}
const body=new El("BODY");body.prepend=e=>{e.parentElement=body;e.previousElementSibling=null;made.push("prepend");};
const els={};
if(inp.stopBand!==null){const s=new El("DIV");s.id="stop-loss-band";s.style.display=inp.stopBand?"block":"none";els[s.id]=s;}
global.document={body,getElementById:id=>els[id]||null,createElement:t=>{const e=new El(t.toUpperCase());return new Proxy(e,{set(o,k,v){o[k]=v;if(k==="id")els[v]=o;return true;}});}};
eval(inp.js+"\nglobalThis.__xl=()=>xl;");
const out={steps:[]};
let s={open:false,spoken:false};
for(const [c,stopOn] of inp.seq){const n=excelStep(s,c,stopOn);out.steps.push(n);s={open:n.open,spoken:n.spoken};}
out.start=globalThis.__xl();
excelBand(true);const b=els["other-excel-band"];
out.band={display:b.style.display,top:b.style.top,text:b.textContent,role:b.attrs.role,css:b.style.cssText,made};
excelBand(false);out.hidden=b.style.display;
console.log(JSON.stringify(out));
"""


class OtherExcelBand(unittest.TestCase):
    def test_only_the_count_is_used_and_nothing_is_kept_about_the_other_excel(self):
        c = code()
        self.assertIn("const c=h&&h.runtime?h.runtime.other_excel_count:null;", c)
        for word in ("MainWindowTitle", "window_title", "file_name", "filename", "workbook", "innerHTML", "/control", "order",
                     "Stop-Process", "close(", "kill"):
            self.assertNotIn(word, c)
        self.assertIn('keep("cockpitOtherExcelV2",xl);', c)          # only {open, spoken}
        self.assertIn("xl={open:n.open,spoken:n.spoken};", c)
        # the gateway still counts processes only, and only while the V10 Excel is known
        self.assertIn("if ($v10ExcelPid -gt 0) {", GW)
        self.assertIn("[int]$_.SessionId -eq $gwSession -and [int]$_.Id -ne $v10ExcelPid }).Count", GW)

    def test_the_voice_waits_for_the_stop_loss_voice_and_the_band_sits_under_its_band(self):
        c = code()
        self.assertIn("stopOn=!!(g&&Array.isArray(g.stop)&&g.stop.length);", c)
        self.assertIn("const n=excelStep(xl,c,stopOn);", c)
        self.assertIn('stop.insertAdjacentElement("afterend",el)', c)
        self.assertIn('el.style.top=(stop&&stop.style.display!=="none"?stop.offsetHeight:0)+"px";', c)
        self.assertIn("z-index:9998", c)                               # the stop-loss band is 9999
        self.assertIn('band.style.cssText="position:sticky;top:0;z-index:9999;', HTML)
        self.assertIn("setInterval(excelCheck,30000);", c)

    def test_the_collector_is_not_changed_by_this(self):
        col = (ROOT / "ms2_live" / "MS2_RSS_100_Collector.ps1").read_text(encoding="utf-8", errors="replace")
        self.assertNotIn("other_excel", col)
        self.assertNotIn("other-excel-band", col)

    @unittest.skipUnless(shutil.which("node"), "node is needed")
    def test_once_per_appearance_and_the_band(self):
        js = "const keep=()=>{};\n" + part()
        seq = [[0, False], [1, False], [1, False], [2, False], [None, False], [0, False],   # opened: said once; unknown keeps; closed
               [1, True], [1, True], [1, False], [1, False],                               # stop-loss band on: waits, then once
               [0, False], [None, False], [1, False]]                                      # closed, unknown, a new one: said again
        r = subprocess.run(["node", "-e", RUN], input=json.dumps({"js": js, "seq": seq, "stopBand": True,
                                                                     "store": {"cockpitOtherExcelV1": {"open": True}}}).encode("utf-8"),
                           capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        o = json.loads(r.stdout.decode("utf-8"))
        says = [x["say"] for x in o["steps"]]
        self.assertEqual(says, [False, True, False, False, False, False, False, False, True, False, False, False, True])
        self.assertEqual([x["open"] for x in o["steps"]], [False, True, True, True, True, False, True, True, True, True, False, False, True])
        # the old note (said = open) is read once, so a reload does not say it again
        self.assertEqual(o["start"], {"open": True, "spoken": True})
        b = o["band"]
        self.assertEqual(b["display"], "block")
        self.assertEqual(b["top"], "40px")                              # under the stop-loss band that is on
        self.assertTrue(b["text"].startswith("別のExcelが開いています"))
        self.assertEqual(b["role"], "alert")
        self.assertIn("background:#B71C1C", b["css"])
        self.assertEqual(b["made"], ["after:stop-loss-band"])
        self.assertEqual(o["hidden"], "none")
        # no stop-loss band on the page: the band goes first and sits at the top
        r = subprocess.run(["node", "-e", RUN], input=json.dumps({"js": js, "seq": [], "stopBand": None, "store": {}}).encode("utf-8"),
                           capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        o = json.loads(r.stdout.decode("utf-8"))
        self.assertEqual((o["band"]["top"], o["band"]["made"]), ("0px", ["prepend"]))
        self.assertEqual(o["start"], {"open": False, "spoken": False})


if __name__ == "__main__":
    unittest.main()
