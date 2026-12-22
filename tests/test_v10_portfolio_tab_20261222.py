"""OWNER 2026-12-22 「ポートフォリオタブつくって」 and the rules of the same day: a virtual book of 3 buys and 3 shorts from the heatmap's themes
(vp_forward.py on the PC writes /portfolio.json). The tab shows ① equity, gain or loss, buys, shorts, the difference, the exit day, what is left to the
whole stop ② the buys and the shorts with theme, shares, entry, price now and its time, gain or loss, stop ③ the next plan with its time and hash
④ the finished rounds against the 1321 and random picks, and the verdict of the past test (「不合格」). 「仮想・検証中」; old or missing prices are marked.
No voice, no order. Made-up values only."""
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
    i = HTML.index("「ポートフォリオタブつくって」, and the rules of\n// the same day")
    return HTML[HTML.index("(()=>{", i):HTML.index("</script>", i)]


BASE = {"schema_version": "100b-v10-portfolio-v1", "real_submit_allowed": False, "trade_instruction": False, "virtual": True, "status_label": "仮想・検証中",
        "made_at": "2030-01-09 16:05:10", "capital": 3000000, "realized": -20000, "equity": 2980000,
        "rules": {"sha256": "ab" * 32, "fixed_at": "2030-01-01 12:00:00", "stop_stock_pct": 5, "stop_total_yen": 90000, "hold_days": 5, "costs": "架空の費用"},
        "verdict": {"result": "不合格", "made_at": "2030-01-08 16:00", "rounds": 40, "total": -50000, "first": 10000, "second": -60000, "ex_top3": -90000,
                    "random_pct": 40.0, "period": "2028-01-01〜2030-01-08", "checks": {"回数30以上": True, "費用後プラス": False}, "bias": ["架空の偏り"]},
        "closed": [{"decided_day": "2030-01-01", "entry_day": "2030-01-02", "exit_day": "2030-01-08", "pnl": -20000, "why": "5日目の引け", "n225_pct": 1.5, "random_pct": 30.0}],
        "skipped": []}
HELD = dict(BASE, current={"status": "保有中", "decided_day": "2030-01-08", "decided_at": "2030-01-08 16:05:00", "sha256": "cd" * 32, "plan_file": "予定_2030-01-08.json",
                           "entry_day": "2030-01-09", "exit_day": "2030-01-15", "picks": [],
                           "positions": [
                               {"side": "買い", "code": "9001", "name": "架空A", "theme": "架空テーマ1", "shares": 100, "entry": 1000, "stop": 950, "last": 1010, "last_day": "2030-01-09",
                                "exit": None, "exit_day": None, "why": None, "pnl": 1000, "gross": 1000},
                               {"side": "空売り", "code": "9002", "name": "架空B", "theme": "架空テーマ2", "shares": 200, "entry": 500, "stop": 525, "last": 520, "last_day": "2030-01-09",
                                "exit": 525.5, "exit_day": "2030-01-09", "why": "損切り", "pnl": -5300, "gross": -5100},
                               {"side": "空売り", "code": "9003", "name": "架空C", "theme": "架空テーマ3", "shares": 100, "entry": 2000, "stop": 2100, "last": 1950, "last_day": "2030-01-09",
                                "exit": None, "exit_day": None, "why": None, "pnl": 5000, "gross": 5000}]})
PLAN = dict(BASE, current={"status": "予定", "decided_day": "2030-01-09", "decided_at": "2030-01-09 16:05:00", "sha256": "ef" * 32, "plan_file": "予定_2030-01-09.json",
                           "entry_day": "2030-01-10", "exit_day": "2030-01-16", "positions": None,
                           "picks": [{"side": "買い", "code": "9004", "name": "架空D", "theme": "架空テーマ4", "shares": 300, "close": 1500, "ratio": 3.2, "chg": 4.1}]})

