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
        self.assertIn("    track(st,rows,now);write(st);render(st);", HTML)
        self.assertIn("function track(st,rows,now){try{after(st,rows,now);}catch(_){}}", self.W)
        self.assertIn('if(closed)put("cl",px);', self.W)

    def test_the_spike_rule_itself_is_unchanged(self):
        self.assertIn("MOVE=2.0,MOVE_V=1.0,VOLX=5,COOL=15*60000,KEEP=20", HTML)
        for bad in NO_ACTION + ("fetch(",):
            self.assertNotIn(bad, self.W)


class HeatmapTab(unittest.TestCase):
    W = part(HTML, "OWNER 2026-12-15 「テーマ別のヒートマップのタブを作って。", "</script>")

    def test_tab(self):
        self.assertIn('b.dataset.tab="theme-heatmap"', self.W)
        self.assertIn('pane.dataset.pane="theme-heatmap"', self.W)
        self.assertEqual(sorted(set(re.findall(r'get\("(/[a-z0-9_]+\.json)"\)', self.W))), ["/scalp8_board.json", "/theme_heatmap.json", "/theme_outside.json"])
        self.assertEqual(sorted(re.findall(r"localStorage\.setItem\(([^()]*)", self.W)), ['"cockpitTabV5","theme-heatmap"', "BIG,JSON.stringify", "KEEP,JSON.stringify", "MARKS,JSON.stringify", "SMP,JSON.stringify"])
        for bad in NO_ACTION:
            self.assertNotIn(bad, self.W)

    def test_big_money_card(self):
        self.assertIn('BIG_AT=["09:05","09:15","09:30","10:00","10:30","11:00","13:00","13:30","14:00","14:30","15:00","15:20"]', self.W)
        from scripts import v10_board_live as bl
        self.assertEqual(re.findall(r'"(\d\d:\d\d)"', self.W[self.W.index("BIG_AT=["):self.W.index(',BIG="')]), list(bl.LOT_SLOTS))
        self.assertIn("l.sort((a,b)=>b.x-a.x).slice(0,5)", self.W)
        self.assertIn("big=stored(BIG,now.day);if(big&&active())draw();", self.W)   # the card is there right after a reload
        self.assertNotIn('<table class="hm-t">', self.W)                          # every table keeps its shape (data-keep-table)
        self.assertEqual(self.W.count("marks=stored(MARKS,now.day)||{day:now.day,at:{}};"), 2)   # also right after a reload
        self.assertIn("買い・売りは推定", self.W)
        self.assertIn("売買の合図ではありません。</small></section>", self.W)

    @unittest.skipUnless(shutil.which("node"), "node is needed")
    def test_bought_less_sold_of_the_100_is_an_estimate(self):
        """OWNER 2026-12-21 「監視100の銘柄は買い・売りの推定の差も表に出す（推定と書く）」"""
        self.assertIn("<th>買い−売り（推定）</th>", self.W)
        cut = lambda a, b: self.W[self.W.index(a):self.W.index(b)]
        js = cut("  function flowStep(", "  function follow(") + cut("  const netOf=", "  function five(") + """
let o=flowStep(null,1000,10000,999,1001);const s=[o.slice(4)],go=(p,v,b,a)=>{o=flowStep(o,p,v,b,a);s.push(o.slice(4).map(x=>Math.round(x*1e4)/1e4));};
go(1001,20000,1000,1002);go(1000,30000,999,1001);go(1000,40000,999,1001);go(1000,40000,999,1001);go(1000.5,50000,999,1001);
const m=(t,b,q,id,from)=>[t,1,b,q,id,from];
console.log(JSON.stringify({s,net:[netOf(true,m(555,5,3,"a",540),m(560,9,4,"a",540)),netOf(true,m(555,5,3,"a",540),m(560,1,4,"b",558)),netOf(false,m(555,5,3,"a",540),m(560,9,4,"a",540)),
netOf(true,[540,0],m(545,6,8,"a",540.5)),netOf(true,[540,0],m(545,6,8,"a",543)),netOf(true,null,m(545,6,8,"a",540))]}));"""
        r = subprocess.run(["node", "-e", js], capture_output=True, timeout=60)
        o = json.loads(r.stdout.decode("utf-8"))
        # first reading: nothing; at the ask: bought; at the bid: sold; between the quotes and unchanged: neither; no volume: neither; up: bought
        self.assertEqual(o["s"], [[0, 0], [0.1001, 0], [0.1001, 0.1], [0.1001, 0.1], [0.1001, 0.1], [0.2002, 0.1]])
        self.assertEqual(o["net"], [3, None, None, -2, None, None])             # not across a reload, not outside the 100

    @unittest.skipUnless(shutil.which("node"), "node is needed")
    def test_five_minutes_against_the_usual(self):
        cut = lambda a, b: self.W[self.W.index(a):self.W.index(b)]
        js = cut("  const num=", "  const pc=") + cut("  function usual(", "  function value(") + cut("  function fiveRatio(", "  function five(") + """
const base=[10,12,15,16],f=(...a)=>{const r=fiveRatio(...a);return r&&r.map(v=>Math.round(v*100)/100);};
console.log(JSON.stringify({open:f(base,null,0,[540,0],[545,30]),usual:f(base,null,2,[550,20],[555,29]),wide:f(base,null,2,[550,20],[556,29]),exact:f(base,[10,2,4,1],2,[550,20],[555,28]),rare:f(base,[10,2,0,1],2,[550,20],[555,22]),few:f(base,[10,2,null,1],2,[550,20],[555,28]),
none:f(base,null,2,null,[555,28]),flat:f(base,null,2,[550,20],[555,20]),nobase:f(null,null,2,[550,20],[555,28])}));"""
        r = subprocess.run(["node", "-e", js], capture_output=True, timeout=60)
        o = json.loads(r.stdout.decode("utf-8"))
        self.assertEqual((o["open"], o["usual"], o["exact"]), ([30, 3], [9, 3], [8, 2]))
        self.assertEqual(o["wide"], [9, 2.81])                                   # the usual of the same minutes, not of 5
        self.assertEqual((o["none"], o["flat"], o["nobase"], o["few"]), (None, None, None, None))
        self.assertEqual(o["rare"], [2, 200])                                    # never a division by nothing
        self.assertIn("if(r[1]>=HOT&&r[0]>=BIG_YEN){", self.W)                   # OWNER 2026-12-21: 100 million yen or more in the 5 minutes
        self.assertIn("BIG_YEN=1,", self.W)

    @unittest.skipUnless(shutil.which("node"), "node is needed")
    def test_times_the_usual_of_now_outside_the_100(self):
        """OWNER 2026-12-21 「２０分遅れだと意味はないから何とかならないのか」"""
        cut = lambda a, b: self.W[self.W.index(a):self.W.index(b)]
        js = cut("  const num=", "  const pc=") + cut("  const toMin=", "  const HOT=") + cut("  function usual(", "  // the figures of one theme")[:0] + cut("  function usual(", "  function value(") + cut("  const trade=", "  // the usual turnover up to this minute") + """
const slots=[];for(let m=545;m<=690;m+=5)slots.push(m);for(let m=755;m<=930;m+=5)slots.push(m);
const name=slots.map(m=>String(Math.floor(m/60)).padStart(2,"0")+":"+String(m%60).padStart(2,"0")),base=slots.map((m,i)=>i);      // the usual: 1 for every 5 minutes after 9:05
// today: 7 at the opening (not in the usual), then twice the usual, and from 10:00 ten times
const ex=t=>{const k=(trade(t)-545)/5;return 2*Math.min(k,11)+10*Math.max(0,k-11);},live=t=>7+ex(t);
const s={first:{A:[553,live(553)]},at:{}};slots.filter(m=>m>=555).forEach(m=>{s.at[m]={A:live(m)};});
const late=up=>({at:name[slots.indexOf(up)],x:ex(up)/base[slots.indexOf(up)]}),r=(t,up,made,z)=>liveRatio(base,name,up?late(up):null,made,"A",t,live(t),z||s),f=v=>v&&[Math.round(v[0]*100)/100,v[1]];
console.log(JSON.stringify({early:f(r(556,null,551)),guide:f(r(570,null,566)),now:f(r(625,600,621)),truth:ex(625)/usual(base,625),late:late(600).x,
lunch:f(r(757,690,756)),lunchTruth:ex(757)/usual(base,757),wrong:f(liveRatio(base,name,{at:"10:05",x:ex(600)/base[slots.indexOf(600)]},621,"A",625,live(625),s)),
end:f(liveRatio(base,name,late(905),926,"A",931,live(930)+500,s)),endTruth:ex(925)/usual(base,925),nosample:f(r(625,600,621,{first:{A:[624,1]},at:{}})),nobase:f(liveRatio(null,name,null,621,"A",625,9,s))}));"""
        r = subprocess.run(["node", "-e", js], capture_output=True, timeout=60)
        o = json.loads(r.stdout.decode("utf-8"))
        self.assertIsNone(o["early"])                                          # under 5 minutes of Excel figures: nothing is said
        self.assertEqual(o["guide"], [2, True])                                  # the opening is not in it
        self.assertAlmostEqual(o["now"][0], o["truth"], delta=0.006); self.assertFalse(o["now"][1])
        self.assertGreater(o["truth"], o["late"] * 1.5)                          # the delayed figure did not know the rise yet
        self.assertAlmostEqual(o["lunch"][0], o["lunchTruth"], delta=0.006); self.assertFalse(o["lunch"][1])
        self.assertEqual(o["wrong"], o["now"])                                  # a bar still in the making is not taken as finished
        self.assertAlmostEqual(o["end"][0], o["endTruth"], delta=0.006); self.assertFalse(o["end"][1])             # without the closing auction
        self.assertIsNone(o["nosample"])
        self.assertIsNone(o["nobase"])

    def test_rules(self):
        self.assertIn("const HOT=3,", self.W)
        self.assertIn("hot=s.x>=HOT", self.W)
        self.assertIn(".sort((p,q)=>q.yen-p.yen)", self.W)                 # themes by turnover
        # OWNER 2026-12-21: 札, 8 tiles and a table, 値なし small and grey
        self.assertIn("TILES=8,CARDS=3", self.W)
        self.assertIn("shown=v.slice(0,TILES)", self.W)
        self.assertIn("rest.push(...v.slice(TILES))", self.W)
        self.assertIn("<th>名前</th><th>コード</th><th>前日比</th><th>ふだんの倍率</th>", self.W)
        self.assertIn('<small class="hm-none">値なし ', self.W)
        self.assertIn("!s.few&&s.nx>=3&&s.x>=1&&s.avg>0&&s.up*2>s.ch", self.W)
        self.assertIn("s.v.filter(z=>z.x>=HOT).sort((a,b)=>b.x-a.x).slice(0,3)", self.W)
        # the kept rows are for after the close and, since 2026-12-22, the lunch break (the page reloads itself every 15 minutes)
        self.assertIn("if(rows.size||!(now.min>=930||(now.min>=690&&now.min<750)))return;", self.W)
        self.assertIn("kept&&now.min<930?'（ブラウザに残した前場の値・今の値ではありません）'", self.W)
        self.assertIn("rowsTime=String(k.time||\"\");kept=true;", self.W)
        self.assertIn("k.day!==now.day", self.W)
        self.assertIn("v*w/1e8", self.W)
        self.assertIn('+"分前"', self.W)
        self.assertEqual(self.W.count("real_submit_allowed===false&&v.trade_instruction===false"), 3)
        self.assertIn('out.state==="READY"&&Date.now()-Date.parse(out.read_at)<90000', self.W)
        self.assertIn("if(now.min>=930)o.x=num(s.x_close)", self.W)
        self.assertIn("銘柄（合計に入っていません）", self.W)               # a missing quote is said, not hidden in the total
        self.assertIn("if(window.cockpitMs2ScreenReady?.(d)===true)readyAt=Date.now();", self.W)
        for field in ("s.name", "s.code", "t.theme", "feed.day", "tip"):
            self.assertIn("esc(%s" % field, self.W)


