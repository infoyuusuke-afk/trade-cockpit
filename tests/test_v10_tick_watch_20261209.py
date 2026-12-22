"""OWNER 2026-12-09 「場中に歩み値が5分入らなかったら声とランプで知らせる版を作って。売買と注文には関係させない」."""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
GW = (ROOT / "downloads" / "AI_COCKPIT_GATEWAY_V10.ps1").read_text(encoding="utf-8-sig")
COL = (ROOT / "ms2_live" / "MS2_RSS_100_Collector.ps1").read_text(encoding="utf-8-sig")


class TickWatch(unittest.TestCase):
    def test_collector_marks_new_trades_and_judges_the_session(self):
        self.assertIn("if ($s8TickLines.Count -gt 0) { $script:tickLastNewAt = $s8Now }", COL)
        i = COL.index("function Get-TickWatchState(")
        block = COL[i:COL.index("\n}", i)]
        self.assertIn("if (-not $on) { return @{ State = 'OFF'; Minutes = 0 } }", block)
        self.assertIn("[TimeSpan]::new(9, 0, 0)", block)
        self.assertIn("$open = $now.Date.AddHours(9).AddMinutes(5)", block)   # first trades came at 9:03-9:06
        self.assertIn("if ($null -ne $startedAt -and $startedAt -gt $since) { $since = $startedAt }", block)
        self.assertIn("[TimeSpan]::new(11, 30, 0)", block)
        self.assertIn("[TimeSpan]::new(12, 30, 0)", block)
        self.assertIn("[TimeSpan]::new(15, 25, 0)", block)
        self.assertIn("if ($minutes -ge 5) { return @{ State = 'STALLED'; Minutes = $minutes } }", block)

    def test_holidays_equal_the_positions_list(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import v10_positions_live as m
        line = COL[COL.index("$TickWatchHolidays = @("):]
        line = line[:line.index(")")]
        self.assertEqual(set(re.findall(r"'(\d{4}-\d{2}-\d{2})'", line)), set(m.EXCHANGE_HOLIDAYS))

    def test_voice_once_per_stop_and_never_stops_the_collector(self):
        i = COL.index("$tw = Get-TickWatchState $twNow $script:tickLastNewAt ([bool]$scalp8Ready) $script:tickWatchStartedAt")
        block = COL[i - 200:COL.index("} catch { }", i) + 11]
        self.assertIn("if (-not $script:tickStallSpoken) {", block)
        self.assertIn('Invoke-SerializedSpeak $speaker "歩み値が5分入っていません。コクピットを起動し直してください。"', block)
        self.assertIn("$script:tickStallSpoken = $false", block)
        self.assertIn("real_submit_allowed = $false; trade_instruction = $false", block)
        self.assertIn('Write-AtomicUtf8 (Join-Path $PSScriptRoot "tick_watch_v1.json") $twText', block)
        self.assertIn("if ($null -ne $script:lastSpeakOk) { $script:tickStallSpoken = $true }", block)   # an untried voice is retried
        self.assertIn("try {", block)
        for bad in ("Submit", "Order", "注文"):
            self.assertNotIn(bad, block)

    def test_gateway_serves_the_watch_only_with_safe_flags(self):
        self.assertIn("function Get-TickWatchView([string]$RuntimeDir) {", GW)
        self.assertIn("$file = Join-Path $RuntimeDir 'tick_watch_v1.json'", GW)
        self.assertIn("[string]$view.schema_version -cne '100b-v10-tick-watch-v1' -or $view.real_submit_allowed -ne $false", GW)
        self.assertIn("$item.Length -le 2 -or $item.Length -gt 4096", GW)
        self.assertIn("if ($path -eq '/tick_watch.json') {", GW)

    def test_lamp_colours(self):
        self.assertIn("<div id='trade-sched-lamp'></div><div id='trade-tick-lamp'></div>", HTML)
        i = HTML.index("const renderTick=()=>{")
        block = HTML[i:HTML.index("setInterval(renderTick,10000);", i)]
        self.assertIn('fetch("/tick_watch.json?t="+Date.now(),{cache:"no-store"})', block)
        self.assertIn('age>120?["gray","歩み値：見張りが古い"', block)
        self.assertIn('j.state==="STALLED"?["red","歩み値：止まり"', block)
        self.assertIn('j.state==="OK"?["green","歩み値：正常"', block)
        self.assertIn('["gray","歩み値：読めない"', block)
        self.assertNotIn("cockpitSpeak", block)   # the voice is the Collector's, once


if __name__ == "__main__":
    unittest.main()