RUN = r"""
const books=JSON.parse(process.argv[1]),js=process.argv[2];
const store={},ready=[];
const mk=(tag)=>{const e={tag,dataset:{},style:{},children:[],classList:{s:new Set(),contains(c){return this.s.has(c);},toggle(c,on){on?this.s.add(c):this.s.delete(c);}},
  set className(v){this.classList.s=new Set(String(v).split(" ").filter(Boolean));},append(x){this.children.push(x);},insertBefore(x){this.children.push(x);},
  querySelector(q){return q==="#pf-body"?(this._b=this._b||{innerHTML:""}):null;},set innerHTML(v){this._h=v;},get innerHTML(){return this._h;}};return e;};
const nav=mk("nav"),main=mk("main");
global.localStorage={getItem:k=>store[k]??null,setItem:(k,v)=>{store[k]=v;}};
global.document={readyState:"complete",addEventListener:()=>{},head:{appendChild(){}},createElement:mk,
  querySelector:q=>q===".cockpit-tabs"?nav:q===".tab-pane"?{parentElement:main}:null,querySelectorAll:()=>[]};
let later=[];global.setTimeout=f=>later.push(f);global.setInterval=()=>0;
let served=null;global.fetch=async u=>({ok:true,json:async()=>served});
const prices={"9001":{price:940,at:"10:00:00",late:false,stale:false}};       // 架空A under its stop now; 架空C has no price now (the file's close, old)
global.window={cockpitThemeFigures:{load:async()=>{},price:c=>prices[c]||null}};
eval(js);
(async()=>{later.forEach(f=>f());const btn=nav.children[0],pane=main.children[0],out={tab:btn.textContent};
  for(const [k,v] of Object.entries(books)){served=v;btn.onclick();for(let i=0;i<5;i++)await new Promise(r=>setImmediate(r));out[k]=pane._b.innerHTML;}
  out.calc=window.cockpitPortfolioCalc(books.held,c=>prices[c]||null);
  console.log(JSON.stringify(out));})();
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
    def test_the_four_parts(self):
        bad = dict(HELD, real_submit_allowed=True)
        r = subprocess.run(["node", "-e", RUN, json.dumps({"held": HELD, "plan": PLAN, "none": BASE, "bad": bad}), block()], capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        o = json.loads(r.stdout.decode("utf-8"))
        self.assertEqual(o["tab"], "ポートフォリオ")
        c = o["calc"]
        # A: live 940 -> (940-1000)x100 = -6000, under its stop; B: out by its stop, after costs -5300; C: no price now -> the file's close 1950, old: +5000
        self.assertEqual([x["pl"] for x in c["rows"]], [-6000, -5300, 5000])
        self.assertEqual([x["src"] for x in c["rows"]], ["live", "out", "old"])
        self.assertEqual(c["pl"], -6300)
        self.assertEqual(c["gross"], -6000 - 5100 + 5000)
        self.assertEqual((c["hits"], c["old"], c["held"]), (1, 1, 2))
        self.assertEqual((c["long"], c["short"]), (94000, 195000))
        h = o["held"]
        for w in ("仮想・検証中", "実口座の保有とは別です", "過去の検証：不合格", "① 今の回", "② 買いと空売り", "③ 次の予定", "④ 終わった回の成績",
                  "−6,300円", "1/15 の引け", "全体の損切りまで", "+83,900円", "架空テーマ1", "10:00:00の値", "1/9の終終値".replace("終終", "終"), "古い値",
                  "出た 1/9・損切り", "損切りの値段を越えた銘柄", "架空A(9001)", "持っている間は次を組みません", "−20,000円", "+1.50%", "30%", "架空の偏り", "✕費用後プラス"):
            self.assertIn(w, h)
        p = o["plan"]
        for w in ("寄りで入る予定", "1/10の寄りで入る", "決めた時刻 2030-01-09 16:05:00", "efefefefefefefef", "選んだ日の終値", "架空D", "300株", "+4.10%", "3.2倍"):
            self.assertIn(w, p)
        self.assertIn("平日16:05に、その日の引けの値で選びます", o["none"])
        self.assertIn("ポートフォリオの材料が形が違います", o["bad"])


class PortfolioRulesV2(unittest.TestCase):
    """OWNER 2026-12-23: rules v2 add the dividend over an ex-dividend day; 逆日歩 and 優待 not known are UNKNOWN, never 0. The tab says the costs are
    provisional and the ratio is daily against the 20 days before. Made-up values only."""

    @unittest.skipUnless(shutil.which("node"), "node is needed")
    def test_dividend_unknown_and_the_notes(self):
        rules = dict(BASE["rules"], v2_sha256="12" * 32, v2_fixed_at="2030-01-09 07:00:00", dividend="架空の配当の決まり")
        verdict = dict(BASE["verdict"], rules="v2（配当あり）", div_total=-1200, unknown_rounds={"逆日歩": 40, "優待（権利落ち）": 3},
                       v1={"result": "不合格", "rounds": 40, "total": -48000, "first": 11000, "second": -59000, "ex_top3": -88000, "random_pct": 41.0})
        held = json.loads(json.dumps(HELD))
        held.update(rules=rules, verdict=verdict)
        cur = held["current"]
        cur["ex_in_window"] = ["2030-01-14"]
        cur["unknown"] = ["配当：2030-01-14の権利落ちの金額がまだ分からない", "優待：分からない（権利落ちをまたぐ）", "逆日歩：分からない"]
        cur["positions"][0].update(div_yen=None, unknown=["配当：2030-01-14の権利落ちの金額がまだ分からない", "優待：分からない（権利落ちをまたぐ）"])
        cur["positions"][2].update(div_yen=-3000, unknown=["逆日歩：分からない"])
        held["closed"][0].update(div_yen=2231, unknown=["逆日歩：分からない"])
        plan = json.loads(json.dumps(PLAN))
        plan.update(rules=rules)
        r = subprocess.run(["node", "-e", RUN, json.dumps({"held": held, "plan": plan}), block()], capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        o = json.loads(r.stdout.decode("utf-8"))
        h = o["held"]
        for w in ("手数料（往復0.1%）・滑り（各1ティック）・金利と貸株料（1日0.02%）は研究の仮の数字で、実際の金額ではありません",
                  "倍率は日足の売買代金を、その日より前の20日の平均と比べたもの", "架空の配当の決まり",
                  "配当を入れた決まり_v2 <code>1212121212121212</code>（2030-01-09 07:00:00に固定）",
                  "この回は 1/14 の権利落ちをまたぎます", "UNKNOWN（0円とはしません）",
                  "分からない費用（UNKNOWN・損益に入れていません）：配当・優待・逆日歩",
                  '<span class="pf-warn">UNKNOWN</span>', "−3,000円", "<th>配当</th>",
                  "v2（配当あり）", "決まり_v1（配当なし）の結果：不合格・40回・合計 −48,000円", "配当の足し引きの合計 −1,200円",
                  "逆日歩 40回・優待（権利落ち） 3回（合計に入れていません・0円とはしていません）", "+2,231円", "UNKNOWNあり"):
            self.assertIn(w, h)
        self.assertNotIn("UNKNOWN</span>0", h)
        self.assertIn("倍率（日足・前の20日の平均比）", o["plan"])
        self.assertIn("研究の仮の数字", o["plan"])


if __name__ == "__main__":
    unittest.main()