class ThemeVoice(unittest.TestCase):
    """OWNER 2026-12-21: (a) the first theme every 30 minutes, (b) a stock at 3 times the usual until the next one, (c) another first theme, (d) three at the ends"""
    W = part(HTML, "the 声の案内 of the themes.", "</script>")
    JS = ("global.window={};global.document={addEventListener(){}};global.localStorage={getItem(){return null},setItem(){}};" + W[W.index("(()=>{"):] +
          "\nconst {decide,hot,button,decideBig,bigLines}=window.cockpitThemeVoice,o={};\n")

    def run_js(self, js):
        r = subprocess.run(["node", "-e", self.JS + js + "\nconsole.log(JSON.stringify(o));"], capture_output=True, timeout=60)
        return json.loads(r.stdout.decode("utf-8"))

    def short(self, o):
        for v in o.values():
            if isinstance(v, list):
                self.assertLessEqual(len(v), 6)                                  # the page keeps 6 voices waiting
                for y in v:
                    self.assertLessEqual(len(y), 75)

    def test_information_only(self):
        for bad in ("speechSynthesis", "/order", "submit(", '"POST"', "sendBeacon", "XMLHttpRequest", "new Audio", ".play(", "renderCockpitCard", "orderCard", "fetch("):
            self.assertNotIn(bad, self.W)
        code = self.W[self.W.index("(()=>{"):]
        big = code[code.index("  function bigLines(r){"):code.index("  // stop = the stop-loss voice is on")]
        self.assertIn("売買は、推定で、", big)                                     # OWNER 2026-12-21: buys and sells, said to be an estimate
        code = code.replace(big, "").replace("買い・売りは推定です", "")
        for word in ("買い", "売り", "ロング", "ショート"):
            self.assertNotIn(word, code)
        self.assertEqual(self.W.count("window.cockpitSpeak(t"), 2)              # the page's own line, with the 音声 OFF switch
        self.assertIn("hot(f,h,guide.length>0||stopOn()||Date.now()-bigAt<45000)", self.W)               # skipped with a 案内 or the stop-loss voice
        self.assertIn("window.realGuardFresh():null;return !!(g&&Array.isArray(g.stop)&&g.stop.length)", self.W)

    @unittest.skipUnless(shutil.which("node"), "node is needed")
    def test_themes(self):
        o = self.run_js("""
const T=(n,x,late)=>({theme:n,x,avg:3.2,ch:6,up:5,v:[{late:!!late}]}),M=()=>({day:"d",times:[],lead:"",themes:{}}),m=M();
const f=(min,themes,z)=>({now:{day:"d",min},fresh:true,rowsTime:"15:29:50",feedAge:1,themes,...z}),long="架空の法案「あ」・架空の会社「い」（27年度予算で計約1.9兆円）架空の長い長い長い名前です";
o.before=decide(f(554,[T(long,9)]),m);o.a=decide(f(555,[T("業種の上位3：機械",5.27)]),m);o.once=decide(f(556,[T("業種の上位3：機械",5.2)]),m);
o.look1=decide(f(570,[T("宇宙",3)]),m);o.c=decide(f(571,[T("宇宙",3)]),m);o.look3=decide(f(572,[T("宇宙",3)]),m);
decide(f(573,[T("業種の上位3：機械",4)]),m);o.back=decide(f(574,[T("業種の上位3：機械",4)]),m);
o.none=decide(f(585,[]),M());o.stale=decide(f(585,[T("a",3)],{fresh:false}),M());o.old=decide(f(585,[T("a",3)],{feedAge:21}),M());
o.noon=decide(f(705,[T("a",3)]),M());o.d1=decide(f(691,[T(long,31.6),T("宇宙",2),T("ゲーム",1.5),T("ＩＰＯ",1.2)],{rowsTime:"11:30:00"}),M());
o.d2=decide(f(933,[T("宇宙",2,true)],{fresh:false}),M());o.dold=decide(f(933,[T("宇宙",2)],{fresh:false,rowsTime:"10:00:00"}),M());o.late=decide(f(615,[T(long,1.2,true)]),M());
""")
        for k in ("before", "once", "look1", "look3", "back", "stale", "old", "noon", "dold"):
            self.assertEqual(o[k], [], k)
        self.assertEqual(o["a"], ["いま強いテーマの1位は機械。ふだんの5.3倍。6銘柄のうち5つが上げ、平均プラス3.2%。"])
        self.assertEqual(o["c"], ["1位のテーマが替わりました。宇宙。ふだんの3.0倍。6銘柄のうち5つが上げ、平均プラス3.2%。"])
        self.assertEqual(o["none"], ["いま、強いテーマはありません。"])
        d = "".join(o["d1"])
        self.assertTrue(d.startswith("前引けです。強いテーマは、1位、"))
        self.assertIn("3位、ゲーム、ふだんの1.5倍、平均プラス3.2%。", d)
        self.assertNotIn("4位", d)
        self.assertTrue("".join(o["d2"]).startswith("大引けです。強いテーマは、1位、宇宙"))
        self.assertIn("約20分おくれの値です。", "".join(o["late"]))
        self.short(o)

    @unittest.skipUnless(shutil.which("node"), "node is needed")
    def test_big_money_check(self):
        """OWNER 2026-12-21 「大口の確認」: once at each time, skipped with the stop-loss voice, the sides are an estimate"""
        o = self.run_js("""
const L=(name,d)=>({name,d}),F=(name,x)=>({name,x}),r=(slot,z)=>({day:"d",slot,lots:[L("架空の重工",25.6),L("架空の電機",-0.42),L("架空の銀行",0)],five:{top:[F("架空の機械（1）",4.25),F("架空の化学",3.1),F("架空の三",3)]},...z}),m={};
o.early=decideBig(r("09:15"),554,m,false);o.a=decideBig(r("09:15"),556,m,false);o.once=decideBig(r("09:15"),557,m,false);
o.stop=decideBig(r("09:30"),571,m,true);o.skipped=decideBig(r("09:30"),572,m,false);o.late=decideBig(r("10:00"),605,m,false);
o.none=decideBig(r("10:30",{lots:[L("架空の銀行",0)],five:{top:[]}}),631,m,false);o.lots=bigLines(r("13:00",{five:null}));o.five=bigLines(r("15:20",{lots:null}));
o.long=bigLines(r("10:00",{lots:[L("架空のとても長い長い長い名前の会社",123),L("架空のとても長い長い長い名前の銀行",-456)]}));o.over=bigLines(r("10:00",{lots:null,five:{top:[F("架空の小型",2062)]}}));o.b=button();
""")
        self.assertEqual("".join(o["over"]), "10時、大口の確認です。5分の売買代金は、架空の小型がふだんの100倍以上。")
        for k in ("early", "once", "stop", "skipped", "late", "none"):
            self.assertEqual(o[k], [], k)
        self.assertEqual("".join(o["a"]), "9時15分、大口の確認です。1000万円以上の売買は、推定で、買いが多いのは架空の重工、差は26億円。売りが多いのは架空の電機、差は4000万円。"
                                         "5分の売買代金は、架空の機械がふだんの4.3倍、架空の化学がふだんの3.1倍。")
        self.assertTrue("".join(o["lots"]).startswith("13時、大口の確認です。1000万円以上"))
        self.assertNotIn("5分の", "".join(o["lots"]))
        self.assertEqual("".join(o["five"]), "15時20分、大口の確認です。5分の売買代金は、架空の機械がふだんの4.3倍、架空の化学がふだんの3.1倍。")
        self.assertIn('data-hm-voice="big"', o["b"])
        self.short(o)

    @unittest.skipUnless(shutil.which("node"), "node is needed")
    def test_a_hot_stock_is_read_until_the_next_one(self):
        o = self.run_js("""
const S=(code,x,late,chg=30)=>({code,name:"架空"+code+"（"+code+"）",x,chg,guide:!!late}),N=()=>({day:"d",seen:{},now:"",at:-999}),m=N(),f=(min,stocks,z)=>({now:{day:"d",min},fresh:true,feedAge:3,stocks,...z}),A=S("A",31.6);
o.low=hot(f(600,[S("Z",2.9)]),m);o.first=hot(f(600,[A]),m);o.soon=hot(f(602,[A]),m);o.again=hot(f(603,[S("A",33,false,-4.2)]),m);
o.busy=hot(f(606,[A]),m,true);o.skipped=hot(f(607,[A]),m);o.after=hot(f(609,[A]),m);
o.wait=hot(f(610,[A,S("B",4.48,true)]),m,true);o.next=hot(f(611,[A,S("B",4.48,true)]),m);o.then=hot(f(614,[A,S("B",4.6,true)]),m);
o.under=hot(f(617,[A,S("B",2.9)]),m);o.up=hot(f(620,[A,S("B",3.2)]),m);
const many=["C","D","E","F","G"].map((c,i)=>S(c,5+i));o.many=hot(f(630,many),m);o.full=hot(f(631,many),m);o.rest=hot(f(635,many),m);
o.stale=hot(f(640,[S("N",9)],{fresh:false}),m);o.noon=hot(f(690,[S("N",9)]),m);o.noon2=hot(f(749,[S("N",9)]),m);o.pm=hot(f(750,[S("N",9)]),m);o.last=hot(f(925,[S("N",9)]),m);o.closed=hot(f(926,[S("P",9)]),m);o.b=button();
""")
        for k in ("low", "soon", "busy", "skipped", "wait", "under", "up", "full", "stale", "noon", "noon2", "closed"):
            self.assertEqual(o[k], [], k)
        self.assertEqual(o["first"], ["新しく3倍を超えました。架空A、ふだんの31倍、プラス30%。"])
        self.assertEqual(o["again"], ["架空A、ふだんの33倍、マイナス4.2%。"])
        self.assertEqual(o["after"], ["架空A、ふだんの31倍、プラス30%。"])
        self.assertEqual(o["next"], ["新しく3倍を超えました。架空B、ふだんの4.5倍、プラス30%。倍は、朝の目安です。"])
        self.assertEqual(o["then"], ["架空B、ふだんの4.6倍、プラス30%。倍は、朝の目安です。"])
        self.assertEqual("".join(o["many"]).count("架空"), 3)                     # at most 3 new ones in 5 minutes
        self.assertTrue(o["many"][0].startswith("新しく3倍を超えました。架空G"))
        self.assertEqual("".join(o["rest"]).count("架空"), 2)
        self.assertEqual((len(o["pm"]), len(o["last"])), (1, 1))
        self.assertIn('data-hm-voice="hot"', o["b"])
        self.short(o)


