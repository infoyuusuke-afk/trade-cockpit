"""OWNER 2026-12-15 「声を出す処理で記録が止まる問題を、次の版で直して。声は別に動かして、記録と画面の更新を止めない。損切りの声は必ず鳴らし、
案内が先の順番は変えない。注文・合図の中身は変えない」: the Collector hands its voices to a queue read out by one background runspace.
The run below uses the shipped functions against a slow made-up bridge on a free local port. Synthetic only, no sound."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
COLLECTOR = ROOT / "ms2_live" / "MS2_RSS_100_Collector.ps1"
COL = COLLECTOR.read_text(encoding="utf-8-sig").replace("\r\n", "\n")

HARNESS = r"""
# the path comes by the environment: a running cockpit counts the command lines that name its Collector
$Collector = $env:VQ_SOURCE; $Port = $env:VQ_PORT; $Day = $env:VQ_DAY
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$t = $null; $e = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($Collector, [ref]$t, [ref]$e)
if ($e.Count) { throw 'PARSE_FAILED' }
foreach ($name in 'Write-GuardVoiceLog','Add-GuardVoiceRow','Convert-ToCockpitSpeechText','Split-CockpitSpeechText','Invoke-SbV2Speak','Complete-VoiceItem','Get-VoiceGuardCount',
                  'Step-VoiceQueue','Test-VoiceBacklog','Wait-VoiceQueue','Close-VoiceQueue','Invoke-SerializedSpeak') {
    $fn = @($ast.FindAll({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name }, $true))
    if ($fn.Count -ne 1) { throw ('FUNCTION_COUNT ' + $name) }
    . ([scriptblock]::Create($fn[0].Extent.Text.Replace('28583', $Port)))
}
foreach ($name in '$VoiceGuardTexts','$VoiceKeepTexts','$script:voiceWaiting','$script:voiceNow','$script:voiceRunspace','$script:lastSpeakItem','$VoiceSendScript') {
    $as = @($ast.FindAll({ param($n) $n -is [Management.Automation.Language.AssignmentStatementAst] -and $n.Left.Extent.Text -eq $name }, $true))
    if ($as.Count -eq 0) { throw ('VARIABLE ' + $name) }
    $one = @($as | Where-Object { $_.Parent.Parent -is [Management.Automation.Language.ScriptBlockAst] -and $null -eq $_.Parent.Parent.Parent })[0]
    . ([scriptblock]::Create($one.Extent.Text.Replace('28583', $Port)))
}
function Ensure-Csv($p, $h) { if (-not (Test-Path -LiteralPath $p)) { [IO.File]::WriteAllText($p, $h + "`r`n", [Text.UTF8Encoding]::new($false)) } }
function Add-RecordLines($p, $l) { foreach ($x in $l) { [IO.File]::AppendAllText($p, $x + "`r`n", [Text.UTF8Encoding]::new($false)) } }
$script:priceSourceMismatch = $false
$out = [ordered]@{}
$max = 0.0
function Say($x) { $w = [Diagnostics.Stopwatch]::StartNew(); Invoke-SerializedSpeak $null $x; if ($w.ElapsedMilliseconds -gt $script:max) { $script:max = $w.ElapsedMilliseconds } }
Say 'あたため'; Wait-VoiceQueue 60
$script:max = 0.0
# 1: two ordinary voices, then the stop-loss twice and another guard voice
Say 'ふつうの声その一'; Say 'ふつうの声その二'
$out.backlog = Test-VoiceBacklog
Say '損切り'; Write-GuardVoiceLog $Day '損切り' '合計' 2
Say '損切り'; Write-GuardVoiceLog $Day '損切り' '合計' 3
$out.tried = $script:lastSpeakOk
Say '口座が読めていません'; Write-GuardVoiceLog $Day '口座が読めていません' '読めない 61秒' 0
Write-GuardVoiceLog $Day '見張りの計算エラー' 'X' 0
$out.max_ms = $script:max
$steps = 0
while ($null -ne $script:voiceNow -or $script:voiceWaiting.Count) { Step-VoiceQueue; $steps++; Start-Sleep -Milliseconds 20 }
$out.steps = $steps
$out.idle = Test-VoiceBacklog
# 2: the bridge refuses: the stop-loss is asked again until it sounds, an ordinary voice is not
Say 'ことわる声'; Say '損切り'; Write-GuardVoiceLog $Day '損切り' '1銘柄' 1; Wait-VoiceQueue 60
# 3: the price source does not agree: nothing is asked for, and an ordinary waiting voice is not read
Say 'ふつうの声その三'; Say '消える声'; Say '損切り'
$script:priceSourceMismatch = $true
Say 'ふいっちの声'
$out.untried = ($null -eq $script:lastSpeakOk)
Wait-VoiceQueue 60
$script:priceSourceMismatch = $false
# 4: the background part is broken once: a new one is made; a stuck voice does not hold the queue
$script:voiceRunspace.Close(); Say '作り直し'; Wait-VoiceQueue 60
Say '詰まる声'; $script:voiceNow.Until = (Get-Date).AddSeconds(-1); Say '損切り'; Wait-VoiceQueue 60
# 6: a guard voice comes between two parts of a long voice; the tick-stall voice is kept although the price source stops agreeing
Say (('い' * 79) + '。' + ('ろ' * 79) + '。' + ('は' * 79) + '。'); Say '損切り'; Wait-VoiceQueue 60
Say 'ふつうの声その五'; Say '歩み値が5分入っていません。コクピットを起動し直してください。'
$script:priceSourceMismatch = $true; Wait-VoiceQueue 60; $script:priceSourceMismatch = $false
# 5: stopping with a voice still waiting leaves its row
Say 'ふつうの声その四'; Say '損切り'; Write-GuardVoiceLog $Day '損切り' '止めた時' 1; Close-VoiceQueue
Write-Output ('RESULT=' + ($out | ConvertTo-Json -Compress))
[Environment]::Exit(0)
"""


class Bridge(BaseHTTPRequestHandler):
    asked, busy, overlap, refuse = [], 0, 0, 0
    lock = threading.Lock()

    def log_message(self, *a):
        pass

    def do_GET(self):
        c = Bridge
        text = parse_qs(urlparse(self.path).query)["text"][0]
        with c.lock:
            c.asked.append(text)
            c.busy += 1
            c.overlap = max(c.overlap, c.busy)
            if text == "ことわる声":
                c.refuse = 2
                code = 503
            elif text == "損切り" and c.refuse:
                c.refuse -= 1
                code = 503
            else:
                code = 200 if "PowerShell" in self.headers.get("User-Agent", "") else 403
        if text == "詰まる声":
            with c.lock:
                c.busy -= 1
            time.sleep(4)
            return
        time.sleep(0.8 if code == 200 else 0)
        with c.lock:
            c.busy -= 1
        try:
            self.send_response(code)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")
        except OSError:
            pass


class VoiceQueue(unittest.TestCase):
    @unittest.skipUnless(shutil.which("powershell.exe"), "Windows PowerShell 5.1 required")
    def test_the_loop_never_waits_and_the_stop_loss_always_sounds(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Bridge)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as d:
                h = Path(d) / "harness.ps1"
                h.write_text(HARNESS, encoding="utf-8-sig")
                p = subprocess.run(["powershell.exe", "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(h)],
                                   env=dict(os.environ, VQ_SOURCE=str(COLLECTOR), VQ_PORT=str(srv.server_address[1]), VQ_DAY=d), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                rows = (Path(d) / "voice_guard.csv").read_text(encoding="utf-8").splitlines()[1:]
        finally:
            srv.shutdown()
            srv.server_close()
        out = json.loads(re.search(r"RESULT=(\{.*\})", p.stdout).group(1))
        self.assertLess(out["max_ms"], 600, out)          # a voice takes 0.8 s here; asking for one does not wait for it
        self.assertGreater(out["steps"], 20)              # the loop kept turning while the voices were read
        self.assertTrue(out["backlog"])
        self.assertFalse(out["idle"])
        self.assertTrue(out["tried"])
        self.assertTrue(out["untried"])
        self.assertEqual(Bridge.overlap, 1)               # one request at a time, so the bridge's own order is untouched
        self.assertEqual(Bridge.asked[:12], ["あたため", "ふつうの声その一", "損切り", "口座が読めていません", "ふつうの声その二",
                                             "ことわる声", "損切り", "損切り", "損切り", "ふつうの声その三", "損切り", "作り直し"])
        self.assertEqual(Bridge.asked[12:14], ["詰まる声", "損切り"])
        self.assertEqual([x[:8] for x in Bridge.asked[14:20]], ["い" * 8, "損切り", "ろ" * 8, "は" * 8, "ふつうの声その五"[:8], "歩み値が5分入っ"])
        self.assertNotIn("消える声", Bridge.asked)
        self.assertNotIn("ふいっちの声", Bridge.asked)
        cells = [r.split(",")[1:5] for r in rows]
        self.assertEqual(cells, [["損切り", "合計 同じ声が順番待ち", "3", ""], ["見張りの計算エラー", "X", "0", ""], ["損切り", "合計", "2", "True"],
                                 ["口座が読めていません", "読めない 61秒", "0", "True"], ["損切り", "1銘柄", "1", "True"], ["損切り", "止めた時", "1", ""]])

    def test_every_voice_of_the_loop_goes_through_the_queue(self):
        loop = COL[COL.index("    while ($true) {\n        # RssMarket"):COL.index("} finally {\n    if ($null -ne $bridgeJob)")]
        for w in ("Invoke-SbV2Speak", "28583", "Wait-Job"):
            self.assertNotIn(w, loop)
        self.assertEqual(loop.count("Wait-VoiceQueue"), 1)          # only after the records of the day are closed
        self.assertIn("Wait-VoiceQueue 120   # the records are closed: let the last voice finish\n            break", loop)
        self.assertEqual(len(re.findall(r"\n        Step-VoiceQueue\n        Add-LoopMark '", loop)), 13)
        self.assertIn("while ((Get-Date) -lt $waitUntil) {\n            Step-VoiceQueue", loop)
        fn = COL[COL.index("function Step-VoiceQueue {"):]
        fn = fn[:fn.index("\n}\n")]
        for w in ("Start-Sleep", "WaitOne", "Invoke-WebRequest"):
            self.assertNotIn(w, fn)

    def test_guard_texts_are_the_ones_the_loop_speaks(self):
        line = re.search(r"\$VoiceGuardTexts = @\((.*)\)", COL).group(1)
        texts = re.findall(r'"([^"]+)"', line)
        self.assertEqual(texts, ["損切り", "現物が読めていません", "損切りの見張りが動いていません", "口座が読めていません"])
        for x in texts:
            self.assertEqual(COL.count('Invoke-SerializedSpeak $speaker "%s"' % x), 1)

    def test_signal_voices_are_checked_again_when_the_voice_before_has_ended(self):
        self.assertEqual(COL.count("$voiceTailOpen = -not (Test-VoiceBacklog)"), 1)
        self.assertEqual(COL.count("if (-not $voiceTailOpen) { break }\n                if ($ruleVoices -ge $MaxRuleVoicesPerCycle) { break }"), 2)
        self.assertIn("if(-not $voiceTailOpen){ break }", COL)
        self.assertIn("$clockNow -lt $HoldingVoiceMorningUntil -and $voiceTailOpen) {", COL)
        self.assertIn("$clockNow -lt $HoldingVoiceCloseUntil -and $voiceTailOpen) {", COL)
        self.assertIn("$inPreopenWindow=($voiceTailOpen -and ", COL)
        # the gate comes before a signal is marked as spoken
        i = COL.index("foreach ($x in (Get-BrainRuleSignals $brainPickPath (Get-Date))) {\n                if (-not $voiceTailOpen")
        self.assertLess(i, COL.index("$spokenRuleSignals[$key]=$now"))


if __name__ == "__main__":
    unittest.main()
