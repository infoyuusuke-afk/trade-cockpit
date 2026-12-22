"""OWNER 2026-12-22 「SWING 5とVALUE 5のIN・OUTを、前もって・その時・記録で分かるようにする版」:
① the plan of the next day is fixed after the close in a file with its hash (hold_plan.py on the PC, /hold_plan.json), shown on top as a card and said at 8:45
② an IN and an OUT (損切り・利確・期限) are said at once with 銘柄・向き・株数・値段・理由; the time limit is told in the morning
③ every row has the time it was decided, the IN and the OUT (time and price); 保有中／IN待ち／終わり; today's IN / OUT with times on top
The rules (hold_track.py), orders, the Collector and the other schedules are not changed; 案内が先・損切りは必ず鳴らす. Made-up values only."""
import hashlib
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
    i = HTML.index('OWNER 2026-11-05 「スイング保有と長期保有も出して」')
    return HTML[HTML.index("(()=>{", i):HTML.index("</script>", i)]


# a made-up day: one IN待ち in each kind, one hold that ends today, one hold that reaches its stop
HOLD = {"schema_version": "100b-v10-hold-track-v1", "generated_at": "2030-01-07T16:33:00+09:00", "real_submit_allowed": False, "trade_instruction": False,
        "swing": {"pending": {"9001": {"code": "9001", "name": "架空A（9001）", "added": "2030-01-07", "trigger": 1000, "stop": 950, "target": 1100}},
                  "open": [{"code": "9002", "name": "架空B（9002）", "added": "2029-12-01", "entry_day": "2029-12-03", "entry": 500, "entry_time": "09:10:00",
                            "entry_time_src": "歩み値", "stop": 480, "target": 560, "days": 19, "last": 505, "last_day": "2030-01-07"},
                           {"code": "9003", "name": "架空C（9003）", "added": "2030-01-06", "entry_day": "2030-01-07", "entry": 2000, "entry_time": "10:00:00",
                            "entry_time_src": "歩み値", "stop": 1900, "target": 2200, "days": 1, "last": 2010, "last_day": "2030-01-07"}],
                  "closed": []},
        "value": {"pending": {"9004": {"code": "9004", "name": "架空D（9004）", "added": "2030-01-06", "trigger": 300, "stop": 280, "target": 330}},
                  "open": [], "closed": []}}
PLAN = {"schema_version": "100b-v10-hold-plan-v1", "real_submit_allowed": False, "trade_instruction": False, "for_day": "2030-01-08",
        "decided_at": "2030-01-07 16:40:00", "rule_in": "IN価格以上で仮想IN", "rule_out": "損切り・利確・期限",
        "items": [{"kind": "swing", "what": "IN予定", "code": "9001", "name": "架空A", "side": "買い", "shares": 100, "in_price": 1000, "stop": 950, "target": 1100,
                   "decided_at": "2030-01-07 16:40:00"},
                  {"kind": "swing", "what": "期限の手じまい予定", "code": "9002", "name": "架空B", "side": "買い", "shares": 100, "stop": 480, "target": 560,
                   "day_no": 20, "ends_at_close": True, "decided_at": None, "in_decided_at": None},
                  {"kind": "swing", "what": "保有中の出口", "code": "9003", "name": "架空C", "side": "買い", "shares": 100, "stop": 1900, "target": 2200,
                   "day_no": 2, "ends_at_close": False, "decided_at": "2030-01-07 16:40:00", "in_decided_at": "2030-01-06 16:40:00"},
                  {"kind": "value", "what": "IN予定", "code": "9004", "name": "架空D", "side": "買い", "shares": 100, "in_price": 300, "stop": 280, "target": 330,
                   "decided_at": None}]}