class DayRange(unittest.TestCase):
    W = part(HTML, "OWNER 2026-12-15 「値幅の目安は、銘柄カードに横の棒で出して", "</script>")

    def test_a_guide_only(self):
        for bad in NO_ACTION:
            self.assertNotIn(bad, self.W)
        self.assertEqual(re.findall(r'fetch\("([^"?]+)', self.W), ["/day_range.json"])
        self.assertIn("v.real_submit_allowed===false&&v.trade_instruction===false", self.W)
        for word in ("天井", "底"):                                      # OWNER: 天井・底とは書かない
            self.assertNotIn(word, self.W)

    def test_live_rows_only(self):
        self.assertIn("window.cockpitMs2ScreenReady?.(d)===true", self.W)
        self.assertIn("if(window.cockpitMs2RowReady?.(r)!==true)return;", self.W)
        self.assertIn("const on=Date.now()-at<60000;", self.W)          # a stopped feed takes the bars away

    @unittest.skipUnless(shutil.which("node"), "node is needed")
    def test_the_bar(self):
        cut = lambda a, b: self.W[self.W.index(a):self.W.index(b)]
        js = cut("  const num=", "  const day=") + cut("  function figure(", "  function take(") + cut("  function bar(", "  function mark(") + """
const s={mid:4,up:2,dn:2,last:"2026-12-14",before:{mid:2,up:2,dn:2}},r={open_price:100,day_high:101,day_low:99,price:100},f=(x,y,b)=>figure({...r,...x},{...s,...y},"2026-12-15","2026-12-03",b);
const k=v=>v&&[Math.round(v.used),v.tone,v.word,Math.round(v.from),Math.round(v.to),Math.round(v.dot),v.top,v.low];
console.log(JSON.stringify({usual:k(f()),small:k(f({day_high:100.5,day_low:99.5})),over:k(f({day_high:103,day_low:99})),far:k(f({day_high:103,day_low:97,price:103})),evening:k(f({},{last:"2026-12-15"})),
old:f({},{last:"2026-11-01"}),noopen:f({open_price:null}),nolow:f({day_low:null}),none:figure(r,undefined,"2026-12-15","2026-12-03"),bad:f({},{mid:0}),
text:bar(f({day_high:103,day_low:97,price:103})),plain:bar(f({day_range_since:"09:25"},{},"09:00")),late:bar(f({},{},"13:05"))}));"""
        r = subprocess.run(["node", "-e", js], capture_output=True, timeout=60)
        o = json.loads(r.stdout.decode("utf-8"))
        self.assertEqual(o["usual"], [50, "mid", "", 25, 75, 50, False, False])
        self.assertEqual(o["small"][:3], [25, "lo", ""])
        self.assertEqual(o["over"], [100, "over", "ふだん超え", 25, 100, 50, True, False])
        self.assertEqual(o["far"], [150, "far", "特別な日", 0, 100, 100, True, True])      # past the ends the bar stays inside
        self.assertEqual(o["evening"][0], 100)                                          # after the close: the middle before today
        for k in ("old", "noopen", "nolow", "none", "bad"):
            self.assertIsNone(o[k])
        self.assertIn("値幅 <b>6.0%</b>（ふだん4.0%）", o["text"])
        self.assertIn("上限に着いた・下限に着いた（6〜7割はさらに伸びた）", o["text"])
        self.assertNotIn("着いた", o["plain"])
        self.assertNotIn("からの値幅", o["plain"])
        self.assertIn("13:05からの値幅（朝の分は入っていません）", o["late"])             # the Collector started in the middle of the day

    def test_the_collector_says_since_when(self):
        self.assertIn("filter(x=>/^\\d\\d:\\d\\d$/.test(x)).sort()[0]", self.W)            # the earliest stock of the day, so a late opening is not a late start
        self.assertEqual(COL.count("$daySince"), 6)
        self.assertIn('$daySince[$ticker]=$now.ToString("HH:mm")', COL)
        self.assertIn("$dayLow=@{}; $daySince=@{};", COL)                         # cleared with the day


