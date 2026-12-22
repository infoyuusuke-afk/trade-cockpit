"""OWNER 2026-12-22 「ヒートマップでポートフォリオ組んで　買い・空売り　資金３００万　リスクヘッジ　１週間くらい持つ」「ポートフォリオタブつくって」:
a tab with the virtual long / short book of /portfolio.json: each row with the price now (the one the ヒートマップ tab has), the gain or loss,
the stop line and how far it is; the totals of the buys and the shorts, the difference, the gain or loss and the loss if every stop is hit.
Virtual only, no costs, no voice, no order. Made-up values only."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
GW = (ROOT / "downloads" / "AI_COCKPIT_GATEWAY_V10.ps1").read_text(encoding="utf-8")


def block():
    i = HTML.index("「ポートフォリオタブつくって」:\n// a tab with the virtual long / short book")
    return HTML[HTML.index("(()=>{", i):HTML.index("</script>", i)]


PF = {"schema_version": "100b-v10-portfolio-v1", "real_submit_allowed": False, "trade_instruction": False, "virtual": True,
      "name": "架空の組み合わせ", "capital": 1000000, "from": "2030-01-07", "until": "2030-01-11", "decided_at": "2030-01-07 12:00",
      "positions": [{"code": "9001", "name": "架空A", "side": "買い", "shares": 100, "entry": 1000, "stop": 900},
                    {"code": "9002", "name": "架空B", "side": "空売り", "shares": 200, "entry": 500, "stop": 550},
                    {"code": "9003", "name": "架空C", "side": "空売り", "shares": 100, "entry": 2000, "stop": 2100},
                    {"code": "9004", "name": "架空D", "side": "買い", "shares": 100, "entry": 300, "stop": 280}]}

RUN = r"""
const P=JSON.parse(process.argv[1]),js=process.argv[2];
const store={},els={},ready=[];let clicked=null;
const mk=(tag)=>{const e={tag,dataset:{},style:{},children:[],classList:{s:new Set(),contains(c){return this.s.has(c);},toggle(c,on){on?this.s.add(c):this.s.delete(c);}},
  set className(v){this.classList.s=new Set(String(v).split(" ").filter(Boolean));},append(x){this.children.push(x);},insertBefore(x){this.children.push(x);},
  querySelector(q){return q==="#pf-body"?(this._b=this._b||{innerHTML:""}):null;},set innerHTML(v){this._h=v;},get innerHTML(){return this._h;}};return e;};
const nav=mk("nav"),main=mk("main");
global.localStorage={getItem:k=>store[k]??null,setItem:(k,v)=>{store[k]=v;}};
global.document={readyState:"complete",addEventListener:()=>{},head:{appendChild(){}},createElement:mk,
  querySelector:q=>q===".cockpit-tabs"?nav:q===".tab-pane"?{parentElement:main}:null,querySelectorAll:()=>[]};
let later=[];global.setTimeout=f=>later.push(f);global.setInterval=()=>0;
let served=P;global.fetch=async u=>({ok:true,json:async()=>served});
const prices={"9001":{price:1050,at:"10:00:00",late:false,stale:false},"9002":{price:560,at:"10:00:00",late:false,stale:false},"9003":{price:1900,at:"11:35",late:true,stale:false}};
global.window={cockpitThemeFigures:{load:async()=>{},price:c=>prices[c]||null}};
eval(js);
(async()=>{later.forEach(f=>f());const btn=nav.children[0],pane=main.children[0];btn.onclick();for(let i=0;i<5;i++)await new Promise(r=>setImmediate(r));
  const a=pane._b.innerHTML;const c=window.cockpitPortfolioCalc(P,k=>prices[k]||null);
  served={...P,real_submit_allowed:true};btn.onclick();for(let i=0;i<5;i++)await new Promise(r=>setImmediate(r));
  console.log(JSON.stringify({tab:btn.textContent,a,c,bad:pane._b.innerHTML}));})();
"""


class PortfolioTab(unittest.TestCase):
    def test_the_gateway_serves_the_book_as_is(self):
        i = GW.index("function Get-PortfolioView([string]$RuntimeDir) {")
        f = GW[i:GW.index("\n}", i)]
        self.assertIn("$file = Join-Path $RuntimeDir 'portfolio_v1.json'", f)
        self.assertIn("[string]$view.schema_version -cne '100b-v10-portfolio-v1' -or $view.real_submit_allowed -ne $false", f)
        self.assertIn("$view.trade_instruction -ne $false -or $view.virtual -ne $true", f)
        self.assertIn("return @{ status = '200 OK'; body = $text }", f)
        self.assertIn("if ($path -eq '/portfolio.json') {", GW)

    def test_the_heatmap_gives_its_price_and_nothing_else_changes(self):
        i = HTML.index("window.cockpitThemeFigures={big:()=>big,load:()=>loadOut().then(loadFeed),")
        s = HTML[i:HTML.index("read(){", i)]
        self.assertIn("price(c){", s)
        self.assertIn("outLive(now.day)?out.quotes[c]:null", s)
        self.assertIn("late:true", s)

    def test_no_voice_no_order(self):
        b = block()
        for w in ("cockpitSpeak", "submitOrder", "speechSynthesis", "renderCockpitCard", "/positions"):
            self.assertNotIn(w, b)
        self.assertIsNone(re.search(r"\border", b, re.I))
        self.assertIn("v.virtual===true", b)
        self.assertIn("v.real_submit_allowed===false&&v.trade_instruction===false", b)

    @unittest.skipUnless(shutil.which("node"), "node is needed")
    def test_rows_totals_and_the_stop_line(self):
        r = subprocess.run(["node", "-e", RUN, json.dumps(PF), block()], capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        o = json.loads(r.stdout.decode("utf-8"))
        self.assertEqual(o["tab"], "ポートフォリオ")
        c = o["c"]
        # A long +50 x100 = +5000; B short 500 -> 560 = -12000 (over its stop 550); C short 2000 -> 1900 = +10000; D no price
        self.assertEqual([x["pl"] for x in c["rows"]], [5000, -12000, 10000, None])
        self.assertEqual(c["pl"], 3000)
        self.assertEqual(c["known"], 3)
        self.assertEqual(c["hits"], 1)
        self.assertEqual([x["hit"] for x in c["rows"]], [False, True, False, False])
        self.assertEqual(c["risk"], -10000 - 10000 - 10000 - 2000)
        self.assertEqual(c["long"], 1050 * 100 + 300 * 100)
        self.assertEqual(c["short"], 560 * 200 + 1900 * 100)
        a = o["a"]
        for w in ("仮想・費用なし・表示だけ", "損切り線を越えた銘柄：架空B(9002)", "+3,000円", "値段のある 3/4 銘柄", "−32,000円", "11:35・おくれ", "値なし",
                  "手数料・貸株料・逆日歩は入っていません"):
            self.assertIn(w, a)
        self.assertIn("ポートフォリオの材料が形が違います", o["bad"])


if __name__ == "__main__":
    unittest.main()