RUN = r"""
const H=JSON.parse(process.argv[1]),P=JSON.parse(process.argv[2]),js=process.argv[3];
let T=0,stop=false;const RD=Date,said=[],store={},timers=[],ready=[],boxes={};
global.Date=class extends RD{constructor(...a){super(...(a.length?a:[T]));}static now(){return T;}};
global.localStorage={getItem:k=>store[k]??null,setItem:(k,v)=>{store[k]=v;}};
global.document={addEventListener:(e,f)=>{if(e==="DOMContentLoaded")ready.push(f);},querySelector:()=>null,
  getElementById:id=>{boxes[id]=boxes[id]||{body:{innerHTML:""},querySelector(){return this.body;}};return boxes[id];},createElement:()=>({})};
global.setInterval=(f,ms)=>{if(ms===10000)timers.push(f);};
global.TextDecoder=require("util").TextDecoder;
const enc=s=>new TextEncoder().encode(s).buffer;
global.fetch=async u=>({ok:true,json:async()=>H,arrayBuffer:async()=>enc(JSON.stringify(u.startsWith("/hold_plan")?P:H))});
const rows={"9001":990,"9002":505,"9003":2010};
global.window={cockpitSpeak:(t)=>said.push([new RD(T+9*3600e3).toISOString().slice(11,19),t]),realGuardFresh:()=>({stop:stop?["x"]:[]}),cockpitRenovation:{muteHoldVoice:false},crypto:globalThis.crypto,
cockpitHoldList:(r,c)=>"<LIST>"+JSON.stringify(r)+"</LIST>",renderCockpitCard:()=>""};
eval(js);
const at=s=>{T=RD.parse("2030-01-08T"+s+"+09:00");};
const run=async(a,b)=>{for(let t=RD.parse("2030-01-08T"+a+"+09:00");t<=RD.parse("2030-01-08T"+b+"+09:00");t+=10000){T=t;window.cockpitLivePrices={at:T,rows:{...rows}};
  window.cockpitLastPrices={day:"2030-01-08",asof:"15:30",rows:{...rows}};timers.forEach(f=>f());}};
(async()=>{at("08:30:00");ready.forEach(f=>f());
  // the files are read once (fetch, then the SHA-256 of the plan): wait until the page has painted them, not a fixed number of ticks (slower on CI)
  for(let i=0;i<500&&!(boxes["ht8-swing"]&&String(boxes["ht8-swing"].body.innerHTML).includes("架空A"));i++)await new Promise(r=>setTimeout(r,10));
  await run("08:44:00","08:46:00");
  rows["9001"]=1000;await run("09:30:00","09:30:20");                     // 架空A reaches its IN price
  stop=true;rows["9003"]=1890;await run("10:00:00","10:00:30");           // 架空C at its stop while the real stop-loss voice is on
  stop=false;await run("10:00:40","10:01:00");
  const mid=boxes["ht8-swing"].body.innerHTML;
  rows["9002"]=512;await run("15:30:00","15:30:30");                       // 架空B ends at today's close
  console.log(JSON.stringify({said,mid,end:boxes["ht8-swing"].body.innerHTML,value:boxes["ht8-value"].body.innerHTML}));})();
"""