class GatewayRoutes(unittest.TestCase):
    def test_views(self):
        for fn, file, schema, route, limit in (
                ("Get-ThemeHeatmapView", "theme_heatmap_v1.json", "100b-v10-theme-heatmap-v1", "/theme_heatmap.json", "524288"),
                ("Get-ThemeOutsideView", "theme_outside_v1.json", "100b-v10-theme-outside-v1", "/theme_outside.json", "131072"),
                ("Get-DayRangeView", "day_range_v1.json", "100b-v10-day-range-v1", "/day_range.json", "131072")):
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
        # audit of f575ad8 (B1), OWNER 2026-12-15: against the loop's own speed before the start, and the time of each Excel step
        self.assertNotIn("8000", self.W)
        for word in ("$themeOutLoops = 20", "$themeOutSlowRatio = 1.5", "$themeOutStepMs = 1500", "$themeOutStepHardMs = 3000"):
            self.assertIn(word, self.W)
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
        after = COL[calls[0]:calls[0] + 400]
        self.assertIn("' theme_out=' + [string][int]$script:themeOut.StepMs", after)   # each step's time is kept in collector_timing.csv
        self.assertIn("} catch { }", after)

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
foreach($f in $ast.FindAll({$args[0] -is [Management.Automation.Language.FunctionDefinitionAst]},$true)){if(@('Test-Scalp8Code','Get-TimeText','Test-QuoteFromToday','Test-ThemeOutEnabled','Get-ThemeOutCodes','New-ThemeOutFormulas','ConvertTo-ThemeOutQuotes') -contains $f.Name){. ([scriptblock]::Create($f.Extent.Text))}}
$themeOut=@{NotToday=@{}};$themeOutMax=120;$themeOutItems=@('a','b','c','d','e')
$codes=@(Get-ThemeOutCodes '%s' '2026-12-16')
$cells=New-ThemeOutFormulas $codes
$data=[Array]::CreateInstance([object],[int[]]@(2,6),[int[]]@(1,1))
$data.SetValue('222A.T',1,1);$data.SetValue(100.5,1,2);$data.SetValue('10:00:00',1,3);$data.SetValue(99.0,1,4);$data.SetValue(1000.0,1,5);$data.SetValue(100.1,1,6)
$data.SetValue('3333.T',2,1);$data.SetValue(-2146826246,2,2)
$q=ConvertTo-ThemeOutQuotes $data $codes ([datetime]'2026-12-16T10:00:30')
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