class HoldPlan(unittest.TestCase):
    def test_the_gateway_serves_the_plan_as_is(self):
        self.assertIn("function Get-HoldPlanView([string]$RuntimeDir) {", GW)
        i = GW.index("function Get-HoldPlanView")
        f = GW[i:GW.index("\n}\n", i)]
        self.assertIn("$file = Join-Path $RuntimeDir 'hold_plan_v1.json'", f)
        self.assertIn("[string]$view.schema_version -cne '100b-v10-hold-plan-v1' -or $view.real_submit_allowed -ne $false", f)
        self.assertIn("return @{ status = '200 OK'; body = $text }", f)              # the bytes as written: the same SHA-256
        self.assertIn("if ($path -eq '/hold_plan.json') {", GW)
        self.assertEqual(GW.count("'hold_plan_v1.json'"), 1)

    def test_no_order_and_the_rules_stay(self):
        b = block()
        self.assertNotIn("submitOrder", b)
        self.assertNotIn("real_submit_allowed:true", b.replace(" ", ""))
        self.assertIn('const how=lv(o.stop)!==null&&px<=o.stop?"損切り":lv(o.target)!==null&&px>=o.target?"利確":null;', b)  # the stop first
        self.assertIn("String(q.added)<n.day&&px>=lv(q.trigger)", b)                       # from the next trading day after the listing
        self.assertIn("muteHoldVoice:false,", HTML)
        self.assertIn("if(e&&!stopOn&&typeof window.cockpitSpeak===\"function\"){", b)   # waits while the stop-loss voice is on
        self.assertEqual(b.count("window.cockpitSpeak("), 1)

    @unittest.skipUnless(shutil.which("node"), "node is needed")
    def test_a_made_up_day(self):
        r = subprocess.run(["node", "-e", RUN, json.dumps(HOLD), json.dumps(PLAN), block()], capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace")[-800:])
        o = json.loads(r.stdout.decode("utf-8"))
        said = o["said"]
        # ① 8:45: the plan of the day, then the hold that ends at today's close
        self.assertEqual(said[0], ["08:45:00", "スイング、今日のIN予定は1銘柄、架空A。"])
        self.assertEqual(said[1][1], "スイング、架空B、9002、買い100株、今日の引けで期限の手じまいの予定です。")
        self.assertEqual(said[2][1], "長期、今日のIN予定は1銘柄、架空D。")
        # ② at once: 銘柄・向き・株数・値段・理由
        self.assertIn(["09:30:00", "スイング、架空A、9001、買い100株、仮想でIN、1,000円、IN価格に届いた"], said)
        out = [s for s in said if "架空C" in s[1]]
        self.assertEqual(out[0][1], "スイング、架空C、9003、買い100株、仮想でOUT、1,900円、損切り")
        self.assertGreaterEqual(out[0][0], "10:00:40")                             # not while the stop-loss voice was on
        self.assertIn(["15:30:00", "スイング、架空B、9002、買い100株、仮想でOUT、512円、期限"], said)
        self.assertTrue(all(len(s[1]) <= 75 for s in said))
        # ③ the plan card, today's list with times, the words of the rows
        m = o["mid"]
        sha = hashlib.sha256(json.dumps(PLAN, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
        self.assertIn("今日の予定（01/07 16:40に固定・SHA-256 %s）" % sha[:12], m)       # the hash of the bytes as served
        self.assertIn("今日の引けで期限の手じまい：架空B(9002) 20営業日目", m)
        self.assertIn("<h3>今日のIN・OUT</h3>", m)
        self.assertLess(m.index("<td>09:30:00</td>"), m.index("<td>10:00:00</td>"))     # in time order; the OUT at the time the price got there
        self.assertIn("場中に見つけた（16:00の記録で確定）", m)
        rows = json.loads(re.search(r"<LIST>(.*?)</LIST>", m).group(1))
        by = {x["code"]: x for x in rows}
        self.assertEqual(by["9001"]["waitLabel"], "保有中（場中にIN）")
        self.assertIn("決めた 01/07 16:40・IN 01/08 09:30:00 1,000円（場中・16:00の記録で確定）・OUT —", by["9001"]["sub"])
        self.assertEqual(by["9003"]["waitLabel"], "終わり（場中）")
        self.assertIn("決めた 01/06 16:40・IN 01/07 10:00:00 2,000円・OUT 01/08 10:00:00 1,900円 損切り", by["9003"]["sub"])
        self.assertEqual(by["9002"]["waitLabel"], "保有中")
        self.assertIn("決めた 記録を始める前", by["9002"]["sub"])
        self.assertIn("今日の引けで期限（20営業日目）", by["9002"]["note"])
        v = json.loads(re.search(r"<LIST>(.*?)</LIST>", o["value"]).group(1))
        self.assertEqual((v[0]["waitLabel"], v[0]["days"]), ("IN待ち", "IN待ち"))


# audit 2026-12-22 (2)-(4): a day made of steps [from, to, prices, stop-loss band on, MS2 prices of today came]
RUN2 = r"""
const H=JSON.parse(process.argv[1]),P=JSON.parse(process.argv[2]),S=JSON.parse(process.argv[3]),js=process.argv[4];
let T=0,stop=false;const RD=Date,said=[],store={},timers=[],ready=[],boxes={};
global.Date=class extends RD{constructor(...a){super(...(a.length?a:[T]));}static now(){return T;}};
global.localStorage={getItem:k=>store[k]??null,setItem:(k,v)=>{store[k]=v;}};
global.document={addEventListener:(e,f)=>{if(e==="DOMContentLoaded")ready.push(f);},querySelector:()=>null,
  getElementById:id=>{boxes[id]=boxes[id]||{body:{innerHTML:""},querySelector(){return this.body;}};return boxes[id];},createElement:()=>({})};
global.setInterval=(f,ms)=>{if(ms===10000)timers.push(f);};
global.TextDecoder=require("util").TextDecoder;
const enc=s=>new TextEncoder().encode(s).buffer;
global.fetch=async u=>u.startsWith("/hold_plan")?(P?{ok:true,arrayBuffer:async()=>enc(JSON.stringify(P))}:{ok:false}):{ok:true,json:async()=>H};
global.window={cockpitSpeak:(t)=>said.push([new RD(T+9*3600e3).toISOString().slice(11,19),t]),realGuardFresh:()=>({stop:stop?["x"]:[]}),cockpitRenovation:{muteHoldVoice:false},crypto:globalThis.crypto,
cockpitHoldList:(r,c)=>"<LIST>"+JSON.stringify(r)+"</LIST>",renderCockpitCard:()=>""};
eval(js);
const D=S.day,ts=s=>RD.parse(D+"T"+s+"+09:00");
(async()=>{T=ts(S.start);ready.forEach(f=>f());
  for(let i=0;i<500&&!(boxes["ht8-swing"]&&String(boxes["ht8-swing"].body.innerHTML).includes("架空"));i++)await new Promise(r=>setTimeout(r,10));
  for(const [a,b,rows,st,ms] of S.steps){stop=st;for(let t=ts(a);t<=ts(b);t+=10000){T=t;
    window.cockpitLivePrices=ms?{at:T,rows:{...rows}}:null;window.cockpitLastPrices=ms?{day:D,asof:"15:30",rows:{...rows}}:null;timers.forEach(f=>f());}}
  console.log(JSON.stringify({said,swing:boxes["ht8-swing"].body.innerHTML}));})();
"""


def run2(hold, plan, day, steps, start="08:30:00"):
    r = subprocess.run(["node", "-e", RUN2, json.dumps(hold), json.dumps(plan), json.dumps({"day": day, "start": start, "steps": steps}), block()],
                       capture_output=True, timeout=60)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")[-800:]
    return json.loads(r.stdout.decode("utf-8"))


class HoldPlanAudit(unittest.TestCase):
    ROWS = {"9001": 990, "9002": 505, "9003": 2010}

    @unittest.skipUnless(shutil.which("node"), "node is needed")
    def test_a_weekday_the_market_is_closed(self):
        # (2) 2030-01-08 is a Tuesday; the plan fixed the evening before is for 2030-01-09 -> the market is closed today
        plan = dict(PLAN, for_day="2030-01-09")
        o = run2(HOLD, plan, "2030-01-08", [["08:44:00", "08:59:50", {}, False, False], ["15:30:00", "15:31:00", {}, False, False]])
        self.assertEqual(o["said"], [])                                        # no 「今日のIN予定」, no 「今日の引けで期限」, no 期限 OUT
        # no plan file and no MS2 price of today: the time limit is not recorded at the close either
        o = run2(HOLD, None, "2030-01-08", [["15:30:00", "15:31:00", {}, False, False]], start="15:29:00")
        self.assertFalse([x for x in o["said"] if "期限" in x[1]])
        # the same without a plan file but with today's MS2 prices: the limit is said at the close as before
        o = run2(HOLD, None, "2030-01-08", [["15:30:00", "15:31:00", dict(self.ROWS, **{"9002": 512}), False, True]], start="15:29:00")
        self.assertIn(["15:30:00", "スイング、架空B、9002、買い100株、仮想でOUT、512円、期限"], o["said"])

    @unittest.skipUnless(shutil.which("node"), "node is needed")
    def test_after_the_evening_record_the_limit_is_the_next_day(self):
        # (3) the record of the evening counted today: last_day is today and days = limit - 1 -> the NEXT trading day's close
        hold = json.loads(json.dumps(HOLD))
        b = hold["swing"]["open"][0]
        b["last_day"], b["days"] = "2030-01-08", 19
        o = run2(hold, None, "2030-01-08", [["17:00:00", "17:00:10", {}, False, False]], start="17:00:00")
        rows = json.loads(re.search(r"<LIST>(.*?)</LIST>", o["swing"]).group(1))
        by = {x["code"]: x for x in rows}
        self.assertIn("次の営業日の引けで期限（20営業日目）", by["9002"]["note"])
        self.assertNotIn("今日の引けで期限", by["9002"]["note"])
        # in the morning of that next day (last_day before today) it is today's close again
        o = run2(hold, None, "2030-01-09", [["10:00:00", "10:00:10", self.ROWS, False, True]], start="10:00:00")
        by = {x["code"]: x for x in json.loads(re.search(r"<LIST>(.*?)</LIST>", o["swing"]).group(1))}
        self.assertIn("今日の引けで期限（20営業日目）", by["9002"]["note"])

    @unittest.skipUnless(shutil.which("node"), "node is needed")
    def test_late_voices_carry_their_time_and_the_plan_is_dropped(self):
        # (4) the stop-loss band from 8:40 to 14:00: the 8:45 plan is not said at 14:00; the IN of 9:30 is said with 「9時30分に」
        o = run2(HOLD, PLAN, "2030-01-08", [["08:40:00", "09:29:50", self.ROWS, True, True],
                                             ["09:30:00", "13:59:50", dict(self.ROWS, **{"9001": 1000}), True, True],
                                             ["14:00:00", "14:01:00", dict(self.ROWS, **{"9001": 1000}), False, True]], start="08:39:00")
        self.assertFalse([x for x in o["said"] if "IN予定" in x[1] or "手じまいの予定" in x[1]])
        self.assertIn(["14:00:00", "9時30分に、スイング、架空A、9001、買い100株、仮想でIN、1,000円、IN価格に届いた"], o["said"])
        # said at once (within 3 minutes) there is no time in front
        o = run2(HOLD, PLAN, "2030-01-08", [["09:30:00", "09:30:20", dict(self.ROWS, **{"9001": 1000}), False, True]], start="09:29:00")
        self.assertIn(["09:30:00", "スイング、架空A、9001、買い100株、仮想でIN、1,000円、IN価格に届いた"], o["said"])

    def test_the_shared_table_words(self):
        i = HTML.index("window.cockpitHoldList(rows, caption)")
        js = HTML[i:HTML.index("</script>", i)]
        self.assertIn("r.endLabel&&(r.result===\"win\"||r.result===\"lose\")?'<span class=\"hl-badge '+r.result+'\">'+esc(r.endLabel)+' '+yen(r.resultYen)+'</span>'", js)
        self.assertIn('if(!w.length)return "・待ち 0";', js)


if __name__ == "__main__":
    unittest.main()