@unittest.skipUnless(shutil.which("powershell") or shutil.which("pwsh"), "PowerShell is needed")
class ExtraSheetGuards(unittest.TestCase):
    """audit of f575ad8 (B1, N1): the real functions of the Collector with a fake Excel and a fake clock"""
    HEAD = r"""$ErrorActionPreference='Stop'
$ast=[Management.Automation.Language.Parser]::ParseFile('@COL@',[ref]$null,[ref]$null)
foreach($f in $ast.FindAll({$args[0] -is [Management.Automation.Language.FunctionDefinitionAst]},$true)){if($f.Name -match 'ThemeOut' -or @('Test-Scalp8Code','Get-TimeText','Test-QuoteFromToday','Test-ExcelComBusyCode','Get-ExcelComErrorCode') -contains $f.Name){. ([scriptblock]::Create($f.Extent.Text))}}
foreach($a in $ast.FindAll({$args[0] -is [Management.Automation.Language.AssignmentStatementAst]},$false)){if($a.Left.Extent.Text -match '^\$(script:)?themeOut\w*$'){. ([scriptblock]::Create($a.Extent.Text))}}
$script:T=[datetime]'2026-12-16T09:00:00'
function Get-Date { return $script:T }
$script:calls=New-Object System.Collections.Generic.List[string]; $script:old=$false; $script:slow=0; $script:fail=$false; $script:nameFail=$false; $script:clearFail=$false; $script:adds=0; $script:findBusy=$false; $script:quoteTime=''
$script:sheet=[pscustomobject]@{Name='';Visible=1}
function Invoke-ExcelCom { param([scriptblock]$Action,[string]$Label,[int]$Retries)
    $script:calls.Add($Label)
    if($script:findBusy -and $Label -match '確認$'){ throw (New-Object Runtime.InteropServices.COMException('busy',-2147418111)) }
    if($Label -match '確認$'){ if($script:old){return $script:sheet}; throw 'none' }
    if($Label -match '作成$'){ $script:adds++; return $script:sheet }
    if($script:nameFail -and $Label -match '命名$'){ throw 'busy' }
    if($script:clearFail -and $Label -match '片付け$'){ throw 'busy' }
    if($script:slow -gt 0){ Start-Sleep -Milliseconds $script:slow }
    if($script:fail -and $Label -match '値取得$'){ throw 'dead' }
    if($Label -match '値取得$'){
        $n=[Math]::Max(2,$script:themeOut.Codes.Count); $d=[Array]::CreateInstance([object],[int[]]@($n,6),[int[]]@(1,1))
        for($i=0;$i -lt $script:themeOut.Codes.Count;$i++){ $d.SetValue($script:themeOut.Codes[$i]+'.T',$i+1,1); foreach($c in 2,4,5,6){$d.SetValue([double]100,$i+1,$c)}; $d.SetValue($(if($script:quoteTime){$script:quoteTime}else{$script:T.ToString('HH:mm:ss')}),$i+1,3) }
        return [pscustomobject]@{Data=$d}
    }
}
function Write-AtomicUtf8([string]$p,[string]$t){ [IO.File]::WriteAllText($p,$t) }
function Ensure-Csv([string]$p,[string]$h){ if(-not (Test-Path -LiteralPath $p)){ [IO.File]::WriteAllText($p,$h+"`n") } }
function Add-RecordLines([string]$p,$l){ foreach($x in $l){ [IO.File]::AppendAllText($p,$x+"`n") } }
$dir='@DIR@'
function Step([double]$Busy,[int]$Times=1){ for($i=0;$i -lt $Times;$i++){ Invoke-ThemeOutsideStep $dir $dir $Busy; $script:T=$script:T.AddSeconds(6) } }
function ToReady([double]$Busy){ $script:T=[datetime]'2026-12-16T09:10:00'; for($i=0;$i -lt 60 -and $themeOut.State -ne 'READY';$i++){ Step $Busy } }
$out=[ordered]@{}
"""

    def run_ps(self, body, codes=("222A", "3333")):
        with tempfile.TemporaryDirectory() as d:
            feed = {"schema_version": "100b-v10-theme-heatmap-v1", "real_submit_allowed": False, "trade_instruction": False, "day": "2026-12-16",
                    "stocks": {c: {"in100": False} for c in codes}}
            Path(d, "theme_heatmap_v1.json").write_text(json.dumps(feed), encoding="utf-8")
            Path(d, "theme_outside_config.json").write_text('{"schema":"100b-theme-outside-config-v1","enabled":true}', encoding="utf-8")
            script = Path(d, "t.ps1")
            head = self.HEAD.replace("@COL@", str(ROOT / "ms2_live" / "MS2_RSS_100_Collector.ps1")).replace("@DIR@", d)
            script.write_text(head + body + "\n$out|ConvertTo-Json -Depth 4 -Compress\n", encoding="utf-8-sig")
            exe = shutil.which("powershell") or shutil.which("pwsh")
            r = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)], capture_output=True, timeout=180)
            self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace")[:600])
            out = json.loads(r.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
            g = Path(d, "theme_outside_guard.csv")
            out["events"] = [x.split(",")[1] for x in g.read_text(encoding="utf-8").splitlines()[1:]] if g.is_file() else []
            f = Path(d, "theme_outside_v1.json")
            out["file"] = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None
            return out

    def test_the_baseline_is_taken_before_any_formula_and_only_in_the_session(self):
        out = self.run_ps("""Step 2000 30; $out.early=$themeOut.State
$script:T=[datetime]'2026-12-16T09:10:00'; Step 2000 1; $out.base=$themeOut.State; Step 3000 10; Step 5000 9; $out.formulas=@($calls|Where-Object{$_ -match '式設定'}).Count; $out.still=$themeOut.State
Step 5000 1; $out.after=$themeOut.State; $out.baseline=$themeOut.Baseline; Step 3000 2; $out.ready=$themeOut.State""")
        self.assertEqual((out["early"], out["base"], out["still"], out["after"], out["ready"]), ("WAIT", "BASELINE", "BASELINE", "SETUP", "READY"))
        self.assertEqual((out["formulas"], out["baseline"]), (0, 4000))
        self.assertEqual(out["events"], ["BASELINE", "READY"])

    def test_stops_at_one_and_a_half_times_the_baseline(self):
        out = self.run_ps("""ToReady 4000; Step 5999 40; $out.below=$themeOut.State; Step 6000 40; $out.at=$themeOut.State; $out.reason=$themeOut.Reason
$out.cleared=@($calls|Where-Object{$_ -match '片付け'}).Count""")
        self.assertEqual((out["below"], out["at"], out["cleared"]), ("READY", "OFF", 1))
        self.assertTrue(out["reason"].startswith("COLLECTOR_SLOW 6000ms baseline 4000ms"))
        self.assertEqual((out["events"][-1], out["file"]["state"], out["file"]["quotes"]), ("STOPPED", "STOPPED", {}))

    def test_one_slow_loop_does_not_stop_it(self):
        out = self.run_ps("ToReady 4000; Step 4000 20; Step 60000 1; Step 4000 5; $out.state=$themeOut.State")
        self.assertEqual(out["state"], "READY")

    def test_two_slow_steps_in_a_row_stop_it(self):
        # the passes between two reads touch nothing and do not break the row; a quick read does
        out = self.run_ps("""$a=@{StepMs=$null;SlowSteps=0;Baseline=0;Busy=@()}
Add-ThemeOutStepTime $a 1500; $out.s1500=$a.SlowSteps; Add-ThemeOutStepTime $a 1501; $out.one=(Get-ThemeOutSlowReason $a); Add-ThemeOutStepTime $a 100; Add-ThemeOutStepTime $a 1600; $out.broken=(Get-ThemeOutSlowReason $a)
Add-ThemeOutStepTime $a 1600; $out.two=(Get-ThemeOutSlowReason $a)
ToReady 4000; $script:T=$script:T.AddSeconds(20); $script:slow=1600; Step 4000 1; $out.first=$themeOut.State; $out.ms=$themeOut.StepMs
Step 4000 1; $out.idle=($null -eq $themeOut.StepMs); $out.mid=$themeOut.State; $script:T=$script:T.AddSeconds(20); Step 4000 1; $out.state=$themeOut.State; $out.reason=$themeOut.Reason""")
        self.assertEqual((out["s1500"], out["one"], out["broken"]), (0, "", ""))
        self.assertTrue(out["two"].startswith("STEP_SLOW_TWICE"))
        self.assertEqual((out["first"], out["idle"], out["mid"], out["state"]), ("READY", True, "READY", "OFF"))
        self.assertGreater(out["ms"], 1500)
        self.assertTrue(out["reason"].startswith("STEP_SLOW_TWICE"))

    def test_one_step_over_three_seconds_stops_it(self):
        out = self.run_ps("ToReady 4000; $script:T=$script:T.AddSeconds(20); $script:slow=3100; Step 4000 1; $out.state=$themeOut.State; $out.reason=$themeOut.Reason")
        self.assertEqual(out["state"], "OFF")
        self.assertTrue(out["reason"].startswith("STEP_SLOW "))

    def test_five_failures_stop_it(self):
        out = self.run_ps("ToReady 4000; $script:fail=$true; for($i=0;$i -lt 5;$i++){$script:T=$script:T.AddSeconds(40);Step 4000 1}; $out.state=$themeOut.State; $out.reason=$themeOut.Reason")
        self.assertEqual(out["state"], "OFF")
        self.assertTrue(out["reason"].startswith("FAILED_READY"))

    def test_one_stock(self):
        out = self.run_ps("""ToReady 4000; $script:T=$script:T.AddSeconds(20); Step 4000 5; $out.state=$themeOut.State; $out.fails=$themeOut.Fails
$flat=@('222A.T',[double]5,'09:10:00',[double]4,[double]3,[double]2); $out.flat=(ConvertTo-ThemeOutQuotes $flat @('222A') $script:T); $out.none=@((ConvertTo-ThemeOutQuotes 'x' @('222A') $script:T).Keys).Count""", codes=("222A",))
        self.assertEqual((out["state"], out["fails"], list(out["file"]["quotes"])), ("READY", 0, ["222A"]))
        self.assertEqual((out["flat"]["222A"]["price"], out["none"]), (5, 0))

    def test_old_formulas_go_out_before_the_baseline(self):
        out = self.run_ps("""$script:old=$true; $script:T=[datetime]'2026-12-16T10:00:00'; Step 4000 1; $out.calls=@(@($calls).Count,@($calls|Where-Object{$_ -match '空に$'}).Count); $out.state=$themeOut.State""")
        self.assertEqual(out["state"], "BASELINE")
        self.assertEqual(out["calls"], [2, 1])

    def test_yesterdays_quote_is_not_taken_as_todays(self):
        out = self.run_ps("""ToReady 4000; $script:quoteTime='15:30:00'; $script:T=$script:T.AddSeconds(20); Step 4000 1; $f=Get-Content -Raw (Join-Path $dir 'theme_outside_v1.json')|ConvertFrom-Json; $out.before=@($f.quotes.PSObject.Properties).Count
$script:T=[datetime]'2026-12-16T15:31:00'; Step 4000 1; $f=Get-Content -Raw (Join-Path $dir 'theme_outside_v1.json')|ConvertFrom-Json; $out.same=@($f.quotes.PSObject.Properties).Count
$script:quoteTime='15:30:01'; $script:T=[datetime]'2026-12-16T15:32:00'; Step 4000 1; $f=Get-Content -Raw (Join-Path $dir 'theme_outside_v1.json')|ConvertFrom-Json; $out.new=@($f.quotes.PSObject.Properties).Count""")
        self.assertEqual((out["before"], out["same"], out["new"]), (0, 0, 2))

    def test_a_refused_clean_up_is_tried_again(self):
        out = self.run_ps("""ToReady 4000; $script:clearFail=$true; Step 9000 25; $out.state=$themeOut.State; $out.dirty=$themeOut.Dirty
$script:clearFail=$false; $script:T=$script:T.AddSeconds(90); Step 4000 1; $out.later=$themeOut.Dirty""")
        self.assertEqual((out["state"], out["dirty"], out["later"]), ("OFF", True, False))

    def test_a_refused_name_does_not_add_a_second_sheet(self):
        out = self.run_ps("""$script:nameFail=$true; $script:T=[datetime]'2026-12-16T10:00:00'; Step 4000 24; $script:nameFail=$false; $script:T=$script:T.AddSeconds(40); Step 4000 3; $out.adds=$script:adds; $out.state=$themeOut.State""")
        self.assertEqual((out["adds"], out["state"]), (1, "READY"))

    def test_a_busy_excel_is_not_a_missing_sheet(self):
        out = self.run_ps("""$script:old=$true; $script:findBusy=$true; $script:T=[datetime]'2026-12-16T10:00:00'; Step 4000 2; $out.busy=$themeOut.State
$script:findBusy=$false; $script:T=$script:T.AddSeconds(40); Step 4000 26; $out.state=$themeOut.State; $out.adds=$script:adds""")
        self.assertEqual((out["busy"], out["state"], out["adds"]), ("WAIT", "READY", 0))

    def test_a_new_day_takes_the_new_list(self):
        out = self.run_ps("ToReady 4000; $script:T=[datetime]'2026-12-17T08:55:00'; Step 4000 2; $out.state=$themeOut.State")
        self.assertEqual(out["state"], "WAIT")


if __name__ == "__main__":
    unittest.main()
