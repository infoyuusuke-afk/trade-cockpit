param(
    [string]$WorkbookName = "Kioxia_MS2_RSS_Live_Signals.xlsx",
    [string]$WatchlistPath = (Join-Path $PSScriptRoot "watchlist_100.json"),
    [int]$IntervalSeconds = 2,
    [int]$SnapshotSeconds = 10,
    [switch]$StopAfterClose,
    [switch]$WorkbookIdentitySelfTest
)

$ErrorActionPreference = "Stop"
$OutputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
. (Join-Path $PSScriptRoot "MS2_Common_Engine.ps1")
$AutoOrderEnabled = $false # 安全上の固定既定値。発注関数はこの収集器に実装しない。

function Get-SafeNumber($value, [double]$minValue, [double]$maxValue) {
    if ($null -eq $value -or $value -is [System.Array]) { return $null }
    try { $number = [Convert]::ToDouble($value) } catch { return $null }
    if ([double]::IsNaN($number) -or [double]::IsInfinity($number)) { return $null }
    if ($number -lt $minValue -or $number -gt $maxValue) { return $null }
    return [double]$number
}

function Escape-Csv([object]$value) {
    if ($null -eq $value) { return "" }
    return '"' + ([string]$value).Replace('"','""') + '"'
}

function Escape-Html([object]$value) {
    return [System.Net.WebUtility]::HtmlEncode([string]$value)
}

function Get-TimeText($value) {
    if ($null -eq $value) { return "" }
    if ($value -is [double] -or $value -is [int]) {
        try { return [DateTime]::FromOADate([double]$value).ToString("HH:mm:ss") } catch { return "" }
    }
    try { return ([DateTime]::Parse([string]$value)).ToString("HH:mm:ss") } catch { return [string]$value }
}

# OWNER 2026-11-10 「OR15とサインにきのうの値の繰り返しを使わない」: on 11/10 MS2 stopped from 06:03 to about 09:30 and the sheet kept
# yesterday's last price and trades; at 09:00-09:15 those were taken as today's OR15, and every signal after 09:31 was priced from them.
# A price or a trade belongs to today's session only when its own time (HH:mm:ss) is not before 08:00 and not after now
# (two minutes of slack for clock skew). A blank or unreadable time is not today's.
function Test-QuoteFromToday([string]$TimeText, [TimeSpan]$Clock) {
    if ([string]::IsNullOrWhiteSpace($TimeText)) { return $false }
    $q = [TimeSpan]::Zero
    if (-not [TimeSpan]::TryParseExact($TimeText.Trim(), 'hh\:mm\:ss', [Globalization.CultureInfo]::InvariantCulture, [ref]$q)) { return $false }
    if ($q -lt [TimeSpan]::Parse("08:00:00")) { return $false }
    if ($q -gt $Clock.Add([TimeSpan]::FromMinutes(2))) { return $false }
    return $true
}

function Get-DateText($value) {
    if ($null -eq $value) { return "" }
    if ($value -is [double] -or $value -is [int]) {
        try { return [DateTime]::FromOADate([double]$value).ToString("yyyy-MM-dd") } catch { return "" }
    }
    try { return ([DateTime]::Parse([string]$value)).ToString("yyyy-MM-dd") } catch { return "" }
}

function Get-TableValue([object]$table, [int]$row, [int]$column, [int]$columnCount = 31) {
    if ($null -eq $table -or $row -lt 1 -or $column -lt 1) { return $null }
    if ($table -is [System.Array] -and $table.Rank -ge 2) {
        return $table[$row,$column]
    }
    $flatIndex = (($row - 1) * $columnCount) + ($column - 1)
    if ($table -is [System.Array] -and $flatIndex -ge 0 -and $flatIndex -lt $table.Count) {
        return $table[$flatIndex]
    }
    return $null
}

function Get-SheetSymbolCode($table, [int]$row) {
    # B2:B101 is already the code column. Index 1 is that column, not sheet column B of a wider grid.
    $raw = Get-TableValue $table $row 1 1
    if ($null -eq $raw) { return "" }
    return ([string]$raw).Trim().ToUpperInvariant()
}

$script:IdentityTicker = "285A.T"
# OWNER 2026-11-06 「本物確認の代わりの銘柄を、東京エレクトロンとアドバンテストではなく、トヨタ7203、だめなら三菱UFJ8306、それもだめならNTT9432にして」「鮮度の基準は変えない、どれもだめなら止める」
$script:IdentityFallbackTickers = @("7203.T", "8306.T", "9432.T")
$script:preopenIdentitySpare = $null
# The identity row this loop when its sheet code is the identity ticker but it
# has no current price (no trade yet). Its own state, not a symbol mismatch.
$script:identityUntraded = $null
$script:identityQuoteObservation = $null
$script:rowQuoteObservations = @{}

function Get-NormalizedLocalWorkbookPath([string]$Value) {
    if ([string]::IsNullOrWhiteSpace($Value)) { return "" }
    $trim = $Value.Trim()
    if ($trim -notmatch '^[A-Za-z]:\\' -and $trim -notmatch '^[A-Za-z]:/') { return "" }
    $slash = ($trim -replace '/', '\')
    while ($slash.Length -gt 3 -and $slash.EndsWith('\')) {
        $slash = $slash.Substring(0, $slash.Length - 1)
    }
    $parts = New-Object System.Collections.Generic.List[string]
    foreach ($part in ($slash -split '\\')) {
        if ($part -eq "" -or $part -eq ".") { continue }
        if ($part -eq "..") {
            if ($parts.Count -gt 1) { $parts.RemoveAt($parts.Count - 1) }
            continue
        }
        [void]$parts.Add($part)
    }
    if ($parts.Count -lt 2) { return "" }
    $root = [string]$parts[0]
    if ($root -notmatch '^[A-Za-z]:$') { return "" }
    $rest = @()
    for ($i = 1; $i -lt $parts.Count; $i++) { $rest += [string]$parts[$i] }
    return $root + '\' + ($rest -join '\')
}

function Get-CollectorFileIdentityType {
    foreach ($asm in [AppDomain]::CurrentDomain.GetAssemblies()) {
        $found = $asm.GetType("CollectorWorkbookFileIdentity")
        if ($null -ne $found) { return $found }
    }
    $code = @"
using System;
using System.IO;
using System.Runtime.InteropServices;
public class CollectorWorkbookFileIdentity {
    [StructLayout(LayoutKind.Sequential)]
    struct ByHandle {
        public uint FileAttributes;
        public uint CreationLow;
        public uint CreationHigh;
        public uint AccessLow;
        public uint AccessHigh;
        public uint WriteLow;
        public uint WriteHigh;
        public uint VolumeSerialNumber;
        public uint FileSizeHigh;
        public uint FileSizeLow;
        public uint NumberOfLinks;
        public uint FileIndexHigh;
        public uint FileIndexLow;
    }
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool GetFileInformationByHandle(IntPtr handle, out ByHandle info);
    public static string Key(string path) {
        using (var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete)) {
            ByHandle info;
            if (!GetFileInformationByHandle(stream.SafeFileHandle.DangerousGetHandle(), out info)) {
                throw new IOException("file identity unreadable");
            }
            return info.VolumeSerialNumber.ToString("X8") + ":" + info.FileIndexHigh.ToString("X8") + ":" + info.FileIndexLow.ToString("X8");
        }
    }
}
"@
    Add-Type -TypeDefinition $code
    foreach ($asm in [AppDomain]::CurrentDomain.GetAssemblies()) {
        $found = $asm.GetType("CollectorWorkbookFileIdentity")
        if ($null -ne $found) { return $found }
    }
    return $null
}

function Test-SameCanonicalWorkbookFile([string]$ActualFullName, [string]$ExpectedPath) {
    $left = Get-NormalizedLocalWorkbookPath $ActualFullName
    $right = Get-NormalizedLocalWorkbookPath $ExpectedPath
    if ($left -eq "" -or $right -eq "") { return $false }
    $cmp = [StringComparison]::OrdinalIgnoreCase
    if ([string]::Equals($left, $right, $cmp)) { return $true }
    if (-not (Test-Path -LiteralPath $left)) { return $false }
    if (-not (Test-Path -LiteralPath $right)) { return $false }
    try {
        $identityType = Get-CollectorFileIdentityType
        if ($null -eq $identityType) { return $false }
        $key = $identityType.GetMethod("Key")
        if ($null -eq $key) { return $false }
        $leftKey = [string]$key.Invoke($null, @($left))
        $rightKey = [string]$key.Invoke($null, @($right))
        return ($leftKey -eq $rightKey -and -not [string]::IsNullOrWhiteSpace($leftKey))
    } catch {
        return $false
    }
}

function Test-CollectorWorkbookIdentity([string]$WorkbookNameActual, [string]$FullName, [string]$ExpectedPath, [string]$ExpectedName) {
    if ([string]::IsNullOrWhiteSpace($WorkbookNameActual) -or [string]::IsNullOrWhiteSpace($ExpectedName)) { return $false }
    $cmp = [StringComparison]::OrdinalIgnoreCase
    if (-not [string]::Equals($WorkbookNameActual.Trim(), $ExpectedName.Trim(), $cmp)) { return $false }
    return (Test-SameCanonicalWorkbookFile $FullName $ExpectedPath)
}

function Test-BoundWorkbookIdentity([string]$WorkbookNameActual, [string]$FullName, [string]$ExpectedPath, [string]$ExpectedName) {
    if (Test-CollectorWorkbookIdentity $WorkbookNameActual $FullName $ExpectedPath $ExpectedName) { return $true }
    if ([string]::IsNullOrWhiteSpace($WorkbookNameActual) -or [string]::IsNullOrWhiteSpace($ExpectedName) -or [string]::IsNullOrWhiteSpace($FullName)) { return $false }
    $cmp = [StringComparison]::OrdinalIgnoreCase
    if (-not [string]::Equals($WorkbookNameActual.Trim(), $ExpectedName.Trim(), $cmp)) { return $false }
    if ((Get-NormalizedLocalWorkbookPath $FullName) -ne "") { return $false }
    if ((Get-NormalizedLocalWorkbookPath $ExpectedPath) -eq "") { return $false }
    if ($FullName -notmatch '^https?://') { return $false }
    $trimmed = $FullName.Trim().TrimEnd('/')
    $splitAt = $trimmed.LastIndexOf('/')
    if ($splitAt -lt 0) { return $false }
    $leaf = $trimmed.Substring($splitAt + 1)
    return [string]::Equals($leaf, $ExpectedName.Trim(), $cmp)
}

function Test-PreopenZeroPriceIdentity([bool]$InPreopen, [string]$Ticker, [string]$SheetCode, [string]$QuoteTime, $Price) {
    if (-not $InPreopen) { return $false }
    $identity = [string]$script:IdentityTicker
    if ([string]$Ticker -ne $identity) { return $false }
    if (([string]$SheetCode).Trim().ToUpperInvariant() -ne $identity) { return $false }
    if ([string]$QuoteTime -notmatch '^\d{2}:\d{2}:\d{2}$') { return $false }
    if ($null -ne $Price) { return $false }
    return $true
}

function Get-JstNow {
    # Explicit JST (UTC+09:00, no DST). Never the PC's local time zone.
    return [DateTimeOffset]::UtcNow.ToOffset([TimeSpan]::FromHours(9))
}

function Update-QuoteObservation($Previous, [string]$SourceTime, [DateTimeOffset]$NowJst, [int]$FutureSkewSeconds = 5) {
    # MS2 RSS 現在値詳細時刻 has no date. A date is attached only when this
    # Collector saw the value change: the change happened by NowJst, so the
    # quote belongs to NowJst's JST date unless that would put it in the
    # future. The first value after start, an unchanged value carried from an
    # earlier day, or a malformed value never gets a date invented for it.
    $text = ([string]$SourceTime).Trim()
    $jst = $NowJst.ToOffset([TimeSpan]::FromHours(9))
    if ($text -notmatch '^\d{2}:\d{2}:\d{2}$') {
        return [pscustomobject]@{ source_time = $text; source_timestamp_at = $null; basis = "SOURCE_TIME_MISSING"; observed_at = $null }
    }
    if ($null -eq $Previous) {
        return [pscustomobject]@{ source_time = $text; source_timestamp_at = $null; basis = "UNOBSERVED_SINCE_START"; observed_at = $null }
    }
    if ([string]$Previous.source_time -eq $text) { return $Previous }
    $clock = [TimeSpan]::Zero
    if (-not [TimeSpan]::TryParseExact($text, 'hh\:mm\:ss', [Globalization.CultureInfo]::InvariantCulture, [ref]$clock)) {
        return [pscustomobject]@{ source_time = $text; source_timestamp_at = $null; basis = "SOURCE_TIME_MISSING"; observed_at = $null }
    }
    $candidate = [DateTimeOffset]::new($jst.Date.Add($clock), [TimeSpan]::FromHours(9))
    $observed = $jst.ToString("yyyy-MM-ddTHH:mm:sszzz", [Globalization.CultureInfo]::InvariantCulture)
    if (($candidate - $jst).TotalSeconds -gt $FutureSkewSeconds) {
        return [pscustomobject]@{ source_time = $text; source_timestamp_at = $null; basis = "SOURCE_TIME_AFTER_OBSERVATION"; observed_at = $observed }
    }
    return [pscustomobject]@{
        source_time = $text
        source_timestamp_at = $candidate.ToString("yyyy-MM-ddTHH:mm:sszzz", [Globalization.CultureInfo]::InvariantCulture)
        basis = "COLLECTOR_OBSERVED_CHANGE"
        observed_at = $observed
    }
}

function Get-RowQuoteObservation([hashtable]$Table, [string]$Ticker, [string]$SourceTime, [DateTimeOffset]$NowJst) {
    # Per-row quote dating, same rule as the identity quote. An observation
    # from an earlier JST day is dropped: the row stays undated until it is
    # seen to change today, so one payload never mixes trading dates.
    $key = ([string]$Ticker).Trim().ToUpperInvariant()
    $previous = $null
    if ($Table.ContainsKey($key)) { $previous = $Table[$key] }
    $today = $NowJst.ToOffset([TimeSpan]::FromHours(9)).ToString("yyyy-MM-dd", [Globalization.CultureInfo]::InvariantCulture)
    if ($null -ne $previous -and -not [string]::IsNullOrEmpty([string]$previous.observed_at) -and
        ([string]$previous.observed_at).Substring(0, 10) -ne $today) {
        $previous = [pscustomobject]@{ source_time = [string]$previous.source_time; source_timestamp_at = $null; basis = "UNOBSERVED_SINCE_START"; observed_at = $null }
    }
    $next = Update-QuoteObservation $previous $SourceTime $NowJst
    $Table[$key] = $next
    return $next
}

function Get-IdentityQuote($Rows) {
    $identity = [string]$script:IdentityTicker
    $match = $null
    foreach ($row in @($Rows)) {
        if ($null -eq $row) { continue }
        if ([string]$row.ticker -eq $identity) { $match = $row; break }
    }
    $sheet = ""
    $price = $null
    $stamp = $null
    $ok = $false
    if ($null -ne $match) {
        $sheet = ([string]$match.sheet_code).Trim().ToUpperInvariant()
        $stamp = $match.source_timestamp
        if ($sheet -eq $identity -and $null -ne $match.price) {
            $price = $match.price
            $ok = $true
        }
    }
    if (-not $ok -and $null -ne $script:preopenIdentitySpare) {
        $spare = $script:preopenIdentitySpare
        $spareTime = [string]$spare.source_timestamp
        $spareSheet = [string]$spare.sheet_code
        if (Test-PreopenZeroPriceIdentity $true $identity $spareSheet $spareTime $null) {
            return [pscustomobject]@{
                ok = $true
                untraded = $false
                symbol = $identity
                current_price = 0
                sheet_code = $identity
                source_timestamp = $spareTime
            }
        }
    }
    if (-not $ok -and $null -eq $match -and $null -ne $script:identityUntraded -and
        ([string]$script:identityUntraded.sheet_code).Trim().ToUpperInvariant() -ceq $identity) {
        # Mapping proved by the sheet code; only the price is missing. Still
        # not a usable quote: ok stays false and nothing is backfilled.
        return [pscustomobject]@{
            ok = $false
            untraded = $true
            symbol = $identity
            current_price = $null
            sheet_code = $identity
            source_timestamp = $script:identityUntraded.source_timestamp
        }
    }
    return [pscustomobject]@{
        ok = $ok
        untraded = $false
        symbol = $(if ($ok) { $identity } else { $null })
        current_price = $price
        sheet_code = $sheet
        source_timestamp = $stamp
    }
}

function Select-IdentityFallback($Rows, $Primary, [bool]$InSession, [DateTimeOffset]$Now) {
    # Only while the session is open and 285A's row is proved but has no trade yet (untraded). Each
    # candidate must map to itself, have a price and be fresh by the same row rule (120 s). Nothing
    # usable returns $null: the caller keeps 285A, which stays IDENTITY_UNTRADED and fails closed.
    if (-not $InSession -or $null -eq $Primary -or $Primary.ok -eq $true -or $Primary.untraded -ne $true) { return $null }
    foreach ($ticker in $script:IdentityFallbackTickers) {
        $row = $null
        foreach ($item in @($Rows)) { if ($null -ne $item -and [string]$item.ticker -ceq $ticker) { $row = $item; break } }
        if ($null -eq $row) { continue }
        if (([string]$row.sheet_code).Trim().ToUpperInvariant() -cne $ticker) { continue }
        if ($null -eq $row.price -or [double]$row.price -le 0) { continue }
        $verdict = Get-RowQuoteFreshness -Row $row -Now $Now -BoardQuoteAt $row.source_timestamp_at
        if ($verdict.fresh -ne $true) { continue }
        return [pscustomobject]@{
            ok = $true; untraded = $false; symbol = $ticker; current_price = $row.price; sheet_code = $ticker; source_timestamp = $row.source_timestamp
            source_timestamp_at = $row.source_timestamp_at; basis = $row.source_timestamp_basis; observed_at = $row.source_timestamp_observed_at
        }
    }
    return $null
}

function Set-IdentityNullPriceState([bool]$InPreopen, [string]$SheetCode, [string]$QuoteTime) {
    # The identity row has no current price this loop. Before the open with a
    # proper quote time it is the zero-price pre-open spare (unchanged).
    # Otherwise remember the sheet code and time so Get-IdentityQuote can tell
    # "not traded yet" (sheet code is the identity) from a wrong mapping.
    $identity = [string]$script:IdentityTicker
    if (Test-PreopenZeroPriceIdentity $InPreopen $identity $SheetCode $QuoteTime $null) {
        $script:preopenIdentitySpare = [pscustomobject]@{
            ok = $true
            symbol = $identity
            current_price = 0
            sheet_code = $SheetCode
            source_timestamp = $QuoteTime
        }
    } else {
        $script:identityUntraded = [pscustomobject]@{ sheet_code = $SheetCode; source_timestamp = $QuoteTime }
    }
}

function New-MissingRowRecord([string]$Ticker, [string]$SheetCode, [string]$QuoteTime) {
    # A watchlist row with no current price. sheet_code_matches=false means
    # the sheet's code cell is not this ticker (mapping problem); true means
    # the mapping is right and only the price is missing (untraded, or the
    # RSS cell is empty). The raw time text is kept as is; no date or price.
    $expected = ([string]$Ticker).Trim().ToUpperInvariant()
    return [ordered]@{
        ticker = $Ticker
        reason = "PRICE_MISSING"
        sheet_code_matches = (-not [string]::IsNullOrWhiteSpace($SheetCode) -and ([string]$SheetCode).Trim().ToUpperInvariant() -ceq $expected)
        source_time_text = $(if ([string]::IsNullOrWhiteSpace($QuoteTime)) { $null } else { [string]$QuoteTime })
        price = $null
    }
}

function Get-IdentitySourceReason($IdentityQuote) {
    # IDENTITY_UNTRADED: the identity row maps to the identity ticker but has
    # no current price yet (before the first trade). WRONG_SYMBOL_MAPPING:
    # anything else that is not a usable identity quote. Both fail closed.
    if ($null -eq $IdentityQuote) { return "WRONG_SYMBOL_MAPPING" }
    if ($IdentityQuote.ok -eq $true) { return "" }
    if ($IdentityQuote.untraded -eq $true) { return "IDENTITY_UNTRADED" }
    return "WRONG_SYMBOL_MAPPING"
}

function Get-WorkbookPublicationId([string]$Value) {
    $path = Get-NormalizedLocalWorkbookPath $Value
    if ([string]::IsNullOrWhiteSpace($path)) { return '' }
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($path.ToUpperInvariant())))).Replace('-', '').ToLowerInvariant() }
    finally { $sha.Dispose() }
}

function Get-PublishedWorkbookGate {
    param(
        [bool]$HasIdentityField,
        [bool]$IdentityVerified,
        [string]$FullName,
        [string]$ExpectedPath,
        [string]$Symbol,
        [bool]$ControllerVerified,
        [string]$PublicationId = "",
        [bool]$FallbackActive = $false
    )
    $reasons = New-Object System.Collections.Generic.List[string]
    $ordinal = [StringComparison]::Ordinal
    $identity = "285A.T"
    # OWNER 2026-11-06: 7203 / 8306 / 9432 prove the source only while the Collector declares that 285A has no trade yet.
    $allowed = $(if ($FallbackActive) { @($identity, "7203.T", "8306.T", "9432.T") } else { @($identity) })
    if ($allowed -cnotcontains [string]$Symbol) {
        [void]$reasons.Add("WRONG_SYMBOL_MAPPING")
    }
    $expectedId = Get-WorkbookPublicationId $ExpectedPath
    $proved = $IdentityVerified -and -not [string]::IsNullOrWhiteSpace($expectedId) -and
        $PublicationId -ceq $expectedId -and $FullName -ceq [IO.Path]::GetFileName($ExpectedPath)
    if ($HasIdentityField) {
        if (-not $proved) { [void]$reasons.Add("WRONG_SOURCE_WORKBOOK") }
    } elseif (-not $ControllerVerified) {
        [void]$reasons.Add("WRONG_SOURCE_WORKBOOK")
    }
    return ($reasons -join ",")
}

# --- V10 shared quote freshness and board availability -------------------
# Verbatim copies of the same functions in downloads/AI_COCKPIT_GATEWAY_V10.ps1.
# The bridge on 127.0.0.1:28580 is the UI's primary live source, so it applies
# the same identity, per-row and universe gate as the Gateway's /live_ms2.json.
# tests/test_v10_row_gate_operability.py fails if the copies drift apart.
function ConvertFrom-OffsetTimestamp($Value) {
    if ($Value -isnot [string]) { return $null }
    $text = $Value.Trim()
    if ([string]::IsNullOrEmpty($text) -or $text -notmatch '(Z|[+-]\d{2}:?\d{2})$') { return $null }
    $parsed = [DateTimeOffset]::MinValue
    $styles = [Globalization.DateTimeStyles]::None
    if (-not [DateTimeOffset]::TryParse($text, [Globalization.CultureInfo]::InvariantCulture, $styles, [ref]$parsed)) { return $null }
    return $parsed.ToOffset([TimeSpan]::FromHours(9))
}

function Get-MarketSession([DateTimeOffset]$Moment) {
    $local = $Moment.ToOffset([TimeSpan]::FromHours(9))
    if ($local.DayOfWeek -eq [DayOfWeek]::Saturday -or $local.DayOfWeek -eq [DayOfWeek]::Sunday) { return "CLOSED_WEEKEND" }
    $clock = $local.TimeOfDay
    foreach ($window in @(@('09:00:00','11:30:00'), @('12:30:00','15:30:00'))) {
        if ($clock -ge [TimeSpan]::Parse($window[0]) -and $clock -le [TimeSpan]::Parse($window[1])) { return "OPEN_BY_CLOCK" }
    }
    return "CLOSED_OUTSIDE_HOURS"
}

function New-QuoteFreshnessVerdict([string]$State, [string[]]$Reasons, [DateTimeOffset]$Now, $QuoteAt, $Basis, [int]$MaxAge) {
    $list = New-Object System.Collections.Generic.List[string]
    foreach ($reason in @($Reasons)) { if (-not [string]::IsNullOrEmpty($reason) -and -not $list.Contains($reason)) { [void]$list.Add($reason) } }
    $sorted = $list.ToArray()
    [Array]::Sort($sorted, [StringComparer]::Ordinal)
    $fmt = "yyyy-MM-ddTHH:mm:sszzz"
    $inv = [Globalization.CultureInfo]::InvariantCulture
    $age = $null
    $quoteText = $null
    if ($null -ne $QuoteAt) {
        $age = [Math]::Round(($Now - $QuoteAt).TotalSeconds, 3)
        $quoteText = $QuoteAt.ToString($fmt, $inv)
    }
    return [ordered]@{
        schema_version = "price-freshness-1"
        state = $State
        fresh = ($State -eq "FRESH" -and $sorted.Count -eq 0)
        reasons = @($sorted)
        quote_at = $quoteText
        quote_basis = $(if ($Basis -is [string]) { $Basis } else { $null })
        quote_age_seconds = $age
        evaluated_at = $Now.ToString($fmt, $inv)
        max_quote_age_seconds = $MaxAge
        market_session = (Get-MarketSession $Now)
        timezone = "Asia/Tokyo"
        order_allowed = $false
        real_submit_allowed = $false
    }
}

function Get-QuoteFreshness {
    param(
        $LiveObj,
        [DateTimeOffset]$Now = (Get-JstNow),
        $PreviousQuoteAt = $null,
        [int]$MaxQuoteAgeSeconds = 120,
        [int]$FutureSkewSeconds = 5
    )
    $Now = $Now.ToOffset([TimeSpan]::FromHours(9))
    if ($null -eq $LiveObj) { return (New-QuoteFreshnessVerdict "UNKNOWN" @("MISSING_PAYLOAD") $Now $null $null $MaxQuoteAgeSeconds) }
    $diag = $LiveObj.live_price_diagnostics
    if ($null -eq $diag) { $diag = [pscustomobject]@{} }
    $rawTime = $diag.source_timestamp
    $rawAt = $diag.source_timestamp_at
    $basis = $diag.source_timestamp_basis
    $timeOnly = ($rawTime -is [string] -and $rawTime.Trim() -match '^\d{2}:\d{2}:\d{2}$')

    if ($null -eq $rawAt -or ($rawAt -is [string] -and $rawAt -eq "")) {
        $reason = if ($null -eq $rawTime -or ($rawTime -is [string] -and $rawTime -eq "")) { "SOURCE_TIMESTAMP_MISSING" } elseif ($timeOnly) { "SOURCE_DATE_UNKNOWN" } else { "SOURCE_TIMESTAMP_UNPARSEABLE" }
        return (New-QuoteFreshnessVerdict "UNKNOWN" @($reason) $Now $null $basis $MaxQuoteAgeSeconds)
    }
    $quoteAt = ConvertFrom-OffsetTimestamp $rawAt
    if ($null -eq $quoteAt) { return (New-QuoteFreshnessVerdict "UNKNOWN" @("SOURCE_TIMESTAMP_NO_OFFSET") $Now $null $basis $MaxQuoteAgeSeconds) }
    if (@("MS2_RSS_DATE_ITEM", "COLLECTOR_OBSERVED_CHANGE") -cnotcontains [string]$basis -or $basis -isnot [string]) {
        return (New-QuoteFreshnessVerdict "UNKNOWN" @("SOURCE_DATE_BASIS_UNVERIFIED") $Now $quoteAt $basis $MaxQuoteAgeSeconds)
    }

    $invalid = New-Object System.Collections.Generic.List[string]
    $inv = [Globalization.CultureInfo]::InvariantCulture
    if ($timeOnly) {
        if ($quoteAt.ToString("HH:mm:ss", $inv) -ne $rawTime.Trim()) { [void]$invalid.Add("SOURCE_TIMESTAMP_INCONSISTENT") }
    } elseif (-not ($null -eq $rawTime -or ($rawTime -is [string] -and $rawTime -eq ""))) {
        [void]$invalid.Add("SOURCE_TIMESTAMP_UNPARSEABLE")
    }
    $age = ($Now - $quoteAt).TotalSeconds
    if ($age -lt -$FutureSkewSeconds) { [void]$invalid.Add("SOURCE_TIMESTAMP_IN_FUTURE") }

    if ($basis -ceq "COLLECTOR_OBSERVED_CHANGE") {
        $observed = ConvertFrom-OffsetTimestamp $diag.source_timestamp_observed_at
        if ($null -eq $observed) { return (New-QuoteFreshnessVerdict "UNKNOWN" @("SOURCE_OBSERVATION_MISSING") $Now $quoteAt $basis $MaxQuoteAgeSeconds) }
        if (($observed - $Now).TotalSeconds -gt $FutureSkewSeconds) { [void]$invalid.Add("SOURCE_OBSERVATION_IN_FUTURE") }
        if (($quoteAt - $observed).TotalSeconds -gt $FutureSkewSeconds) { [void]$invalid.Add("SOURCE_TIMESTAMP_AFTER_OBSERVATION") }
    }

    $previous = ConvertFrom-OffsetTimestamp $PreviousQuoteAt
    if ($null -ne $previous -and $quoteAt -lt $previous) { [void]$invalid.Add("SOURCE_TIMESTAMP_REGRESSION") }

    $rowDates = New-Object System.Collections.Generic.HashSet[string]
    foreach ($row in @($LiveObj.all_targets)) {
        if ($null -eq $row) { continue }
        $rowAt = $row.source_timestamp_at
        if ($null -eq $rowAt -or ($rowAt -is [string] -and $rowAt -eq "")) { continue }
        $parsedRow = ConvertFrom-OffsetTimestamp $rowAt
        [void]$rowDates.Add($(if ($null -eq $parsedRow) { "INVALID" } else { $parsedRow.ToString("yyyy-MM-dd", $inv) }))
    }
    if ($rowDates.Count -gt 0 -and ($rowDates.Count -ne 1 -or -not $rowDates.Contains($quoteAt.ToString("yyyy-MM-dd", $inv)))) {
        [void]$invalid.Add("MIXED_SOURCE_DATES")
    }

    if ($invalid.Count -gt 0) { return (New-QuoteFreshnessVerdict "INVALID" $invalid.ToArray() $Now $quoteAt $basis $MaxQuoteAgeSeconds) }
    if ($age -gt $MaxQuoteAgeSeconds) { return (New-QuoteFreshnessVerdict "STALE" @("STALE_SOURCE_QUOTE") $Now $quoteAt $basis $MaxQuoteAgeSeconds) }
    return (New-QuoteFreshnessVerdict "FRESH" @() $Now $quoteAt $basis $MaxQuoteAgeSeconds)
}

function Get-RowQuoteFreshness {
    # One board row, judged by its own quote with the identity-quote rules.
    # Same rule as row_quote_freshness in scripts/ai_shadow_supervisor.py: a
    # fresh identity quote says nothing about another row's price, and a row
    # dated on another JST day than the identity quote is never fresh.
    # The Gateway also refuses a row whose quote went back in time against
    # the last quote it served for that ticker.
    param(
        $Row,
        [DateTimeOffset]$Now = (Get-JstNow),
        $BoardQuoteAt = $null,
        $PreviousQuoteAt = $null,
        [int]$MaxQuoteAgeSeconds = 120
    )
    $fields = [ordered]@{}
    $isObject = ($Row -is [System.Management.Automation.PSCustomObject]) -or ($Row -is [System.Collections.IDictionary])
    foreach ($key in @("source_timestamp", "source_timestamp_at", "source_timestamp_basis", "source_timestamp_observed_at")) {
        $fields[$key] = $(if ($isObject) { $Row.$key } else { $null })
    }
    $probe = [pscustomobject]@{ live_price_diagnostics = [pscustomobject]$fields; all_targets = @() }
    $verdict = Get-QuoteFreshness -LiveObj $probe -Now $Now -PreviousQuoteAt $PreviousQuoteAt -MaxQuoteAgeSeconds $MaxQuoteAgeSeconds
    if ($verdict.fresh -eq $true) {
        $board = ConvertFrom-OffsetTimestamp $BoardQuoteAt
        $rowAt = ConvertFrom-OffsetTimestamp $verdict.quote_at
        $inv = [Globalization.CultureInfo]::InvariantCulture
        if ($null -eq $board -or $null -eq $rowAt -or $rowAt.ToString("yyyy-MM-dd", $inv) -ne $board.ToString("yyyy-MM-dd", $inv)) {
            $reason = if ($null -eq $board) { "BOARD_QUOTE_DATE_UNKNOWN" } else { "MIXED_SOURCE_DATES" }
            $verdict = New-QuoteFreshnessVerdict "INVALID" @($reason) $Now $rowAt $verdict.quote_basis $MaxQuoteAgeSeconds
        }
    }
    return $verdict
}

function Get-BoardRowFreshness {
    # Every row of all_targets must carry its own fresh quote before
    # /live_ms2.json is served as LIVE. Masking single rows cannot be made
    # complete: market_state, breadth_pct, valid, kioxia, top5, hold_top5,
    # pts_top5, ir_pts_top5 and every row's market_state/breadth_pct are
    # computed over all rows. So one stale, undated, future or regressed row
    # rejects the whole response. Unknown is not fresh. Every row's verdict is
    # still returned (row_verdicts, state_counts) so the observation layer can
    # report fresh and missing rows without serving any derived value.
    param(
        $LiveObj,
        [DateTimeOffset]$Now = (Get-JstNow),
        $BoardQuoteAt = $null,
        $PreviousRowQuotes = $null,
        [int]$MaxQuoteAgeSeconds = 120
    )
    $reasons = New-Object System.Collections.Generic.List[string]
    $accepted = [ordered]@{}
    $notFresh = New-Object System.Collections.Generic.List[object]
    $verdictRows = New-Object System.Collections.Generic.List[object]
    $stateCounts = [ordered]@{ FRESH = 0; STALE = 0; UNKNOWN = 0; INVALID = 0 }
    $rowCount = 0
    $freshCount = 0
    $rows = $null
    if ($null -ne $LiveObj) { $rows = $LiveObj.all_targets }
    if ($null -eq $rows -or $rows -is [string] -or @($rows).Count -eq 0) {
        [void]$reasons.Add("BOARD_ROWS_MISSING")
    } else {
        $seen = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::Ordinal)
        foreach ($row in @($rows)) {
            $rowCount++
            $isObject = ($row -is [System.Management.Automation.PSCustomObject]) -or ($row -is [System.Collections.IDictionary])
            $ticker = $(if ($isObject) { $row.ticker } else { $null })
            if ($ticker -isnot [string] -or [string]::IsNullOrWhiteSpace($ticker)) {
                [void]$reasons.Add("ROW_TICKER_MISSING")
                $stateCounts.UNKNOWN++
                [void]$verdictRows.Add([ordered]@{ ticker = $null; state = "UNKNOWN"; reasons = @("ROW_TICKER_MISSING"); quote_at = $null; quote_age_seconds = $null })
                if ($notFresh.Count -lt 10) { [void]$notFresh.Add([ordered]@{ ticker = $null; state = "UNKNOWN"; reasons = @("ROW_TICKER_MISSING") }) }
                continue
            }
            if (-not $seen.Add($ticker)) {
                [void]$reasons.Add("ROW_TICKER_DUPLICATE")
                $stateCounts.INVALID++
                [void]$verdictRows.Add([ordered]@{ ticker = $ticker; state = "INVALID"; reasons = @("ROW_TICKER_DUPLICATE"); quote_at = $null; quote_age_seconds = $null })
                if ($notFresh.Count -lt 10) { [void]$notFresh.Add([ordered]@{ ticker = $ticker; state = "INVALID"; reasons = @("ROW_TICKER_DUPLICATE") }) }
                continue
            }
            $previous = $null
            if ($PreviousRowQuotes -is [System.Collections.IDictionary] -and $PreviousRowQuotes.Contains($ticker)) { $previous = $PreviousRowQuotes[$ticker] }
            $verdict = Get-RowQuoteFreshness -Row $row -Now $Now -BoardQuoteAt $BoardQuoteAt -PreviousQuoteAt $previous -MaxQuoteAgeSeconds $MaxQuoteAgeSeconds
            $stateName = [string]$verdict.state
            if ($stateCounts.Contains($stateName)) { $stateCounts[$stateName]++ } else { $stateCounts.INVALID++ }
            [void]$verdictRows.Add([ordered]@{ ticker = $ticker; state = $stateName; reasons = @($verdict.reasons); quote_at = $verdict.quote_at; quote_age_seconds = $verdict.quote_age_seconds })
            if ($verdict.fresh -eq $true) {
                $freshCount++
                $accepted[$ticker] = $verdict.quote_at
                continue
            }
            $own = @($verdict.reasons | Where-Object { -not [string]::IsNullOrEmpty([string]$_) })
            if ($own.Count -eq 0) { $own = @("FRESHNESS_NOT_FRESH") }
            foreach ($r in $own) { [void]$reasons.Add("ROW_" + [string]$r) }
            if ($notFresh.Count -lt 10) { [void]$notFresh.Add([ordered]@{ ticker = $ticker; state = [string]$verdict.state; reasons = @($own) }) }
        }
    }
    if ($reasons.Count -gt 0) { [void]$reasons.Add("ROW_QUOTE_NOT_FRESH") }
    $unique = @($reasons | Select-Object -Unique)
    $sorted = [string[]]$unique
    if ($null -eq $sorted) { $sorted = [string[]]@() }
    [Array]::Sort($sorted, [StringComparer]::Ordinal)
    return [ordered]@{
        schema_version = "board-row-freshness-1"
        fresh = ($sorted.Count -eq 0)
        reasons = @($sorted)
        row_count = $rowCount
        fresh_row_count = $freshCount
        not_fresh_row_count = ($rowCount - $freshCount)
        not_fresh_sample = $notFresh.ToArray()
        state_counts = $stateCounts
        row_verdicts = $verdictRows.ToArray()
        accepted_quote_at = $accepted
        board_quote_at = $(if ($BoardQuoteAt -is [string]) { $BoardQuoteAt } else { $null })
        max_quote_age_seconds = $MaxQuoteAgeSeconds
        order_allowed = $false
        real_submit_allowed = $false
    }
}

function Get-ExpectedUniverse([string]$RuntimeDirectory) {
    # The Collector watches the first 100 stocks of watchlist_100.json in its
    # runtime directory (the Controller pins that file's hash at start-up).
    # The board is complete only against that set. When the set cannot be
    # read, has fewer than 100 tickers, or repeats one, completeness is not
    # verified and is never reported as passing.
    $expectedCount = 100
    $result = [ordered]@{ verified = $false; reason = "UNIVERSE_WATCHLIST_MISSING"; expected_count = $expectedCount; tickers = [string[]]@() }
    if ([string]::IsNullOrWhiteSpace($RuntimeDirectory)) { return $result }
    $path = Join-Path $RuntimeDirectory "watchlist_100.json"
    if (-not (Test-Path -LiteralPath $path)) { return $result }
    try {
        $watch = [IO.File]::ReadAllText($path, [Text.Encoding]::UTF8) | ConvertFrom-Json
        $list = New-Object System.Collections.Generic.List[string]
        $seen = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::Ordinal)
        $stocks = $null
        if ($null -ne $watch) { $stocks = $watch.stocks }
        if ($null -eq $stocks -or $stocks -isnot [System.Management.Automation.PSCustomObject]) { $result.reason = "UNIVERSE_WATCHLIST_INVALID"; return $result }
        foreach ($prop in @($stocks.PSObject.Properties)) {
            if ($list.Count -ge $expectedCount) { break }
            $ticker = $null
            if ($null -ne $prop.Value) { $ticker = $prop.Value.ticker }
            if ($ticker -isnot [string] -or [string]::IsNullOrWhiteSpace($ticker)) { $result.reason = "UNIVERSE_WATCHLIST_INVALID"; return $result }
            $ticker = $ticker.Trim()
            if (-not $seen.Add($ticker)) { $result.reason = "UNIVERSE_WATCHLIST_DUPLICATE"; return $result }
            [void]$list.Add($ticker)
        }
        if ($list.Count -ne $expectedCount) { $result.reason = "UNIVERSE_WATCHLIST_COUNT"; return $result }
        $result.verified = $true
        $result.reason = $null
        $result.tickers = $list.ToArray()
    } catch {
        $result.reason = "UNIVERSE_WATCHLIST_UNREADABLE"
    }
    return $result
}

function Get-BoardAvailability {
    # Decision availability of one live_ms2.json board, kept apart from the
    # health of the data source. The board may be used for signals, ranking
    # or any derived value only when the identity quote is fresh, every
    # all_targets row is fresh, and the rows are exactly the expected
    # universe. Missing rows are reported, never dropped: 99 present rows of
    # 100 are an incomplete board, not a 99-symbol board. The Collector's
    # valid>=90 quality count is reported separately and grants nothing.
    param($LiveObj, $QuoteFreshness, $RowFreshness, $Universe)
    $reasons = New-Object System.Collections.Generic.List[string]
    $identityFresh = ($null -ne $QuoteFreshness -and $QuoteFreshness.fresh -eq $true)
    if (-not $identityFresh) { [void]$reasons.Add("IDENTITY_QUOTE_NOT_FRESH") }
    $rowsFresh = ($null -ne $RowFreshness -and $RowFreshness.fresh -eq $true)
    if ($null -eq $RowFreshness) {
        [void]$reasons.Add("ROW_QUOTE_NOT_FRESH")
    } elseif (-not $rowsFresh) {
        foreach ($r in @($RowFreshness.reasons)) { if (-not [string]::IsNullOrEmpty([string]$r)) { [void]$reasons.Add([string]$r) } }
    }
    $present = New-Object System.Collections.Generic.List[string]
    $rows = $null
    if ($null -ne $LiveObj) { $rows = $LiveObj.all_targets }
    $rowCount = 0
    if ($null -ne $rows -and $rows -isnot [string]) {
        foreach ($row in @($rows)) {
            $rowCount++
            $isObject = ($row -is [System.Management.Automation.PSCustomObject]) -or ($row -is [System.Collections.IDictionary])
            $ticker = $(if ($isObject) { $row.ticker } else { $null })
            if ($ticker -is [string] -and -not [string]::IsNullOrWhiteSpace($ticker)) { [void]$present.Add($ticker.Trim()) }
        }
    }
    $declared = $null
    if ($null -ne $LiveObj) { $declared = $LiveObj.universe }
    $declaredOk = (($declared -is [int]) -or ($declared -is [long])) -and $declared -gt 0
    if (-not $declaredOk) { [void]$reasons.Add("UNIVERSE_DECLARED_MISSING") }
    elseif ($declared -ne $rowCount) { [void]$reasons.Add("UNIVERSE_DECLARED_MISMATCH") }
    $missing = New-Object System.Collections.Generic.List[string]
    $unexpected = New-Object System.Collections.Generic.List[string]
    $expectedCount = $null
    $universeVerified = ($null -ne $Universe -and $Universe.verified -eq $true)
    if (-not $universeVerified) {
        [void]$reasons.Add("UNIVERSE_UNVERIFIED")
        if ($null -ne $Universe -and -not [string]::IsNullOrEmpty([string]$Universe.reason)) { [void]$reasons.Add([string]$Universe.reason) }
    } else {
        $expected = @($Universe.tickers)
        $expectedCount = $expected.Count
        $expectedSet = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::Ordinal)
        foreach ($t in $expected) { [void]$expectedSet.Add([string]$t) }
        $presentSet = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::Ordinal)
        foreach ($t in $present) { [void]$presentSet.Add($t) }
        foreach ($t in $expected) { if (-not $presentSet.Contains([string]$t)) { [void]$missing.Add([string]$t) } }
        foreach ($t in $presentSet) { if (-not $expectedSet.Contains($t)) { [void]$unexpected.Add($t) } }
        if ($missing.Count -gt 0) { [void]$reasons.Add("UNIVERSE_ROW_MISSING") }
        if ($unexpected.Count -gt 0) { [void]$reasons.Add("UNIVERSE_ROW_UNEXPECTED") }
        if ($declaredOk -and $declared -ne $expectedCount) { [void]$reasons.Add("UNIVERSE_DECLARED_MISMATCH") }
    }
    # OWNER 2026-10-26 「特別気配の直し」: rows missing only because the stock has no price yet
    # (特別気配 at the open) do not block the board. Each such row must be listed by the
    # Collector in missing_rows as PRICE_MISSING with its sheet code matching, at most 5 rows,
    # no unexpected row, the declared universe equal to the expected one and to present +
    # pending rows, >= 95% of the expected rows FRESH, and the Collector's FRESH_ROWS_ONLY
    # declaration (the same as the partial rule). The rows stay reported (missing_*,
    # quote_pending_*) and are never used; the board becomes AVAILABLE_PARTIAL.
    $quotePendingMax = 5
    $quotePending = New-Object System.Collections.Generic.List[string]
    if ($universeVerified -and $missing.Count -gt 0 -and $missing.Count -le $quotePendingMax -and $unexpected.Count -eq 0 -and
        $declaredOk -and $declared -eq $expectedCount -and $declared -eq ($rowCount + $missing.Count) -and $null -ne $LiveObj -and
        [string]$LiveObj.aggregate_basis -ceq "FRESH_ROWS_ONLY" -and
        $null -ne $RowFreshness -and $null -ne $RowFreshness.state_counts -and $expectedCount -gt 0 -and
        (100.0 * [int]$RowFreshness.state_counts.FRESH / $expectedCount) -ge 95.0) {
        $pendingDeclared = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::Ordinal)
        foreach ($m in @($LiveObj.missing_rows)) {
            if ($null -ne $m -and [string]$m.reason -ceq "PRICE_MISSING" -and $m.sheet_code_matches -eq $true -and $m.ticker -is [string]) { [void]$pendingDeclared.Add($m.ticker) }
        }
        $allPending = $true
        foreach ($t in $missing) { if (-not $pendingDeclared.Contains([string]$t)) { $allPending = $false } }
        if ($allPending) {
            foreach ($t in $missing) { [void]$quotePending.Add([string]$t) }
            [void]$reasons.RemoveAll([Predicate[string]]{ param($r) $r -ceq "UNIVERSE_ROW_MISSING" -or $r -ceq "UNIVERSE_DECLARED_MISMATCH" })
        }
    }
    $unique = @($reasons | Select-Object -Unique)
    $sorted = [string[]]$unique
    if ($null -eq $sorted) { $sorted = [string[]]@() }
    [Array]::Sort($sorted, [StringComparer]::Ordinal)
    $completenessReasons = @($sorted | Where-Object { $_ -like 'UNIVERSE_*' })
    $status = "AVAILABLE"
    if (-not $identityFresh) { $status = "BLOCKED_IDENTITY_QUOTE" }
    elseif ($completenessReasons.Count -gt 0) { $status = "BLOCKED_UNIVERSE_INCOMPLETE" }
    elseif (-not $rowsFresh) { $status = "BLOCKED_ROW_QUOTES" }
    # Fresh-rows-only use (P0-V10-INTEGRATION-AND-LIVE-START-20261020). A board
    # whose only fault is STALE or UNKNOWN rows may be used row by row when the
    # identity quote is fresh, the universe is complete, no row is INVALID, at
    # least 95% of the expected rows are FRESH, and the Collector declares that
    # every market aggregate was computed from FRESH rows only and that the
    # signals of all other rows are blocked (aggregate_basis FRESH_ROWS_ONLY).
    # A non-fresh row is still never used: consumers keep their per-row check.
    $partialMinFreshPct = 95.0
    $partialRows = $false
    $partialReasons = [string[]]@()
    $aggregateBasis = $null
    if ($null -ne $LiveObj) { $aggregateBasis = $LiveObj.aggregate_basis }
    if ($status -ceq "BLOCKED_ROW_QUOTES" -and $aggregateBasis -ceq "FRESH_ROWS_ONLY" -and $null -ne $RowFreshness -and
        $null -ne $RowFreshness.state_counts -and $null -ne $expectedCount -and $expectedCount -gt 0) {
        $partialFresh = [int]$RowFreshness.state_counts.FRESH
        $partialInvalid = [int]$RowFreshness.state_counts.INVALID
        $partialOther = @($sorted | Where-Object { $_ -notlike 'ROW_*' -or $_ -like 'ROW_TICKER_*' })
        if ($partialInvalid -eq 0 -and $partialOther.Count -eq 0 -and (100.0 * $partialFresh / $expectedCount) -ge $partialMinFreshPct) {
            $partialRows = $true
            $partialReasons = $sorted
            $sorted = [string[]]@()
            $status = "AVAILABLE_PARTIAL"
        }
    }
    if ($quotePending.Count -gt 0) {
        $partialRows = $true
        $partialReasons = [string[]]@(@($partialReasons) + @("UNIVERSE_QUOTE_PENDING") | Select-Object -Unique)
        if ($status -ceq "AVAILABLE") { $status = "AVAILABLE_PARTIAL" }
    }
    $counts = [ordered]@{ FRESH = 0; STALE = 0; UNKNOWN = 0; INVALID = 0; MISSING = $missing.Count }
    if ($null -ne $RowFreshness -and $null -ne $RowFreshness.state_counts) {
        foreach ($k in @("FRESH", "STALE", "UNKNOWN", "INVALID")) { $counts[$k] = [int]$RowFreshness.state_counts[$k] }
    }
    $base = $(if ($null -ne $expectedCount) { $expectedCount } elseif ($declaredOk) { [int]$declared } else { $rowCount })
    $coverage = $null
    if ($base -gt 0) { $coverage = [Math]::Round(100.0 * $counts.FRESH / $base, 1) }
    $valid = $null
    if ($null -ne $LiveObj -and (($LiveObj.valid -is [int]) -or ($LiveObj.valid -is [long]))) { $valid = [int]$LiveObj.valid }
    $missingSample = @($missing | Select-Object -First 10)
    $unexpectedSample = @($unexpected | Select-Object -First 10)
    return [ordered]@{
        schema_version = "board-availability-1"
        decision_available = ($sorted.Count -eq 0)
        availability_status = $status
        reasons = @($sorted)
        identity_quote_fresh = $identityFresh
        universe_verified = $universeVerified
        universe_expected_count = $expectedCount
        universe_declared = $(if ($declaredOk) { [int]$declared } else { $null })
        row_count = $rowCount
        state_counts = $counts
        fresh_coverage_pct = $coverage
        missing_count = $missing.Count
        missing_sample = $missingSample
        unexpected_count = $unexpected.Count
        unexpected_sample = $unexpectedSample
        collector_valid_count = $valid
        collector_valid_quality_pass = ($null -ne $valid -and $valid -ge 90)
        partial_rows = $partialRows
        partial_reasons = @($partialReasons)
        partial_min_fresh_pct = $partialMinFreshPct
        quote_pending_count = $quotePending.Count
        quote_pending_sample = @($quotePending | Select-Object -First 10)
        order_allowed = $false
        real_submit_allowed = $false
    }
}

function Get-AvailabilitySummary($Availability) {
    # The consumer-facing subset of Get-BoardAvailability (no ticker lists
    # beyond the 10-item samples).
    if ($null -eq $Availability) { return $null }
    return [ordered]@{
        decision_available = ($Availability.decision_available -eq $true)
        availability_status = [string]$Availability.availability_status
        reasons = @($Availability.reasons)
        universe_verified = ($Availability.universe_verified -eq $true)
        universe_expected_count = $Availability.universe_expected_count
        universe_declared = $Availability.universe_declared
        row_count = $Availability.row_count
        state_counts = $Availability.state_counts
        fresh_coverage_pct = $Availability.fresh_coverage_pct
        missing_count = $Availability.missing_count
        missing_sample = @($Availability.missing_sample)
        unexpected_count = $Availability.unexpected_count
        quote_pending_count = $Availability.quote_pending_count
        quote_pending_sample = @($Availability.quote_pending_sample)
        collector_valid_count = $Availability.collector_valid_count
        collector_valid_quality_pass = ($Availability.collector_valid_quality_pass -eq $true)
        order_allowed = $false
        real_submit_allowed = $false
    }
}
# --- end V10 shared functions ---------------------------------------------

function Get-WorkbookIdentityInitialization {
    $names = @(
        "Get-NormalizedLocalWorkbookPath",
        "Get-CollectorFileIdentityType",
        "Test-SameCanonicalWorkbookFile",
        "Get-WorkbookPublicationId",
        "Get-PublishedWorkbookGate"
    )
    $text = ""
    foreach ($fn in $names) {
        $body = (Get-Item ("function:" + $fn)).ScriptBlock.ToString()
        $text += "function " + $fn + " {`r`n" + $body + "`r`n}`r`n"
    }
    return [scriptblock]::Create($text)
}

function Invoke-WorkbookIdentitySelfTest {
    $script:preopenIdentitySpare = $null
    $expected = "C:\MarketSpeed II RSS\files\Kioxia_MS2_RSS_Live_Signals.xlsx"
    $name = "Kioxia_MS2_RSS_Live_Signals.xlsx"
    if (-not (Test-CollectorWorkbookIdentity $name $expected $expected $name)) { throw "same path must match" }
    if (-not (Test-CollectorWorkbookIdentity $name "c:/marketspeed ii rss/files/kioxia_ms2_rss_live_signals.xlsx" $expected $name)) { throw "case and slash must match" }
    if (-not (Test-CollectorWorkbookIdentity $name ($expected + "\") $expected $name)) { throw "trailing slash must match" }
    if (-not (Test-CollectorWorkbookIdentity $name "C:\MarketSpeed II RSS\files\.\Kioxia_MS2_RSS_Live_Signals.xlsx" $expected $name)) { throw "dot segment must match" }
    if (Test-CollectorWorkbookIdentity $name "C:\other\Kioxia_MS2_RSS_Live_Signals.xlsx" $expected $name) { throw "other directory must not match" }
    if (Test-CollectorWorkbookIdentity "Kioxia_MS2_RSS_Live_Signals_backup.xlsx" "C:\MarketSpeed II RSS\files\Kioxia_MS2_RSS_Live_Signals_backup.xlsx" $expected $name) { throw "backup name must not match" }
    if (Test-CollectorWorkbookIdentity $name "https://example.invalid/Kioxia_MS2_RSS_Live_Signals.xlsx" $expected $name) { throw "url must not match local file identity" }
    if (-not (Test-BoundWorkbookIdentity $name "https://example.invalid/Kioxia_MS2_RSS_Live_Signals.xlsx" $expected $name)) { throw "moniker cloud full name of the canonical leaf must match" }
    if (Test-BoundWorkbookIdentity $name "https://example.invalid/Other.xlsx" $expected $name) { throw "cloud full name of another leaf must not match" }
    if (Test-BoundWorkbookIdentity $name $name $expected $name) { throw "filename only must not match" }
    if (Test-CollectorWorkbookIdentity $name $name $expected $name) { throw "filename only must not match local file identity" }
    if (Test-CollectorWorkbookIdentity $name "" $expected $name) { throw "empty full name must not match" }
    $rows = @(
        [pscustomobject]@{ticker="8035.T"; sheet_code="8035.T"; price=12100; source_timestamp="09:00:01"},
        [pscustomobject]@{ticker="285A.T"; sheet_code="285A.T"; price=100; source_timestamp="09:00:02"}
    )
    $quote = Get-IdentityQuote $rows
    if (-not $quote.ok) { throw "285A quote must be ok" }
    if ($quote.symbol -ne "285A.T") { throw "symbol must be 285A.T" }
    if ($quote.current_price -ne 100) { throw "price must be the 285A row" }
    if ($quote.source_timestamp -ne "09:00:02") { throw "timestamp must be the 285A row" }
    $only = Get-IdentityQuote @([pscustomobject]@{ticker="8035.T"; sheet_code="8035.T"; price=12100; source_timestamp="09:00:01"})
    if ($only.ok -or $null -ne $only.symbol -or $null -ne $only.current_price) { throw "non-285A must fail closed" }
    $badSheet = Get-IdentityQuote @([pscustomobject]@{ticker="285A.T"; sheet_code="8035.T"; price=12100; source_timestamp="09:00:01"})
    if ($badSheet.ok -or $null -ne $badSheet.symbol -or $null -ne $badSheet.current_price) { throw "sheet code mismatch must fail closed" }
    $missingPrice = Get-IdentityQuote @([pscustomobject]@{ticker="285A.T"; sheet_code="285A.T"; price=$null; source_timestamp="09:00:01"})
    if ($missingPrice.ok -or $null -ne $missingPrice.symbol) { throw "missing 285A price without a preopen spare must fail closed" }
    if (-not (Test-PreopenZeroPriceIdentity $true "285A.T" "285A.T" "08:05:53" $null)) { throw "preopen zero price with a quote clock must stay" }
    if (Test-PreopenZeroPriceIdentity $false "285A.T" "285A.T" "08:05:53" $null) { throw "session zero price must not use the preopen spare" }
    if (Test-PreopenZeroPriceIdentity $true "8035.T" "8035.T" "08:05:53" $null) { throw "another symbol must not use the preopen spare" }
    if (Test-PreopenZeroPriceIdentity $true "285A.T" "8035.T" "08:05:53" $null) { throw "sheet mismatch must not use the preopen spare" }
    if (Test-PreopenZeroPriceIdentity $true "285A.T" "285A.T" "" $null) { throw "blank quote clock must not use the preopen spare" }
    if (Test-PreopenZeroPriceIdentity $true "285A.T" "285A.T" "08:05:53" 100) { throw "a positive price is not the zero-only path" }
    $script:preopenIdentitySpare = [pscustomobject]@{ ok = $true; symbol = "285A.T"; current_price = 0; sheet_code = "285A.T"; source_timestamp = "08:05:53" }
    $kept = Get-IdentityQuote @([pscustomobject]@{ticker="285A.T"; sheet_code="285A.T"; price=$null; source_timestamp="08:05:53"})
    if (-not $kept.ok -or $kept.symbol -ne "285A.T" -or $kept.current_price -ne 0 -or $kept.source_timestamp -ne "08:05:53") { throw "preopen zero price must publish 285A.T" }
    $script:preopenIdentitySpare = $null
    $proved = Get-PublishedWorkbookGate $true $true ([IO.Path]::GetFileName($expected)) $expected "285A.T" $false (Get-WorkbookPublicationId $expected)
    if (-not [string]::IsNullOrWhiteSpace($proved)) { throw ("proved 285A must pass without controller flag: " + $proved) }
    $legacy = Get-PublishedWorkbookGate $false $false "" $expected "8035.T" $false
    if ($legacy -notmatch "WRONG_SOURCE_WORKBOOK") { throw "missing identity must keep controller fail-closed" }
    if ($legacy -notmatch "WRONG_SYMBOL_MAPPING") { throw "8035 must fail closed" }
    $legacyVerified = Get-PublishedWorkbookGate $false $false "" $expected "285A.T" $false
    if ($legacyVerified -notmatch "WRONG_SOURCE_WORKBOOK") { throw "legacy payload without identity proof must stay fail-closed" }
    $otherBook = Get-PublishedWorkbookGate $true $true "C:\other\Kioxia_MS2_RSS_Live_Signals.xlsx" $expected "285A.T" $true
    if ($otherBook -notmatch "WRONG_SOURCE_WORKBOOK") { throw "other workbook must fail closed even when controller is true" }
    $wrongSymbol = Get-PublishedWorkbookGate $true $true ([IO.Path]::GetFileName($expected)) $expected "8035.T" $true (Get-WorkbookPublicationId $expected)
    if ($wrongSymbol -notmatch "WRONG_SYMBOL_MAPPING") { throw "proved workbook with 8035 must fail closed" }
    $fallbackGate = Get-PublishedWorkbookGate $true $true ([IO.Path]::GetFileName($expected)) $expected "7203.T" $true (Get-WorkbookPublicationId $expected) $true
    if (-not [string]::IsNullOrWhiteSpace($fallbackGate)) { throw "declared fallback 7203 must pass" }
    $otherGate = Get-PublishedWorkbookGate $true $true ([IO.Path]::GetFileName($expected)) $expected "8035.T" $true (Get-WorkbookPublicationId $expected) $true
    if ($otherGate -notmatch "WRONG_SYMBOL_MAPPING") { throw "only the listed fallback symbols may pass" }
    $init = Get-WorkbookIdentityInitialization
    $probe = Start-Job -InitializationScript $init -ScriptBlock {
        Get-PublishedWorkbookGate $true $true "Kioxia_MS2_RSS_Live_Signals.xlsx" "C:\MarketSpeed II RSS\files\Kioxia_MS2_RSS_Live_Signals.xlsx" "285A.T" $false (Get-WorkbookPublicationId "C:\MarketSpeed II RSS\files\Kioxia_MS2_RSS_Live_Signals.xlsx")
    }
    $done = Wait-Job $probe -Timeout 30
    if ($null -eq $done) {
        Stop-Job $probe
        Remove-Job $probe -Force
        throw "bridge copy timed out"
    }
    if ($probe.State -ne "Completed") {
        $jobErr = ""
        try { $jobErr = ($probe.ChildJobs[0].Error | Out-String) } catch { $jobErr = [string]$_ }
        Remove-Job $probe -Force
        throw ("bridge copy failed: " + $jobErr)
    }
    $probeResult = Receive-Job $probe
    Remove-Job $probe -Force
    if (-not [string]::IsNullOrWhiteSpace([string]$probeResult)) { throw ("bridge copy rejected a proved 285A workbook: " + [string]$probeResult) }
    Write-Output "WORKBOOK_IDENTITY_SELFTEST PASS"
}

if ($WorkbookIdentitySelfTest) {
    Invoke-WorkbookIdentitySelfTest
    exit 0
}

function Get-ScriptProcessCount([string]$ScriptName) {
    try {
        $procs = @(Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe'" -ErrorAction Stop | Where-Object {
            [string]$_.CommandLine -like ("*" + $ScriptName + "*")
        })
        return $procs.Count
    } catch {
        return $null
    }
}

function Hide-UntrustedLivePrices($rows) {
    foreach ($row in @($rows)) {
        if ($null -eq $row) { continue }
        foreach ($name in @("price","change_pct","entry_price","stop_price","target1","target2","vwap","preopen_quote","open_price","pts_price","reference_price","bars_1m")) {
            if ($row.PSObject.Properties.Name -contains $name) { $row.$name = $null }
        }
        if ($row.PSObject.Properties.Name -contains "signal") { $row.signal = "売買禁止" }
        if ($row.PSObject.Properties.Name -contains "data") { $row.data = "PRICE_SOURCE_MISMATCH" }
    }
}

function Write-AtomicUtf8([string]$path, [string]$content) {
    # The single stable "$path.tmp" collided after crash/restart or overlapping
    # attempts. Use a private temporary file per call, in the same directory.
    $identity = [Guid]::NewGuid().ToString('N')
    $tmp = "$path.$identity.tmp"
    $backup = "$path.$identity.bak"
    [IO.File]::WriteAllText($tmp, $content, [Text.UTF8Encoding]::new($false))
    $maxAttempts = 5
    try {
        for ($attempt = 1; $attempt -le $maxAttempts; $attempt++) {
            try {
                if ([IO.File]::Exists($path)) {
                    # Atomic replacement of an existing JSON/CSV file. Readers
                    # see either complete previous or complete new bytes.
                    # Windows PowerShell 5.1/.NET Framework requires a legal
                    # backup path; null may raise "path is not of a legal form".
                    [IO.File]::Replace($tmp, $path, $backup)
                } else {
                    # Initial publication; Move is atomic within this directory.
                    [IO.File]::Move($tmp, $path)
                }
                return
            } catch {
                if ($attempt -ge $maxAttempts) {
                    # Do not overwrite/remove the previous good publication.
                    Write-Host ("Write-AtomicUtf8: publish failed after " + $maxAttempts + " attempts: " + $_.Exception.GetType().Name) -ForegroundColor Yellow
                    throw
                }
                Start-Sleep -Milliseconds 150
            }
        }
    } finally {
        # Remove only this invocation's staging file. Older crash leftovers
        # are handled by independent housekeeping after review.
        if ([IO.File]::Exists($tmp)) {
            try { [IO.File]::Delete($tmp) } catch { }
        }
        if ([IO.File]::Exists($backup)) {
            try { [IO.File]::Delete($backup) } catch { }
        }
    }
}


function Publish-OptionalCockpitMirror([string]$mirrorPath, [string]$payload) {
    # The primary Collector /live_ms2.json publication is authoritative.
    # The optional dashboard copy must never terminate market-data capture.
    # Its consumers must independently reject stale snapshots by timestamp.
    try {
        Write-AtomicUtf8 $mirrorPath $payload
        return $true
    } catch {
        # Public-safe operational reason, no private path or raw market bytes.
        Write-Host '[COCKPIT_MIRROR_WRITE_FAILED] primary Collector data remains authoritative' -ForegroundColor Yellow
        return $false
    }
}

function Ensure-Csv([string]$path, [string]$header) {
    if (-not (Test-Path $path)) { [IO.File]::WriteAllText($path, $header + [Environment]::NewLine, [Text.UTF8Encoding]::new($true)) }
}

# OWNER 2026-10-29 「場中に起動し直しても、その日の記録から9:00〜9:15の高値・安値を読み直して、OR15を作り直すように」:
# replays today's ticks.csv (exchange prints, captured in order) up to 11:30 and rebuilds each stock's OR15 with the
# same windows as the live loop: 09:00-09:15, or first trade + 15 min for a stock whose first print is 09:01 or later
# while other stocks already printed before 09:01 (a late open). The polled prices in market_snapshots.csv inside the same
# windows are added too, so the range is at least what the live loop saw. Returns the number of stocks restored.
function Restore-Or15FromTicks([string]$Path, $OrHigh, $OrLow, $OrStart, [string]$SnapshotPath = "") {
    if (-not (Test-Path $Path)) { return 0 }
    $start = @{}; $end = @{}; $sawEarly = $false
    $fs = New-Object IO.FileStream($Path, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
    $reader = New-Object IO.StreamReader($fs, [Text.Encoding]::UTF8)
    try {
        [void]$reader.ReadLine()
        while ($null -ne ($line = $reader.ReadLine())) {
            $f = $line.Split('"')
            if ($f.Count -lt 10) { continue }
            if ($f[1].Length -ge 16 -and $f[1].Substring(11, 5) -ge "11:30") { break }
            $ticker = $f[3]; $t = $f[7]; $px = 0.0
            # OWNER 2026-10-29 「記録した時刻より後の時刻の歩み値（前日の値段）は外して」「5秒以上後のものだけに」: a print stamped 5 s or more
            # after its capture is yesterday's; up to 4 s is today's (the capture time is cut to the second)
            if ($f[1].Length -lt 19) { continue }
            if ($t -gt $f[1].Substring(11, 8) -and $t.Length -eq 8 -and ([TimeSpan]::Parse($t) - [TimeSpan]::Parse($f[1].Substring(11, 8))).TotalSeconds -ge 5) { continue }
            if ($t.Length -ne 8 -or $t -lt "09:00:00" -or -not [double]::TryParse($f[9], [Globalization.NumberStyles]::Float, [Globalization.CultureInfo]::InvariantCulture, [ref]$px) -or $px -le 0) { continue }
            if (-not $start.ContainsKey($ticker)) {
                $st = if ($t -lt "09:01:00" -or -not $sawEarly) { "09:00:00" } else { $t }
                $start[$ticker] = $st
                $end[$ticker] = [TimeSpan]::Parse($st).Add([TimeSpan]::FromMinutes(15)).ToString("hh\:mm\:ss")
            } elseif ($start[$ticker] -ne "09:00:00" -and $t -lt $start[$ticker]) {
                $start[$ticker] = $t
                $end[$ticker] = [TimeSpan]::Parse($t).Add([TimeSpan]::FromMinutes(15)).ToString("hh\:mm\:ss")
            }
            if ($t -lt "09:01:00") { $sawEarly = $true }
            if ($t -ge $start[$ticker] -and $t -lt $end[$ticker]) {
                if (-not $OrHigh.ContainsKey($ticker) -or $px -gt $OrHigh[$ticker]) { $OrHigh[$ticker] = $px }
                if (-not $OrLow.ContainsKey($ticker) -or $px -lt $OrLow[$ticker]) { $OrLow[$ticker] = $px }
            }
        }
    } finally { $reader.Dispose(); $fs.Dispose() }
    if ($SnapshotPath -and (Test-Path $SnapshotPath)) {
        $fs = New-Object IO.FileStream($SnapshotPath, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
        $reader = New-Object IO.StreamReader($fs, [Text.Encoding]::UTF8)
        try {
            [void]$reader.ReadLine()
            while ($null -ne ($line = $reader.ReadLine())) {
                $f = $line.Split('"')
                if ($f.Count -lt 8 -or $f[1].Length -lt 19) { continue }
                $t = $f[1].Substring(11, 8)
                if ($t -ge "11:30:00") { break }
                $ticker = $f[3]; $px = 0.0
                if (-not $start.ContainsKey($ticker) -or $t -lt $start[$ticker] -or $t -ge $end[$ticker]) { continue }
                if (-not [double]::TryParse($f[7], [Globalization.NumberStyles]::Float, [Globalization.CultureInfo]::InvariantCulture, [ref]$px) -or $px -le 0) { continue }
                if ($px -gt $OrHigh[$ticker]) { $OrHigh[$ticker] = $px }
                if ($px -lt $OrLow[$ticker]) { $OrLow[$ticker] = $px }
            }
        } finally { $reader.Dispose(); $fs.Dispose() }
    }
    foreach ($k in $start.Keys) { if (-not $OrStart.ContainsKey($k)) { $OrStart[$k] = [TimeSpan]::Parse($start[$k]) } }
    return @($OrHigh.Keys).Count
}

# OWNER 2026-10-26 「ブレインとまりすぎ」: Add-Content fails ("used by another process") while any reader
# has the record open (the Brain observer reads ticks.csv for the virtual holdings), and with
# $ErrorActionPreference Stop that stopped the whole Collector 12 times in one morning. Records are now
# appended with FileShare.ReadWrite, retried 3 times, and a write that still fails is skipped with a
# warning: a record line may be lost, the Collector keeps running.
$script:recordWriteFailures = 0
function Add-RecordLines([string]$Path, $Value) {
    $lines = @($Value | ForEach-Object { [string]$_ })
    if ($lines.Count -eq 0) { return }
    $bytes = (New-Object Text.UTF8Encoding($false)).GetBytes(($lines -join [Environment]::NewLine) + [Environment]::NewLine)
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        try {
            $fs = New-Object IO.FileStream($Path, [IO.FileMode]::Append, [IO.FileAccess]::Write, [IO.FileShare]::ReadWrite)
            try { $fs.Write($bytes, 0, $bytes.Length) } finally { $fs.Dispose() }
            return
        } catch {
            if ($attempt -lt 3) { Start-Sleep -Milliseconds 40 }
        }
    }
    $script:recordWriteFailures++
    Write-Host ("[RECORD] WARN / WRITE SKIPPED " + [IO.Path]::GetFileName($Path) + " (count " + $script:recordWriteFailures + ") - Collector continues") -ForegroundColor DarkYellow
}

function Write-CsvObjects([string]$path, [object[]]$rows) {
    if ($null -eq $rows -or $rows.Count -eq 0) { return }
    $csv = ($rows | ConvertTo-Csv -NoTypeInformation) -join [Environment]::NewLine
    Write-AtomicUtf8 $path ($csv + [Environment]::NewLine)
}

# OWNER 2026-12-18 「買った後の値段の記録が無い取引は決済済みにせず、UNKNOWNとして別に数える」: Saturday, Sunday and the exchange holidays have no
# price after the 15:30 entry, so a hold is not scored on them, and an old row scored on such a day is counted apart (unknown).
function Test-ExchangeDay([string]$day) {
    $d = [DateTime]::MinValue
    if (-not [DateTime]::TryParseExact($day, 'yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::None, [ref]$d)) { return $false }
    return -not ($d.DayOfWeek -in @([DayOfWeek]::Saturday, [DayOfWeek]::Sunday) -or $TickWatchHolidays -contains $day)
}

function Get-OvernightHoldStats([object[]]$rows) {
    $scored = @($rows | Where-Object { $_.status -eq "検証済み" })
    $resolved = @($scored | Where-Object { Test-ExchangeDay ([string]$_.evaluation_date) })
    $wins = @($resolved | Where-Object { $_.result -eq "勝ち" }).Count
    $losses = @($resolved | Where-Object { $_.result -eq "負け" }).Count
    $longRows = @($resolved | Where-Object { $_.side -eq "LONG" })
    $shortRows = @($resolved | Where-Object { $_.side -eq "SHORT" })
    $longWins = @($longRows | Where-Object { $_.result -eq "勝ち" }).Count
    $shortWins = @($shortRows | Where-Object { $_.result -eq "勝ち" }).Count
    $avgReturn = if ($resolved.Count -gt 0) { [Math]::Round((($resolved | Measure-Object -Property return_close_pct -Average).Average),2) } else { $null }
    $longAvg = if ($longRows.Count -gt 0) { [Math]::Round((($longRows | Measure-Object -Property return_close_pct -Average).Average),2) } else { $null }
    $shortAvg = if ($shortRows.Count -gt 0) { [Math]::Round((($shortRows | Measure-Object -Property return_close_pct -Average).Average),2) } else { $null }
    return [pscustomobject]@{
        samples=$resolved.Count; unknown=($scored.Count-$resolved.Count+@($rows | Where-Object { $_.status -eq "決済不明" }).Count); wins=$wins; losses=$losses
        win_rate=if($resolved.Count -gt 0){[Math]::Round($wins/$resolved.Count*100,1)}else{$null}
        avg_return_pct=$avgReturn
        long_samples=$longRows.Count; long_wins=$longWins
        long_win_rate=if($longRows.Count -gt 0){[Math]::Round($longWins/$longRows.Count*100,1)}else{$null}
        long_avg_return_pct=$longAvg
        short_samples=$shortRows.Count; short_wins=$shortWins
        short_win_rate=if($shortRows.Count -gt 0){[Math]::Round($shortWins/$shortRows.Count*100,1)}else{$null}
        short_avg_return_pct=$shortAvg
        recent=@($resolved | Sort-Object @{Expression={[string]$_.evaluation_date};Descending=$true}, @{Expression={[int]$_.rank}} | Select-Object -First 10)
    }
}

function Limit([double]$value, [double]$low, [double]$high) {
    return [Math]::Max($low, [Math]::Min($high, $value))
}

function Get-RegimeFit([string]$regime, [string]$side, [string]$sector, [double]$turnover) {
    if ([string]::IsNullOrWhiteSpace($regime) -or $regime -in @("判定不能","MIXED")) { return $null }
    $fit = 10.0
    if ($regime -in @("FOREIGN RISK-ON","FOREIGN RE-ENTRY")) {
        if ($side -eq "SHORT") { return 0.0 }
        if ($turnover -ge 10000000000) { $fit += 5 }
        if ($sector -match "半導体|電機|重工|金融") { $fit += 5 }
    } elseif ($regime -eq "DOMESTIC SUPPORT") {
        $fit = if($side -eq "LONG"){15.0}else{5.0}
    } elseif ($regime -in @("RETAIL REVERSAL","CREDIT SPECULATION")) {
        $fit = if($side -eq "LONG"){14.0}else{4.0}
    } elseif ($regime -in @("DISTRIBUTION","RISK-OFF")) {
        $fit = if($side -eq "SHORT"){20.0}else{0.0}
    } elseif ($regime -eq "LATE RISK-ON") {
        $fit = if($side -eq "SHORT"){15.0}else{5.0}
    }
    return Limit $fit 0 20
}

function Write-ImmutableJson([string]$path, [object]$payload) {
    $json = $payload | ConvertTo-Json -Depth 12
    try {
        $stream = [IO.File]::Open($path,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::Read)
        try {
            $bytes = [Text.UTF8Encoding]::new($false).GetBytes($json)
            $stream.Write($bytes,0,$bytes.Length)
        } finally { $stream.Dispose() }
        return $true
    } catch [IO.IOException] { return $false }
}

# OWNER 2026-10-24 (overnight / 10-23 session logs): the loop grew from ~1.3 s to 10-19 s within a
# couple of hours, because every cycle walked the whole day's 1-minute bars of all 100 rows with
# Select-Object pipelines and a full-day EMA. Index slices and a bounded EMA keep each cycle flat.
function Get-LastItems($Items, [int]$Count) {
    $all = @($Items)
    if ($Count -le 0 -or $all.Count -eq 0) { return @() }
    if ($all.Count -le $Count) { return $all }
    return $all[($all.Count - $Count)..($all.Count - 1)]
}

# EMA over the most recent bars only: the weight left on bars older than 150 is (1-2/21)^150 < 0.0001,
# so EMA9 / EMA20 match the full-day value to well below one tick.
$EmaWindowBars = 150
function Get-EmaValue([object[]]$bars, [int]$period) {
    if ($null -eq $bars -or $bars.Count -lt 3) { return $null }
    $bars = @(Get-LastItems $bars $(if ($script:EmaWindowBars -gt 0) { $script:EmaWindowBars } else { 150 }))
    $alpha = 2.0 / ($period + 1.0)
    $ema = [double]$bars[0].Close
    foreach ($bar in $bars) { $ema = ([double]$bar.Close * $alpha) + ($ema * (1.0 - $alpha)) }
    return $ema
}

function Get-ObservedTick([object]$samples) {
    $tick = $null
    for ($i=1; $i -lt $samples.Count; $i++) {
        $diff = [Math]::Abs([double]$samples[$i].Price - [double]$samples[$i-1].Price)
        if ($diff -gt 0 -and ($null -eq $tick -or $diff -lt $tick)) { $tick = $diff }
    }
    if ($null -eq $tick -or $tick -le 0) { return 1.0 }
    return [double]$tick
}

function Get-Median([double[]]$values) {
    if ($null -eq $values -or $values.Count -eq 0) { return 0.0 }
    $sorted = @($values | Sort-Object)
    $mid = [Math]::Floor($sorted.Count / 2)
    if (($sorted.Count % 2) -eq 0) { return ([double]$sorted[$mid-1] + [double]$sorted[$mid]) / 2.0 }
    return [double]$sorted[$mid]
}

function Convert-LiveBars([object[]]$bars, [int]$minutes, [double]$currentVwap = 0) {
    if ($null -eq $bars -or $bars.Count -eq 0) { return @() }
    $groups = [ordered]@{}
    foreach ($bar in $bars) {
        $rawTime = if ($null -ne $bar.ts) { [string]$bar.ts } elseif ($null -ne $bar.Key) { [string]$bar.Key } else { "" }
        try { $at = [DateTime]::Parse($rawTime) } catch { continue }
        $open = if ($null -ne $bar.o) { [double]$bar.o } else { [double]$bar.Open }
        $high = if ($null -ne $bar.h) { [double]$bar.h } else { [double]$bar.High }
        $low = if ($null -ne $bar.l) { [double]$bar.l } else { [double]$bar.Low }
        $close = if ($null -ne $bar.c) { [double]$bar.c } else { [double]$bar.Close }
        $volume = if ($null -ne $bar.v) { [double]$bar.v } else { [double]$bar.Volume }
        $bucketMinute = [Math]::Floor($at.Minute / $minutes) * $minutes
        $bucket = [DateTime]::new($at.Year,$at.Month,$at.Day,$at.Hour,$bucketMinute,0)
        $key = $bucket.ToString("yyyy-MM-dd HH:mm:ss")
        if (-not $groups.Contains($key)) {
            $groups[$key] = [pscustomobject]@{
                ts=$key; t=$bucket.ToString("HH:mm"); o=$open; h=$high;
                l=$low; c=$close; v=$volume; vwap=$currentVwap
            }
        } else {
            $x = $groups[$key]
            $x.h = [Math]::Max([double]$x.h,$high)
            $x.l = [Math]::Min([double]$x.l,$low)
            $x.c = $close
            $x.v = [double]$x.v + $volume
            $x.vwap = $currentVwap
        }
    }
    return @(Get-LastItems @($groups.Values) 180)
}

function Get-MarketTimeBand([DateTime]$at) {
    $clock = $at.TimeOfDay
    if ($clock -lt [TimeSpan]::Parse("09:00:00")) { return "寄り前" }
    if ($clock -lt [TimeSpan]::Parse("09:15:00")) { return "9時00分から9時15分・OR形成" }
    if ($clock -lt [TimeSpan]::Parse("10:00:00")) { return "9時15分から10時・初動" }
    if ($clock -lt [TimeSpan]::Parse("10:30:00")) { return "10時から10時30分・反転注意" }
    if ($clock -le [TimeSpan]::Parse("11:30:00")) { return "10時30分から前引け" }
    if ($clock -lt [TimeSpan]::Parse("12:30:00")) { return "昼休み" }
    if ($clock -lt [TimeSpan]::Parse("13:00:00")) { return "12時30分から13時・後場初動" }
    if ($clock -lt [TimeSpan]::Parse("14:00:00")) { return "13時から14時" }
    if ($clock -lt [TimeSpan]::Parse("15:00:00")) { return "14時から15時・方向確認" }
    if ($clock -le [TimeSpan]::Parse("15:30:00")) { return "15時から大引け・需給注意" }
    return "ザラバ終了"
}

function Test-JnxSession([DateTime]$at) {
    if ($at.DayOfWeek -in @([DayOfWeek]::Saturday,[DayOfWeek]::Sunday)) { return $false }
    $clock = $at.TimeOfDay
    return ($clock -ge [TimeSpan]::Parse("16:30:00") -and $clock -lt [TimeSpan]::Parse("23:59:00"))
}

# OWNER 2026-12-09 「場中に歩み値が5分入らなかったら声とランプで知らせる版を作って。売買と注文には関係させない」:
# on 12/9 the Collector ran overnight and the next morning the SCALP8 reads went on but no new trade came in from 9:00 to the
# 11:04 restart. This watch only looks at when the last new SCALP8 trade was read: in the session (9:05-11:30, 12:30-15:25 on an
# exchange day) 5 minutes without one is STALLED. It speaks once per stop and writes RuntimeDir\tick_watch_v1.json for the screen
# lamp. Display and voice only: nothing here reads or changes an order, a signal or a position.
# The same weekday exchange holidays as the Gateway and scripts/v10_positions_live.py EXCHANGE_HOLIDAYS (a test keeps them equal).
$TickWatchHolidays = @('2026-11-23', '2026-12-31', '2027-01-01', '2027-01-11', '2027-02-11', '2027-02-23', '2027-03-22', '2027-04-29', '2027-05-03', '2027-05-04', '2027-05-05', '2027-07-19', '2027-08-11', '2027-09-20', '2027-09-23', '2027-10-11', '2027-11-03', '2027-11-23', '2027-12-31', '2028-01-03')
function Get-TickWatchState([DateTime]$now, $lastNewAt, [bool]$on, $startedAt) {
    if (-not $on) { return @{ State = 'OFF'; Minutes = 0 } }
    if ($now.DayOfWeek -in @([DayOfWeek]::Saturday, [DayOfWeek]::Sunday) -or $TickWatchHolidays -contains $now.ToString('yyyy-MM-dd')) {
        return @{ State = 'OUT_OF_SESSION'; Minutes = 0 }
    }
    $clock = $now.TimeOfDay
    if ($clock -ge [TimeSpan]::new(9, 0, 0) -and $clock -lt [TimeSpan]::new(11, 30, 0)) { $open = $now.Date.AddHours(9).AddMinutes(5) }   # the first trades of the day came in at 9:03-9:06 (11/20-12/8)
    elseif ($clock -ge [TimeSpan]::new(12, 30, 0) -and $clock -lt [TimeSpan]::new(15, 25, 0)) { $open = $now.Date.AddHours(12.5) }
    else { return @{ State = 'OUT_OF_SESSION'; Minutes = 0 } }
    $since = $open
    if ($null -ne $lastNewAt -and $lastNewAt -gt $since) { $since = $lastNewAt }
    if ($null -ne $startedAt -and $startedAt -gt $since) { $since = $startedAt }   # a start in the session waits 5 minutes too
    $minutes = [int][Math]::Floor(($now - $since).TotalMinutes)
    if ($minutes -ge 5) { return @{ State = 'STALLED'; Minutes = $minutes } }
    return @{ State = 'OK'; Minutes = 0 }
}
$script:tickLastNewAt = $null
$script:tickWatchStartedAt = Get-Date
$script:tickStallSpoken = $false
$script:tickWatchWrittenAt = [datetime]::MinValue
$script:tickWatchLastState = ''

function Get-UnderRatioAt([object]$samples, [DateTime]$cutoff) {
    $baseline = $null
    foreach ($sample in $samples) {
        if ($sample.At -le $cutoff) { $baseline = $sample.UnderRatio } else { break }
    }
    return $baseline
}

function Get-PriceAt([object]$samples, [DateTime]$cutoff) {
    $baseline = $null
    foreach ($sample in $samples) {
        if ($sample.At -le $cutoff) { $baseline = $sample.Price } else { break }
    }
    return $baseline
}

function Get-TextValue($value) {
    if ($null -eq $value -or $value -is [System.Array]) { return "" }
    return ([string]$value).Trim()
}

function Get-IrMaterialAssessment([string]$title) {
    $text = ([string]$title).Trim()
    $score = 0
    $label = "公式IR"
    $blocked = $false
    if ($text -match '下方修正|減配|無配|第三者割当|新株予約権|希薄化|継続企業の前提|監理銘柄|債務超過') {
        $blocked = $true; $label = "悪材料・希薄化警戒"
    } elseif ($text -match '公開買付|ＴＯＢ|TOB|ＭＢＯ|MBO') {
        $score = 35; $label = "TOB/MBO"
    } elseif ($text -match '上方修正|上方予想修正') {
        $score = 28; $label = "上方修正"
    } elseif ($text -match '増配|記念配当') {
        $score = 25; $label = "増配"
    } elseif ($text -match '自己株式.*取得|自社株買い') {
        $score = 25; $label = "自社株買い"
    } elseif ($text -match '承認|採択|大型受注|受注獲得|契約締結|販売許可') {
        $score = 18; $label = "承認・受注・契約"
    } elseif ($text -match '資本業務提携|業務提携|共同開発') {
        $score = 15; $label = "提携・共同開発"
    } elseif ($text -match '業績予想.*修正|決算短信|決算補足') {
        $score = 5; $label = "決算・業績修正（内容確認）"
    }
    return [pscustomobject]@{ score=$score; label=$label; blocked=$blocked }
}

function Get-Utf8WebContent([string]$Uri, [int]$TimeoutSec = 15) {
    # Invoke-WebRequestの.Contentは、HTTPヘッダーにcharsetが無くHTML内<meta>頼みのページ
    # （TDnetがまさにこれ）では文字コード判定を誤り、日本語が文字化けすることを実機で確認した。
    # TDnetの実ページは実際にはUTF-8（メタタグでも明示）のため、生バイトから明示的に
    # UTF-8としてデコードする（2026-09-15・ユーザー指摘「IR急騰PTSが常に0件」の根本原因の一つ）。
    $resp = Invoke-WebRequest -UseBasicParsing -TimeoutSec $TimeoutSec -Uri $Uri
    $bytes = $resp.RawContentStream.ToArray()
    return [System.Text.Encoding]::UTF8.GetString($bytes)
}

function Get-TdnetDisclosures([DateTime]$date) {
    # 無料のTDnet閲覧サービスを利用する。公式有料APIの代替ではないため、
    # 取得失敗時は推定せず空配列を返し、画面上で「確認待ち」にする。
    $dateText = $date.ToString('yyyyMMdd')
    $base = 'https://www.release.tdnet.info/inbs/'
    $urls = @()
    try {
        $main = Get-Utf8WebContent ($base+'I_main_00.html')
        foreach($match in [regex]::Matches($main,'(?i)(?:src|href)=["'']([^"'']*I_list_[^"'']+\.html[^"'']*)')) {
            $href = [Net.WebUtility]::HtmlDecode($match.Groups[1].Value)
            if($href -notmatch '^https?://'){ $href = $base + $href.TrimStart('./') }
            $urls += $href
        }
    } catch {}
    for($page=1;$page -le 10;$page++) {
        $urls += ($base + ('I_list_{0:D3}_{1}.html' -f $page,$dateText))
    }
    $found = @{}
    foreach($url in @($urls|Select-Object -Unique)) {
        try { $html = Get-Utf8WebContent $url } catch { continue }
        foreach($rowMatch in [regex]::Matches($html,'(?is)<tr\b[^>]*>(.*?)</tr>')) {
            $rowHtml = $rowMatch.Groups[1].Value
            $cells = @([regex]::Matches($rowHtml,'(?is)<td\b[^>]*>(.*?)</td>')|ForEach-Object{
                [Net.WebUtility]::HtmlDecode(([regex]::Replace($_.Groups[1].Value,'<[^>]+>',' '))) -replace '\s+',' '
            }|ForEach-Object{$_.Trim()})
            # TDnetの列順は固定（時刻・コード・会社名・表題・...）。実機確認済み。
            # コード欄は「4桁コード+検査数字1桁」（例: 82810）または
            # 「3桁+英字+検査数字1桁」（例: 266A0）の5文字で、先頭4文字が実コード。
            # 以前は全セル結合テキストから正規表現で汎用検索していたため、
            # 表題内の西暦（例: "2026年"）を誤ってコードと誤認する不具合があった
            # （2026-09-15実機確認・修正）。列位置を直接指定する方式に変更する。
            if($cells.Count -lt 4){continue}
            $timeMatch = [regex]::Match([string]$cells[0],'^(\d{2}:\d{2})$')
            if(-not $timeMatch.Success){continue}
            $codeMatch = [regex]::Match([string]$cells[1],'^([0-9]{4}|[0-9]{3}[A-Z])')
            if(-not $codeMatch.Success){continue}
            $title = [string]$cells[3]
            if([string]::IsNullOrWhiteSpace($title)){continue}
            $nameGuess = [string]$cells[2]
            $link = $url
            $pdfMatch = [regex]::Match($rowHtml,'(?is)href=["'']([^"'']+\.pdf[^"'']*)')
            if($pdfMatch.Success){
                $link=[Net.WebUtility]::HtmlDecode($pdfMatch.Groups[1].Value)
                if($link -notmatch '^https?://'){ $link=$base+$link.TrimStart('./') }
            }
            $key=$codeMatch.Groups[1].Value+'|'+$timeMatch.Groups[1].Value+'|'+$title
            $found[$key]=[pscustomobject]@{code=$codeMatch.Groups[1].Value;time=$timeMatch.Groups[1].Value;title=$title;url=$link;name=$nameGuess}
        }
    }
    return @($found.Values|Sort-Object time -Descending)
}

function Start-LocalJsonBridge([string]$jsonFile, [int]$port = 28580, [string]$CanonicalWorkbookPath = "", [string]$UniverseDirectory = "", [string]$GateSource = "") {
    $controllerState = "C:\AI_Cockpit_OneClick_Starter\V9_CONTROLLER_STATE.json"
    $identityInit = Get-WorkbookIdentityInitialization
    return Start-Job -Name ("MS2_JSON_BRIDGE_" + $PID) -InitializationScript $identityInit -ArgumentList $jsonFile,$port,$controllerState,$CanonicalWorkbookPath,$UniverseDirectory,$GateSource -ScriptBlock {
        param($JsonFile,$Port,$ControllerState,$CanonicalWorkbookPath,$UniverseDirectory,$GateSource)
        # Windows PowerShell 5.1 passes -InitializationScript on the child
        # process command line, so the shared gate functions are too large to
        # go there ("The filename or extension is too long"). The job loads
        # them from this Collector file instead; any missing one stops it.
        $gateNames = @("Get-JstNow","ConvertFrom-OffsetTimestamp","Get-MarketSession","New-QuoteFreshnessVerdict",
                       "Get-QuoteFreshness","Get-RowQuoteFreshness","Get-BoardRowFreshness","Get-ExpectedUniverse",
                       "Get-BoardAvailability","Get-AvailabilitySummary")
        if (-not [string]::IsNullOrWhiteSpace($GateSource)) {
            $gateTokens = $null
            $gateErrors = $null
            $gateAst = [Management.Automation.Language.Parser]::ParseFile($GateSource, [ref]$gateTokens, [ref]$gateErrors)
            if ($gateErrors.Count -ne 0) { throw "V10_BRIDGE_GATE_SOURCE_PARSE_FAILED" }
            foreach ($gateName in $gateNames) {
                $gateDefs = @($gateAst.FindAll({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $gateName }, $true))
                if ($gateDefs.Count -ne 1) { throw ("V10_BRIDGE_GATE_FUNCTION_AMBIGUOUS " + $gateName) }
                . ([scriptblock]::Create($gateDefs[0].Extent.Text))
            }
        }
        foreach ($gateName in $gateNames) {
            if (-not (Get-Command $gateName -CommandType Function -ErrorAction SilentlyContinue)) {
                throw ("V10_BRIDGE_GATE_FUNCTION_MISSING " + $gateName)
            }
        }
        $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback,[int]$Port)
        $utf8 = [Text.UTF8Encoding]::new($false)
        $canonicalSource = "MarketSpeed II RSS / local PC"
        # Quote times this bridge last served as LIVE. Only a 200 moves them;
        # an older quote afterwards is a regression and is refused.
        $bridgeServed = @{ identity = $null; rows = @{}; pending = $null }
        function Get-BridgeProcessCount([string]$ScriptName) {
            try {
                $procs = @(Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe'" -ErrorAction Stop | Where-Object {
                    [string]$_.CommandLine -like ("*" + $ScriptName + "*")
                })
                return $procs.Count
            } catch { return $null }
        }
        function Get-BridgeRejection([string]$RawText, $FileItem) {
            $reasons = New-Object System.Collections.Generic.List[string]
            $obj = $null
            $updatedAtRaw = $null
            $payloadAge = [double]::PositiveInfinity
            try {
                $obj = $RawText | ConvertFrom-Json
                $updatedAtRaw = [string]$obj.updated_at
                if (-not [string]::IsNullOrWhiteSpace($updatedAtRaw)) {
                    $clean = $updatedAtRaw -replace '\s+JST\s*$',''
                    $parsed = Get-Date $clean -ErrorAction Stop
                    $payloadAge = ((Get-Date) - $parsed).TotalSeconds
                }
            } catch {
                $obj = $null
                $payloadAge = [double]::PositiveInfinity
            }
            $fileAge = ((Get-Date) - $FileItem.LastWriteTime).TotalSeconds
            if ($fileAge -lt 0 -or $fileAge -gt 60 -or $payloadAge -lt 0 -or $payloadAge -gt 60) {
                [void]$reasons.Add("STALE_OR_MISSING_TIMESTAMP")
            }
            # Writer time is not quote time. Same identity, per-row and
            # universe gate as the Gateway's /live_ms2.json.
            $bridgeNow = Get-JstNow
            $quoteFreshness = Get-QuoteFreshness -LiveObj $obj -Now $bridgeNow -PreviousQuoteAt $bridgeServed.identity
            $rowFreshness = Get-BoardRowFreshness -LiveObj $obj -Now $bridgeNow -BoardQuoteAt $quoteFreshness.quote_at -PreviousRowQuotes $bridgeServed.rows
            $availability = Get-BoardAvailability -LiveObj $obj -QuoteFreshness $quoteFreshness -RowFreshness $rowFreshness -Universe (Get-ExpectedUniverse $UniverseDirectory)
            if ($quoteFreshness.fresh -ne $true) {
                foreach ($r in @($quoteFreshness.reasons)) { if (-not [string]::IsNullOrEmpty([string]$r)) { [void]$reasons.Add([string]$r) } }
                if (@($quoteFreshness.reasons).Count -eq 0) { [void]$reasons.Add("FRESHNESS_NOT_FRESH") }
            }
            if ($availability.decision_available -ne $true) {
                foreach ($r in @($availability.reasons)) { if (-not [string]::IsNullOrEmpty([string]$r)) { [void]$reasons.Add([string]$r) } }
                if (@($availability.reasons).Count -eq 0) { [void]$reasons.Add("BOARD_DECISION_UNAVAILABLE") }
            }
            $bridgeServed.pending = [ordered]@{ identity = $quoteFreshness.quote_at; rows = $rowFreshness.accepted_quote_at }
            $source = if ($null -ne $obj) { [string]$obj.source } else { "" }
            if ($source -ne $canonicalSource -or $source -match '(?i)sample|snapshot|cache|static|fixture|公開') {
                [void]$reasons.Add("CACHED_OR_SAMPLE_PAYLOAD")
            }
            $diag = if ($null -ne $obj) { $obj.live_price_diagnostics } else { $null }
            $sourceMode = ""
            $sourceTimestamp = $null
            $symbol = $null
            $currentPrice = $null
            $dataConflict = $false
            if ($null -eq $diag) {
                [void]$reasons.Add("MISSING_PRICE_DIAGNOSTICS")
            } else {
                $sourceMode = [string]$diag.source_mode
                $sourceTimestamp = $diag.source_timestamp
                $symbol = $diag.symbol
                $currentPrice = $diag.current_price
                $dataConflict = ($diag.data_conflict -eq $true)
                if ([string]$diag.price_source_status -ne "OK") { [void]$reasons.Add("PRICE_SOURCE_MISMATCH") }
                if ($sourceMode -ne "MS2_RSS_WORKBOOK") { [void]$reasons.Add("WRONG_SOURCE_WORKBOOK") }
                if ($dataConflict) { [void]$reasons.Add("DATA_CONFLICT") }
                if ($diag.live_values_available -ne $true) { [void]$reasons.Add("LIVE_VALUES_UNAVAILABLE") }
                if ($diag.duplicate_collector -eq $true) { [void]$reasons.Add("DUPLICATE_COLLECTOR") }
                if ($diag.duplicate_watcher -eq $true) { [void]$reasons.Add("DUPLICATE_WATCHER") }
                if ([string]$diag.stale_reason -match 'WRONG_SYMBOL_MAPPING') { [void]$reasons.Add("WRONG_SYMBOL_MAPPING") }
                foreach ($namedReason in @("IDENTITY_UNTRADED", "EXCEL_COM_BUSY", "EXCEL_COM_READ_FAILED")) {
                    if ((([string]$diag.stale_reason) -split ',') -ccontains $namedReason) { [void]$reasons.Add($namedReason) }
                }
            }
            if ($null -ne $obj -and ($obj.data_conflict -eq $true)) { [void]$reasons.Add("DATA_CONFLICT") }
            if ($null -ne $obj -and [string]$obj.price_source_status -eq "PRICE_SOURCE_MISMATCH") { [void]$reasons.Add("PRICE_SOURCE_MISMATCH") }
            $collectorCount = Get-BridgeProcessCount "MS2_RSS_100_Collector.ps1"
            $watcherCount = Get-BridgeProcessCount "Kioxia_RSS_Live_Watcher.ps1"
            if ($null -eq $collectorCount) { [void]$reasons.Add("DUPLICATE_PROCESS_CHECK_UNAVAILABLE") }
            elseif ($collectorCount -gt 1) { [void]$reasons.Add("DUPLICATE_COLLECTOR") }
            elseif ($collectorCount -lt 1) { [void]$reasons.Add("COLLECTOR_PROCESS_UNVERIFIED") }
            if ($null -eq $watcherCount) { [void]$reasons.Add("DUPLICATE_PROCESS_CHECK_UNAVAILABLE") }
            elseif ($watcherCount -gt 1) { [void]$reasons.Add("DUPLICATE_WATCHER") }
            $workbookVerified = $false
            try {
                if (Test-Path -LiteralPath $ControllerState) {
                    $st = [IO.File]::ReadAllText($ControllerState, [Text.Encoding]::UTF8) | ConvertFrom-Json
                    $workbookVerified = ($st.workbook_identity_verified -eq $true)
                }
            } catch { $workbookVerified = $false }
            $hasIdentityField = $false
            $identityVerified = $false
            $workbookFullName = ""
            $identitySymbol = [string]$symbol
            if ($null -ne $diag) {
                foreach ($prop in $diag.PSObject.Properties) {
                    if ($prop.Name -eq "workbook_identity_verified") {
                        $hasIdentityField = $true
                        $identityVerified = ($prop.Value -eq $true)
                    } elseif ($prop.Name -eq "workbook_full_name") {
                        $workbookFullName = [string]$prop.Value
                    }
                }
            }
            $gateText = Get-PublishedWorkbookGate $hasIdentityField $identityVerified $workbookFullName $CanonicalWorkbookPath $identitySymbol $workbookVerified ([string]$diag.workbook_identity_id) ($diag.identity_fallback_active -eq $true)
            if (-not [string]::IsNullOrWhiteSpace($gateText)) {
                foreach ($gateReason in ($gateText -split ",")) {
                    if (-not [string]::IsNullOrWhiteSpace($gateReason)) { [void]$reasons.Add($gateReason) }
                }
            }
            $unique = @($reasons | Select-Object -Unique)
            if ($unique.Count -eq 0) { return $null }
            $freshnessCodes = @("STALE_SOURCE_QUOTE","SOURCE_DATE_UNKNOWN","SOURCE_TIMESTAMP_MISSING","SOURCE_TIMESTAMP_UNPARSEABLE",
                "SOURCE_TIMESTAMP_NO_OFFSET","SOURCE_DATE_BASIS_UNVERIFIED","SOURCE_TIMESTAMP_INCONSISTENT","SOURCE_TIMESTAMP_IN_FUTURE",
                "SOURCE_OBSERVATION_MISSING","SOURCE_OBSERVATION_IN_FUTURE","SOURCE_TIMESTAMP_AFTER_OBSERVATION",
                "SOURCE_TIMESTAMP_REGRESSION","MIXED_SOURCE_DATES","FRESHNESS_NOT_FRESH","MISSING_PAYLOAD")
            $identity = @($unique | Where-Object { $_ -notin (@("STALE_OR_MISSING_TIMESTAMP","LIVE_VALUES_UNAVAILABLE","INSUFFICIENT_COVERAGE","IDENTITY_QUOTE_NOT_FRESH","BOARD_DECISION_UNAVAILABLE") + $freshnessCodes) -and $_ -notmatch '^(ROW_|UNIVERSE_|BOARD_ROWS_MISSING$)' })
            $statusName = if ($identity.Count -gt 0) { "PRICE_SOURCE_MISMATCH" } else { "stale" }
            return [ordered]@{
                status = $statusName
                reason = ($unique -join ",")
                stale_reason = ($unique -join ",")
                price_source_status = $(if ($identity.Count -gt 0) { "PRICE_SOURCE_MISMATCH" } else { "STALE" })
                source_mode = $sourceMode
                source_timestamp = $sourceTimestamp
                file_mtime = $FileItem.LastWriteTime.ToString("yyyy-MM-dd HH:mm:ss")
                updated_at = $updatedAtRaw
                file_age_seconds = [Math]::Round($fileAge, 1)
                payload_age_seconds = $(if ([double]::IsInfinity($payloadAge)) { $null } else { [Math]::Round($payloadAge, 1) })
                symbol = $symbol
                current_price = $null
                collector_count = $collectorCount
                watcher_count = $watcherCount
                data_conflict = [bool]($dataConflict -or $identity.Count -gt 0)
                workbook_identity_verified = [bool]$identityVerified
                workbook_full_name = [IO.Path]::GetFileName($workbookFullName)
                real_submit_allowed = $false
                live_values_available = $false
                max_age_seconds = 60
                quote_freshness = $quoteFreshness
                row_freshness = [ordered]@{
                    fresh = ($rowFreshness.fresh -eq $true)
                    reasons = @($rowFreshness.reasons)
                    row_count = $rowFreshness.row_count
                    fresh_row_count = $rowFreshness.fresh_row_count
                    not_fresh_row_count = $rowFreshness.not_fresh_row_count
                    not_fresh_sample = @($rowFreshness.not_fresh_sample)
                }
                availability = (Get-AvailabilitySummary $availability)
            }
        }
        try {
            $listener.Start()
            while ($true) {
                $client = $listener.AcceptTcpClient()
                try {
                    $stream = $client.GetStream()
                    $reader = [IO.StreamReader]::new($stream,[Text.Encoding]::ASCII,$false,1024,$true)
                    $requestLine = $reader.ReadLine()
                    $requestHeaders = @{}
                    $headerCount = 0
                    while (($line = $reader.ReadLine()) -ne $null -and $line -ne "") {
                        $headerCount++
                        if ($headerCount -gt 64 -or $line.Length -gt 8192) { throw "V10_HTTP_HEADERS_TOO_LARGE" }
                        $splitAt = $line.IndexOf(':')
                        if ($splitAt -le 0) { throw "V10_HTTP_HEADER_MALFORMED" }
                        $key = $line.Substring(0, $splitAt).Trim().ToLowerInvariant()
                        if ($requestHeaders.ContainsKey($key)) { throw "V10_HTTP_DUPLICATE_HEADER" }
                        $requestHeaders[$key] = $line.Substring($splitAt + 1).Trim()
                    }
                    $parts = if ($requestLine) { $requestLine -split ' ' } else { @() }
                    $method = if ($parts.Count -ge 1) { $parts[0] } else { "" }
                    $target = if ($parts.Count -ge 2) { $parts[1] } else { "" }
                    $route = ($target -split '\?')[0]
                    $expectedHost = "127.0.0.1:" + [string]$Port
                    $browserOrigin = 'http://127.0.0.1:28581'
                    $hasOrigin = $requestHeaders.ContainsKey('origin')
                    $hostOk = $requestHeaders.ContainsKey('host') -and
                        ($requestHeaders['host'] -ceq $expectedHost -or
                         ($requestHeaders['host'] -ceq '127.0.0.1' -and -not $hasOrigin -and
                          -not $requestHeaders.ContainsKey('sec-fetch-site')))
                    $originOk = -not $hasOrigin -or $requestHeaders['origin'] -ceq $browserOrigin
                    $siteOk = -not $requestHeaders.ContainsKey('sec-fetch-site') -or $requestHeaders['sec-fetch-site'] -cne 'cross-site'
                    if (-not ($hostOk -and $originOk -and $siteOk)) {
                        $bodyBytes = $utf8.GetBytes('{"status":"blocked","reason":"V10_HTTP_ORIGIN_BLOCKED","real_submit_allowed":false}')
                        $status = "403 Forbidden"
                        $contentType = "application/json; charset=utf-8"
                    } elseif ($route -notin @('/', '/live_ms2.json')) {
                        $bodyBytes = $utf8.GetBytes('{"status":"blocked","reason":"V10_HTTP_ROUTE_BLOCKED","real_submit_allowed":false}')
                        $status = "404 Not Found"
                        $contentType = "application/json; charset=utf-8"
                    } elseif ($method -notin @("GET", "OPTIONS")) {
                        $bodyBytes = $utf8.GetBytes('{"status":"blocked","reason":"V10_HTTP_METHOD_BLOCKED","real_submit_allowed":false}')
                        $status = "405 Method Not Allowed"
                        $contentType = "application/json; charset=utf-8"
                    } elseif ($method -eq "OPTIONS") {
                        $bodyBytes = [byte[]]@()
                        $status = "204 No Content"
                        $contentType = "text/plain"
                    } elseif (Test-Path -LiteralPath $JsonFile) {
                        $raw = [IO.File]::ReadAllText($JsonFile,[Text.Encoding]::UTF8)
                        $rejection = Get-BridgeRejection $raw (Get-Item -LiteralPath $JsonFile)
                        if ($null -ne $rejection) {
                            $bodyBytes = $utf8.GetBytes(($rejection | ConvertTo-Json -Depth 6 -Compress))
                            $status = "503 Service Unavailable"
                        } else {
                            $bodyBytes = $utf8.GetBytes($raw)
                            $status = "200 OK"
                            $bridgeServed.identity = $bridgeServed.pending.identity
                            foreach ($servedTicker in @($bridgeServed.pending.rows.Keys)) { $bridgeServed.rows[$servedTicker] = $bridgeServed.pending.rows[$servedTicker] }
                        }
                        $contentType = "application/json; charset=utf-8"
                    } else {
                        $bodyBytes = $utf8.GetBytes('{"status":"waiting","reason":"live_ms2.json not found","stale_reason":"MISSING_PAYLOAD","real_submit_allowed":false,"live_values_available":false,"data_conflict":true}')
                        $status = "503 Service Unavailable"
                        $contentType = "application/json; charset=utf-8"
                    }
                    $allowUiOrigin = $hasOrigin -and $requestHeaders['origin'] -ceq $browserOrigin -and $hostOk -and $siteOk
                    $cors = if ($allowUiOrigin) { "`r`nAccess-Control-Allow-Origin: $browserOrigin`r`nAccess-Control-Allow-Methods: GET, OPTIONS`r`nAccess-Control-Allow-Headers: Content-Type`r`nAccess-Control-Allow-Private-Network: true`r`nVary: Origin" } else { "" }
                    $headers = "HTTP/1.1 $status`r`nContent-Type: $contentType`r`nContent-Length: $($bodyBytes.Length)`r`nCache-Control: no-store`r`nX-Content-Type-Options: nosniff" + $cors + "`r`nConnection: close`r`n`r`n"
                    $headerBytes = [Text.Encoding]::ASCII.GetBytes($headers)
                    $stream.Write($headerBytes,0,$headerBytes.Length)
                    if ($bodyBytes.Length -gt 0) { $stream.Write($bodyBytes,0,$bodyBytes.Length) }
                    $stream.Flush()
                } catch {} finally { $client.Close() }
            }
        } finally { $listener.Stop() }
    }
}

function Invoke-ExcelCom {
    param(
        [Parameter(Mandatory=$true)][scriptblock]$Action,
        [string]$Label = "Excel操作",
        [int]$Retries = 240,
        [int]$DelayMilliseconds = 250
    )
    for ($attempt = 1; $attempt -le $Retries; $attempt++) {
        try { return (& $Action) }
        catch {
            $errorCode = $_.Exception.HResult
            if ($null -ne $_.Exception.InnerException) { $errorCode = $_.Exception.InnerException.HResult }
            $excelIsBusy = ($errorCode -eq -2147418111 -or $errorCode -eq -2147417846 -or $errorCode -eq -2146777998)
            if ($excelIsBusy -and $attempt -lt $Retries) {
                if ($attempt -eq 1) {
                    Write-Host "[EXCEL] RSS update in progress..." -ForegroundColor Yellow
                }
                Start-Sleep -Milliseconds $DelayMilliseconds
                continue
            }
            throw
        }
    }
    throw ($Label + "：Excelが応答しません。数秒後にもう一度実行してください。")
}

# --- Excel COM reads inside the monitoring loop (P0-2) --------------------
# Excel rejects COM calls while RSS is recalculating (0x80010001
# RPC_E_CALL_REJECTED, 0x8001010A RPC_E_SERVERCALL_RETRYLATER, 0x800AC472
# VBA_E_IGNORE). A loop read retries those at most 8 times, 250 ms apart
# (about 2 s), like the Watcher's short retry, instead of the 60 s startup
# retry. Every busy error, recovery and final failure is counted and logged.
# A read that still fails makes this loop publish a fail-closed payload with
# no prices; the previous board is never re-published as LIVE.
$script:excelComTelemetry = [ordered]@{
    busy_errors = 0; recovered_reads = 0; failed_reads = 0; other_errors = 0; stopped_reads = 0
    consecutive_failed_loops = 0; last_event = $null
}

function Get-ExcelComErrorCode($ErrorRecord) {
    $code = $ErrorRecord.Exception.HResult
    if ($null -ne $ErrorRecord.Exception.InnerException) { $code = $ErrorRecord.Exception.InnerException.HResult }
    return [int]$code
}

function Test-ExcelComBusyCode([int]$Code) {
    return (@(-2147418111, -2147417846, -2146777998) -contains $Code)
}

function Add-ExcelComEvent([string]$Kind, [string]$Label, $Code, [int]$Attempts) {
    $hex = $(if ($null -eq $Code) { "" } else { "0x{0:X8}" -f [int]$Code })
    $script:excelComTelemetry.last_event = [ordered]@{
        kind = $Kind; label = $Label; code = $hex; attempts = $Attempts
        at = (Get-JstNow).ToString("yyyy-MM-ddTHH:mm:sszzz", [Globalization.CultureInfo]::InvariantCulture)
    }
    Write-Host ("[EXCEL-COM] {0} {1} code={2} attempts={3}" -f $Kind, $Label, $hex, $Attempts) -ForegroundColor $(if ($Kind -eq "RECOVERED") { "Yellow" } else { "Red" })
}

function Invoke-ExcelComRead {
    # Never throws. ok=$true with value, or ok=$false with error_class
    # BUSY (retries used up), OTHER (not a busy error; not retried) or
    # STOPPED (ShouldStop returned true before the next attempt).
    param(
        [Parameter(Mandatory = $true)][string]$Label,
        [Parameter(Mandatory = $true)][scriptblock]$Action,
        [int]$MaxAttempts = 8,
        [int]$DelayMilliseconds = 250,
        [scriptblock]$ShouldStop = $null
    )
    $busy = 0
    $code = $null
    for ($attempt = 1; $attempt -le $MaxAttempts; $attempt++) {
        if ($null -ne $ShouldStop -and (& $ShouldStop)) {
            $script:excelComTelemetry.stopped_reads++
            Add-ExcelComEvent "STOPPED" $Label $code ($attempt - 1)
            return [pscustomobject]@{ ok = $false; value = $null; attempts = ($attempt - 1); error_class = "STOPPED"; error_code = $code }
        }
        try {
            $value = & $Action
            if ($busy -gt 0) {
                $script:excelComTelemetry.recovered_reads++
                Add-ExcelComEvent "RECOVERED" $Label $code $attempt
            }
            return [pscustomobject]@{ ok = $true; value = $value; attempts = $attempt; error_class = ""; error_code = $null }
        } catch {
            $code = Get-ExcelComErrorCode $_
            if (-not (Test-ExcelComBusyCode $code)) {
                $script:excelComTelemetry.other_errors++
                $script:excelComTelemetry.failed_reads++
                Add-ExcelComEvent "FAILED_OTHER" $Label $code $attempt
                return [pscustomobject]@{ ok = $false; value = $null; attempts = $attempt; error_class = "OTHER"; error_code = $code }
            }
            $busy++
            $script:excelComTelemetry.busy_errors++
            if ($attempt -lt $MaxAttempts) { Start-Sleep -Milliseconds $DelayMilliseconds }
        }
    }
    $script:excelComTelemetry.failed_reads++
    Add-ExcelComEvent "FAILED_BUSY" $Label $code $MaxAttempts
    return [pscustomobject]@{ ok = $false; value = $null; attempts = $MaxAttempts; error_class = "BUSY"; error_code = $code }
}

function Get-ExcelComReason($Read) {
    if ($Read.ok -eq $true) { return "" }
    if ($Read.error_class -ceq "BUSY") { return "EXCEL_COM_BUSY" }
    return "EXCEL_COM_READ_FAILED"
}

function New-ExcelComFailClosedPayload([datetime]$Now, [string]$Reason) {
    # Published when this loop could not read the board. No rows, prices,
    # signals or candidates: only the reason and the COM counters.
    $diag = [ordered]@{
        price_source_status = $Reason; stale_reason = $Reason; source_mode = "MS2_RSS_WORKBOOK"
        symbol = $null; current_price = $null; live_values_available = $false; data_conflict = $true
        real_submit_allowed = $false; collector_pid = $PID; excel_com = $script:excelComTelemetry
    }
    return [ordered]@{
        schema_version = 'ms2-common-1.0'; updated_at = $Now.ToString("yyyy-MM-dd HH:mm:ss")
        observed_at_offset = $Now.ToString("yyyy-MM-ddTHH:mm:sszzz"); timestamp_timezone = "Asia/Tokyo"
        source = "MarketSpeed II RSS / local PC"; source_mode = "MS2_RSS_WORKBOOK"; universe = 100; valid = 0
        stale = $true; stale_reason = $Reason; data_conflict = $true; price_source_status = $Reason
        live_values_available = $false; real_submit_allowed = $false; live_price_diagnostics = $diag
        top5 = @(); hold_top5 = @(); pts_top5 = @(); ir_pts_top5 = @(); all_targets = @()
    }
}

if (-not (Test-Path $WatchlistPath)) { throw "watchlist_100.json がありません: $WatchlistPath" }
$watch = Get-Content -Raw -Encoding UTF8 $WatchlistPath | ConvertFrom-Json
$stocks = @($watch.stocks.PSObject.Properties | ForEach-Object {
    [pscustomobject]@{ Name=$_.Name; Ticker=$_.Value.ticker; Sector=$_.Value.sector }
} | Select-Object -First 100)
if ($stocks.Count -ne 100) { throw "監視銘柄は100件必要です。現在: $($stocks.Count)件" }

$script:canonicalWorkbookPath = Join-Path $PSScriptRoot $WorkbookName
try { $script:canonicalWorkbookPath = [IO.Path]::GetFullPath($script:canonicalWorkbookPath) } catch {}
if (-not (Test-Path -LiteralPath $script:canonicalWorkbookPath)) {
    throw "WRONG_SOURCE_WORKBOOK"
}
$book = $null
try { $book = [Runtime.InteropServices.Marshal]::BindToMoniker($script:canonicalWorkbookPath) }
catch { throw "RSS接続済みのExcelが見つかりません。MarketSpeed IIへログインし、ExcelのRSSタブで接続してから実行してください。" }
$boundName = ""
$boundFullName = ""
try { $boundName = [string]$book.Name } catch { $boundName = "" }
try { $boundFullName = [string]$book.FullName } catch { $boundFullName = "" }
if (-not (Test-BoundWorkbookIdentity $boundName $boundFullName $script:canonicalWorkbookPath $WorkbookName)) {
    throw "WRONG_SOURCE_WORKBOOK"
}
Write-Host ("[BOOK] " + $boundName) -ForegroundColor Green
Start-Sleep -Milliseconds 500

$sheet = $null
$liveSheetReady = $false
try {
    $sheet = Invoke-ExcelCom -Label "100銘柄RSSシート確認" -Action { $book.Worksheets.Item("100銘柄RSS") }
    if ($null -ne $sheet) { $liveSheetReady = $true }
} catch {
    $sheet = $null
}
# LIVE_SHEET_KEEP: an already-live workbook is read in place.
# Rewriting every RssMarket formula here touches Excel and keeps 28580 closed
# until that rewrite finishes, so acceptance sees PORT_CLOSED and rolls back.
if ($liveSheetReady) {
    Write-Host "[BOOK] existing 100銘柄RSS sheet; Excel formulas were not rewritten" -ForegroundColor Green
} else {
    $sheet = Invoke-ExcelCom -Label "100銘柄RSSシート作成" -Action { $book.Worksheets.Add() }
    Invoke-ExcelCom -Label "100銘柄RSSシート命名" -Action { $sheet.Name = "100銘柄RSS" } | Out-Null
}
# LIVE_SHEET_KEEP_END
# Do not mutate Excel.Application.ScreenUpdating here. This collector must only perform workbook-scoped writes.
$headers = @("順位","コード","会社名","分類","現在値","時刻","前日終値","前日比率","出来高","VWAP","買気配","売気配","買気配数量","売気配数量","売成行","買成行","OVER","UNDER","歩み1","歩み1時刻","歩み2","歩み2時刻","歩み3","歩み3時刻","歩み4","歩み4時刻","信用売残","信用売残前週比","信用買残","信用買残前週比","信用倍率","当日基準値","特別売気配","特別買気配","始値","売建可能数量")
if (-not $liveSheetReady) {
for ($c=0; $c -lt $headers.Count; $c++) {
    $headerColumn = $c + 1
    $headerText = [string]$headers[$c]
    Invoke-ExcelCom -Label "見出し設定" -Action { $sheet.Cells.Item(1,$headerColumn).Value2 = $headerText } | Out-Null
}
$items = @("現在値","現在値詳細時刻","前日終値","前日比率","出来高","出来高加重平均","最良買気配値","最良売気配値","最良買気配数量1","最良売気配数量1","売成行数量","買成行数量","OVER気配数量","UNDER気配数量","歩み1","歩み1詳細時刻","歩み2","歩み2詳細時刻","歩み3","歩み3詳細時刻","歩み4","歩み4詳細時刻","信用売残","信用売残前週比","信用買残","信用買残前週比","信用倍率","当日基準値","特別売気配フラグ","特別買気配フラグ","始値")
$formulaColumns = @("E","F","G","H","I","J","K","L","M","N","O","P","Q","R","S","T","U","V","W","X","Y","Z","AA","AB","AC","AD","AE","AF","AG","AH","AI")
for ($i=0; $i -lt $stocks.Count; $i++) {
    $row = $i + 2; $stock = $stocks[$i]
    $rankText = [string]($i + 1)
    $tickerText = [string]$stock.Ticker
    $nameText = [string]$stock.Name
    $sectorText = [string]$stock.Sector
    Invoke-ExcelCom -Label "順位設定" -Action { $sheet.Cells.Item($row,1).Value2 = $rankText } | Out-Null
    Invoke-ExcelCom -Label "コード設定" -Action { $sheet.Cells.Item($row,2).Value2 = $tickerText } | Out-Null
    Invoke-ExcelCom -Label "会社名設定" -Action { $sheet.Cells.Item($row,3).Value2 = $nameText } | Out-Null
    Invoke-ExcelCom -Label "分類設定" -Action { $sheet.Cells.Item($row,4).Value2 = $sectorText } | Out-Null
    for ($j=0; $j -lt $items.Count; $j++) {
        $cellAddress = $formulaColumns[$j] + [string]$row
        $formulaText = '=RssMarket("' + [string]$stock.Ticker + '","' + [string]$items[$j] + '")'
        Invoke-ExcelCom -Label ("RSS式設定 " + $cellAddress) -Action { $sheet.Range($cellAddress).FormulaLocal = [string]$formulaText } | Out-Null
    }
}
Invoke-ExcelCom -Label "見出し強調" -Action { $sheet.Rows.Item(1).Font.Bold = $true } | Out-Null
Invoke-ExcelCom -Label "フィルター設定" -Action { $sheet.Range("A1:AI101").AutoFilter() } | Out-Null
Invoke-ExcelCom -Label "列幅設定" -Action { $sheet.Range("A:AI").ColumnWidth = 13 } | Out-Null
Invoke-ExcelCom -Label "会社名列幅設定" -Action { $sheet.Range("C:D").ColumnWidth = 28 } | Out-Null
for ($i=0; $i -lt $stocks.Count; $i++) {
    $row = $i + 2
    $marginFormula = '=RssMarginInfo("' + [string]$stocks[$i].Ticker + '","売建可能数量")'
    Invoke-ExcelCom -Label ("売建可能数量設定 AJ" + $row) -Action { $sheet.Cells.Item($row,36).FormulaLocal = [string]$marginFormula } | Out-Null
}
Invoke-ExcelCom -Label "RSSシート非表示" -Action { $sheet.Visible = 0 } | Out-Null
}


# キオクシア夜間PTS（JNX）は東証データと混ぜず、専用シートで取得する。
# OWNER 2026-10-23 夜 「PTS修正」: the JNX code is the 4-character code + ".JNX" (e.g. 8035.JNX).
# The old pattern '\\.T$' (a literal backslash) never matched, so every row asked RSS for
# "8035.T.JNX", got nothing, and no PTS row was ever recorded (kioxia_jnx_pts.csv held the
# header only from 10/10 to 10/23).
function ConvertTo-JnxTicker([string]$Ticker) {
    return (($Ticker.Trim()) -replace '\.T$', '') + '.JNX'
}
# JNXは補助データのため、Excel/RSSが起動直後で不安定でもCollector本体を停止させない。
$jnxSheet = $null
$jnxReady = $false
$jnxStatus = "STANDBY"
$jnxExpectedOpen = Test-JnxSession (Get-Date)
try {
    try {
        $jnxSheet = Invoke-ExcelCom -Label "JNXシート確認" -Action { $book.Worksheets.Item("KIOXIA_JNX") }
    } catch {
        if ($liveSheetReady) {
            $jnxSheet = $null
        } else {
            $jnxSheet = Invoke-ExcelCom -Label "JNXシート作成" -Action { $book.Worksheets.Add() }
            if ($null -ne $jnxSheet) {
                Invoke-ExcelCom -Label "JNXシート命名" -Action { $jnxSheet.Name = "KIOXIA_JNX" } | Out-Null
            }
        }
    }

    if ($liveSheetReady) {
        if ($null -ne $jnxSheet) { $jnxReady = $true }
    } elseif ($null -eq $jnxSheet) {
        throw "KIOXIA_JNX worksheet is unavailable."
    }

    # A prepared workbook keeps its JNX sheet, so wrong codes saved in it are rewritten for this
    # session (Safe Stop closes the workbook without saving).
    $jnxRewrite = -not $liveSheetReady
    if ($liveSheetReady -and $null -ne $jnxSheet -and $stocks.Count -gt 0) {
        $jnxExpectedCode = ConvertTo-JnxTicker ([string]$stocks[0].Ticker)
        $jnxFirstCode = [string](Invoke-ExcelCom -Label "JNXコード確認" -Action { $jnxSheet.Cells.Item(2,1).Value2 })
        if ($jnxFirstCode -cne $jnxExpectedCode) {
            $jnxRewrite = $true
            Write-Host ("[JNX] codes corrected: " + $jnxFirstCode + " -> " + $jnxExpectedCode) -ForegroundColor Yellow
        }
    }

    if ($jnxRewrite) {
    $jnxHeaders = @("コード","現在値","時刻","前日終値","前日比率","出来高","VWAP","買気配","売気配","買数量","売数量","OVER","UNDER","歩み1","歩み1時刻","現在日付")
    $jnxItems = @("現在値","現在値詳細時刻","前日終値","前日比率","出来高","出来高加重平均","最良買気配値","最良売気配値","最良買気配数量1","最良売気配数量1","OVER気配数量","UNDER気配数量","歩み1","歩み1詳細時刻","現在日付")

    for ($c=0; $c -lt $jnxHeaders.Count; $c++) {
        $jnxCol = $c + 1
        $jnxHeader = [string]$jnxHeaders[$c]
        Invoke-ExcelCom -Label "JNX見出し設定" -Action {
            $cell = $jnxSheet.Cells.Item(1,$jnxCol)
            if ($null -eq $cell) { throw "JNX header cell unavailable." }
            $cell.Value2 = $jnxHeader
        } | Out-Null
    }

    for ($i=0; $i -lt $stocks.Count; $i++) {
        $jnxRow = $i + 2
        $jnxTicker = ConvertTo-JnxTicker ([string]$stocks[$i].Ticker)
        Invoke-ExcelCom -Label "JNXコード設定" -Action {
            $cell = $jnxSheet.Cells.Item($jnxRow,1)
            if ($null -eq $cell) { throw "JNX ticker cell unavailable." }
            $cell.Value2 = [string]$jnxTicker
        } | Out-Null

        for ($j=0; $j -lt $jnxItems.Count; $j++) {
            $jnxCol = $j + 2
            $jnxFormula = '=RssMarket("' + [string]$jnxTicker + '","' + [string]$jnxItems[$j] + '")'
            Invoke-ExcelCom -Label "JNX RSS式設定" -Action {
                $cell = $jnxSheet.Cells.Item($jnxRow,$jnxCol)
                if ($null -eq $cell) { throw "JNX formula cell unavailable." }
                $cell.FormulaLocal = [string]$jnxFormula
            } | Out-Null
        }
    }

    Invoke-ExcelCom -Label "JNX見出し強調" -Action { $jnxSheet.Rows.Item(1).Font.Bold = $true } | Out-Null
    Invoke-ExcelCom -Label "JNX列幅設定" -Action { $jnxSheet.Range("A:P").ColumnWidth = 14 } | Out-Null
    Invoke-ExcelCom -Label "JNXシート非表示" -Action { $jnxSheet.Visible = 0 } | Out-Null
    $jnxReady = $true
    }
    if ($jnxReady -and $jnxExpectedOpen) {
        $jnxStatus = "READY"
        Write-Host "[JNX] READY" -ForegroundColor Green
    } elseif ($jnxReady) {
        $jnxStatus = "OFF / MARKET CLOSED"
        Write-Host "[JNX] OFF / MARKET CLOSED" -ForegroundColor DarkGray
    }
} catch {
    $jnxSheet = $null
    $jnxReady = $false
    if ($jnxExpectedOpen) {
        $jnxStatus = "WARN / UNAVAILABLE"
        Write-Host "[JNX] WARN / UNAVAILABLE - Collector continues" -ForegroundColor DarkYellow
    } else {
        $jnxStatus = "OFF / MARKET CLOSED"
        Write-Host "[JNX] OFF / MARKET CLOSED" -ForegroundColor DarkGray
    }
}

# OWNER 2026-10-22 「先物を追加」「グロースも追加」 / D-045 R2: the 7 futures/index series
# are recorded with the 100 stocks on the same cycle, to records/<day>/futures_index.csv.
# Record only: nothing here feeds a signal, gate, freshness, Brain, voice, screen or order,
# and a failure suspends only this recorder (the Collector continues).
# Local switch and contract months: d045_futures_index_config.json next to this script
# (RuntimeDir, not in GitHub), e.g.
#   {"schema":"100b-d045-config-v1","enabled":true,
#    "contract_month":{"N225MF":"202612","TOPIX":"202612","MOTF":"202612"}}
# Missing or invalid file -> OFF. "enabled": false -> OFF and latched until the Collector
# restarts (the OWNER's off switch; V10 keeps running). The months are the OWNER's: no
# automatic month choice; from a contract's SQ day (second Friday) its row records no data.
$d045ConfigPath = Join-Path $PSScriptRoot "d045_futures_index_config.json"
$d045Latched = $false
function Get-D045Config {
    if ($script:d045Latched) { return $null }
    try {
        if (-not (Test-Path -LiteralPath $d045ConfigPath -PathType Leaf)) { return $null }
        $cfg = [IO.File]::ReadAllText($d045ConfigPath, [Text.Encoding]::UTF8) | ConvertFrom-Json
        if ($null -eq $cfg -or [string]$cfg.schema -cne "100b-d045-config-v1") { return $null }
        if ($cfg.enabled -ne $true) { $script:d045Latched = $true; return $null }
        return $cfg
    } catch {
        return $null
    }
}
function Test-D045Month([string]$Month, [datetime]$Day) {
    # A quarterly YYYYMM whose SQ (second Friday of that month) is still ahead of $Day.
    if ($Month -notmatch '^(20\d\d)(03|06|09|12)$') { return $false }
    $m = New-Object datetime ([int]$Matches[1]), ([int]$Matches[2]), 1
    $offset = (([int][DayOfWeek]::Friday - [int]$m.DayOfWeek) + 7) % 7
    return ($Day.Date -lt $m.AddDays($offset + 7))
}
function ConvertTo-D045Month($value) {
    # The month an RSS 限月 cell names (e.g. 202612, 2026/12, 26/12) as YYYYMM, else $null.
    if ($null -eq $value) { return $null }
    $digits = ([string]$value) -replace '[^0-9]', ''
    if ($digits.Length -ge 6 -and $digits.Substring(0, 2) -eq '20') { return $digits.Substring(0, 6) }
    if ($digits.Length -eq 4) { return '20' + $digits }
    return $null
}
# Fn RssFOPMarket rows read 限月 in column J and are kept only when it equals the
# configured month. TOPIX futures are not in the RssFOPCode product list. OWNER 2026-10-23 fix:
# "TOPX.FUT01.OS" is an RssIndexMarket (指標) code, so RssFOPMarket returned nothing and every
# row was MONTH_NOT_CONFIRMED. The 9-digit Osaka code is now built from the configured month
# (楽天証券 先物OPコード構成: 1, 6 = futures, year digit (2015 = 0, cycling) + month, 00, 05 =
# TOPIX), and the row is still kept only while its returned 限月 is the configured month.
function ConvertTo-JpxFutureCode([string]$Month, [string]$IndexDigits) {
    if ($Month -notmatch '^20\d{2}(0[1-9]|1[0-2])$' -or $IndexDigits -notmatch '^\d{2}$') { return $null }
    $yearDigit = ([int]$Month.Substring(0, 4) - 2015) % 10
    return ("16" + [string]$yearDigit + $Month.Substring(4, 2) + "00" + $IndexDigits)
}
$futIndexDefs = @(
    @{ Key = "N225MF"; Code = "N225MF";        Resolve = "RssFOPCode"; Name = "日経225ミニ";        Fn = "RssFOPMarket" },
    @{ Key = "TOPIX";  Code = "05";            Resolve = "JPX9";       Name = "TOPIX先物";          Fn = "RssFOPMarket" },
    @{ Key = "MOTF";   Code = "MOTF";          Resolve = "RssFOPCode"; Name = "グロース250先物";     Fn = "RssFOPMarket" },
    @{ Key = "N225";   Code = "N225";          Resolve = "";           Name = "日経225";            Fn = "RssIndexMarket" },
    @{ Key = "TOPX";   Code = "TOPX";          Resolve = "";           Name = "TOPIX";              Fn = "RssIndexMarket" },
    @{ Key = "MTHR";   Code = "MTHR";          Resolve = "";           Name = "東証グロース250指数";  Fn = "RssIndexMarket" },
    @{ Key = "TSGM";   Code = "TSGM";          Resolve = "";           Name = "東証グロース市場指数";  Fn = "RssIndexMarket" },
    # OWNER 2026-10-26 「ドル円を先物と同じように記録に足して」: USD/JPY through RssFXMarket (楽天
    # ms2rss_function.pdf 2026/9/19: 指標コード 186 USD/JPY, 取得項目 現在値(Bid)/(Ask), 現在値更新日時, 前日終値(Bid)).
    @{ Key = "USDJPY"; Code = "USD/JPY";       Resolve = "";           Name = "ドル円";             Fn = "RssFXMarket" },
    # OWNER 2026-11-19 「MS2でとれるから実施して」 (前夜の米国シート, to raise the analysis accuracy): US indices through RssIndexMarket,
    # codes from 楽天 MS2 RSS online help 取得項目・銘柄コード一覧 (海外株価指数・米国). Record only; MS2 RSS has no US single stocks.
    @{ Key = "SOX";    Code = "SOX";           Resolve = "";           Name = "SOX指数";            Fn = "RssIndexMarket" },
    @{ Key = "NQ100";  Code = "NQ100";         Resolve = "";           Name = "NASDAQ100";          Fn = "RssIndexMarket" },
    @{ Key = "SP500";  Code = "SP500";         Resolve = "";           Name = "S&P500";             Fn = "RssIndexMarket" },
    @{ Key = "DJIA";   Code = "DJIA";          Resolve = "";           Name = "NYダウ";             Fn = "RssIndexMarket" },
    @{ Key = "VIX";    Code = "VIX";           Resolve = "";           Name = "VIX指数";            Fn = "RssIndexMarket" },
    # OWNER 2026-11-20 「米国株がRSSで取れるか試して」: three trial rows for one US stock in three code forms through RssMarket. 楽天's FAQ says RSS
    # has no US stocks; these rows only record what RSS returns (a value, an error text or nothing) so it can be read once. Record only.
    @{ Key = "USTEST1"; Code = "NVDA";         Resolve = "";           Name = "米国株の試し NVDA";      Fn = "RssMarket" },
    @{ Key = "USTEST2"; Code = "NVDA.US";      Resolve = "";           Name = "米国株の試し NVDA.US";   Fn = "RssMarket" },
    @{ Key = "USTEST3"; Code = "NVDA.O";       Resolve = "";           Name = "米国株の試し NVDA.O";    Fn = "RssMarket" }
)
# Columns B..J read through the code in column A. Indexes have no 詳細時刻, VWAP, quotes,
# open interest or 限月 (empty columns); their 更新時刻 is HH:MM only.
$futItems = @("現在値","現在値詳細時刻","前日比率","出来高","出来高加重平均","最良売気配値1","最良買気配値1","建玉","限月")
$indexItems = @("現在値","更新時刻","前日比率","出来高","","","","","")
# FX: B 現在値(Bid), C 現在値更新日時 (YY/MM/DD HH:MM, minute), G ask, H bid, I 前日終値(Bid) (used for
# change_pct; open_interest stays empty), no volume / VWAP / 限月.
$fxItems = @("現在値(Bid)","現在値更新日時","","","","現在値(Ask)","現在値(Bid)","前日終値(Bid)","")
$futIndexSheet = $null
$futIndexReady = $false
$d045StartConfig = Get-D045Config
if ($null -eq $d045StartConfig) {
    Write-Host "[FUT_INDEX] OFF (no local D-045 config or switched off)" -ForegroundColor DarkGray
} else {
    try {
        try {
            $futIndexSheet = Invoke-ExcelCom -Label "先物指数シート確認" -Action { $book.Worksheets.Item("FUT_INDEX") }
        } catch {
            $futIndexSheet = $null
        }
        if ($null -eq $futIndexSheet) {
            # The saved workbook has no such sheet; it is added for this session only (Safe Stop
            # closes the workbook without saving).
            $futIndexSheet = Invoke-ExcelCom -Label "先物指数シート作成" -Action { $book.Worksheets.Add() }
            Invoke-ExcelCom -Label "先物指数シート命名" -Action { $futIndexSheet.Name = "FUT_INDEX" } | Out-Null
        }
        # OWNER 2026-10-26: the saved workbook already had a FUT_INDEX sheet, so the formulas were never
        # written again (the USD/JPY row stayed empty, TOPIX kept an old code). Every start now clears the
        # rows and writes the formulas from $futIndexDefs.
        if ($null -ne $futIndexSheet) {
            Invoke-ExcelCom -Label "先物指数シート消去" -Action { $futIndexSheet.Range("A2:J" + [string]($futIndexDefs.Count + 9)).ClearContents() } | Out-Null
            for ($i=0; $i -lt $futIndexDefs.Count; $i++) {
                $fiRow = $i + 2
                $fiDef = $futIndexDefs[$i]
                $fiItems = if ($fiDef.Fn -eq "RssFOPMarket") { $futItems } elseif ($fiDef.Fn -eq "RssFXMarket") { $fxItems } else { $indexItems }
                $fiMonth = [string]$d045StartConfig.contract_month.($fiDef.Key)
                if ($fiDef.Resolve -eq "RssFOPCode") {
                    if (-not (Test-D045Month $fiMonth (Get-Date))) { continue }   # no valid month: no formula, no data
                    $fiCodeFormula = '=RssFOPCode("' + [string]$fiDef.Code + '","' + $fiMonth + '")'
                    Invoke-ExcelCom -Label "先物限月コード設定" -Action { $futIndexSheet.Cells.Item($fiRow,1).FormulaLocal = [string]$fiCodeFormula } | Out-Null
                } elseif ($fiDef.Resolve -eq "JPX9") {
                    $fiJpxCode = ConvertTo-JpxFutureCode $fiMonth ([string]$fiDef.Code)
                    if (-not (Test-D045Month $fiMonth (Get-Date)) -or $null -eq $fiJpxCode) { continue }   # no valid month: no formula, no data
                    Invoke-ExcelCom -Label "先物限月コード設定" -Action { $futIndexSheet.Cells.Item($fiRow,1).Value2 = [string]$fiJpxCode } | Out-Null
                } else {
                    Invoke-ExcelCom -Label "先物指数コード設定" -Action { $futIndexSheet.Cells.Item($fiRow,1).Value2 = [string]$fiDef.Code } | Out-Null
                }
                for ($j=0; $j -lt $fiItems.Count; $j++) {
                    if ([string]::IsNullOrEmpty($fiItems[$j])) { continue }
                    $fiCol = $j + 2
                    $fiFormula = '=' + $fiDef.Fn + '(A' + [string]$fiRow + ',"' + [string]$fiItems[$j] + '")'
                    Invoke-ExcelCom -Label "先物指数RSS式設定" -Action { $futIndexSheet.Cells.Item($fiRow,$fiCol).FormulaLocal = [string]$fiFormula } | Out-Null
                }
            }
            Invoke-ExcelCom -Label "先物指数シート非表示" -Action { $futIndexSheet.Visible = 0 } | Out-Null
        }
        $futIndexReady = ($null -ne $futIndexSheet)
        Write-Host "[FUT_INDEX] READY (record only)" -ForegroundColor Green
    } catch {
        $futIndexSheet = $null
        $futIndexReady = $false
        Write-Host "[FUT_INDEX] WARN / UNAVAILABLE - Collector continues" -ForegroundColor DarkYellow
    }
}

# OWNER 2026-10-26 「ドル円の時刻は日付ごと読んで、今日の日付でなければ古い値として記録して」:
# the date of the FX 現在値更新日時 (YY/MM/DD HH:MM, YYYY/MM/DD HH:MM, or a date-time serial) as yyyy-MM-dd, else $null.
function Get-FxQuoteDate($value) {
    if ($null -eq $value) { return $null }
    if ($value -is [double]) {
        if ($value -lt 1) { return $null }   # a time without a date
        try { return [DateTime]::FromOADate($value).ToString("yyyy-MM-dd") } catch { return $null }
    }
    $text = ([string]$value).Trim()
    if ($text -match '^(\d{2}|\d{4})/(\d{1,2})/(\d{1,2})') {
        $y = [int]$Matches[1]; if ($y -lt 100) { $y += 2000 }
        try { return (New-Object datetime $y, ([int]$Matches[2]), ([int]$Matches[3])).ToString("yyyy-MM-dd") } catch { return $null }
    }
    return $null
}

# The source clock as text with its precision: futures 詳細時刻 to the second, index
# 更新時刻 to the minute. A minute clock is never padded into a fake second.
function ConvertTo-FutIndexClock($value, [string]$Precision) {
    if ($null -eq $value) { return $null }
    $clock = $null
    # a date and time serial (e.g. FX 現在値更新日時 read as a number) keeps its time of day
    if ($value -is [double] -and $value -ge 1) { $value = $value - [Math]::Floor($value) }
    if ($value -is [double] -and $value -ge 0 -and $value -lt 1) {
        $clock = [TimeSpan]::FromSeconds([Math]::Round($value * 86400)).ToString("hh\:mm\:ss")
    } else {
        $text = ([string]$value).Trim()
        if ($text -match '(\d{1,2}):(\d{2})(?::(\d{2}))?') {
            if ($Precision -eq "second" -and -not $Matches[3]) { return $null }   # no seconds given
            $clock = $Matches[1].PadLeft(2, '0') + ":" + $Matches[2] + $(if ($Matches[3]) { ":" + $Matches[3] } else { "" })
        }
    }
    if ($null -eq $clock) { return $null }
    if ($Precision -eq "minute") { return $clock.Substring(0, 5) }
    return $clock
}
# Lag of a same-day source clock behind the capture time, in seconds: exact for a second
# clock, a [min, max] range for a minute clock. A clock in the future (or before midnight
# of a night session) gives no lag.
function Get-FutIndexLag([datetime]$Now, [string]$Clock, [string]$Precision) {
    $none = @{ Exact = ""; Min = ""; Max = "" }
    if ([string]::IsNullOrEmpty($Clock)) { return $none }
    $fmt = if ($Precision -eq "minute") { "yyyy-MM-dd HH:mm" } else { "yyyy-MM-dd HH:mm:ss" }
    $at = [datetime]::ParseExact($Now.ToString("yyyy-MM-dd") + " " + $Clock, $fmt, [Globalization.CultureInfo]::InvariantCulture)
    if ($Precision -eq "minute") {
        $max = [Math]::Floor(($Now - $at).TotalSeconds)
        $min = $max - 59
        if ($max -lt 0) { return $none }
        return @{ Exact = ""; Min = [string][Math]::Max(0, $min); Max = [string]$max }
    }
    $lag = [Math]::Round(($Now - $at).TotalSeconds)
    if ($lag -lt 0) { return $none }
    return @{ Exact = [string]$lag; Min = [string]$lag; Max = [string]$lag }
}

# OWNER 2026-10-23 「Phase 2」 (SCALP8-SYSTEM-SPEC-001): up to 8 focus issues, each with its
# RssTickList (300 prints, with the volume of every print) and its 10-level board, read on the
# same 2-second cycle as the 100 stocks with ONE extra COM read, and saved to
# records/<day>/scalp8_ticks.csv, scalp8_board.csv and scalp8_diag.csv.
# Record only: nothing here feeds a signal, gate, freshness, Brain, voice, screen or order,
# and a failure suspends only this recorder (the Collector continues).
# Local switch and issues: scalp8_config.json next to this script (RuntimeDir, not in GitHub), e.g.
#   {"schema":"100b-scalp8-config-v1","enabled":true,"codes":["285A","6857","8035","9984"]}
# Missing or invalid file -> OFF. "enabled": false -> OFF and latched until the Collector restarts.
# The issues are fixed for the session (no intraday switching: a new formula loses prints).
# Phase 1 (2026-10-23, copy of the workbook): 8 issues read in about 6 ms, 2.0 s cycle.
$scalp8ConfigPath = Join-Path $PSScriptRoot "scalp8_config.json"
$scalp8Latched = $false
$scalp8MaxIssues = 8
$scalp8TickRows = 300
$scalp8TickFirstRow = 22   # RssTickList at row 20: header on row 21, prints from row 22 (newest first)
$scalp8BlockWidth = 6
function Test-Scalp8Code([string]$Code) {
    return ($Code -cmatch '^[0-9][0-9A-Z]{3}$')
}
function Get-Scalp8Config {
    if ($script:scalp8Latched) { return $null }
    try {
        if (-not (Test-Path -LiteralPath $scalp8ConfigPath -PathType Leaf)) { return $null }
        $cfg = [IO.File]::ReadAllText($scalp8ConfigPath, [Text.Encoding]::UTF8) | ConvertFrom-Json
        if ($null -eq $cfg -or [string]$cfg.schema -cne "100b-scalp8-config-v1") { return $null }
        if ($cfg.enabled -ne $true) { $script:scalp8Latched = $true; return $null }
        $codes = @($cfg.codes | ForEach-Object { ([string]$_).Trim().ToUpperInvariant() } | Where-Object { Test-Scalp8Code $_ } | Select-Object -Unique)
        if ($codes.Count -lt 1 -or $codes.Count -gt $script:scalp8MaxIssues) { return $null }
        return @{ Codes = $codes }
    } catch {
        return $null
    }
}
# Prints that are new since the previous read. RssTickList has no print id, so the newest part of
# the previous window is looked for inside the current one (same time, price and volume in the
# same order); everything above the match is new. Repeated identical prints are kept. When the
# previous window cannot be found at all, every print is returned and Gap is set (more than 300
# prints in 2 s, or a restart of the list).
function Get-Scalp8NewTicks($Previous, $Current) {
    $cur = if ($null -eq $Current) { @() } else { @($Current) }
    $prev = if ($null -eq $Previous) { @() } else { @($Previous) }
    if ($cur.Count -eq 0) { return @{ New = @(); Gap = $false } }
    if ($prev.Count -eq 0) { return @{ New = $cur; Gap = $false } }
    $probe = [Math]::Min(10, $prev.Count)
    for ($o = 0; $o -lt $cur.Count; $o++) {
        $m = [Math]::Min($probe, $cur.Count - $o)
        if ($m -lt [Math]::Min($probe, 3) -and $o -gt 0) { break }
        $same = $true
        for ($k = 0; $k -lt $m; $k++) {
            if ($cur[$o + $k] -cne $prev[$k]) { $same = $false; break }
        }
        if ($same) {
            if ($o -eq 0) { return @{ New = @(); Gap = $false } }
            return @{ New = @($cur[0..($o - 1)]); Gap = $false }
        }
    }
    return @{ New = $cur; Gap = $true }
}
# OWNER 2026-11-08: RssTickList has no print id, and many identical prints (same second, price and 100 shares) make the
# 10-print probe of Get-Scalp8NewTicks match too early and drop new prints. With the day's volume added since the previous
# read ($Delta), every offset whose first 30 prints (or the whole overlap) match the previous window is a candidate, and the
# one whose new prints add up to $Delta (or the nearest; a tie keeps the smaller) is used. Missing = $Delta - the new shares:
# above 0 means prints were lost (more than 300 since the last read, or the volume cell ran ahead of the list).
# Without a usable $Delta (first read, no volume, a lower volume) it is exactly Get-Scalp8NewTicks.
function Get-Scalp8NewTicksByVolume($Previous, $Current, $Volumes, $Delta) {
    # (not "$x = if ...": an if statement unrolls a one-item array into a string)
    $cur = @(); if ($null -ne $Current) { $cur = @($Current) }
    $prev = @(); if ($null -ne $Previous) { $prev = @($Previous) }
    if ($null -ne $Delta) { try { $Delta = [double]$Delta } catch { $Delta = $null } }
    if ($null -eq $Delta -or $Delta -lt 0 -or $prev.Count -eq 0 -or $cur.Count -eq 0) {
        $r = Get-Scalp8NewTicks $Previous $Current
        return @{ New = @($r.New); Gap = [bool]$r.Gap; Missing = $null; Candidates = 0 }
    }
    $vols = @($Volumes)
    $prefix = New-Object double[] ($cur.Count + 1)
    for ($i = 0; $i -lt $cur.Count; $i++) { $prefix[$i + 1] = $prefix[$i] + [double]$vols[$i] }
    $probe = [Math]::Min(30, $prev.Count)
    $best = -1
    $bestErr = [double]::MaxValue
    $n = 0
    for ($o = 0; $o -lt $cur.Count; $o++) {
        $m = [Math]::Min($probe, $cur.Count - $o)
        if ($m -lt [Math]::Min($probe, 3) -and $o -gt 0) { break }
        $same = $true
        for ($k = 0; $k -lt $m; $k++) {
            if ($cur[$o + $k] -cne $prev[$k]) { $same = $false; break }
        }
        if (-not $same) { continue }
        $n++
        $err = [Math]::Abs($prefix[$o] - [double]$Delta)
        if ($err -lt $bestErr) { $best = $o; $bestErr = $err }
        if ($err -eq 0) { break }
    }
    if ($best -lt 0) {
        $miss = [double]$Delta - $prefix[$cur.Count]
        return @{ New = $cur; Gap = $true; Missing = $(if ($miss -gt 0) { $miss } else { 0.0 }); Candidates = 0 }
    }
    $new = if ($best -eq 0) { @() } else { @($cur[0..($best - 1)]) }
    return @{ New = $new; Gap = $false; Missing = ([double]$Delta - $prefix[$best]); Candidates = $n }
}
# Which side took the print, judged against the best quotes of the same read (an estimate).
function Get-Scalp8Side([double]$Price, $Bid, $Ask) {
    if ($Ask -is [double] -and $Ask -gt 0 -and $Price -ge $Ask) { return "BUY" }
    if ($Bid -is [double] -and $Bid -gt 0 -and $Price -le $Bid) { return "SELL" }
    return "MID"
}
# OWNER 2026-11-02 「SCALP8の8銘柄で、下で大口が吸収している時に音声で知らせて。約定で確かめた時だけ、1銘柄5分に1回、
# 未検証と言って、鳴った時刻は記録して」: judged only from the SCALP8 prints (executions with size), never from board
# quantities (those can be cancelled). In the last 60 s of prints: the volume sold into the bid (side SELL) is at least
# $Scalp8AbsorbRatio x the stock's median volume per minute so far today (10+ finished minutes), and the last print is
# still at or above the best bid at the start of those 60 s (the selling was absorbed, the price did not give way).
# 9:05-11:25 and 12:35-15:15 only. One voice per stock per 5 minutes. Every voice is logged (records/<day>/absorb_voice.csv).
# Research only: on 10/23-11/2 the same shape came 7 times and the price did not go up afterwards (absorb_below_test.py).
# OWNER 2026-11-02 「直近60秒に新しい約定がある時だけ判断して、同じ約定で2回鳴らさないように」: judged only after new prints
# came in since the last check and the newest print is within 60 s of now; the prints of a voice are never counted again.
# OWNER 2026-11-02 (Cursor's review): 1) a "gap" read (the previous window not found) re-lists prints already fed.
# OWNER 2026-11-02 「歩み値の突き合わせに失敗した回（gap）の約定は数えないように」: no print of a gap read is counted. 2) prints inside the 5-minute quiet time are marked used, so a big
# selling held back by the quiet time can never ring later. 3) the read's quotes are the quotes at the read, not at each print: a
# SELL above the previous print (or a BUY below it) is counted as unknown (tick rule), and "the price did not give way" compares
# the last print with the first print of the window (exchange prices), not with a quote.
$Scalp8AbsorbRatio = 4.0
$script:s8Absorb = @{}
function Add-Scalp8AbsorbPrint($State, [int]$Sec, [double]$Price, [double]$Vol, [string]$Side, $Bid, [bool]$Gap = $false) {
    if ($Gap) { return }
    $b = 0.0
    if ($null -ne $Bid -and "$Bid" -ne "") { try { $b = [double]$Bid } catch { $b = 0.0 } }
    if ($State.LastPrice -gt 0 -and (($Side -eq "SELL" -and $Price -gt $State.LastPrice) -or ($Side -eq "BUY" -and $Price -lt $State.LastPrice))) { $Side = "MID" }
    $State.LastPrice = $Price
    $State.Seq++
    $State.Fresh = $true
    [void]$State.Prints.Add([pscustomobject]@{ Seq = $State.Seq; Sec = $Sec; Price = $Price; Vol = $Vol; Side = $Side; Bid = $b })
    $m = [int][Math]::Floor($Sec / 60)
    if ($State.Minutes.ContainsKey($m)) { $State.Minutes[$m] += $Vol } else { $State.Minutes[$m] = $Vol }
    while ($State.Prints.Count -gt 0 -and $State.Prints[0].Sec -lt $Sec - 180) { $State.Prints.RemoveAt(0) }
}
function Get-Scalp8AbsorbHit($State, [int]$NowSec, [double]$Ratio) {
    if ($State.Prints.Count -eq 0 -or -not $State.Fresh) { return $null }
    $State.Fresh = $false
    $inSession = (($NowSec -ge 32700 -and $NowSec -le 41100) -or ($NowSec -ge 45300 -and $NowSec -le 54900))   # 9:05-11:25, 12:35-15:15
    if (-not $inSession) { return $null }
    if ($NowSec - $State.LastVoiceSec -lt 300) { $State.UsedSeq = $State.Prints[$State.Prints.Count - 1].Seq; return $null }
    $latest = $State.Prints[$State.Prints.Count - 1].Sec
    if ($latest -lt $NowSec - 60) { return $null }
    $win = @($State.Prints | Where-Object { $_.Sec -gt $latest - 60 -and $_.Seq -gt $State.UsedSeq })
    if ($win.Count -eq 0) { return $null }
    $cur = [int][Math]::Floor($latest / 60)
    $done = @($State.Minutes.Keys | Where-Object { $_ -lt $cur } | ForEach-Object { [double]$State.Minutes[$_] } | Sort-Object)
    if ($done.Count -lt 10) { return $null }
    $base = if ($done.Count % 2) { $done[[int](($done.Count - 1) / 2)] } else { ($done[$done.Count / 2 - 1] + $done[$done.Count / 2]) / 2 }
    if ($base -le 0) { return $null }
    $sold = 0.0
    foreach ($x in $win) { if ($x.Side -eq "SELL") { $sold += $x.Vol } }
    $start = $win[0].Price
    $last = $win[$win.Count - 1].Price
    if ($sold -lt $Ratio * $base -or $last -lt $start) { return $null }
    $State.LastVoiceSec = $NowSec
    $State.UsedSeq = $win[$win.Count - 1].Seq
    return [pscustomobject]@{ Sold = $sold; Base = $base; X = [Math]::Round($sold / $base, 1); Start = $start; Last = $last }
}
$scalp8Sheet = $null
$scalp8Ready = $false
$scalp8Codes = @()
$scalp8PrevKeys = @{}
$scalp8PrevBoard = @{}
# OWNER 2026-11-08 「歩み値と板の直しを、1周の内訳の記録・SCALP8を2秒おき・出来高での突き合わせの3つで1つの版にして」:
# the day's volume of each issue (RssMarket 出来高, row 2 of its block) is read in the same single read; the volume added
# since the previous read decides where the previous window sits in the new one (see Get-Scalp8NewTicksByVolume).
$scalp8PrevVolume = @{}
# SCALP8 is also read while the loop waits, so its prints and boards come about every 2 s (the read takes about 8 ms).
$Scalp8ReadEveryMs = 2000
$scalp8LastReadAt = [datetime]::MinValue
$scalp8Seq = 0
# OWNER 2026-10-27 「SCALP8の直し」: on 10/26 every start stopped the recorder after one READ FAILED and it stayed off
# all day without a reason. Now the reason is written to records/<day>/scalp8_errors.csv and the read is tried again
# after 10, 20, 40 ... seconds (at most 5 minutes) with the same sheet; only the local off switch stops it for good.
$scalp8FailCount = 0
$scalp8RetryAt = [datetime]::MinValue
# OWNER 2026-10-27: at the 18:36 start the setup itself failed ("UNAVAILABLE") and nothing said why. The setup is
# now a function: a failure keeps its reason and the cycle tries the setup again.
# OWNER 2026-10-27 「SCALP8の準備やり直しは…1回の待ちを短く8:50から上限ありにして」: a retry from the cycle waits for
# Excel at most about 2 s per call (8 tries of 250 ms instead of 240), runs only from 08:50, every 30 s, at most 10 times
# a run, so it never holds up the 100-stock collection for long.
$scalp8SetupError = $null
$scalp8SetupTries = 0
# OWNER 2026-11-17 「SCALP8の起動時の準備が失敗する原因を調べて…失敗した時に、止まった行番号も残るようにする」: every SCALP8
# failure (setup and read) carries the step it was in, the script line number and that line's text, so the next failure
# shows where it stopped. The first setup failure at start is also written to records/<day>/scalp8_errors.csv.
$script:scalp8Step = ""
function Get-Scalp8FailWhere($ErrorRecord) {
    try {
        $inv = $ErrorRecord.InvocationInfo
        $lineText = if ($null -ne $inv) { ([string]$inv.Line).Trim() } else { "" }
        if ($lineText.Length -gt 90) { $lineText = $lineText.Substring(0, 90) }
        $where = " @step=" + [string]$script:scalp8Step + " line=" + $(if ($null -ne $inv) { [string]$inv.ScriptLineNumber } else { "?" }) + " code=" + $lineText
        return ($where -replace '[\r\n,"]', ' ')
    } catch {
        return " @where=unknown"
    }
}
$scalp8SetupRetryAt = [datetime]::MinValue
function Initialize-Scalp8([int]$Retries = 240) {
    $script:scalp8SetupTries++
    try {
        $script:scalp8Step = "config"
        $codes = @($script:scalp8StartConfig.Codes)
        $sheet = $null
        $script:scalp8Step = "find-sheet"
        if ($null -eq $book) { throw "SCALP8_BOOK_NULL" }
        try {
            $sheet = Invoke-ExcelCom -Retries $Retries -Label "SCALP8シート確認" -Action { $book.Worksheets.Item("SCALP8") }
        } catch {
            $sheet = $null
        }
        if ($null -eq $sheet) {
            # Added for this session only (Safe Stop closes the workbook without saving).
            $script:scalp8Step = "add-sheet"
            $sheet = Invoke-ExcelCom -Retries $Retries -Label "SCALP8シート作成" -Action { $book.Worksheets.Add() }
            if ($null -eq $sheet) { throw "SCALP8_ADD_RETURNED_NULL" }
            $script:scalp8Step = "name-sheet"
            Invoke-ExcelCom -Retries $Retries -Label "SCALP8シート命名" -Action { $sheet.Name = "SCALP8" } | Out-Null
        }
        for ($i = 0; $i -lt $codes.Count; $i++) {
            $script:scalp8Step = "formulas-" + [string]$codes[$i]
            $s8Col = 1 + $scalp8BlockWidth * $i
            $s8Sym = [string]$codes[$i] + ".T"
            Invoke-ExcelCom -Retries $Retries -Label "SCALP8コード設定" -Action { $sheet.Cells.Item(1, $s8Col).Value2 = $s8Sym } | Out-Null
            for ($lv = 1; $lv -le 10; $lv++) {
                $s8Items = @(("最良売気配値" + $lv), ("最良売気配数量" + $lv), ("最良買気配値" + $lv), ("最良買気配数量" + $lv))
                for ($j = 0; $j -lt 4; $j++) {
                    $s8Formula = '=RssMarket("' + $s8Sym + '","' + $s8Items[$j] + '")'
                    Invoke-ExcelCom -Retries $Retries -Label "SCALP8板式設定" -Action { $sheet.Cells.Item(2 + $lv, $s8Col + $j).FormulaLocal = [string]$s8Formula } | Out-Null
                }
            }
            $s8VolFormula = '=RssMarket("' + $s8Sym + '","出来高")'
            Invoke-ExcelCom -Retries $Retries -Label "SCALP8出来高式設定" -Action { $sheet.Cells.Item(2, $s8Col).FormulaLocal = [string]$s8VolFormula } | Out-Null
            $s8TickFormula = '=RssTickList(,"' + $s8Sym + '",' + [string]$scalp8TickRows + ')'
            Invoke-ExcelCom -Retries $Retries -Label "SCALP8歩み値式設定" -Action { $sheet.Cells.Item(20, $s8Col).FormulaLocal = [string]$s8TickFormula } | Out-Null
        }
        $script:scalp8Step = "hide-sheet"
        Invoke-ExcelCom -Retries $Retries -Label "SCALP8シート非表示" -Action { $sheet.Visible = 0 } | Out-Null
        $script:scalp8Codes = $codes
        $script:scalp8Sheet = $sheet
        $script:scalp8Ready = $true
        $script:scalp8SetupError = $null
        Write-Host ("[SCALP8] READY (record only) " + ($codes -join ",")) -ForegroundColor Green
    } catch {
        $script:scalp8Sheet = $null
        $script:scalp8Ready = $false
        $reason = (([string]$_.Exception.GetType().Name) + ": " + ([string]$_.Exception.Message)) -replace '[\r\n,"]', ' '
        if ($reason.Length -gt 200) { $reason = $reason.Substring(0, 200) }
        $reason = $reason + (Get-Scalp8FailWhere $_)
        $script:scalp8SetupError = $reason
        if ($script:scalp8SetupTries -eq 1) {   # the start's own failure: written too (the retries already write theirs)
            try {
                $s8StartDir = Join-Path (Join-Path $PSScriptRoot "records") (Get-Date).ToString("yyyy-MM-dd")
                if (Test-Path -LiteralPath $s8StartDir -PathType Container) {
                    $s8StartCsv = Join-Path $s8StartDir "scalp8_errors.csv"
                    Ensure-Csv $s8StartCsv "captured_at,fail_count,retry_after_s,reason"
                    Add-RecordLines $s8StartCsv @(((Get-Date).ToString("yyyy-MM-dd HH:mm:ss.fff") + ",setup0-start,30," + $reason))
                }
            } catch { }
        }
        $script:scalp8SetupRetryAt = (Get-Date).AddSeconds(30)
        Write-Host "[SCALP8] WARN / UNAVAILABLE - Collector continues" -ForegroundColor DarkYellow
        Write-Host ("[SCALP8] setup retry in 30s from 08:50 (" + [string]$script:scalp8SetupTries + "/10): " + $reason) -ForegroundColor DarkYellow
    }
}
$scalp8StartConfig = Get-Scalp8Config
if ($null -eq $scalp8StartConfig) {
    Write-Host "[SCALP8] OFF (no local scalp8 config or switched off)" -ForegroundColor DarkGray
} else {
    Initialize-Scalp8
}

# OWNER 2026-12-15 「テーマ別のヒートマップ…監視100の外の銘柄は、まず今のExcelの中で値段が取れるか…別のExcelは立ち上げない」:
# one extra hidden sheet THEME_OUT in the SAME workbook for the theme stocks outside the 100 (at most 120; 5 RssMarket items each),
# written to RuntimeDir\theme_outside_v1.json for the heatmap tab. Display only: nothing here feeds a signal, gate, freshness, Brain,
# voice or order, and the sheet of the 100 is not touched.
# It runs only in the wait at the end of the loop (all decisions and voices of the loop are done), with short Excel waits.
# OWNER 2026-12-15 「安全装置を、始める前の1周の速さを基準にして、1.5倍以上遅くなったら止める…読み取り1回の時間も測って1.5秒を2回続けて超えたら止める」
# (audit of f575ad8, B1): first the middle of 20 busy times WITHOUT the extra formulas is kept as the baseline, then the formulas go in (10 rows a
# pass), then one range read every 15 s. It clears its formulas and stays off until the Collector restarts when
#   - the middle of the last 20 busy times is 1.5 times the baseline or more,
#   - two Excel steps in a row took over 1.5 s, or one took over 3 s, or
#   - 5 steps failed.
# The baseline is taken from 09:10 (12:35 after lunch): the loop is slower in the session than before the open on every day, so a baseline from
# 08:50 would stop it on an ordinary morning. The time of each Excel step is kept in collector_timing.csv (theme_out=ms), the events in
# records/<day>/theme_outside_guard.csv. The screen shows the delayed prices whenever this is off.
# Local switch: theme_outside_config.json next to this script, {"schema":"100b-theme-outside-config-v1","enabled":true}. Missing -> OFF.
$script:themeOut = @{ State = 'WAIT'; Sheet = $null; Codes = @(); Next = 0; Fails = 0; RetryAt = [datetime]::MinValue; ReadAt = [datetime]::MinValue
    RecordAt = [datetime]::MinValue; Busy = (New-Object System.Collections.Generic.List[double]); Reason = ''
    Baseline = 0.0; SlowSteps = 0; Touched = $false; StepMs = $null; Named = $false; Dirty = $false; Looked = $false; Day = ''; NotToday = @{} }
$themeOutMax = 120
$themeOutLoops = 20
$themeOutSlowRatio = 1.5
$themeOutStepMs = 1500
$themeOutStepHardMs = 3000
function Get-ThemeOutMedian($Values) {
    $v = @($Values | Sort-Object)
    if ($v.Count -lt 1) { return 0.0 }
    $h = [int][Math]::Floor($v.Count / 2)
    if ($v.Count % 2 -eq 1) { return [double]$v[$h] }
    return ([double]$v[$h - 1] + [double]$v[$h]) / 2
}
function Test-ThemeOutBaselineTime([string]$Hm) {
    return (($Hm -ge "09:10" -and $Hm -lt "11:29") -or ($Hm -ge "12:35" -and $Hm -lt "15:20"))
}
function Get-ThemeOutSlowReason($O) {
    # the two speed guards; '' while both are fine
    if ([double]$O.StepMs -gt $themeOutStepHardMs) { return ("STEP_SLOW " + [string][int]$O.StepMs + "ms") }
    if ($O.SlowSteps -ge 2) { return ("STEP_SLOW_TWICE " + [string][int]$O.StepMs + "ms") }
    if ($O.Baseline -gt 0 -and $O.Busy.Count -ge $themeOutLoops) {
        $m = Get-ThemeOutMedian $O.Busy
        if ($m -ge $O.Baseline * $themeOutSlowRatio) { return ("COLLECTOR_SLOW " + [string][int]$m + "ms baseline " + [string][int]$O.Baseline + "ms") }
    }
    return ''
}
function Add-ThemeOutStepTime($O, [double]$Ms) {
    # only a step that touched Excel counts; a pass with nothing to do does not break the row
    $O.StepMs = $Ms
    if ($Ms -gt $themeOutStepMs) { $O.SlowSteps++ } else { $O.SlowSteps = 0 }
}
function Write-ThemeOutEvent([string]$DayDir, [datetime]$Now, [string]$Name) {
    try {
        $csv = Join-Path $DayDir "theme_outside_guard.csv"
        Ensure-Csv $csv "captured_at,event,baseline_ms,recent_median_ms,step_ms,codes,reason"
        $o = $script:themeOut
        Add-RecordLines $csv @((@($Now.ToString("yyyy-MM-dd HH:mm:ss"), $Name, [string][int]$o.Baseline, [string][int](Get-ThemeOutMedian $o.Busy), $(if ($null -eq $o.StepMs) { "" } else { [string][int]$o.StepMs }), [string]@($o.Codes).Count, [string]$o.Reason) -join ","))
    } catch { }
}
$themeOutItems = @("現在値", "現在値詳細時刻", "前日終値", "出来高", "出来高加重平均")
function Test-ThemeOutEnabled([string]$Dir) {
    try {
        $f = Join-Path $Dir "theme_outside_config.json"
        if (-not (Test-Path -LiteralPath $f -PathType Leaf)) { return $false }
        $cfg = [IO.File]::ReadAllText($f, [Text.Encoding]::UTF8) | ConvertFrom-Json
        return ($null -ne $cfg -and [string]$cfg.schema -ceq "100b-theme-outside-config-v1" -and $cfg.enabled -eq $true)
    } catch { return $false }
}
function Get-ThemeOutCodes([string]$Dir, [string]$Today) {
    # the stocks outside the 100 of today's theme_heatmap_v1.json; another day's file or a bad flag gives none
    try {
        $v = [IO.File]::ReadAllText((Join-Path $Dir "theme_heatmap_v1.json"), [Text.Encoding]::UTF8) | ConvertFrom-Json
        if ([string]$v.schema_version -cne "100b-v10-theme-heatmap-v1" -or $v.real_submit_allowed -ne $false -or [string]$v.day -cne $Today) { return @() }
        return @($v.stocks.PSObject.Properties | Where-Object { $_.Value.in100 -eq $false -and (Test-Scalp8Code ([string]$_.Name)) } | ForEach-Object { [string]$_.Name } | Select-Object -First $themeOutMax)
    } catch { return @() }
}
function New-ThemeOutFormulas([string[]]$Codes) {
    $cells = New-Object 'object[,]' $Codes.Count, 6
    for ($r = 0; $r -lt $Codes.Count; $r++) {
        $cells[$r, 0] = $Codes[$r] + ".T"
        for ($c = 0; $c -lt 5; $c++) { $cells[$r, ($c + 1)] = '=RssMarket("' + $Codes[$r] + '.T","' + $themeOutItems[$c] + '")' }
    }
    return , $cells
}
function ConvertTo-ThemeOutQuotes($Data, [string[]]$Codes, [datetime]$At) {
    # A quote without a date can be yesterday's (before the open, an issue without a trade, a holiday): its own time must be 09:00 or later and not
    # after now, and a time once seen as "after now" stays refused until it changes.
    $refused = $script:themeOut.NotToday
    # Value2 is 1-based; an Excel error comes as a negative integer and a waiting cell as text: only a price above 0 in its own row counts
    $quotes = [ordered]@{}
    if ($null -eq $Data) { throw "THEME_OUT_EMPTY_READ" }
    if (-not ($Data -is [array]) -or $Data.Rank -ne 2) {
        # one row can come back as a flat list: put it into the same 1-based block
        $flat = @($Data)
        $block = [Array]::CreateInstance([object], [int[]]@(1, 6), [int[]]@(1, 1))
        for ($k = 0; $k -lt 6 -and $k -lt $flat.Count; $k++) { $block.SetValue($flat[$k], 1, ($k + 1)) }
        $Data = $block
    }
    for ($i = 0; $i -lt $Codes.Count -and $i -lt $Data.GetLength(0); $i++) {
        if ([string]$Data[($i + 1), 1] -cne ($Codes[$i] + ".T")) { continue }
        $n = @($null, $null, $null, $null)
        $cols = @(2, 4, 5, 6)
        for ($k = 0; $k -lt 4; $k++) {
            $x = 0.0
            $col = $cols[$k]
            $cellText = [string]$Data[($i + 1), $col]
            if ([double]::TryParse($cellText, [ref]$x) -and $x -gt 0) { $n[$k] = $x }
        }
        if ($null -eq $n[0]) { continue }
        $clock = Get-TimeText $Data[($i + 1), 3]
        if ($clock -lt "09:00:00" -or -not (Test-QuoteFromToday $clock $At.TimeOfDay)) { $refused[$Codes[$i]] = $clock; continue }
        if ($refused.ContainsKey($Codes[$i])) {
            if ($refused[$Codes[$i]] -ceq $clock) { continue }
            $refused.Remove($Codes[$i])
        }
        $quotes[$Codes[$i]] = [ordered]@{ price = $n[0]; prev = $n[1]; volume = $n[2]; vwap = $n[3]; time = $clock }
    }
    return $quotes
}
function Write-ThemeOutFile([string]$Dir, [datetime]$Now, [string]$State, $Quotes) {
    $text = ([ordered]@{ schema_version = "100b-v10-theme-outside-v1"; real_submit_allowed = $false; trade_instruction = $false; day = $Now.ToString("yyyy-MM-dd");
        read_at = $Now.ToString("yyyy-MM-ddTHH:mm:ss+09:00"); state = $State; reason = [string]$script:themeOut.Reason;
        baseline_ms = [int]$script:themeOut.Baseline; step_ms = $(if ($null -eq $script:themeOut.StepMs) { $null } else { [int]$script:themeOut.StepMs }); quotes = $Quotes }) | ConvertTo-Json -Compress -Depth 4
    Write-AtomicUtf8 (Join-Path $Dir "theme_outside_v1.json") $text
}
function Clear-ThemeOutSheet {
    # Excel can refuse while it is busy: the formulas then stay, so this is asked again every minute until it worked
    $o = $script:themeOut
    if ($null -eq $o.Sheet -or -not $o.Dirty) { return }
    try {
        Invoke-ExcelCom -Retries 4 -Label "テーマ外シート片付け" -Action { $script:themeOut.Sheet.Range("A1:F" + [string]$themeOutMax).ClearContents() } | Out-Null
        $o.Dirty = $false
    } catch { $o.RetryAt = (Get-Date).AddSeconds(60) }
}
function Find-ThemeOutSheet {
    # the sheet an earlier Collector left in this workbook, if any; its old formulas go out
    $o = $script:themeOut
    if ($null -eq $o.Sheet) {
        try { $o.Sheet = Invoke-ExcelCom -Retries 2 -Label "テーマ外シート確認" -Action { $book.Worksheets.Item("THEME_OUT") } }
        catch {
            # a busy Excel is not "no such sheet": ask again later instead of adding a second one
            if (Test-ExcelComBusyCode (Get-ExcelComErrorCode $_)) { throw }
            $o.Sheet = $null
        }
        $o.Named = ($null -ne $o.Sheet)
        $o.Dirty = $o.Named
    }
    if ($o.Dirty) {
        Invoke-ExcelCom -Retries 4 -Label "テーマ外シート空に" -Action { $script:themeOut.Sheet.Range("A1:F" + [string]$themeOutMax).ClearContents() } | Out-Null
        $o.Dirty = $false
    }
}
function Stop-ThemeOutside([string]$Dir, [string]$DayDir, [datetime]$Now, [string]$Reason) {
    $script:themeOut.State = 'OFF'
    $script:themeOut.Reason = ($Reason -replace '[\r\n,"]', ' ')
    Write-Host ("[THEME_OUT] OFF - " + $script:themeOut.Reason) -ForegroundColor DarkYellow
    Clear-ThemeOutSheet
    try { Write-ThemeOutFile $Dir $Now 'STOPPED' ([ordered]@{}) } catch { }
    Write-ThemeOutEvent $DayDir $Now 'STOPPED'
}
function Invoke-ThemeOutsideStep([string]$Dir, [string]$DayDir, [double]$LoopBusyMs) {
    # one pass: does at most one Excel step, times it, then asks the guards
    $o = $script:themeOut
    $o.StepMs = $null
    $o.Touched = $false
    $watch = [Diagnostics.Stopwatch]::StartNew()
    if ($o.State -eq 'OFF') {
        if ($o.Dirty -and (Get-Date) -ge $o.RetryAt) { Clear-ThemeOutSheet; $o.StepMs = $watch.ElapsedMilliseconds }
        return
    }
    Invoke-ThemeOutsideWork $Dir $DayDir $LoopBusyMs
    if ($o.Touched) { Add-ThemeOutStepTime $o $watch.ElapsedMilliseconds }
    if ($o.State -eq 'OFF') { return }
    $why = Get-ThemeOutSlowReason $o
    if ($why -ne '') { Stop-ThemeOutside $Dir $DayDir (Get-Date) $why }
}
function Invoke-ThemeOutsideWork([string]$Dir, [string]$DayDir, [double]$LoopBusyMs) {
    $o = $script:themeOut
    $at = Get-Date
    $hm = $at.ToString("HH:mm")
    if ($at.DayOfWeek -in @([DayOfWeek]::Saturday, [DayOfWeek]::Sunday) -or $hm -lt "08:50" -or $hm -gt "15:40") { return }
    if ($o.State -ne 'WAIT' -and $o.Day -ne $at.ToString("yyyy-MM-dd")) { $o.State = 'WAIT'; $o.NotToday = @{}; $o.RetryAt = [datetime]::MinValue }   # a Collector left on overnight takes the new day's list
    # every loop's busy time after the formulas began to go in is watched, also while a failed step waits for its retry
    if ($o.State -eq 'SETUP' -or $o.State -eq 'READY') {
        $o.Busy.Add($LoopBusyMs)
        if ($o.Busy.Count -gt $themeOutLoops) { $o.Busy.RemoveAt(0) }
    }
    if ($at -lt $o.RetryAt) { return }
    try {
        if ($o.State -eq 'WAIT') {
            if (-not (Test-ThemeOutBaselineTime $hm)) { return }
            if (-not (Test-ThemeOutEnabled $Dir)) {
                $o.RetryAt = $at.AddSeconds(60)
                if (-not $o.Looked) { $o.Touched = $true; Find-ThemeOutSheet; $o.Looked = $true; $o.Fails = 0 }
                return
            }
            $codes = @(Get-ThemeOutCodes $Dir $at.ToString("yyyy-MM-dd"))
            if ($codes.Count -lt 1) { $o.RetryAt = $at.AddSeconds(60); return }
            # a Collector restarted on a live workbook finds its old formulas: they go out before the baseline is taken
            $o.Touched = $true
            Find-ThemeOutSheet
            $o.Codes = $codes; $o.Day = $at.ToString("yyyy-MM-dd"); $o.Baseline = 0.0; $o.Busy.Clear(); $o.Fails = 0; $o.State = 'BASELINE'
            return
        }
        if ($o.State -eq 'BASELINE') {
            if (-not (Test-ThemeOutBaselineTime $hm)) { $o.Busy.Clear(); return }
            $o.Busy.Add($LoopBusyMs)
            if ($o.Busy.Count -lt $themeOutLoops) { return }
            $o.Touched = $true
            if ($null -eq $o.Sheet) {
                # Added for this session only (Safe Stop closes the workbook without saving).
                $sheet = Invoke-ExcelCom -Retries 4 -Label "テーマ外シート作成" -Action { $book.Worksheets.Add() }
                if ($null -eq $sheet) { throw "THEME_OUT_ADD_RETURNED_NULL" }
                $o.Sheet = $sheet                      # kept at once: when the naming fails the next try names this same sheet
            }
            if (-not $o.Named) {
                Invoke-ExcelCom -Retries 4 -Label "テーマ外シート命名" -Action { $o.Sheet.Name = "THEME_OUT" } | Out-Null
                $o.Named = $true
            }
            Invoke-ExcelCom -Retries 4 -Label "テーマ外シート非表示" -Action { $o.Sheet.Visible = 0 } | Out-Null
            $o.Baseline = Get-ThemeOutMedian $o.Busy
            $o.Busy.Clear(); $o.Next = 0; $o.State = 'SETUP'
            Write-ThemeOutEvent $DayDir $at 'BASELINE'
            return
        }
        if ($o.State -eq 'SETUP') {
            $o.Touched = $true
            $o.Dirty = $true
            $part = @($o.Codes | Select-Object -Skip $o.Next -First 10)
            $cells = New-ThemeOutFormulas $part
            $address = "A" + [string]($o.Next + 1) + ":F" + [string]($o.Next + $part.Count)
            Invoke-ExcelCom -Retries 4 -Label "テーマ外の式設定" -Action { $o.Sheet.Range($address).FormulaLocal = $cells } | Out-Null
            $o.Next += $part.Count
            if ($o.Next -ge $o.Codes.Count) {
                $o.State = 'READY'
                Write-ThemeOutEvent $DayDir $at 'READY'
                Write-Host ("[THEME_OUT] READY (display only) " + [string]$o.Codes.Count) -ForegroundColor Green
            }
            return
        }
        if (($at - $o.ReadAt).TotalSeconds -lt 15) { return }
        if (-not (Test-ThemeOutEnabled $Dir)) { Stop-ThemeOutside $Dir $DayDir $at "SWITCHED_OFF"; return }
        $o.ReadAt = $at
        $o.Touched = $true
        # at least two rows, so one stock also comes back as a block
        $address = "A1:F" + [string]([Math]::Max(2, $o.Codes.Count))
        $packet = Invoke-ExcelCom -Retries 2 -Label "テーマ外の値取得" -Action { [pscustomobject]@{ Data = $o.Sheet.Range($address).Value2 } }
        $quotes = ConvertTo-ThemeOutQuotes $packet.Data $o.Codes $at
        Write-ThemeOutFile $Dir $at 'READY' $quotes
        $o.Fails = 0
        if (($at - $o.RecordAt).TotalSeconds -ge 60 -and $hm -ge "09:00" -and $hm -le "15:30" -and $quotes.Count -gt 0) {
            $o.RecordAt = $at
            $csv = Join-Path $DayDir "theme_outside.csv"
            Ensure-Csv $csv "captured_at,code,price,prev_close,volume,vwap,quote_time"
            $stamp = $at.ToString("yyyy-MM-dd HH:mm:ss")
            Add-RecordLines $csv @($quotes.Keys | ForEach-Object { $q = $quotes[$_]; (@($stamp, $_, $q.price, $q.prev, $q.volume, $q.vwap, $q.time) | ForEach-Object { ([string]$_) -replace '[\r\n,"]', ' ' }) -join "," })
        }
    } catch {
        $o.Fails++
        $o.RetryAt = (Get-Date).AddSeconds(30)
        $why = [string]$_.Exception.Message
        Write-Host ("[THEME_OUT] WARN " + [string]$o.Fails + " " + $o.State + ": " + $why) -ForegroundColor DarkYellow
        if ($o.Fails -ge 5) { Stop-ThemeOutside $Dir $DayDir (Get-Date) ("FAILED_" + $o.State + " " + $why.Substring(0, [Math]::Min(120, $why.Length))) }
    }
}

# OWNER 2026-10-23 夜 「コントロールに保有株をカード表示追加、場中、売買したら保有中」「両方 ただし分けて表示」:
# the OWNER's real holdings are read with the RSS list functions that only READ the account
# (RssMarginPositionList = 信用建玉一覧, RssPositionList = 現物保有一覧, RssExecutionList = 約定一覧 for the
# open time and today's closed trades; 楽天 MS2 RSS 関数一覧) into
# RuntimeDir\real_positions_v1.json for the CONTROL tab of this PC only. Display only: no order
# function is written or called, the file is not published (not in the public feed, GitHub, the
# Brain or any AI), and a failure stops only this reader.
# Local switch: real_positions_config.json next to this script,
#   {"schema":"100b-real-positions-config-v1","enabled":true}
# Missing or invalid file -> OFF. "enabled": false -> OFF and latched until the Collector restarts.
$realPosConfigPath = Join-Path $PSScriptRoot "real_positions_config.json"
$realPosFile = Join-Path $PSScriptRoot "real_positions_v1.json"
$realPosLatched = $false
$realPosEvery = 5            # loops between reads (about 6 to 10 s)
$stopLossVoiceAt = [datetime]::MinValue
$script:lastSpeakOk = $null
$script:lastSpeakItem = $null
$script:guardErrorSince = $null
$script:guardErrorVoiceAt = [datetime]::MinValue
$realPosRows = 300           # rows kept for each list
$realPosMarginTop = 1        # formula cell; header on the next row, positions after it
$realPosCashTop = 310
$realPosExecTop = 620
function Get-RealPosConfig {
    if ($script:realPosLatched) { return $null }
    try {
        if (-not (Test-Path -LiteralPath $realPosConfigPath -PathType Leaf)) { return $null }
        $cfg = [IO.File]::ReadAllText($realPosConfigPath, [Text.Encoding]::UTF8) | ConvertFrom-Json
        if ($null -eq $cfg -or [string]$cfg.schema -cne "100b-real-positions-config-v1") { return $null }
        if ($cfg.enabled -ne $true) { $script:realPosLatched = $true; return $null }
        return $cfg
    } catch {
        return $null
    }
}
# One list block (header row + rows) of the read range -> objects keyed by the RSS header names.
# A block whose header has no 銘柄コード is not ready (null), an empty list is @().
function ConvertFrom-RealPosBlock($Data, [int]$HeaderRow, [int]$Rows, [int]$Cols) {
    $names = @{}
    for ($c = 1; $c -le $Cols; $c++) {
        $h = $Data[$HeaderRow, $c]
        if ($null -ne $h -and -not [string]::IsNullOrWhiteSpace([string]$h)) { $names[$c] = ([string]$h).Trim() }
    }
    if (-not ($names.Values -contains "銘柄コード")) { return $null }
    $out = New-Object System.Collections.Generic.List[object]
    for ($r = $HeaderRow + 1; $r -le $HeaderRow + $Rows; $r++) {
        $row = [ordered]@{}
        foreach ($c in $names.Keys) { $row[$names[$c]] = $Data[$r, $c] }
        $code = [string]$row["銘柄コード"]
        if ([string]::IsNullOrWhiteSpace($code)) { break }
        # OWNER PC check 2026-10-24 (copy of the workbook, V10 stopped): an empty list is shown by RSS as
        # one row of "--------" in every column; that row is not a position.
        if ($code.Trim() -match '^-+$') { break }
        $out.Add([pscustomobject]$row)
    }
    return ,$out.ToArray()
}
# The execution date may come as an Excel date number (Value2) or as text; both become yyyy/MM/dd.
function Get-RealPosDate($Value) {
    if ($Value -is [double]) {
        try { return [DateTime]::FromOADate($Value).ToString("yyyy/MM/dd") } catch { return "" }
    }
    $s = ([string]$Value).Trim()
    $m = [regex]::Match($s, '^(\d{4})[/-](\d{1,2})[/-](\d{1,2})')
    if ($m.Success) { return ("{0}/{1:D2}/{2:D2}" -f $m.Groups[1].Value, [int]$m.Groups[2].Value, [int]$m.Groups[3].Value) }
    return ""
}
# OWNER 2026-11-20 「約定の時刻も毎日残して」: the time of an execution, from a column whose name has 時刻 or 時間, else from the
# time part of 約定日 (an Excel date number with a time, or text such as 2026/11/20 09:01:05). No time found -> "" (never guessed).
function Get-RealPosTime($Value) {
    if ($Value -is [double]) {
        try {
            $dt = [DateTime]::FromOADate($Value)
            if ($Value -ne [Math]::Floor($Value)) { return $dt.ToString("HH:mm:ss") }
            if ($Value -gt 0 -and $Value -lt 1) { return $dt.ToString("HH:mm:ss") }
        } catch { }
        return ""
    }
    $m = [regex]::Match(([string]$Value).Trim(), '(?:^|\s|T)(\d{1,2}):(\d{2})(?::(\d{2}))?$')
    if ($m.Success) {
        $sec = if ($m.Groups[3].Success) { [int]$m.Groups[3].Value } else { 0 }
        return ("{0:D2}:{1:D2}:{2:D2}" -f [int]$m.Groups[1].Value, [int]$m.Groups[2].Value, $sec)
    }
    return ""
}
function Get-RealPosExecTime($Row) {
    foreach ($pr in @($Row.PSObject.Properties)) {
        if ($pr.Name -match '時刻|時間') {
            $v = Get-RealPosTime $pr.Value
            if ($v) { return $v }
        }
    }
    return (Get-RealPosTime $Row."約定日")
}
function Get-AccountRetrySeconds([int]$FailCount) {
    # OWNER 2026-11-06 「失敗が続いたら15秒、30秒、1分と間隔を広げて最長5分にする。読めたら元に戻す」
    if ($FailCount -lt 1) { return 0 }
    return [int][Math]::Min(300, 15 * [Math]::Pow(2, $FailCount - 1))
}
function Test-AccountListsReady($Margin, $Executions) {
    # OWNER 2026-11-07 「口座の一覧が空（NOT_READY）のときは成功にせず」: no header means the list was not read.
    # A list with its header and no rows is a real empty list (@()), which is ready.
    return ($null -ne $Margin -and $null -ne $Executions)
}
# OWNER 2026-11-14 Cursor audit ①: the stop-loss total without Measure-Object -Property, which throws PSArgumentException
# on [ordered] rows in Windows PowerShell 5.1. A row without a number is skipped (the same rows the old filter kept).
function Get-GuardPnlSum($Rows) {
    $sum = 0.0
    foreach ($x in @($Rows)) {
        if ($null -eq $x) { continue }
        $v = $x["pnl"]
        if ($v -is [double] -or $v -is [int] -or $v -is [long] -or $v -is [decimal]) { $sum += [double]$v }
    }
    return $sum
}
# OWNER 2026-11-14 「損切り・『現物が読めていません』の声に時刻つきの記録を残す」: records\<day>\voice_guard.csv, one line per
# guard voice (or guard error), with whether the voice part answered. No amounts are written. Never throws.
# OWNER 2026-12-15: the voice now runs apart from the loop, so a row is written when its voice has finished (captured_at and
# voice_ok mean the same as before). A voice that was not handed over, or that was already waiting, is written at once with an empty voice_ok.
function Write-GuardVoiceLog([string]$DayDir, [string]$Kind, [string]$Detail, [int]$Rows) {
    try {
        if ([string]::IsNullOrWhiteSpace($DayDir)) { return }
        $csv = Join-Path $DayDir "voice_guard.csv"
        $d = ([string]$Detail) -replace '[\r\n,"]', ' '
        if ($d.Length -gt 160) { $d = $d.Substring(0, 160) }
        $row = @{ Csv = $csv; Kind = $Kind; Detail = $d; Rows = $Rows; Mismatch = [bool]$script:priceSourceMismatch }
        $item = $script:lastSpeakItem
        $script:lastSpeakItem = $null
        if ($null -ne $item -and [string]$item.Text -ceq $Kind) {
            if ($item.State -ceq 'SAME') { $row.Detail = $d + " 同じ声が順番待ち" }
            elseif ($item.State -cne 'DONE') { $item.Row = $row; return }
            Add-GuardVoiceRow $row $item.Ok
        } else {
            Add-GuardVoiceRow $row $null
        }
    } catch { }
}
function Add-GuardVoiceRow($Row, $Ok) {
    try {
        Ensure-Csv $Row.Csv "captured_at,kind,detail,rows,voice_ok,price_source_mismatch"
        $okText = $(if ($null -eq $Ok) { "" } else { [string][bool]$Ok })
        Add-RecordLines $Row.Csv @(((Get-Date).ToString("yyyy-MM-dd HH:mm:ss.fff") + "," + $Row.Kind + "," + $Row.Detail + "," + [string]$Row.Rows + "," + $okText + "," + [string]$Row.Mismatch))
    } catch { }
}
function Get-RealPosNumber($Value) {
    if ($Value -is [double]) { return $Value }
    $t = ([string]$Value) -replace '[,\s円株%]', ''
    $n = 0.0
    if ([double]::TryParse($t, [ref]$n)) { return $n }
    return $null
}
$realPosSheet = $null
$realPosReady = $false
$realPosSeq = 0
function Initialize-RealPosSheet([int]$Retries = 240) {
    try {
        $sheet = Invoke-ExcelCom -Retries $Retries -Label "実保有シート確認" -Action { $book.Worksheets.Item("REAL_POS") }
    } catch {
        $sheet = $null
    }
    if ($null -eq $sheet) {
        # Added for this session only (Safe Stop closes the workbook without saving).
        $sheet = Invoke-ExcelCom -Retries $Retries -Label "実保有シート作成" -Action { $book.Worksheets.Add() }
        try {
            Invoke-ExcelCom -Retries $Retries -Label "実保有シート命名" -Action { $sheet.Name = "REAL_POS" } | Out-Null
        } catch {
            # the retry from the cycle must not leave an empty sheet behind each time
            try { Invoke-ExcelCom -Retries $Retries -Label "実保有シート片付け" -Action { $sheet.Delete() } | Out-Null } catch { }
            throw
        }
    }
    # read-only list functions only (all issues, all accounts, all margin kinds and sides)
    Invoke-ExcelCom -Retries $Retries -Label "信用建玉一覧式設定" -Action { $sheet.Cells.Item($realPosMarginTop, 1).FormulaLocal = '=RssMarginPositionList(,,"A",0,0,0)' } | Out-Null
    Invoke-ExcelCom -Retries $Retries -Label "現物保有一覧式設定" -Action { $sheet.Cells.Item($realPosCashTop, 1).FormulaLocal = '=RssPositionList(,,"A")' } | Out-Null
    Invoke-ExcelCom -Retries $Retries -Label "約定一覧式設定" -Action { $sheet.Cells.Item($realPosExecTop, 1).FormulaLocal = '=RssExecutionList(,0,,"A",0,0)' } | Out-Null
    Invoke-ExcelCom -Retries $Retries -Label "実保有シート非表示" -Action { $sheet.Visible = 0 } | Out-Null
    return $sheet
}
# OWNER 2026-11-06 「口座の読み取りが失敗しても、再起動を待たずに少し置いて自動で読み直して。読めない状態が1分続いたら、声と赤い表示で『口座が読めていません』と知らせる」
$realPosFailCount = 0
$realPosRetryAt = [datetime]::MinValue
$realPosSetupFailed = $false
$realPosLastOkAt = Get-Date
$accountReadFailSeconds = 0
$accountReadVoiceAt = [datetime]::MinValue
$cashUnreadSince = $null
if ($null -eq (Get-RealPosConfig)) {
    Write-Host "[REAL_POS] OFF (no local real positions config or switched off)" -ForegroundColor DarkGray
} else {
    try {
        # OWNER 2026-11-07 「起動の最初の読みも -Retries 8 にする」: a failed start goes to the cycle's retry
        $realPosSheet = Initialize-RealPosSheet -Retries 8
        $realPosReady = $true
        Write-Host "[REAL_POS] READY (read only, this PC only)" -ForegroundColor Green
    } catch {
        $realPosSheet = $null
        $realPosReady = $false
        $realPosSetupFailed = $true   # OWNER 2026-11-07 「起動時の失敗も周回で読み直す」
        Write-Host "[REAL_POS] WARN / UNAVAILABLE - retried from the cycle, Collector continues" -ForegroundColor DarkYellow
    }
}

# 決算・IR開示があった銘柄（固定100銘柄リスト外を含む）を引け後に動的追跡するための専用シート。
# TDnetで好材料判定された銘柄をその場でRssMarket式として追加し、100銘柄リストに
# 偶然含まれていなくてもPTS反応を検知できるようにする（ユーザー指示: 2026-09-15）。
# 固定100銘柄・KIOXIA_JNXシートの設定には一切触れない。起動時はヘッダーのみ作成し、
# 数式は開示が来た時点で1銘柄ずつ追加する（起動時の一括COM負荷を避けるため）。
$irDynamicCapacity = 30
$irDynamicSheet = $null
try {
    $irDynamicSheet = Invoke-ExcelCom -Label "IR動的追跡シート確認" -Action { $book.Worksheets.Item("IR_DYNAMIC_PTS") }
} catch {
    if (-not $liveSheetReady) {
        $irDynamicSheet = Invoke-ExcelCom -Label "IR動的追跡シート作成" -Action { $book.Worksheets.Add() }
        Invoke-ExcelCom -Label "IR動的追跡シート命名" -Action { $irDynamicSheet.Name = "IR_DYNAMIC_PTS" } | Out-Null
    }
}
if (-not $liveSheetReady -and $null -ne $irDynamicSheet) {
$irDynamicHeaders = @("コード","TSE現在値","JNX現在値","JNX時刻","出来高","VWAP","買気配","売気配","買数量","売数量","OVER","UNDER","歩み1","現在日付")
for ($c=0; $c -lt $irDynamicHeaders.Count; $c++) {
    $irHeaderCol = $c + 1
    $irHeaderText = [string]$irDynamicHeaders[$c]
    Invoke-ExcelCom -Label "IR動的見出し設定" -Action { $irDynamicSheet.Cells.Item(1,$irHeaderCol).Value2 = $irHeaderText } | Out-Null
}
Invoke-ExcelCom -Label "IR動的見出し強調" -Action { $irDynamicSheet.Rows.Item(1).Font.Bold = $true } | Out-Null
Invoke-ExcelCom -Label "IR動的列幅設定" -Action { $irDynamicSheet.Range("A:N").ColumnWidth = 14 } | Out-Null
Invoke-ExcelCom -Label "IR動的シート非表示" -Action { $irDynamicSheet.Visible = 0 } | Out-Null
}

$dataRoot = Join-Path $PSScriptRoot "records"
New-Item -ItemType Directory -Force -Path $dataRoot | Out-Null
$holdHistoryPath = Join-Path $PSScriptRoot "overnight_hold_history.csv"
$holdStatsPath = Join-Path $PSScriptRoot "overnight_hold_stats.json"
$actualFillsPath = Join-Path $PSScriptRoot "overnight_actual_fills.csv"
$auditV2Path = Join-Path $PSScriptRoot "overnight_hold_results_v2.csv"
$holdHistoryHeader = "decision_date,finalized_at,rank,ticker,name,side,hold_score,reference_price_1525,entry_close_price,entry_date,evaluation_date,next_open,next_close,next_high,next_low,return_open_pct,return_close_pct,mfe_pct,mae_pct,result,status"
Ensure-Csv $holdHistoryPath $holdHistoryHeader
Ensure-Csv $actualFillsPath "decision_date,ticker,side,actual_fill_price,actual_fill_time,quantity,fee_yen,note"
Ensure-Csv $auditV2Path "decision_date,rank,ticker,name,side,model_version,snapshot_sha256,reference_price_1525,actual_fill_price,fill_source,cost_bps,benchmark,next_trade_date,next_open,next_high,next_low,next_close,return_open_pct,return_close_pct,excess_open_pct,excess_close_pct,mfe_pct,mae_pct,result,missing_reason"
$regimePath = Join-Path (Split-Path $PSScriptRoot -Parent) "investor_regime.json"
if(-not (Test-Path $regimePath)){
    $regimePath = Join-Path $PSScriptRoot "investor_regime.json"
}
$investorRegime = $null
try { if(Test-Path $regimePath){$investorRegime=Get-Content -Raw -Encoding UTF8 $regimePath|ConvertFrom-Json} } catch {}
$statsScript = Join-Path $PSScriptRoot "BUILD_KIOXIA_TIME_STATS.ps1"
$statsJsonPath = Join-Path $PSScriptRoot "kioxia_time_stats.json"
if ((-not $liveSheetReady) -and (Test-Path $statsScript)) {
    try { & $statsScript -RecordsRoot $dataRoot -OutputJson $statsJsonPath -OutputCsv (Join-Path $PSScriptRoot "kioxia_time_stats.csv") }
    catch { Write-Host "[STATS] 時間帯統計: 保留" -ForegroundColor DarkYellow }
}
$kioxiaStats = $null
$statsStatus = "NO_RECORDS"
$lastStatsRefreshDay = ""
if (Test-Path $statsJsonPath) {
    try {
        $kioxiaStats = Get-Content -Raw -Encoding UTF8 $statsJsonPath | ConvertFrom-Json
        if ($null -ne $kioxiaStats.status) { $statsStatus = [string]$kioxiaStats.status }
        elseif ([int]$kioxiaStats.completed_days -gt 0) { $statsStatus = "ACCUMULATING" }
    }
    catch { Write-Host "[STATS] 統計JSON: 読込保留" -ForegroundColor DarkYellow }
}
$jsonPath = Join-Path $PSScriptRoot "live_ms2.json"
$cockpitJsonPath = Join-Path (Split-Path $PSScriptRoot -Parent) "live_ms2.json"
$htmlPath = Join-Path $PSScriptRoot "AI_Cockpit_MS2_LIVE.html"
$publicCockpitUrl = "" # Browser launch is owned by START_AI_COCKPIT.cmd
$speaker = $null # AI Cockpit uses SBV2 only; Windows SAPI is intentionally disabled

# AIコクピットの標準音声は Style-Bert-VITS2 FastAPI (server_fastapi.py / port 5000)。
# App.bat のWebUI(port 7860)を起動しただけでは音声経路は変わらないため、CollectorからAPIへ直接送る。
$SbV2ApiBase = "http://127.0.0.1:5000"
$SbV2ModelId = 0
$SbV2SpeakerId = 0
$SbV2Style = "Neutral"
$SbV2Length = 1.10

$script:SpeechNameReadings = @(
    @("DOWA HD（5714）", "ドーワ ホールディングス（5714）"), @("GO（581A）", "ゴー（581A）"), @("HENNGE（4475）", "ヘンゲ（4475）"),
    @("HOYA（7741）", "ホーヤ（7741）"), @("IHI（7013）", "アイエイチアイ（7013）"), @("INPEX（1605）", "インペックス（1605）"),
    @("JR東日本（9020）", "ジェイアール東日本（9020）"), @("JX金属（5016）", "ジェイエックス金属（5016）"), @("KDDI（9433）", "ケーディーディーアイ（9433）"),
    @("KOKUSAI ELECTRIC（6525）", "コクサイ エレクトリック（6525）"), @("MS&AD（8725）", "エムエスアンドエーディー（8725）"),
    @("NEC（6701）", "エヌイーシー（6701）"), @("NTT（9432）", "エヌティーティー（9432）"), @("SCREEN HD（7735）", "スクリーン ホールディングス（7735）"),
    @("SHIFT（3697）", "シフト（3697）"), @("SUMCO（3436）", "サムコ（3436）"), @("SWCC（5805）", "エスダブリューシーシー（5805）"),
    @("Sansan（4443）", "サンサン（4443）"), @("TDK（6762）", "ティーディーケー（6762）"), @("THK（6481）", "ティーエイチケー（6481）"),
    @("Terra Drone（278A）", "テラドローン（278A）"), @("note（5243）", "ノート（5243）"), @("三菱UFJ FG（8306）", "三菱ユーエフジェイ フィナンシャルグループ（8306）"),
    @("キオクシアHD（285A）", "きおくしあ ホールディングス（285A）")
)

function Convert-ToCockpitSpeechText([string]$text) {
    if ([string]::IsNullOrWhiteSpace($text)) { return "" }
    $s = [string]$text
    # 読み間違いを避ける発声用テキスト。表示用文字列には影響させない。
    # OWNER 2026-11-02 「8時56分の音声が聞きとれない、はっきりしゃべらせて」: names are read without the stock code
    # in brackets, English names in katakana, and HD / FG in full words.
    foreach ($pair in $script:SpeechNameReadings) { $s = $s.Replace([string]$pair[0], [string]$pair[1]) }
    # OWNER 2026-11-11 「コードもよんで」: the code in brackets is read one character at a time after the name (was dropped, 11/02)
    # OWNER 2026-11-25 voice reading check: the hiragana 8 was spoken as "wachi", so 8 is written in katakana
    $speechCodeRead = @{"0"="ぜろ";"1"="いち";"2"="に";"3"="さん";"4"="よん";"5"="ご";"6"="ろく";"7"="なな";"8"="ハチ";"9"="きゅう";"A"="エー";"B"="ビー";"C"="シー";"D"="ディー";"E"="イー";"F"="エフ";"G"="ジー";"H"="エイチ";"I"="アイ";"J"="ジェー";"K"="ケー";"L"="エル";"M"="エム";"N"="エヌ";"O"="オー";"P"="ピー";"Q"="キュー";"R"="アール";"S"="エス";"T"="ティー";"U"="ユー";"V"="ブイ";"W"="ダブリュー";"X"="エックス";"Y"="ワイ";"Z"="ゼット"}
    $s = [regex]::Replace($s, '（([0-9][0-9A-Z]{3})）|\(([0-9][0-9A-Z]{3})\)', [System.Text.RegularExpressions.MatchEvaluator]{ param($m)
        $c = $m.Groups[1].Value + $m.Groups[2].Value
        "、コード " + ((@($c.ToCharArray() | ForEach-Object { $speechCodeRead[[string]$_] })) -join " ") + "、" })
    $s = $s.Replace("、、", "、").Replace("、。", "。")
    $s = $s.Replace("HD", "ホールディングス").Replace("FG", "フィナンシャルグループ")
    $s = $s.Replace("キオクシア","きおくしあ")
    $s = $s.Replace("VWAP","ぶいわっぷ")
    $s = $s.Replace("OR15","おーあーるじゅうご")
    $s = $s.Replace("OR5","おーあーるご")
    $s = $s.Replace("EMA20","いーえむえーにじゅう")
    $s = $s.Replace("EMA9","いーえむえーきゅう")
    $s = $s.Replace("PTS","ぴーてぃーえす")
    $s = $s.Replace("TDnet","てぃーでぃーねっと")
    $s = $s.Replace("IR","あいあーる")
    $s = $s.Replace("UNDER","アンダー")
    $s = $s.Replace("OVER","オーバー")
    $s = $s.Replace("GU","ギャップアップ")
    $s = $s.Replace("GD","ギャップダウン")
    return $s
}

function Split-CockpitSpeechText([string]$text, [int]$maxLength = 88) {
    $result = New-Object System.Collections.Generic.List[string]
    if ([string]::IsNullOrWhiteSpace($text)) { return @() }
    $parts = [regex]::Split($text,'(?<=。|！|？)')
    $buffer = ""
    foreach($part in $parts) {
        if ([string]::IsNullOrWhiteSpace($part)) { continue }
        if (($buffer.Length + $part.Length) -le $maxLength) {
            $buffer += $part
            continue
        }
        if (-not [string]::IsNullOrWhiteSpace($buffer)) {
            $result.Add($buffer)
            $buffer = ""
        }
        $rest = $part
        while($rest.Length -gt $maxLength) {
            $result.Add($rest.Substring(0,$maxLength))
            $rest = $rest.Substring($maxLength)
        }
        $buffer = $rest
    }
    if (-not [string]::IsNullOrWhiteSpace($buffer)) { $result.Add($buffer) }
    return @($result)
}

function Invoke-SbV2Speak([string]$text) {
    $speechText = Convert-ToCockpitSpeechText $text
    if ([string]::IsNullOrWhiteSpace($speechText)) { return $true }
    foreach($chunk in @(Split-CockpitSpeechText $speechText)) {
        try {
            $encoded = [Uri]::EscapeDataString($chunk)
            $uri = "http://127.0.0.1:28583/announce?level=WATCH&text=" + $encoded
            $r = Invoke-WebRequest -UseBasicParsing -Uri $uri -TimeoutSec 35
            if ($r.StatusCode -ne 200) { return $false }
        } catch {
            return $false
        }
    }
    return $true
}

# Watcher・Heartbeat・AUTO_START等と共有の名前付きMutexで音声を直列化する。
# Timing only (OWNER 2026-10-21 "2だけ"): one [TIMING] line per completed cycle in the
# Collector log, milliseconds per section. Decisions and outputs are unchanged.
function Add-LoopMark([string]$Name) {
    if ($null -eq $script:loopTimer) { return }
    $script:loopMarks.Add($Name + '=' + ($script:loopTimer.ElapsedMilliseconds - $script:loopLastMs))
    $script:loopLastMs = $script:loopTimer.ElapsedMilliseconds
}

# OWNER 2026-12-15 「声を出す処理で記録が止まる問題を、次の版で直して。声は別に動かして、記録と画面の更新を止めない。損切りの声は必ず鳴らし、
# 案内が先の順番は変えない。注文・合図の中身は変えない」: on 12/15 the loop waited for the voices about 26 minutes in the session (up to 38 s
# at once) and nothing was recorded meanwhile. The loop now only puts the text in this queue; one background runspace sends it to
# the bridge and waits there. Rules:
#  - one request at a time, as before: the bridge speaks in the order it is asked, so a 案内 voice sent by another program
#    before ours is still spoken to its end first
#  - the guard voices ($VoiceGuardTexts) go to the front of the voices waiting HERE, and between two parts of a long voice of
#    ours (audit 2026-12-15; a part being read is never cut, the rest is read right after), are
#    asked again when the reply proves nothing was played, and are never dropped. The same guard text is not stacked while it
#    is waiting or being read: the one in the queue sounds
#  - if the background part cannot be started the voice is spoken the old way (the loop waits), never silently lost
$VoiceGuardTexts = @("損切り", "現物が読めていません", "損切りの見張りが動いていません", "口座が読めていません")
# kept although the price source stops agreeing while it waits: the loop counts it as said and does not repeat it
$VoiceKeepTexts = @("歩み値が5分入っていません。コクピットを起動し直してください。")
$script:voiceWaiting = New-Object System.Collections.Generic.List[object]
$script:voiceNow = $null
$script:voiceRunspace = $null
$script:lastSpeakItem = $null
$VoiceSendScript = {
    param([string[]]$chunks, [int]$tries, $flag)
    $done = 0
    $ProgressPreference = 'SilentlyContinue'
    foreach ($chunk in $chunks) {
        if ($done -gt 0 -and $flag.GuardWaiting) { return ("PART " + $done) }
        $played = $false
        for ($try = 1; $try -le $tries; $try++) {
            try {
                # longer than the bridge's own worst case (20 s lock + 30 s engine + play) and a 案内 in front of it
                $r = Invoke-WebRequest -UseBasicParsing -Uri ("http://127.0.0.1:28583/announce?level=WATCH&text=" + [Uri]::EscapeDataString($chunk)) -TimeoutSec 150
                if ($r.StatusCode -eq 200) { $played = $true }
                break
            } catch [System.Net.WebException] {
                $st = $_.Exception.Status
                # only a refusal or an error reply proves that nothing was played
                if ($st -ne [System.Net.WebExceptionStatus]::ProtocolError -and $st -ne [System.Net.WebExceptionStatus]::ConnectFailure) { break }
                if ($try -lt $tries) { Start-Sleep -Seconds 3 }
            } catch { break }
        }
        if (-not $played) { return "NG" }
        $done++
    }
    return "OK"
}
function Complete-VoiceItem($Item, $Ok) {
    $Item.Ok = $Ok
    $Item.State = 'DONE'
    if ($null -ne $Item.Row) { Add-GuardVoiceRow $Item.Row $Ok; $Item.Row = $null }
    if ($Ok -eq $false) { Write-Host "[VOICE] V9 SBV2 bridge unavailable - no legacy fallback" -ForegroundColor Red }
}
# How many guard voices stand at the front of the waiting voices.
function Get-VoiceGuardCount {
    $c = 0
    while ($c -lt $script:voiceWaiting.Count -and $script:voiceWaiting[$c].Guard) { $c++ }
    return $c
}
# Looks at the voice being read and starts the next one. Never waits and never throws.
function Step-VoiceQueue {
    try {
        $n = $script:voiceNow
        if ($null -ne $n) {
            if (-not $n.Handle.IsCompleted) {
                if ((Get-Date) -lt $n.Until) { return }
                # far beyond every time limit of the sender: leave it behind and go on with a new runspace
                $script:voiceNow = $null
                $script:voiceRunspace = $null
                Complete-VoiceItem $n.Item $false
                try { [void]$n.Shell.BeginStop($null, $null) } catch { }
            } else {
                $script:voiceNow = $null
                $res = ""
                try { $res = [string](@($n.Shell.EndInvoke($n.Handle)) | Select-Object -Last 1) } catch { $res = "" }
                try { $n.Shell.Dispose() } catch { }
                if ($res -cmatch '^PART (\d+)$') {
                    # a guard voice came in between two parts: the rest waits right behind the guard voices
                    $n.Item.Chunks = @($n.Item.Chunks | Select-Object -Skip ([int]$Matches[1]))
                    $script:voiceWaiting.Insert((Get-VoiceGuardCount), $n.Item)
                } else {
                    Complete-VoiceItem $n.Item ($res -ceq "OK")
                }
            }
        }
        while ($null -eq $script:voiceNow -and $script:voiceWaiting.Count -gt 0) {
            $item = $script:voiceWaiting[0]
            $script:voiceWaiting.RemoveAt(0)
            # as before, nothing but a guard voice already accepted is spoken while the price source does not agree
            if ($script:priceSourceMismatch -and -not $item.Guard -and $item.State -ceq 'WAITING' -and $VoiceKeepTexts -cnotcontains $item.Text) { Complete-VoiceItem $item $null; continue }
            try {
                if ($null -eq $script:voiceRunspace -or [string]$script:voiceRunspace.RunspaceStateInfo.State -cne 'Opened') {
                    $script:voiceRunspace = [runspacefactory]::CreateRunspace()
                    $script:voiceRunspace.Open()
                }
                $shell = [powershell]::Create()
                $shell.Runspace = $script:voiceRunspace
                $flag = [hashtable]::Synchronized(@{ GuardWaiting = $false })
                [void]$shell.AddScript($VoiceSendScript.ToString()).AddArgument([string[]]$item.Chunks).AddArgument($(if ($item.Guard) { 3 } else { 1 })).AddArgument($flag)
                $handle = $shell.BeginInvoke()
                $item.State = 'READING'
                $script:voiceNow = @{ Item = $item; Shell = $shell; Handle = $handle; Flag = $flag; Until = (Get-Date).AddSeconds(30 + 160 * @($item.Chunks).Count) }
            } catch {
                $script:voiceRunspace = $null
                Write-Host ("[VOICE] background voice not started, spoken in the loop: " + $_.Exception.GetType().Name) -ForegroundColor Yellow
                Complete-VoiceItem $item ([bool](Invoke-SbV2Speak $item.Text))
            }
        }
    } catch { }
}
# True while any voice of ours is waiting or being read. The loop used to stand still during a voice, so a
# signal was always checked right before it was read out; the signal voices are therefore asked for only when this is false.
function Test-VoiceBacklog {
    return ($null -ne $script:voiceNow -or $script:voiceWaiting.Count -gt 0)
}
# Only for the end of the day, when nothing is recorded any more.
function Wait-VoiceQueue([int]$Seconds) {
    $until = (Get-Date).AddSeconds($Seconds)
    Step-VoiceQueue
    while (($null -ne $script:voiceNow -or $script:voiceWaiting.Count -gt 0) -and (Get-Date) -lt $until) {
        Start-Sleep -Milliseconds 200
        Step-VoiceQueue
    }
}
function Close-VoiceQueue {
    try {
        $left = $script:voiceWaiting.ToArray()
        if ($null -ne $script:voiceNow) { $left = @($script:voiceNow.Item) + $left; try { [void]$script:voiceNow.Shell.BeginStop($null, $null) } catch { } }
        $script:voiceNow = $null
        $script:voiceWaiting.Clear()
        foreach ($w in $left) { Complete-VoiceItem $w $null }
    } catch { }
}

function Invoke-SerializedSpeak($speaker, [string]$text) {
    $script:lastSpeakOk = $null   # empty = not tried; true = handed to the voice queue (whether it answered is in voice_guard.csv)
    $script:lastSpeakItem = $null
    if ($script:priceSourceMismatch) { return }
    if ([string]::IsNullOrWhiteSpace($text)) { return }
    # V9 VoiceBridge owns Global\KioxiaVoiceMutex. Do not acquire that
    # mutex here before making the HTTP call or caller/bridge would deadlock.
    $guard = $VoiceGuardTexts -ccontains $text
    $item = [pscustomobject]@{ Text = $text; Guard = $guard; Chunks = @(); State = 'WAITING'; Ok = $null; Row = $null }
    Step-VoiceQueue
    if ($guard) {
        $same = ($null -ne $script:voiceNow -and $script:voiceNow.Item.Text -ceq $text)
        foreach ($w in $script:voiceWaiting) { if ($w.Text -ceq $text) { $same = $true } }
        if ($same) {
            $item.State = 'SAME'
            $script:lastSpeakItem = $item
            $script:lastSpeakOk = $true
            return
        }
    }
    $item.Chunks = @(Split-CockpitSpeechText (Convert-ToCockpitSpeechText $text))
    if ($item.Chunks.Count -eq 0) { return }
    $at = $script:voiceWaiting.Count
    if ($guard) { $at = Get-VoiceGuardCount; if ($null -ne $script:voiceNow) { $script:voiceNow.Flag.GuardWaiting = $true } }
    $script:voiceWaiting.Insert($at, $item)
    $script:lastSpeakItem = $item
    $script:lastSpeakOk = $true
    Step-VoiceQueue
}
# OWNER 2026-10-22 「音声は①②④⑤だけ」: signal voices come only from the Brain
# observer's rule matches in brain_pick_v1.json (same folder, at most 30 s old,
# flags checked). Any problem gives an empty list, i.e. silence, never a guess.
# Audit 6325885133: the file's own generated_at (offset-aware) must be at most 30 s old
# and not in the future, the flags must be real booleans and the state PICK or NO_PICK.
function Test-BrainPickFresh($GeneratedAt, [datetime]$Now) {
    # pwsh 7 ConvertFrom-Json turns ISO strings into DateTime; 5.1 keeps the string.
    if ($GeneratedAt -is [datetime]) { $GeneratedAt = ([DateTimeOffset]$GeneratedAt).ToString('o') }
    $GeneratedAt = [string]$GeneratedAt
    $at = [DateTimeOffset]::MinValue
    if ($GeneratedAt -notmatch '(Z|[+-]\d{2}:\d{2})$' -or
        -not [DateTimeOffset]::TryParse($GeneratedAt, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::None, [ref]$at)) { return $false }
    $age = ([DateTimeOffset]$Now - $at).TotalSeconds
    return ($age -ge -2 -and $age -le 30)
}
function Get-BrainRuleSignals([string]$Path, [datetime]$Now) {
    try {
        if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return @() }
        $item = Get-Item -LiteralPath $Path -Force
        if ($item.Length -le 2 -or $item.Length -gt 1048576) { return @() }
        $view = [IO.File]::ReadAllText($Path, [Text.UTF8Encoding]::new($false)) | ConvertFrom-Json -ErrorAction Stop
        if ([string]$view.schema_version -cne '100b-v10-brain-pick-v1' -or
            $view.real_submit_allowed -isnot [bool] -or $view.real_submit_allowed -or
            $view.trade_instruction -isnot [bool] -or $view.trade_instruction -or
            [string]$view.state -notin @('PICK','NO_PICK')) { return @() }
        if (-not (Test-BrainPickFresh $view.generated_at $Now)) { return @() }
        # OWNER 2026-10-26 「ルール①を記録だけにして」: a record-only rule signal is never spoken
        return @($view.rule_signals | Where-Object { [string]$_.rule -in @('R1','R2','R4','R5') -and [string]$_.signal -in @('買いサイン','空売りサイン') -and $_.record_only -ne $true })
    } catch {
        return @()
    }
}
# OWNER 2026-10-30 「朝の気配が出て、札の条件（窓−3%以下など）が本当にそろった銘柄だけ、9:00前に声で知らせる」:
# rows of the Brain observer's pts_pickup_v1.json that carry a 買い/空売り badge (ev_side BUY/SHORT) and whose
# MS2 pre-open gap now falls in the same gap band the badge was computed for (ev_bucket). Watch only, no
# order. Any problem (missing, stale, unsafe flags, other schema) gives an empty list, i.e. silence.
function Get-PtsGapBand($Gap) {
    $g = [double]$Gap
    if ($g -ge 3) { return '+3%以上' } elseif ($g -ge 2) { return '+2〜3%' } elseif ($g -ge 1) { return '+1〜2%' }
    elseif ($g -lt -3) { return '−3%以下' } elseif ($g -lt -2) { return '−2〜−3%' } elseif ($g -lt -1) { return '−1〜−2%' }
    return $null
}
function Get-PtsBadgeMatches([string]$Path, $Rows, [datetime]$Now) {
    try {
        if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return @() }
        $item = Get-Item -LiteralPath $Path -Force
        if ($item.Length -le 2 -or $item.Length -gt 1048576) { return @() }
        if (($Now - $item.LastWriteTime).TotalMinutes -gt 15) { return @() }
        $view = [IO.File]::ReadAllText($Path, [Text.UTF8Encoding]::new($false)) | ConvertFrom-Json -ErrorAction Stop
        if ([string]$view.schema_version -cne '100b-v10-pts-pickup-v1' -or
            $view.real_submit_allowed -isnot [bool] -or $view.real_submit_allowed -or
            $view.trade_instruction -isnot [bool] -or $view.trade_instruction) { return @() }
        # the PTS evening must be an earlier day, at most 4 days back (Friday night -> Monday morning)
        $session = [datetime]::MinValue
        if (-not [datetime]::TryParseExact([string]$view.pts_session_date, 'yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture,
                [Globalization.DateTimeStyles]::None, [ref]$session)) { return @() }
        $days = ($Now.Date - $session.Date).TotalDays
        if ($days -lt 1 -or $days -gt 4) { return @() }
        $out = @()
        foreach ($p in @($view.rows)) {
            if ([string]$p.ev_side -notin @('BUY','SHORT')) { continue }
            $live = @($Rows | Where-Object { [string]$_.ticker -ceq [string]$p.ticker } | Select-Object -First 1)
            if ($live.Count -eq 0 -or $null -eq $live[0].preopen_gap_pct) { continue }
            $gap = [double]$live[0].preopen_gap_pct
            if ($gap -le -20 -or $gap -ge 20) { continue }
            if ((Get-PtsGapBand $gap) -cne [string]$p.ev_bucket) { continue }
            $out += [pscustomobject]@{ ticker = [string]$p.ticker; name = [string]$p.name; side = [string]$p.ev_side; gap = $gap
                                       ev_pct = $p.ev_pct }
        }
        return @($out | Sort-Object { -[Math]::Abs([double]$_.gap) } | Select-Object -First 5)
    } catch {
        return @()
    }
}
# OWNER 2026-10-23 「新しく載った時は『検証中』付きで音声で1回知らせる」: a stock's first entry into
# the Brain ranking today, from the same fresh, checked file (the same gates as the rule voice).
function Get-BrainNewPicks([string]$Path, [datetime]$Now) {
    try {
        if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return @() }
        $item = Get-Item -LiteralPath $Path -Force
        if ($item.Length -le 2 -or $item.Length -gt 1048576) { return @() }
        $view = [IO.File]::ReadAllText($Path, [Text.UTF8Encoding]::new($false)) | ConvertFrom-Json -ErrorAction Stop
        if ([string]$view.schema_version -cne '100b-v10-brain-pick-v1' -or
            $view.real_submit_allowed -isnot [bool] -or $view.real_submit_allowed -or
            $view.trade_instruction -isnot [bool] -or $view.trade_instruction -or
            [string]$view.state -cne 'PICK') { return @() }
        if (-not (Test-BrainPickFresh $view.generated_at $Now)) { return @() }
        # only stocks still picked now (never an old entry after a restart)
        $pickedNow = @($view.picks | ForEach-Object { [string]$_.ticker+'|'+[string]$_.signal+'|'+[string]$_.strategy })
        return @($view.today.attention | Where-Object { [string]$_.kind -ceq 'RANKING' -and
            [string]$_.signal -in @('買いサイン', '空売りサイン') -and
            ([string]$_.ticker+'|'+[string]$_.signal+'|'+[string]$_.strategy) -in $pickedNow })
    } catch {
        return @()
    }
}
# OWNER 2026-10-23 「オーバーナイト、スイング、バリューもまた音声で何銘柄保有中と朝の8時50分くらいに告知、
# 引けは15時30分保有銘柄告知」: the virtual holdings the Brain observer wrote into the same fresh,
# checked pick file. Any problem gives $null, i.e. silence.
function Get-BrainPositions([string]$Path, [datetime]$Now) {
    try {
        if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
        $item = Get-Item -LiteralPath $Path -Force
        if ($item.Length -le 2 -or $item.Length -gt 1048576) { return $null }
        $view = [IO.File]::ReadAllText($Path, [Text.UTF8Encoding]::new($false)) | ConvertFrom-Json -ErrorAction Stop
        if ([string]$view.schema_version -cne '100b-v10-brain-pick-v1' -or
            $view.real_submit_allowed -isnot [bool] -or $view.real_submit_allowed -or
            $view.trade_instruction -isnot [bool] -or $view.trade_instruction) { return $null }
        if (-not (Test-BrainPickFresh $view.generated_at $Now)) { return $null }
        if ($null -eq $view.positions -or $null -eq $view.positions.counts) { return $null }
        return $view.positions
    } catch {
        return $null
    }
}
function Format-HoldingVoice($Positions, [string]$When) {
    $parts = @("保有の告知、" + $When + "。仮想の検証で、注文はありません。")
    $on = @($Positions.overnight)
    if ($on.Count -gt 0) {
        $names = @($on | ForEach-Object { ([string]$_.name -replace '（[0-9A-Z]{4}）$','') + "、" + $(if ([string]$_.side -eq 'LONG') { "買い" } else { "空売り" }) })
        $parts += ("オーバーナイト" + $on.Count + "銘柄。" + ($names -join "。") + "。")
    } else {
        $parts += "オーバーナイトの保有はありません。"
    }
    $open = @($Positions.rule_positions | Where-Object { [string]$_.status -eq 'OPEN' })
    if ($open.Count -gt 0) { $parts += ("ルールの仮想売買で保有中" + $open.Count + "銘柄。") }
    $parts += "スイングとバリューは、保有の記録がまだありません。"
    return ($parts -join "")
}
function Test-RuleSignalStillListed([string]$Path, [string]$Key) {
    # Re-read right before speaking: the setup must still be listed in a fresh, valid file.
    foreach ($y in (Get-BrainRuleSignals $Path (Get-Date))) {
        if (([string]$y.ticker+'|'+[string]$y.strategy+'|'+[string]$y.signal+'|'+[string]$y.signal_bar+'|'+[string]$y.rule) -ceq $Key) { return $true }
    }
    return $false
}
$MaxRuleVoicesPerCycle = 1   # one per cycle; the next is asked for after the one before has been read (Test-VoiceBacklog)
$PreopenVoiceFrom = [TimeSpan]::Parse("08:55:00")
$PreopenVoiceUntil = [TimeSpan]::Parse("08:59:30")   # audit 6326225807: never spoken at or after the open
$preopenSkipLoggedAt = Get-Date "2000-01-01"
$brainPickPath = Join-Path $PSScriptRoot "brain_pick_v1.json"
$spokenRuleSignals = @{}
# OWNER 2026-10-23 hotfix: set at start-up as well (the day-reset line alone left it null on a
# same-day start, and the first new ranking entry stopped the Collector at 09:16)
$spokenNewPicks = @{}
$holdingVoiceMorningDone = $false; $holdingVoiceCloseDone = $false
$HoldingVoiceMorningFrom = [TimeSpan]::Parse("08:50:00"); $HoldingVoiceMorningUntil = [TimeSpan]::Parse("08:55:00")
$HoldingVoiceCloseFrom = [TimeSpan]::Parse("15:30:00"); $HoldingVoiceCloseUntil = [TimeSpan]::Parse("15:35:00")
$preopenGapSpoken = $false
$ptsBadgeSpoken = $false
$ptsPickupPath = Join-Path $PSScriptRoot "pts_pickup_v1.json"
$PreopenMinCoverage = 80   # PROVISIONAL: issues (of 100) that need a pre-open gap before the 08:55 voice
$previous = @{}
$history = @{}
$seenTicks = @{}
$creditSaved = @{}
$orHigh = @{}
$orStart = @{}
$orRestoredDay = ""
$orWaiting = @{}
$orLow = @{}
$or5High = @{}
$or5Low = @{}
$minuteBars = @{}
$LiveRowBars1m = 60
$LiveRowBars5m = 24
$currentMinuteBars = @{}
$dayHigh = @{}
$daySince = @{}   # OWNER 2026-12-15 (audit 8a36117): when today's high / low began to be seen; a start in the middle of the day misses the morning. Display only.
$dayLow = @{}
$pmAboveSince = @{}
$pmBelowSince = @{}
$lastSignal = @{}
$lastSpoken = @{}
$lastHoldSpoken = @{}
$loggedSignals = @{}
$kioFlowCandidate = ""
$kioFlowCandidateSince = Get-Date
$lastKioFlowSpoken = ""
$lastKioFlowSpokenAt = Get-Date "2000-01-01"
$preopenHistory = @{}
$preopenState = @{}
$lastPreopenVoice = ""
$lastOpenDecisionVoice = ""
$lastPtsBand = 0
$lastPtsVoiceAt = Get-Date "2000-01-01"
$tdnetDisclosures = @()
$lastTdnetFetchAt = Get-Date "2000-01-01"
$tdnetStatus = "取得待ち"
$tdnetLastOkAt = $null   # OWNER 2026-11-03: the 急変 card shows when TDnet was last read successfully
$lastIrVoiceCodes = @{}
$irDynamicSlots = @{}
$lastSnapshotAt = Get-Date "2000-01-01"
$activeDay = (Get-Date).ToString("yyyy-MM-dd")
$pricedTodayTickers = @{}
$loadedHoldDay = ""
$holdFinalized = $false
$holdFinalizedAt = $null
$holdEntryCaptured = $false
$finalHoldTop5 = @()
$holdHistory = @()
try { $holdHistory = @(Import-Csv -Encoding UTF8 $holdHistoryPath) } catch { $holdHistory = @() }
$holdStats = Get-OvernightHoldStats $holdHistory
$browserOpened = $true # Collector must never open browser tabs
$script:priceSourceMismatch = $false
$script:deferFirstTdnet = $liveSheetReady
$bridgeJob = Start-LocalJsonBridge $jsonPath 28580 $script:canonicalWorkbookPath (Split-Path -Parent ([IO.Path]::GetFullPath($WatchlistPath))) $PSCommandPath

Write-Host "[RSS] 100 STOCKS : RUNNING / CTRL+C TO STOP" -ForegroundColor Green
Write-Host "[LIVE] 127.0.0.1:28580 : READY" -ForegroundColor Cyan
Write-Host "[VOICE] SBV2 API : READY / SBV2 ONLY" -ForegroundColor Cyan
# OWNER 2026-11-24 「起動したの音声がまずでない」「起動の声のやり直しは、待つ時間を3秒ほどに短くして、値段の取り込みを止めない形にして」:
# the voice engine (Style-Bert-VITS2) starts with the cockpit and, on the first start of the day, made the first voice in 105 s
# (7:50:34 -> 7:52:19), so the one startup call (35 s wait) failed and was never tried again. The startup voice is now handed to a
# background job: the job asks the bridge, and while it fails asks again every 10 s for up to 4 minutes. The loop only looks at the
# job's state (no wait), so collecting prices is never held up; the result is written to this window once.
$script:startupVoiceText = "キオクシアを含む、100銘柄の音声監視を開始しました。"
$script:startupVoiceJob = $null
if (-not $script:priceSourceMismatch) {
    try {
        $startupChunks = @(Split-CockpitSpeechText (Convert-ToCockpitSpeechText $script:startupVoiceText))
        $script:startupVoiceJob = Start-Job -Name ("MS2_STARTUP_VOICE_" + $PID) -ArgumentList (,$startupChunks) -ScriptBlock {
            param([string[]]$chunks)
            # audit 92a5979: the bridge answers /announce only after it has played the voice and does not notice a caller that
            # left, so a retry after the caller's own time-out could play the line twice. So: wait (every 10 s, up to 4 min) until
            # /health says sbv2_ready, then send each chunk once with a long wait (150 s, longer than the bridge's own 20 s lock
            # + 30 s engine + play). Ask again only when the reply proves nothing was played (the bridge refused or answered an
            # error, or it could not be reached); after a time-out never ask again. A chunk that played is never sent again.
            $until = (Get-Date).AddMinutes(4)
            $ready = $false
            while ((Get-Date) -lt $until) {
                try {
                    $h = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:28583/health" -TimeoutSec 5
                    if (($h.Content | ConvertFrom-Json).sbv2_ready -eq $true) { $ready = $true; break }
                } catch { }
                Start-Sleep -Seconds 10
            }
            if (-not $ready) { return "GAVE_UP not_ready" }
            $i = 0
            $try = 0
            while ($i -lt $chunks.Count -and (Get-Date) -lt $until) {
                $try++
                try {
                    $r = Invoke-WebRequest -UseBasicParsing -Uri ("http://127.0.0.1:28583/announce?level=WATCH&text=" + [Uri]::EscapeDataString($chunks[$i])) -TimeoutSec 150
                    if ($r.StatusCode -eq 200) { $i++; continue }
                    Start-Sleep -Seconds 10
                } catch [System.Net.WebException] {
                    $st = $_.Exception.Status
                    if ($st -eq [System.Net.WebExceptionStatus]::Timeout) { return ("TIMEOUT_NO_RETRY chunk=" + $i + " try=" + $try) }
                    if ($st -ne [System.Net.WebExceptionStatus]::ProtocolError -and $st -ne [System.Net.WebExceptionStatus]::ConnectFailure) {
                        return ("STOPPED " + $st + " chunk=" + $i + " try=" + $try)
                    }
                    Start-Sleep -Seconds 10
                } catch {
                    return ("STOPPED " + $_.Exception.GetType().Name + " chunk=" + $i + " try=" + $try)
                }
            }
            if ($i -ge $chunks.Count) { return ("OK try=" + $try) }
            return ("GAVE_UP chunk=" + $i + " try=" + $try)
        }
    } catch {
        Write-Host ("[VOICE] startup voice job not started: " + $_.Exception.GetType().Name) -ForegroundColor Yellow
    }
}
function Test-StartupVoiceJob {
    $j = $script:startupVoiceJob
    if ($null -eq $j -or $j.State -eq 'Running' -or $j.State -eq 'NotStarted') { return }
    $res = ""
    try { $res = [string](Receive-Job $j -ErrorAction SilentlyContinue | Select-Object -Last 1) } catch { $res = "" }
    Remove-Job $j -Force -ErrorAction SilentlyContinue
    $script:startupVoiceJob = $null
    if ($res -like "OK*") { Write-Host ("[VOICE] startup voice played (" + $res + ")") -ForegroundColor Cyan }
    else { Write-Host ("[VOICE] startup voice not played (" + $res + ")") -ForegroundColor Yellow }
}

try {
    while ($true) {
        # RssMarket関数はアドイン側から自動更新されるため、2秒ごとの強制再計算は行わない。
        # 強制再計算するとRSS更新と衝突し、Excel固有の0x800AC472が発生する。
        $now = Get-Date
        $loopJst = Get-JstNow
        Step-VoiceQueue
        $script:loopTimer = [Diagnostics.Stopwatch]::StartNew(); $script:loopLastMs = 0; $script:loopMarks = New-Object System.Collections.Generic.List[string]
        if ($StopAfterClose -and $now.TimeOfDay -ge [TimeSpan]::Parse("23:59:00")) {
            if (Test-Path $statsScript) {
                try { & $statsScript -RecordsRoot $dataRoot -OutputJson $statsJsonPath -OutputCsv (Join-Path $PSScriptRoot "kioxia_time_stats.csv") }
                catch { Write-Host "[STATS] 引け後統計: 保留" -ForegroundColor DarkYellow }
            }
            Invoke-SerializedSpeak $speaker "東証と夜間PTSの記録を終了し、キオクシアの時間帯統計を更新しました。"
            Wait-VoiceQueue 120   # the records are closed: let the last voice finish
            break
        }
        if ($now.ToString("yyyy-MM-dd") -ne $activeDay) {
            $activeDay=$now.ToString("yyyy-MM-dd")
            $pricedTodayTickers=@{}
            $previous=@{}; $history=@{}; $preopenHistory=@{}; $preopenState=@{}; $seenTicks=@{}; $creditSaved=@{}; $orHigh=@{}; $orLow=@{}; $orStart=@{}; $orWaiting=@{}; $script:s8Absorb=@{}; $or5High=@{}; $or5Low=@{}; $minuteBars=@{}; $currentMinuteBars=@{}; $dayHigh=@{}; $dayLow=@{}; $daySince=@{}; $pmAboveSince=@{}; $pmBelowSince=@{}; $lastSignal=@{}; $lastHoldSpoken=@{}; $loggedSignals=@{}
            $kioFlowCandidate=""; $lastKioFlowSpoken=""; $lastKioFlowSpokenAt=Get-Date "2000-01-01"
            $lastPreopenVoice=""; $lastOpenDecisionVoice=""; $spokenRuleSignals=@{}; $spokenNewPicks=@{}; $holdingVoiceMorningDone=$false; $holdingVoiceCloseDone=$false; $preopenGapSpoken=$false; $ptsBadgeSpoken=$false
            $lastPtsBand=0; $lastPtsVoiceAt=Get-Date "2000-01-01"
            $tdnetDisclosures=@(); $lastTdnetFetchAt=Get-Date "2000-01-01"; $tdnetStatus="取得待ち"; $lastIrVoiceCodes=@{}; $irDynamicSlots=@{}
            $loadedHoldDay=""; $holdFinalized=$false; $holdFinalizedAt=$null; $holdEntryCaptured=$false; $finalHoldTop5=@()
        }
        # STATS DAILY REFRESH: once after the TSE session is complete.
        if ($now.TimeOfDay -ge [TimeSpan]::Parse("15:35:00") -and $lastStatsRefreshDay -ne $activeDay) {
            if (Test-Path $statsScript) {
                try {
                    & $statsScript -RecordsRoot $dataRoot -OutputJson $statsJsonPath -OutputCsv (Join-Path $PSScriptRoot "kioxia_time_stats.csv")
                    if (Test-Path $statsJsonPath) {
                        $kioxiaStats = Get-Content -Raw -Encoding UTF8 $statsJsonPath | ConvertFrom-Json
                        $statsStatus = if ($null -ne $kioxiaStats.status) { [string]$kioxiaStats.status } else { "ACCUMULATING" }
                    }
                    $lastStatsRefreshDay = $activeDay
                    Write-Host ("[STATS] daily refresh: " + $statsStatus) -ForegroundColor Green
                } catch {
                    $statsStatus = "WARN / REFRESH FAILED"
                    Write-Host "[STATS] daily refresh failed - Collector continues" -ForegroundColor DarkYellow
                }
            }
        }

        $dayDir = Join-Path $dataRoot $now.ToString("yyyy-MM-dd")
        New-Item -ItemType Directory -Force -Path $dayDir | Out-Null
        $tickCsv = Join-Path $dayDir "ticks.csv"
        $supplyCsv = Join-Path $dayDir "under_over.csv"
        $snapshotCsv = Join-Path $dayDir "market_snapshots.csv"
        $preopenCsv = Join-Path $dayDir "preopen.csv"
        $creditCsv = Join-Path $dayDir "credit_supply.csv"
        $ptsCsv = Join-Path $dayDir "kioxia_jnx_pts.csv"
        $irPtsCsv = Join-Path $dayDir "ir_pts_snapshots.csv"
        $signalCsv = Join-Path $dayDir "trade_signals.csv"
        $conditionCsv = Join-Path $dayDir "condition_log.csv"
        $holdFinalCsv = Join-Path $dayDir "overnight_hold_final.csv"
        $holdFinalMarker = Join-Path $dayDir "overnight_hold_finalized.json"
        $holdImmutableJson = Join-Path $dayDir "overnight_hold_immutable.json"
        Ensure-Csv $tickCsv "captured_at,ticker,name,exchange_time,price,direction_estimate,bid,ask,note"
        Ensure-Csv $supplyCsv "captured_at,ticker,name,price,over,under,under_ratio,over_under_change,vwap"
        Ensure-Csv $snapshotCsv "captured_at,ticker,name,price,volume,vwap,bid,ask,bid_qty,ask_qty,market_sell,market_buy,over,under"
        Ensure-Csv $preopenCsv "captured_at,ticker,name,reference_price,quote_center,gap_pct,bid,ask,bid_qty,ask_qty,market_sell,market_buy,market_imbalance,over,under,under_ratio,quote_change_1m_pct,quote_change_5m_pct,special_sell,special_buy,score,plan"
        Ensure-Csv $creditCsv "captured_at,ticker,name,credit_sell,credit_sell_weekly_change,credit_buy,credit_buy_weekly_change,credit_ratio"
        Ensure-Csv $ptsCsv "captured_at,ticker,name,pts_date,exchange_time,price,tse_close,gap_pct,volume,tse_volume,pts_volume_ratio,turnover,vwap,bid,ask,spread_pct,bid_qty,ask_qty,over,under,under_ratio,last_tick,bias_score,expectation_score,stance"
        Ensure-Csv $irPtsCsv "captured_at,code,ticker,name,disclosure_time,material_label,material_score,title,official_url,pts_price,tse_close,gap_pct,turnover,spread_pct,under_ratio,pts_score,total_score,judgement"
        Ensure-Csv $signalCsv "captured_at,ticker,name,signal,strategy,signal_bar,entry,stop,target1,target2,market_state,breadth_pct,sector_breadth_pct,hold_signal,hold_score"
        # ユーザー依頼（2026-09-15・引け後分析）: シグナルが発火しなかった銘柄について「そもそも
        # 条件外だったのか、あと一歩で届かなかったのか」を後から検証できるよう、実際に発火したものだけ
        # ではなく、毎分すべての銘柄の条件評価値そのものを記録する。売買判定ロジック自体は変更しない。
        Ensure-Csv $conditionCsv "captured_at,ticker,name,price,vwap,ema9,ema20,trend_long,trend_short,or5_high,or5_low,or15_high,or15_low,bar_burst,flow_bias,whipsaw,chase_guard,or5_long,or5_short,or15_long,or15_short,pullback_long,pullback_short,signal,strategy"
        Ensure-Csv $holdFinalCsv "finalized_at,rank,ticker,name,hold_signal,hold_score,reference_price_1525,vwap,or15_high,or15_low,pm_above_minutes,pm_below_minutes,close_location_pct,market_state,breadth_pct,sector_breadth_pct,flow_bias,under_ratio"
        if ($orRestoredDay -ne $activeDay) {
            $orRestoredDay = $activeDay
            if ($now.TimeOfDay -ge [TimeSpan]::Parse("09:00:00")) {
                try {
                    $restoredOr = Restore-Or15FromTicks $tickCsv $orHigh $orLow $orStart $snapshotCsv
                    Write-Host ("[OR15] restored from today's ticks.csv: " + $restoredOr + " stocks") -ForegroundColor Green
                } catch {
                    Write-Host ("[OR15] WARN / restore failed - Collector continues: " + $_.Exception.Message) -ForegroundColor DarkYellow
                }
            }
        }
        if($loadedHoldDay -ne $activeDay){
            $loadedHoldDay=$activeDay
            try {
                $savedFinal=@(Import-Csv -Encoding UTF8 $holdFinalCsv | Where-Object { -not [string]::IsNullOrWhiteSpace([string]$_.ticker) })
                if($savedFinal.Count -gt 0){
                    $finalHoldTop5=@($savedFinal|ForEach-Object{
                        $_|Add-Member -NotePropertyName price -NotePropertyValue $_.reference_price_1525 -Force
                        $_|Add-Member -NotePropertyName or_high -NotePropertyValue $_.or15_high -Force
                        $_|Add-Member -NotePropertyName or_low -NotePropertyValue $_.or15_low -Force
                        $_
                    })
                }
            } catch {}
            if(Test-Path $holdFinalMarker){
                try{$marker=Get-Content -Raw -Encoding UTF8 $holdFinalMarker|ConvertFrom-Json;$holdFinalized=$true;$holdFinalizedAt=[string]$marker.finalized_at}catch{}
            }
            try { $holdHistory=@(Import-Csv -Encoding UTF8 $holdHistoryPath) } catch { $holdHistory=@() }
            $holdStats=Get-OvernightHoldStats $holdHistory
        }

        if ($script:deferFirstTdnet) {
            $script:deferFirstTdnet = $false
            $lastTdnetFetchAt = $now
        } elseif (($now-$lastTdnetFetchAt).TotalSeconds -ge 120) {
            try {
                $freshTdnet = @(Get-TdnetDisclosures $now)
                if($freshTdnet.Count -gt 0){$tdnetDisclosures=$freshTdnet; $tdnetStatus=("TDnet確認済み "+$freshTdnet.Count+"件"); $tdnetLastOkAt=$now}
                else{$tdnetStatus="TDnet取得0件・確認待ち"}
            } catch {
                $tdnetStatus="TDnet取得失敗・推定禁止"
            }
            $lastTdnetFetchAt=$now
            # OWNER 2026-11-03 「急変カードを作って」: the day's TDnet list (time, code, title, link) for the cockpit's 急変 card.
            # Display only; a failed write never stops the Collector.
            try {
                $tdnetView = [ordered]@{
                    schema_version = '100b-v10-tdnet-today-v1'; date = $now.ToString('yyyy-MM-dd'); fetched_at = $now.ToString('yyyy-MM-ddTHH:mm:ss')
                    status = [string]$tdnetStatus
                    last_ok_at = if ($null -ne $tdnetLastOkAt) { $tdnetLastOkAt.ToString('yyyy-MM-ddTHH:mm:ss') } else { $null }
                    items = @($tdnetDisclosures | Select-Object -First 3000 | ForEach-Object { [ordered]@{ code = [string]$_.code; time = [string]$_.time; title = [string]$_.title; url = [string]$_.url } })
                    real_submit_allowed = $false; trade_instruction = $false
                }
                Write-AtomicUtf8 (Join-Path $PSScriptRoot 'tdnet_today_v1.json') ($tdnetView | ConvertTo-Json -Depth 4 -Compress)
            } catch {}

            # 引け後(15:30以降)の開示のうち好材料判定(スコア>0・非ブロック)の銘柄を、
            # 固定100銘柄リスト外でも動的追跡枠(IR_DYNAMIC_PTS)へ登録する。
            # 登録は新規銘柄1件ごとに数式十数個を追加するのみで、起動時のような
            # 一括追加は行わないためCOM負荷は小さい。枠(既定30件)を超えたら追加しない。
            $fixedTickerCodes = @($stocks | ForEach-Object { ($_.Ticker -replace '\.T$','') })
            foreach ($disclosure in @($tdnetDisclosures)) {
                if ([string]$disclosure.time -lt "15:30") { continue }
                $dynCode = [string]$disclosure.code
                if ($fixedTickerCodes -contains $dynCode) { continue }
                if ($irDynamicSlots.ContainsKey($dynCode)) { continue }
                if ($irDynamicSlots.Count -ge $irDynamicCapacity) { continue }
                if ($null -eq $irDynamicSheet) { continue }
                $dynAssessment = Get-IrMaterialAssessment ([string]$disclosure.title)
                if ($dynAssessment.blocked -or [double]$dynAssessment.score -le 0) { continue }
                $dynRowNum = $irDynamicSlots.Count + 2
                $dynTseTicker = "$dynCode.T"; $dynJnxTicker = "$dynCode.JNX"
                Invoke-ExcelCom -Label "IR動的コード設定" -Action { $irDynamicSheet.Cells.Item($dynRowNum,1).Value2 = $dynCode } | Out-Null
                Invoke-ExcelCom -Label "IR動的TSE式設定" -Action { $irDynamicSheet.Cells.Item($dynRowNum,2).FormulaLocal = '=RssMarket("' + $dynTseTicker + '","現在値")' } | Out-Null
                $dynJnxCols = @("現在値","現在値詳細時刻","出来高","出来高加重平均","最良買気配値","最良売気配値","最良買気配数量1","最良売気配数量1","OVER気配数量","UNDER気配数量","歩み1","現在日付")
                for ($dynJc=0; $dynJc -lt $dynJnxCols.Count; $dynJc++) {
                    $dynCol = $dynJc + 3
                    $dynFormula = '=RssMarket("' + $dynJnxTicker + '","' + [string]$dynJnxCols[$dynJc] + '")'
                    Invoke-ExcelCom -Label "IR動的JNX式設定" -Action { $irDynamicSheet.Cells.Item($dynRowNum,$dynCol).FormulaLocal = $dynFormula } | Out-Null
                }
                $irDynamicSlots[$dynCode] = $dynRowNum
                Write-Host ("IR動的追跡に追加: " + $dynCode + "（" + $disclosure.name + "） " + $disclosure.title) -ForegroundColor Cyan
            }
        }

        $valueRead = Invoke-ExcelComRead -Label "リアルタイム値取得" -Action {
            [pscustomobject]@{ Data = $sheet.Range("E2:AJ101").Value2 }
        }
        if ($valueRead.ok -ne $true) {
            # No board this loop: publish fail-closed (no prices) and try again
            # next loop. A non-busy error still stops the Collector as before.
            $script:excelComTelemetry.consecutive_failed_loops++
            $failText = (New-ExcelComFailClosedPayload $now (Get-ExcelComReason $valueRead)) | ConvertTo-Json -Depth 6
            Write-AtomicUtf8 $jsonPath $failText
            if (Test-Path (Join-Path (Split-Path $PSScriptRoot -Parent) "index.html")) { $null = Publish-OptionalCockpitMirror $cockpitJsonPath $failText }
            if ($valueRead.error_class -ceq "OTHER") { throw ("リアルタイム値取得：Excel COM エラー " + $script:excelComTelemetry.last_event.code) }
            Step-VoiceQueue
            Start-Sleep -Seconds $IntervalSeconds
            continue
        }
        Step-VoiceQueue
        Add-LoopMark 'excel_read'
        $script:excelComTelemetry.consecutive_failed_loops = 0
        $values = $valueRead.value.Data
        $codeColumn = $null
        $codeRead = Invoke-ExcelComRead -Label "銘柄コード照合" -Action {
            [pscustomobject]@{ Data = $sheet.Range("B2:B101").Value2 }
        }
        if ($codeRead.ok -eq $true -and $null -ne $codeRead.value) { $codeColumn = $codeRead.value.Data }
        $symbolMismatchCount = 0
        $symbolMismatchSamples = @()
        $diagnosticSamples = @()
        $jnxExpectedOpen = Test-JnxSession $now
        if (-not $jnxExpectedOpen) {
            $jnxStatus = "OFF / MARKET CLOSED"
        } elseif ($jnxReady) {
            $jnxStatus = "READY"
        } else {
            $jnxStatus = "WARN / UNAVAILABLE"
        }

        $jnxValues = $null
        if ($jnxReady -and $null -ne $jnxSheet) {
            try {
                $jnxPacket = Invoke-ExcelCom -Label "JNXリアルタイム値取得" -Action {
                    if ($null -eq $jnxSheet) { throw "KIOXIA_JNX worksheet is unavailable." }
                    $range = $jnxSheet.Range("B2:P101")
                    if ($null -eq $range) { throw "KIOXIA_JNX range is unavailable." }
                    [pscustomobject]@{ Data = $range.Value2 }
                }
                if ($null -ne $jnxPacket) { $jnxValues = $jnxPacket.Data }
            } catch {
                $jnxReady = $false
                $jnxSheet = $null
                $jnxValues = $null
                if ($jnxExpectedOpen) {
                    $jnxStatus = "WARN / LIVE READ FAILED"
                    Write-Host "[JNX] WARN / LIVE READ FAILED - Collector continues" -ForegroundColor DarkYellow
                } else {
                    $jnxStatus = "OFF / MARKET CLOSED"
                }
            }
        }
        # OWNER 2026-10-22: futures and index quotes, record only (see FUT_INDEX above).
        $d045Config = if ($futIndexReady) { Get-D045Config } else { $null }
        if ($futIndexReady -and $null -eq $d045Config) {
            $futIndexReady = $false   # switched off or config gone: stays off until restart
            Write-Host "[FUT_INDEX] OFF - switched off by local config (latched)" -ForegroundColor DarkYellow
        }
        if ($futIndexReady -and $null -ne $futIndexSheet) {
            try {
                $fiPacket = Invoke-ExcelCom -Label "先物指数値取得" -Action {
                    [pscustomobject]@{ Data = $futIndexSheet.Range("A2:J" + [string]($futIndexDefs.Count + 1)).Value2 }
                }
                $fiCsv = Join-Path $dayDir "futures_index.csv"
                Ensure-Csv $fiCsv "captured_at,key,code,configured_month,contract_code,contract_month_seen,status,name,price,source_clock,source_precision,lag_seconds,lag_min_seconds,lag_max_seconds,change_pct,volume,vwap,ask,bid,open_interest"
                $fiNow = Get-Date
                $fiLines = New-Object System.Collections.Generic.List[string]
                for ($i=0; $i -lt $futIndexDefs.Count; $i++) {
                    $fiDef = $futIndexDefs[$i]
                    $fiRowVals = @(for ($j=1; $j -le 10; $j++) { Get-TableValue $fiPacket.Data ($i + 1) $j 10 })
                    $fiVals = @($fiRowVals[1..9])
                    $isFut = ($fiDef.Fn -eq "RssFOPMarket")
                    $isFx = ($fiDef.Fn -eq "RssFXMarket")
                    $fiPrecision = if ($isFut) { "second" } else { "minute" }
                    $fiMonth = if ($isFut) { [string]$d045Config.contract_month.($fiDef.Key) } else { "" }
                    $fiSeen = if ($isFut) { ConvertTo-D045Month $fiVals[8] } else { $null }
                    $fiStatus = "OK"
                    if ($isFut) {
                        if (-not (Test-D045Month $fiMonth $fiNow)) { $fiStatus = "NO_VALID_MONTH_OR_EXPIRED" }
                        elseif ($fiSeen -ne $fiMonth) { $fiStatus = "MONTH_NOT_CONFIRMED" }
                    }
                    if ($fiStatus -eq "OK" -and ($null -eq $fiVals[0] -or [string]::IsNullOrWhiteSpace([string]$fiVals[0]))) { $fiStatus = "NO_VALUE" }
                    # audit 1c20526 (3) / OWNER 2026-11-20 "RSS error values are recorded as RSS_ERROR, never as a price": an Excel error
                    # (COM returns it as an Int32 code such as -2146826246 = #N/A) or a value that is not a number
                    if ($fiStatus -eq "OK") {
                        $fiNum = 0.0
                        $fiV0 = $fiVals[0]
                        if (($fiV0 -is [int] -and [int]$fiV0 -le -2146826200 -and [int]$fiV0 -ge -2146826300) -or
                                -not [double]::TryParse([string]$fiV0, [System.Globalization.NumberStyles]::Float, [System.Globalization.CultureInfo]::InvariantCulture, [ref]$fiNum)) {
                            $fiStatus = "RSS_ERROR"
                        }
                    }
                    if ($isFx -and $fiStatus -eq "OK") {
                        # an FX value whose update date is not today is recorded as old (never as today's value)
                        $fxDate = Get-FxQuoteDate $fiVals[1]
                        if ($null -eq $fxDate) { $fiStatus = "STALE_DATE_UNKNOWN" }
                        elseif ($fxDate -ne $fiNow.ToString("yyyy-MM-dd")) { $fiStatus = "STALE_OLD_DATE" }
                    }
                    $fiClock = $null
                    $fiLag = @{ Exact = ""; Min = ""; Max = "" }
                    if ($fiStatus -eq "OK" -or ($isFx -and $fiStatus -like "STALE_*")) {
                        $fiClock = ConvertTo-FutIndexClock $fiVals[1] $fiPrecision
                        $fiLag = Get-FutIndexLag $fiNow ([string]$fiClock) $fiPrecision
                    }
                    # old FX values keep their price and clock in the record, marked by the status
                    $ok = ($fiStatus -eq "OK" -or ($isFx -and $fiStatus -like "STALE_*"))
                    $fiChange = $(if ($ok) { [string]$fiVals[2] } else { "" })
                    $fiOi = $(if ($ok) { [string]$fiVals[7] } else { "" })
                    if ($isFx) {
                        # change_pct from 現在値(Bid) and 前日終値(Bid); no open interest for FX
                        $fiChange = ""
                        $fiOi = ""
                        $fxNow = 0.0; $fxPrev = 0.0
                        if ($ok -and [double]::TryParse([string]$fiVals[0], [ref]$fxNow) -and [double]::TryParse([string]$fiVals[7], [ref]$fxPrev) -and $fxPrev -gt 0) {
                            $fiChange = [string][Math]::Round(($fxNow / $fxPrev - 1) * 100, 3)
                        }
                    }
                    $fiCells = @($fiNow.ToString("yyyy-MM-ddTHH:mm:sszzz"), $fiDef.Key, $fiDef.Code, $fiMonth,
                        [string]$fiRowVals[0], [string]$fiSeen, $fiStatus, $fiDef.Name,
                        $(if ($ok) { [string]$fiVals[0] } else { "" }), [string]$fiClock, $fiPrecision,
                        $fiLag.Exact, $fiLag.Min, $fiLag.Max,
                        $fiChange, $(if ($ok) { [string]$fiVals[3] } else { "" }),
                        $(if ($ok) { [string]$fiVals[4] } else { "" }), $(if ($ok) { [string]$fiVals[5] } else { "" }),
                        $(if ($ok) { [string]$fiVals[6] } else { "" }), $fiOi)
                    $fiLines.Add((@($fiCells | ForEach-Object { '"' + ([string]$_).Replace('"', '""') + '"' }) -join ','))
                }
                Add-RecordLines $fiCsv $fiLines
            } catch {
                $futIndexReady = $false
                $futIndexSheet = $null
                Write-Host "[FUT_INDEX] WARN / READ FAILED - recorder suspended, Collector continues" -ForegroundColor DarkYellow
            }
        }
        # OWNER 2026-10-23 Phase 2: SCALP8 prints and 10-level boards, record only (see SCALP8 above).
        # OWNER 2026-10-27: a failed setup is tried again (from 08:50, every 30 s, at most 10 times, short Excel waits)
        # and its reason is written to records/<day>/scalp8_errors.csv.
        if (-not $scalp8Ready -and $null -ne $scalp8StartConfig -and $null -ne $scalp8SetupError -and
                $scalp8SetupTries -lt 10 -and (Get-Date).ToString("HH:mm") -ge "08:50" -and
                (Get-Date) -ge $scalp8SetupRetryAt -and $null -ne (Get-Scalp8Config)) {
            try {
                $s8ErrCsv = Join-Path $dayDir "scalp8_errors.csv"
                Ensure-Csv $s8ErrCsv "captured_at,fail_count,retry_after_s,reason"
                Add-RecordLines $s8ErrCsv @(((Get-Date).ToString("yyyy-MM-dd HH:mm:ss.fff") + ",setup" + [string]$scalp8SetupTries + ",30," + $scalp8SetupError))
            } catch { }
            Initialize-Scalp8 -Retries 8
        }
        $scalp8Config = if ($scalp8Ready) { Get-Scalp8Config } else { $null }
        if ($scalp8Ready -and $null -eq $scalp8Config) {
            $scalp8Ready = $false   # switched off or config gone: stays off until restart
            Write-Host "[SCALP8] OFF - switched off by local config (latched)" -ForegroundColor DarkYellow
        }
        # OWNER 2026-11-08 「SCALP8を2秒おき」: the same read as a block, dot-sourced here and again from the wait at the end of the
        # loop (same scope, same variables). A busy Excel waits at most about 2 s (8 tries of 250 ms), then the usual retry later.
        $scalp8ReadBlock = {
        if ($scalp8Ready -and $null -ne $scalp8Sheet -and (Get-Date) -ge $scalp8RetryAt) {
            $scalp8LastReadAt = Get-Date
            try {
                $s8Started = Get-Date
                $s8Packet = Invoke-ExcelCom -Retries 8 -Label "SCALP8値取得" -Action {
                    [pscustomobject]@{ Data = $scalp8Sheet.Range($scalp8Sheet.Cells.Item(1, 1), $scalp8Sheet.Cells.Item($scalp8TickFirstRow + $scalp8TickRows - 1, $scalp8BlockWidth * $scalp8Codes.Count)).Value2 }
                }
                $s8Now = Get-Date
                $s8ReadMs = [int]($s8Now - $s8Started).TotalMilliseconds
                $scalp8Seq++
                $s8Data = $s8Packet.Data
                $s8TickCsv = Join-Path $dayDir "scalp8_ticks.csv"
                $s8BoardCsv = Join-Path $dayDir "scalp8_board.csv"
                $s8DiagCsv = Join-Path $dayDir "scalp8_diag.csv"
                Ensure-Csv $s8TickCsv "captured_at,ticker,exchange_time,price,volume,side_estimate,best_bid,best_ask,read_seq,batch"
                $s8BoardHeader = "captured_at,ticker,read_seq," + ((1..10 | ForEach-Object { "ask$_,ask_qty$_,bid$_,bid_qty$_" }) -join ",")
                Ensure-Csv $s8BoardCsv $s8BoardHeader
                Ensure-Csv $s8DiagCsv "captured_at,read_seq,read_ms,ticker,window,new_ticks,gap_suspected"
                $s8Stamp = $s8Now.ToString("yyyy-MM-dd HH:mm:ss.fff")
                $s8TickLines = New-Object System.Collections.Generic.List[string]
                $s8BoardLines = New-Object System.Collections.Generic.List[string]
                $s8DiagLines = New-Object System.Collections.Generic.List[string]
                $s8VolCsv = Join-Path $dayDir "scalp8_volume_check.csv"
                Ensure-Csv $s8VolCsv "captured_at,read_seq,ticker,volume,delta,new_shares,missing_shares,candidates,gap"
                $s8VolLines = New-Object System.Collections.Generic.List[string]
                for ($i = 0; $i -lt $scalp8Codes.Count; $i++) {
                    $c = 1 + $scalp8BlockWidth * $i
                    $code = [string]$scalp8Codes[$i]
                    $ask = $s8Data[3, $c]
                    $bid = $s8Data[3, ($c + 2)]
                    $keys = New-Object System.Collections.Generic.List[string]
                    $s8Vols = New-Object System.Collections.Generic.List[double]
                    $s8Volume = $s8Data[2, $c]
                    for ($r = $scalp8TickFirstRow; $r -lt $scalp8TickFirstRow + $scalp8TickRows; $r++) {
                        $tm = $s8Data[$r, $c]; $vol = $s8Data[$r, ($c + 1)]; $px = $s8Data[$r, ($c + 2)]
                        if ($vol -is [double] -and $px -is [double] -and $vol -gt 0 -and $px -gt 0) {
                            $tt = if ($tm -is [double]) { [TimeSpan]::FromSeconds([Math]::Round(($tm % 1) * 86400)).ToString("hh\:mm\:ss") } else { ([string]$tm).Trim() }
                            $keys.Add($tt + "|" + [string]$px + "|" + [string]$vol)
                            $s8Vols.Add([double]$vol)
                        }
                    }
                    $first = -not $scalp8PrevKeys.ContainsKey($code)
                    $s8Delta = $null
                    if ($s8Volume -is [double] -and $scalp8PrevVolume.ContainsKey($code)) { $s8Delta = $s8Volume - [double]$scalp8PrevVolume[$code] }
                    if ($s8Volume -is [double]) { $scalp8PrevVolume[$code] = $s8Volume }
                    $diff = Get-Scalp8NewTicksByVolume $scalp8PrevKeys[$code] $keys $s8Vols $s8Delta
                    if ($null -ne $diff.Missing -and ($diff.Missing -ne 0 -or $diff.Gap -or ($scalp8Seq % 30) -eq 1)) {
                        $s8NewShares = [double]$s8Delta - [double]$diff.Missing
                        $s8VolLines.Add((@($s8Stamp, [string]$scalp8Seq, $code, [string]$s8Volume, [string]$s8Delta, [string]$s8NewShares, [string]$diff.Missing, [string]$diff.Candidates, [string]([bool]$diff.Gap)) -join ","))
                    }
                    $scalp8PrevKeys[$code] = $keys
                    $batch = if ($first) { "initial" } elseif ($diff.Gap) { "gap" } else { "" }
                    $newTicks = @($diff.New)
                    for ($k = $newTicks.Count - 1; $k -ge 0; $k--) {   # oldest first
                        $parts = ([string]$newTicks[$k]).Split("|")
                        # the first read holds older prints: the quotes of this read say nothing about them
                        $side = if ($first) { "" } else { Get-Scalp8Side ([double]$parts[1]) $bid $ask }
                        $s8TickLines.Add((@($s8Stamp, $code, $parts[0], $parts[1], $parts[2], $side, [string]$bid, [string]$ask, [string]$scalp8Seq, $batch) -join ","))
                        if (-not $first -and $parts[0] -match '^\d\d:\d\d:\d\d$') {
                            $tSec = [int][TimeSpan]::Parse($parts[0]).TotalSeconds
                            $capSec = [int]$s8Now.TimeOfDay.TotalSeconds
                            if ($tSec -ge 32400 -and $tSec -le $capSec + 4) {
                                if (-not $script:s8Absorb.ContainsKey($code)) {
                                    $script:s8Absorb[$code] = [pscustomobject]@{ Prints = [Collections.ArrayList]::new(); Minutes = @{}; LastVoiceSec = -100000; Seq = 0; UsedSeq = 0; Fresh = $false; LastPrice = 0.0 }
                                }
                                Add-Scalp8AbsorbPrint $script:s8Absorb[$code] $tSec ([double]$parts[1]) ([double]$parts[2]) $side $bid ([bool]$diff.Gap)
                            }
                        }
                    }
                    if ($script:s8Absorb.ContainsKey($code)) {
                        $hit = Get-Scalp8AbsorbHit $script:s8Absorb[$code] ([int]$s8Now.TimeOfDay.TotalSeconds) $Scalp8AbsorbRatio
                        if ($null -ne $hit) {
                            $s8Name = [string](@($stocks | Where-Object { [string]$_.Ticker -eq ($code + ".T") } | Select-Object -First 1).Name)
                            if (-not $s8Name) { $s8Name = $code }
                            $absorbCsv = Join-Path $dayDir "absorb_voice.csv"
                            Ensure-Csv $absorbCsv "rang_at,ticker,name,sold_into_bid_60s,median_volume_per_minute,times,price_at_start,last_price,voice"
                            $voiced = -not $script:priceSourceMismatch
                            Invoke-SerializedSpeak $speaker ($s8Name + "、下で大口が売りを吸収しています。約定で確認しました。未検証です。")
                            Add-RecordLines $absorbCsv @((@((Get-Date).ToString("yyyy-MM-dd HH:mm:ss"), $code, $s8Name, [string]$hit.Sold, [string]$hit.Base, [string]$hit.X, [string]$hit.Start, [string]$hit.Last, $(if ($voiced) { "spoken" } else { "silent_price_mismatch" })) -join ","))
                        }
                    }
                    $boardVals = @(for ($lv = 1; $lv -le 10; $lv++) { for ($j = 0; $j -lt 4; $j++) { $bv = $s8Data[(2 + $lv), ($c + $j)]; if ($bv -is [double]) { [string]$bv } else { "" } } })
                    $boardText = $boardVals -join ","
                    if ($scalp8PrevBoard[$code] -cne $boardText -and ($boardVals | Where-Object { $_ -ne "" }).Count -gt 0) {
                        $scalp8PrevBoard[$code] = $boardText
                        $s8BoardLines.Add($s8Stamp + "," + $code + "," + [string]$scalp8Seq + "," + $boardText)
                    }
                    if ($newTicks.Count -gt 0 -or $diff.Gap -or ($scalp8Seq % 30) -eq 1) {
                        $s8DiagLines.Add((@($s8Stamp, [string]$scalp8Seq, [string]$s8ReadMs, $code, [string]$keys.Count, [string]$newTicks.Count, [string]([bool]$diff.Gap)) -join ","))
                    }
                }
                if ($s8TickLines.Count -gt 0) { $script:tickLastNewAt = $s8Now }   # OWNER 2026-12-09: the 歩み値 watch
                if ($s8TickLines.Count -gt 0) { Add-RecordLines $s8TickCsv $s8TickLines }
                if ($s8BoardLines.Count -gt 0) { Add-RecordLines $s8BoardCsv $s8BoardLines }
                if ($s8DiagLines.Count -gt 0) { Add-RecordLines $s8DiagCsv $s8DiagLines }
                if ($s8VolLines.Count -gt 0) { Add-RecordLines $s8VolCsv $s8VolLines }
                $scalp8FailCount = 0
            } catch {
                $scalp8FailCount++
                $s8Wait = [Math]::Min(300, 10 * [Math]::Pow(2, [Math]::Min(5, $scalp8FailCount - 1)))
                $scalp8RetryAt = (Get-Date).AddSeconds($s8Wait)
                $s8Reason = (([string]$_.Exception.GetType().Name) + ": " + ([string]$_.Exception.Message)) -replace '[\r\n,"]', ' '
                if ($s8Reason.Length -gt 200) { $s8Reason = $s8Reason.Substring(0, 200) }
                $script:scalp8Step = "read"
                $s8Reason = $s8Reason + (Get-Scalp8FailWhere $_)
                try {
                    $s8ErrCsv = Join-Path $dayDir "scalp8_errors.csv"
                    Ensure-Csv $s8ErrCsv "captured_at,fail_count,retry_after_s,reason"
                    Add-RecordLines $s8ErrCsv @(((Get-Date).ToString("yyyy-MM-dd HH:mm:ss.fff") + "," + [string]$scalp8FailCount + "," + [string]$s8Wait + "," + $s8Reason))
                } catch { }
                Write-Host "[SCALP8] WARN / READ FAILED - recorder suspended, Collector continues" -ForegroundColor DarkYellow
                Write-Host ("[SCALP8] retry in " + [string]$s8Wait + "s (" + [string]$scalp8FailCount + "): " + $s8Reason) -ForegroundColor DarkYellow
            }
        }
        }
        . $scalp8ReadBlock
        # OWNER 2026-12-09 「場中に歩み値が5分入らなかったら声とランプで知らせる」: once per stop in the voice, the lamp's file every 10 s
        # (and at once when the state changes). Any error here is ignored: the watch never stops the Collector.
        try {
            $twNow = Get-Date
            $tw = Get-TickWatchState $twNow $script:tickLastNewAt ([bool]$scalp8Ready) $script:tickWatchStartedAt
            if ($tw.State -eq 'STALLED') {
                if (-not $script:tickStallSpoken) {
                    Write-Host ("[TICK_WATCH] STALLED - no new SCALP8 trade for " + [string]$tw.Minutes + " min") -ForegroundColor Red
                    Invoke-SerializedSpeak $speaker "歩み値が5分入っていません。コクピットを起動し直してください。"
                    # audit 2026-12-10: only a voice that was tried counts (a price-source mismatch returns at once without trying,
                    # and the next look tries again); a tried voice, answered or not, is not repeated in the same stop
                    if ($null -ne $script:lastSpeakOk) { $script:tickStallSpoken = $true }
                }
            } else {
                $script:tickStallSpoken = $false
            }
            if (($twNow - $script:tickWatchWrittenAt).TotalSeconds -ge 10 -or $tw.State -cne $script:tickWatchLastState) {
                $twLast = if ($null -ne $script:tickLastNewAt) { $script:tickLastNewAt.ToString("yyyy-MM-ddTHH:mm:ss+09:00") } else { "" }
                $twText = ([ordered]@{ schema_version = '100b-v10-tick-watch-v1'; checked_at = $twNow.ToString("yyyy-MM-ddTHH:mm:ss+09:00");
                    state = [string]$tw.State; stalled_minutes = [int]$tw.Minutes; last_new_tick_at = $twLast;
                    real_submit_allowed = $false; trade_instruction = $false }) | ConvertTo-Json -Compress
                Write-AtomicUtf8 (Join-Path $PSScriptRoot "tick_watch_v1.json") $twText   # audit 2026-12-10: no moment without the file
                $script:tickWatchWrittenAt = $twNow
                $script:tickWatchLastState = [string]$tw.State
            }
        } catch { }
        # OWNER 2026-10-23 夜: the OWNER's real holdings, read only, this PC only (see REAL_POS above).
        if ($realPosReady -and $null -eq (Get-RealPosConfig)) {
            $realPosReady = $false   # switched off: stays off until restart. Only unreadable: the next line lets the cycle retry
            $realPosSetupFailed = (-not $script:realPosLatched)   # a config that could only not be read this time comes back through the cycle's retry
            Write-Host ("[REAL_POS] OFF - " + $(if ($script:realPosLatched) { "switched off by local config (latched)" } else { "local config not readable, retried from the cycle" })) -ForegroundColor DarkYellow
        }
        # OWNER 2026-11-07 「設定を切ったら、警告の秒数と旗を下ろす」
        if ($realPosSetupFailed -and $script:realPosLatched) { $realPosSetupFailed = $false }
        $realPosSeq++
        $rpFail = ""
        if ($realPosSetupFailed -and -not $realPosReady -and ($realPosSeq % $realPosEvery) -eq 1 -and (Get-Date) -ge $realPosRetryAt -and $null -ne (Get-RealPosConfig)) {
            try {
                $realPosSheet = Initialize-RealPosSheet -Retries 8
                $realPosReady = $true
                $realPosSetupFailed = $false
                $realPosFailCount = 0
                $realPosRetryAt = [datetime]::MinValue
                Write-Host "[REAL_POS] READY after a failed start (read only, this PC only)" -ForegroundColor Green
            } catch {
                $realPosSheet = $null
                $rpFail = "SETUP " + ([string]$_.Exception.GetType().Name) + ": " + ([string]$_.Exception.Message)
            }
        }
        if ($realPosReady -and ($realPosSeq % $realPosEvery) -eq 1 -and (Get-Date) -ge $realPosRetryAt) {
            try {
                # OWNER 2026-11-06 「1回の待ち時間を板の読み取りと同じ短さ（約2秒）にして」: 8 tries of 250 ms instead of the default 60 s, so a busy Excel does not hold the loop
                if ($null -eq $realPosSheet) { $realPosSheet = Invoke-ExcelCom -Retries 8 -Label "実保有シート確認" -Action { $book.Worksheets.Item("REAL_POS") } }
                $rpLast = $realPosExecTop + $realPosRows + 2
                $rpPacket = Invoke-ExcelCom -Retries 8 -Label "実保有取得" -Action {
                    [pscustomobject]@{ Data = $realPosSheet.Range($realPosSheet.Cells.Item(1, 1), $realPosSheet.Cells.Item($rpLast, 20)).Value2 }
                }
                $rpData = $rpPacket.Data
                $rpMargin = $null
                foreach ($h in @($realPosMarginTop, ($realPosMarginTop + 1), ($realPosMarginTop + 2))) {
                    $rpMargin = ConvertFrom-RealPosBlock $rpData $h $realPosRows 20
                    if ($null -ne $rpMargin) { break }
                }
                $rpCash = $null
                foreach ($h in @($realPosCashTop, ($realPosCashTop + 1), ($realPosCashTop + 2))) {
                    $rpCash = ConvertFrom-RealPosBlock $rpData $h $realPosRows 20
                    if ($null -ne $rpCash) { break }
                }
                $rpExec = $null
                foreach ($h in @($realPosExecTop, ($realPosExecTop + 1), ($realPosExecTop + 2))) {
                    $rpExec = ConvertFrom-RealPosBlock $rpData $h $realPosRows 20
                    if ($null -ne $rpExec) { break }
                }
                # OWNER 2026-11-07: a list without its header is not a success. The file is not rewritten, so the screen falls to 読めません.
                if (-not (Test-AccountListsReady $rpMargin $rpExec)) {
                    $rpFail = "LIST_NOT_READY margin=" + [string]($null -ne $rpMargin) + " executions=" + [string]($null -ne $rpExec)
                } else {
                $rpToday = (Get-Date).ToString("yyyy/MM/dd")
                # OWNER 2026-11-14 「1行が壊れても全体が読めなくならないよう直す」: a row that cannot be turned into a record is skipped and counted (bad_rows), the rest of the list is kept.
                $rpBadRows = 0
                $rpExecRows = @(foreach ($p in @($rpExec)) { try { if ($null -ne $p -and (Get-RealPosDate $p."約定日") -eq $rpToday) {
                    [ordered]@{ at = Get-RealPosDate $p."約定日"; code = [string]$p."銘柄コード"; name = [string]$p."銘柄名称"; account = [string]$p."口座区分"
                                market = [string]$p."市場名称"; trade = [string]$p."取引"; side = [string]$p."売買"
                                qty = Get-RealPosNumber $p."約定数量"; price = Get-RealPosNumber $p."約定単価"; time = Get-RealPosExecTime $p } } } catch { $rpBadRows++ } })
                # OWNER 2026-11-20: the names of the execution list's columns (names only), to see where the time comes from
                $rpExecColumns = @(if (@($rpExec).Count -gt 0 -and $null -ne @($rpExec)[0]) { @(@($rpExec)[0].PSObject.Properties | ForEach-Object { [string]$_.Name }) })
                $rpMarginRows = @(foreach ($p in @($rpMargin)) { try { if ($null -ne $p) {
                    [ordered]@{ code = [string]$p."銘柄コード"; name = [string]$p."銘柄名称"; account = [string]$p."口座区分"
                                market = [string]$p."建市場"; kind = [string]$p."信用区分"; term = [string]$p."弁済期限"; side = [string]$p."売買"
                                qty = Get-RealPosNumber $p."建玉数量"; price = Get-RealPosNumber $p."建値"; open_date = [string]$p."建日"
                                last = Get-RealPosNumber $p."時価"; pnl = Get-RealPosNumber $p."評価損益額"; pnl_pct = Get-RealPosNumber $p."評価損益率" } } } catch { $rpBadRows++ } })
                $rpCashRows = @(foreach ($p in @($rpCash)) { try { if ($null -ne $p) {
                    [ordered]@{ code = [string]$p."銘柄コード"; name = [string]$p."銘柄名称"; account = [string]$p."口座区分"
                                qty = Get-RealPosNumber $p."保有数量"; price = Get-RealPosNumber $p."平均取得価額"
                                last = Get-RealPosNumber $p."時価"; pnl = Get-RealPosNumber $p."評価損益額"; pnl_pct = Get-RealPosNumber $p."評価損益率" } } } catch { $rpBadRows++ } })
                $rpView = [ordered]@{
                    schema_version = "100b-v10-real-positions-v1"
                    updated_at = (Get-Date).ToString("yyyy-MM-ddTHH:mm:sszzz")
                    source = "MS2 RSS RssMarginPositionList / RssPositionList (read only)"
                    margin_state = $(if ($null -eq $rpMargin) { "NOT_READY" } else { "OK" })
                    cash_state = $(if ($null -eq $rpCash) { "NOT_READY" } else { "OK" })
                    executions_state = $(if ($null -eq $rpExec) { "NOT_READY" } else { "OK" })
                    margin = $rpMarginRows
                    cash = $rpCashRows
                    executions_today = $rpExecRows
                    executions_columns = $rpExecColumns
                    bad_rows = $rpBadRows
                    read_only = $true
                    real_submit_allowed = $false
                    trade_instruction = $false
                }
                Write-AtomicUtf8 $realPosFile ($rpView | ConvertTo-Json -Depth 5)
                $realPosLastOkAt = Get-Date
                $realPosFailCount = 0
                $realPosRetryAt = [datetime]::MinValue
                # OWNER 2026-11-14 Cursor audit ①: on 11/13 every read wrote the file and then threw PSArgumentException in the
                # stop-loss sum (Measure-Object -Property on [ordered] rows, Windows PowerShell 5.1), so the read was counted as
                # failed (503 times), the fail count went back to 1 each time (the 15 s retry, never 60 s without a read) and
                # neither the 損切り voice nor the 口座が読めていません voice was reached. The guard now has its own try:
                # a guard error is written to voice_guard.csv and never turns a read into a failure.
                try {
                $slClock = (Get-Date).TimeOfDay
                $slInSession = ($slClock -ge [TimeSpan]"09:00:00" -and $slClock -lt [TimeSpan]"11:30:00") -or ($slClock -ge [TimeSpan]"12:30:00" -and $slClock -lt [TimeSpan]"15:30:00")
                # OWNER 2026-11-05 「両建て中の銘柄の建玉は声を止めて赤い帯だけにして。両建てでない建玉は今のまま声も出す」: hedged = the same rule as the screen (short and long or cash in one code).
                $slShort = @($rpMarginRows | Where-Object { ([string]$_.side).Contains("売") } | ForEach-Object { [string]$_.code })
                $slLong = @(@($rpMarginRows | Where-Object { -not ([string]$_.side).Contains("売") }) + @($rpCashRows) | ForEach-Object { [string]$_.code })
                # OWNER 2026-11-07 「現物の一覧が読めないときは、両建てを『現物が読めていない』と表示し、損切りの声も止める」
                # OWNER 2026-11-11 「合計で−1万円でなる」「両方：どちらかで鳴る」: one position at −1万 or the total of the margin positions that are not hedged at −1万
                $slPlain = @($rpMarginRows | Where-Object { $null -ne $_.pnl -and -not ($slShort -contains [string]$_.code -and $slLong -contains [string]$_.code) })
                $slTotal = Get-GuardPnlSum $slPlain
                $slOne = @($slPlain | Where-Object { [double]$_.pnl -le -10000 }).Count -gt 0
                if ($slInSession -and $null -ne $rpCash -and ((Get-Date) - $stopLossVoiceAt).TotalSeconds -ge 12 -and $slPlain.Count -gt 0 -and ($slOne -or $slTotal -le -10000)) {
                    $stopLossVoiceAt = Get-Date
                    Invoke-SerializedSpeak $speaker "損切り"
                    Write-GuardVoiceLog $dayDir "損切り" $(if ($slOne -and $slTotal -le -10000) { "1銘柄と合計" } elseif ($slOne) { "1銘柄" } else { "合計" }) $slPlain.Count
                }
                # OWNER 2026-11-08 「直せるものは全てなおす」: the stop-loss voice is silent while the cash list is unread, so a long gap must be heard. Speaks only.
                if ($null -eq $rpCash) {
                    if ($null -eq $cashUnreadSince) { $cashUnreadSince = Get-Date }
                    if ($slInSession -and ((Get-Date) - $cashUnreadSince).TotalSeconds -ge 60 -and ((Get-Date) - $accountReadVoiceAt).TotalSeconds -ge 60) {
                        $accountReadVoiceAt = Get-Date
                        Invoke-SerializedSpeak $speaker "現物が読めていません"
                        Write-GuardVoiceLog $dayDir "現物が読めていません" ("読めない " + [string][int]((Get-Date) - $cashUnreadSince).TotalSeconds + "秒") 0
                    }
                } else {
                    $cashUnreadSince = $null
                }
                $script:guardErrorSince = $null
                } catch {
                    # audit e7abbe9: the type only (a conversion message can carry a value)
                    Write-GuardVoiceLog $dayDir "見張りの計算エラー" ([string]$_.Exception.GetType().Name) 0
                    # audit e7abbe9 「見張りの計算エラーで声を出す」: a guard that keeps failing must not be silent again (11/13). In session,
                    # after 60 s of failing guards, once a minute. Speaks only.
                    if ($null -eq $script:guardErrorSince) { $script:guardErrorSince = Get-Date }
                    $geClock = (Get-Date).TimeOfDay
                    $geInSession = ($geClock -ge [TimeSpan]"09:00:00" -and $geClock -lt [TimeSpan]"11:30:00") -or ($geClock -ge [TimeSpan]"12:30:00" -and $geClock -lt [TimeSpan]"15:30:00")
                    if ($geInSession -and ((Get-Date) - $script:guardErrorSince).TotalSeconds -ge 60 -and ((Get-Date) - $script:guardErrorVoiceAt).TotalSeconds -ge 60) {
                        $script:guardErrorVoiceAt = Get-Date
                        Invoke-SerializedSpeak $speaker "損切りの見張りが動いていません"
                        Write-GuardVoiceLog $dayDir "損切りの見張りが動いていません" ("続いて " + [string][int]((Get-Date) - $script:guardErrorSince).TotalSeconds + "秒") 0
                    }
                }
                }
            } catch {
                $realPosSheet = $null
                $rpFail = ([string]$_.Exception.GetType().Name) + ": " + ([string]$_.Exception.Message)
            }
        }
        if ($rpFail) {
            $realPosFailCount++
            $rpWait = Get-AccountRetrySeconds $realPosFailCount
            $realPosRetryAt = (Get-Date).AddSeconds($rpWait)
            $rpReason = $rpFail -replace '[\r\n,"]', ' '
            if ($rpReason.Length -gt 200) { $rpReason = $rpReason.Substring(0, 200) }
            try {
                $rpErrCsv = Join-Path $dayDir "account_read_errors.csv"
                Ensure-Csv $rpErrCsv "captured_at,fail_count,retry_after_s,reason"
                Add-RecordLines $rpErrCsv @(((Get-Date).ToString("yyyy-MM-dd HH:mm:ss.fff") + "," + [string]$realPosFailCount + "," + [string]$rpWait + "," + $rpReason))
            } catch { }
            Write-Host ("[REAL_POS] WARN / READ FAILED - retry in " + [string]$rpWait + "s (" + [string]$realPosFailCount + "), Collector continues: " + $rpReason) -ForegroundColor DarkYellow
        }
        # Speaks only; it cannot do anything to the account. In session, once a minute.
        $accountReadFailSeconds = $(if (($realPosReady -or $realPosSetupFailed) -and $null -ne (Get-RealPosConfig)) { [int]((Get-Date) - $realPosLastOkAt).TotalSeconds } else { 0 })
        if ($accountReadFailSeconds -ge 60 -and ((Get-Date) - $accountReadVoiceAt).TotalSeconds -ge 60) {
            $arClock = (Get-Date).TimeOfDay
            if (($arClock -ge [TimeSpan]"09:00:00" -and $arClock -lt [TimeSpan]"11:30:00") -or ($arClock -ge [TimeSpan]"12:30:00" -and $arClock -lt [TimeSpan]"15:30:00")) {
                $accountReadVoiceAt = Get-Date
                Invoke-SerializedSpeak $speaker "口座が読めていません"
                Write-GuardVoiceLog $dayDir "口座が読めていません" ("読めない " + [string]$accountReadFailSeconds + "秒") 0
            }
        }
        $script:preopenIdentitySpare = $null
        $script:identityUntraded = $null
        $results = @()
        $staleTodayTickers = @{}   # rows whose price is not from today (from 09:00)
        # Rows with no current price this loop. They are not on the board, but
        # they are published by ticker (no price, no time invented) so the
        # observation layer can list all 100 symbols.
        $missingRows = New-Object System.Collections.Generic.List[object]
        $validCount = 0
        $preopenQuoteCount = 0
        $snapshotDue = (($now - $lastSnapshotAt).TotalSeconds -ge $SnapshotSeconds)

        for ($i=0; $i -lt $stocks.Count; $i++) {
            $r=$i+1; $s=$stocks[$i]; $ticker=$s.Ticker
            $price=Get-SafeNumber (Get-TableValue $values $r 1 32) 0.01 10000000
            $volume=Get-SafeNumber (Get-TableValue $values $r 5) 0 1000000000000
            $vwap=Get-SafeNumber (Get-TableValue $values $r 6) 0 10000000
            $bid=Get-SafeNumber (Get-TableValue $values $r 7) 0 10000000
            $ask=Get-SafeNumber (Get-TableValue $values $r 8) 0 10000000
            $bidQty=Get-SafeNumber (Get-TableValue $values $r 9) 0 1000000000000
            $askQty=Get-SafeNumber (Get-TableValue $values $r 10) 0 1000000000000
            $marketSell=Get-SafeNumber (Get-TableValue $values $r 11) 0 1000000000000
            $marketBuy=Get-SafeNumber (Get-TableValue $values $r 12) 0 1000000000000
            $over=Get-SafeNumber (Get-TableValue $values $r 13) 0 1000000000000
            $under=Get-SafeNumber (Get-TableValue $values $r 14) 0 1000000000000
            $creditSell=Get-SafeNumber (Get-TableValue $values $r 23) 0 1000000000000
            $creditSellChange=Get-SafeNumber (Get-TableValue $values $r 24) -1000000000000 1000000000000
            $creditBuy=Get-SafeNumber (Get-TableValue $values $r 25) 0 1000000000000
            $creditBuyChange=Get-SafeNumber (Get-TableValue $values $r 26) -1000000000000 1000000000000
            $creditRatio=Get-SafeNumber (Get-TableValue $values $r 27) 0 1000000
            $referencePrice=Get-SafeNumber (Get-TableValue $values $r 28) 0.01 10000000
            $specialSell=Get-TextValue (Get-TableValue $values $r 29)
            $specialBuy=Get-TextValue (Get-TableValue $values $r 30)
            $openPrice=Get-SafeNumber (Get-TableValue $values $r 31) 0.01 10000000
            $shortableQuantity=Get-SafeNumber (Get-TableValue $values $r 32 32) 0 1000000000000
            $clock=$now.TimeOfDay
            $inOr5=($clock -ge [TimeSpan]::Parse("09:00:00") -and $clock -lt [TimeSpan]::Parse("09:05:00"))
            $afterOr5=($clock -ge [TimeSpan]::Parse("09:05:00"))
            # OWNER 2026-10-29 「寄りが遅れた銘柄は、寄ってから15分で高値・安値を作る」: a stock still untraded (volume 0, no open) at 09:01
            # builds its OR15 from its first trade + 15 min. Already traded by 09:01, or first seen after 11:30 (a restart), stays 09:00-09:15.
            if(-not $orStart.ContainsKey($ticker) -and $clock -ge [TimeSpan]::Parse("09:00:00")){
                # OWNER 2026-11-10 (audit 32e1ad2): a row whose price is not today's (MS2 stopped, yesterday's volume still on the sheet) has not
                # opened yet; like a late open, its OR15 starts at its first price of today (the same as a restart, which rebuilds OR15 from today's ticks)
                $tradedYet=(($null -ne $volume -and $volume -gt 0) -or ($null -ne $openPrice -and $openPrice -gt 0)) -and (Test-QuoteFromToday (Get-TimeText (Get-TableValue $values $r 2)) $clock)
                if(-not $tradedYet){if($clock -lt [TimeSpan]::Parse("11:30:00")){$orWaiting[$ticker]=$true}}
                elseif($orWaiting.ContainsKey($ticker) -and $clock -ge [TimeSpan]::Parse("09:01:00")){$orStart[$ticker]=$clock}
                else{$orStart[$ticker]=[TimeSpan]::Parse("09:00:00")}
            }
            $orBegin=if($orStart.ContainsKey($ticker)){$orStart[$ticker]}else{$null}
            $inOr=($null -ne $orBegin -and $clock -ge $orBegin -and $clock -lt $orBegin.Add([TimeSpan]::FromMinutes(15)))
            $inPreopen=($clock -ge [TimeSpan]::Parse("08:00:00") -and $clock -lt [TimeSpan]::Parse("09:00:00"))
            $afterOr=($null -ne $orBegin -and $clock -ge $orBegin.Add([TimeSpan]::FromMinutes(15))); $inSession=(($clock -ge [TimeSpan]::Parse("09:00:00") -and $clock -le [TimeSpan]::Parse("11:30:00")) -or ($clock -ge [TimeSpan]::Parse("12:30:00") -and $clock -le [TimeSpan]::Parse("15:30:00")))

            # Before the opening auction, RSS may leave Current Price blank even
            # though bid/ask and the reference price are already populated.  Do
            # not discard those rows: the pre-open model is driven by the quote.
            $quoteCenter=0.0
            if($bid -gt 0 -and $ask -gt 0){$quoteCenter=($bid+$ask)/2}
            elseif($bid -gt 0){$quoteCenter=$bid}
            elseif($ask -gt 0){$quoteCenter=$ask}
            if($inPreopen -and $quoteCenter -gt 0){$preopenQuoteCount++}
            $reference=if($null -ne $referencePrice -and $referencePrice -gt 0){$referencePrice}else{Get-SafeNumber (Get-TableValue $values $r 3) 0.01 10000000}
            if ($null -eq $price) {
                if($inPreopen -and $quoteCenter -gt 0){$price=$quoteCenter}
                elseif($inPreopen -and $null -ne $reference -and $reference -gt 0){$price=$reference}
                else {
                    [void]$missingRows.Add((New-MissingRowRecord $ticker (Get-SheetSymbolCode $codeColumn $r) (Get-TimeText (Get-TableValue $values $r 2))))
                    if ($ticker -eq $script:IdentityTicker) {
                        $sheetEarly = Get-SheetSymbolCode $codeColumn $r
                        $quoteEarly = Get-TimeText (Get-TableValue $values $r 2)
                        Set-IdentityNullPriceState $inPreopen $sheetEarly $quoteEarly
                    }
                    continue
                }
            }
            $validCount++
            # OWNER 2026-11-10: from 09:00, a row whose current price is not from today (its quote time) builds no OR / OR5 / day range / bar / signal
            $staleToday=($clock -ge [TimeSpan]::Parse("09:00:00") -and -not (Test-QuoteFromToday (Get-TimeText (Get-TableValue $values $r 2)) $clock))
            if ($staleToday) { $staleTodayTickers[$ticker] = $true }
            elseif ($clock -ge [TimeSpan]::Parse("09:00:00") -and $clock -lt [TimeSpan]::Parse("15:25:00")) { $pricedTodayTickers[$ticker] = $true }   # seen with a price of today (yesterday's 15:30:00 cannot be told apart from about 15:28)
            if ($null -eq $volume) {$volume=0}; if ($null -eq $vwap) {$vwap=0}; if ($null -eq $bid) {$bid=0}; if ($null -eq $ask) {$ask=0}
            if ($null -eq $bidQty) {$bidQty=0}; if ($null -eq $askQty) {$askQty=0}; if ($null -eq $marketSell) {$marketSell=0}; if ($null -eq $marketBuy) {$marketBuy=0}
            if ($null -eq $over) {$over=0}; if ($null -eq $under) {$under=0}
            $underRatio = if (($over+$under) -gt 0) {$under/($over+$under)} else {0.5}
            $prev = $previous[$ticker]
            $volumeDelta = if ($null -ne $prev) {[Math]::Max(0,$volume-$prev.Volume)} else {0}
            $priceDelta = if ($null -ne $prev) {$price-$prev.Price} else {0}
            $uoChange = if ($null -ne $prev) {$underRatio-$prev.UnderRatio} else {0}

            if ($inOr -and -not $staleToday) {
                if (-not $orHigh.ContainsKey($ticker) -or $price -gt $orHigh[$ticker]) {$orHigh[$ticker]=$price}
                if (-not $orLow.ContainsKey($ticker) -or $price -lt $orLow[$ticker]) {$orLow[$ticker]=$price}
            }
            if ($inOr5 -and -not $staleToday) {
                if (-not $or5High.ContainsKey($ticker) -or $price -gt $or5High[$ticker]) {$or5High[$ticker]=$price}
                if (-not $or5Low.ContainsKey($ticker) -or $price -lt $or5Low[$ticker]) {$or5Low[$ticker]=$price}
            }
            if ($clock -ge [TimeSpan]::Parse("09:00:00") -and $clock -le [TimeSpan]::Parse("15:30:00") -and -not $staleToday) {
                if (-not $daySince.ContainsKey($ticker)) {$daySince[$ticker]=$now.ToString("HH:mm")}
                if (-not $dayHigh.ContainsKey($ticker) -or $price -gt $dayHigh[$ticker]) {$dayHigh[$ticker]=$price}
                if (-not $dayLow.ContainsKey($ticker) -or $price -lt $dayLow[$ticker]) {$dayLow[$ticker]=$price}
            }

            if (-not $history.ContainsKey($ticker)) {$history[$ticker]=[Collections.ArrayList]::new()}
            $direction = if ($ask -gt 0 -and $price -ge $ask) {"BUY"} elseif ($bid -gt 0 -and $price -le $bid) {"SELL"} elseif ($priceDelta -gt 0) {"BUY"} elseif ($priceDelta -lt 0) {"SELL"} else {"NEUTRAL"}
            if (-not $staleToday) {[void]$history[$ticker].Add([pscustomobject]@{At=$now;Price=$price;Vwap=$vwap;UnderRatio=$underRatio;Direction=$direction;VolumeDelta=$volumeDelta})}
            while ($history[$ticker].Count -gt 0 -and ($now-$history[$ticker][0].At).TotalMinutes -gt 10) {$history[$ticker].RemoveAt(0)}

            if (-not $minuteBars.ContainsKey($ticker)) {$minuteBars[$ticker]=[Collections.ArrayList]::new()}
            $minuteKey=$now.ToString("yyyy-MM-dd HH:mm")
            $building=$currentMinuteBars[$ticker]
            if (-not $staleToday) {
            if ($null -eq $building -or $building.Key -ne $minuteKey) {
                if ($null -ne $building) {
                    [void]$minuteBars[$ticker].Add($building)
                    # Keep one full TSE session.  This gives the 15-minute panel enough
                    # history to remain useful in the afternoon without changing the
                    # raw CSV retention policy.
                    while ($minuteBars[$ticker].Count -gt 390) {$minuteBars[$ticker].RemoveAt(0)}
                }
                $building=[pscustomobject]@{Key=$minuteKey;At=$now;Open=$price;High=$price;Low=$price;Close=$price;Volume=0.0}
                $currentMinuteBars[$ticker]=$building
            }
            if ($price -gt $building.High) {$building.High=$price}
            if ($price -lt $building.Low) {$building.Low=$price}
            $building.Close=$price
            $building.Volume=[double]$building.Volume+[double]$volumeDelta
            }

            $crosses=0; $buyFlow=0; $sellFlow=0; $deltas=@()
            for ($h=0; $h -lt $history[$ticker].Count; $h++) {
                $x=$history[$ticker][$h]; if ($x.VolumeDelta -gt 0) {$deltas += $x.VolumeDelta}
                if ($x.Direction -eq "BUY") {$buyFlow += $x.VolumeDelta}; if ($x.Direction -eq "SELL") {$sellFlow += $x.VolumeDelta}
                if ($h -gt 0 -and $x.Vwap -gt 0 -and $history[$ticker][$h-1].Vwap -gt 0) {
                    if ((($x.Price-$x.Vwap)*($history[$ticker][$h-1].Price-$history[$ticker][$h-1].Vwap)) -lt 0) {$crosses++}
                }
            }
            $avgDelta=if ($deltas.Count -gt 2) {($deltas|Measure-Object -Average).Average} else {0}
            $burst=if ($avgDelta -gt 0) {$volumeDelta/$avgDelta} else {0}
            $flowTotal=$buyFlow+$sellFlow; $flowBias=if ($flowTotal -gt 0) {($buyFlow-$sellFlow)/$flowTotal} else {0}
            $historySeconds=if($history[$ticker].Count -gt 1){($now-$history[$ticker][0].At).TotalSeconds}else{0}
            $under1mBase=if($historySeconds -ge 60){Get-UnderRatioAt $history[$ticker] $now.AddMinutes(-1)}else{$null}
            $under5mBase=if($historySeconds -ge 300){Get-UnderRatioAt $history[$ticker] $now.AddMinutes(-5)}else{$null}
            $underChange1m=if($null -ne $under1mBase){$underRatio-$under1mBase}else{$null}
            $underChange5m=if($null -ne $under5mBase){$underRatio-$under5mBase}else{$null}

            $completedBars=@($minuteBars[$ticker])
            $lastBar=if($completedBars.Count -gt 0){$completedBars[-1]}else{$null}
            $ema9=Get-EmaValue $completedBars 9
            $ema20=Get-EmaValue $completedBars 20
            $emaReady=($completedBars.Count -ge 20)
            $barBurst=0.0; $atr1m=0.0; $medianBody=0.0; $chaseGuard=$false; $observedTick=Get-ObservedTick $history[$ticker]
            if($completedBars.Count -ge 3 -and $null -ne $lastBar){
                $priorBars=@(Get-LastItems $completedBars[0..($completedBars.Count-2)] 10)
                $avgBarVolume=($priorBars|Measure-Object -Property Volume -Average).Average
                if($avgBarVolume -gt 0){$barBurst=[double]$lastBar.Volume/[double]$avgBarVolume}
                $ranges=@(Get-LastItems $completedBars 14|ForEach-Object{[double]$_.High-[double]$_.Low})
                if($ranges.Count -gt 0){$atr1m=($ranges|Measure-Object -Average).Average}
                $bodies=@($priorBars|ForEach-Object{[Math]::Abs([double]$_.Close-[double]$_.Open)})
                $medianBody=Get-Median $bodies
                $lastBody=[Math]::Abs([double]$lastBar.Close-[double]$lastBar.Open)
                $tooLong=($medianBody -gt 0 -and $lastBody -gt $medianBody*1.5)
                $tooFar=($atr1m -gt 0 -and $vwap -gt 0 -and [Math]::Abs([double]$lastBar.Close-$vwap) -gt $atr1m)
                $chaseGuard=($tooLong -or $tooFar)
            }
            $trendLong=($vwap -gt 0 -and $null -ne $lastBar -and [double]$lastBar.Close -gt $vwap -and (($emaReady -and $ema9 -gt $ema20) -or (-not $emaReady -and [double]$lastBar.Close -gt [double]$completedBars[0].Close)))
            $trendShort=($vwap -gt 0 -and $null -ne $lastBar -and [double]$lastBar.Close -lt $vwap -and (($emaReady -and $ema9 -lt $ema20) -or (-not $emaReady -and [double]$lastBar.Close -lt [double]$completedBars[0].Close)))

            $gapPct=if($null -ne $reference -and $reference -gt 0 -and $quoteCenter -gt 0){(($quoteCenter/$reference)-1)*100}else{$null}
            $marketTotal=$marketBuy+$marketSell
            $marketImbalance=if($marketTotal -gt 0){($marketBuy-$marketSell)/$marketTotal}else{0}
            $spreadPct=if($null -ne $reference -and $reference -gt 0 -and $bid -gt 0 -and $ask -gt 0){[Math]::Abs($ask-$bid)/$reference*100}else{$null}
            if(-not $preopenHistory.ContainsKey($ticker)){$preopenHistory[$ticker]=[Collections.ArrayList]::new()}
            if($inPreopen -and $quoteCenter -gt 0){
                [void]$preopenHistory[$ticker].Add([pscustomobject]@{At=$now;Price=$quoteCenter})
                while($preopenHistory[$ticker].Count -gt 0 -and ($now-$preopenHistory[$ticker][0].At).TotalMinutes -gt 10){$preopenHistory[$ticker].RemoveAt(0)}
            }
            $quote1mBase=if($preopenHistory[$ticker].Count -gt 1){Get-PriceAt $preopenHistory[$ticker] $now.AddMinutes(-1)}else{$null}
            $quote5mBase=if($preopenHistory[$ticker].Count -gt 1){Get-PriceAt $preopenHistory[$ticker] $now.AddMinutes(-5)}else{$null}
            $quoteChange1m=if($null -ne $quote1mBase -and $quote1mBase -gt 0 -and $quoteCenter -gt 0){(($quoteCenter/$quote1mBase)-1)*100}else{$null}
            $quoteChange5m=if($null -ne $quote5mBase -and $quote5mBase -gt 0 -and $quoteCenter -gt 0){(($quoteCenter/$quote5mBase)-1)*100}else{$null}
            $preopenScore=0.0
            $preopenScore += Limit ($marketImbalance*35) -35 35
            $preopenScore += Limit (($underRatio-0.5)*40) -20 20
            if($null -ne $quoteChange5m){$preopenScore += Limit ($quoteChange5m*4) -20 20}
            $hasSpecialSell=(-not [string]::IsNullOrWhiteSpace($specialSell) -and $specialSell -notin @("0","False","FALSE"))
            $hasSpecialBuy=(-not [string]::IsNullOrWhiteSpace($specialBuy) -and $specialBuy -notin @("0","False","FALSE"))
            $preopenPlan="寄り待ち"
            if($hasSpecialSell){$preopenPlan="特売り・寄り待ち"}
            elseif($hasSpecialBuy){$preopenPlan="特買い・寄り待ち"}
            elseif($null -eq $gapPct -or $quoteCenter -le 0){$preopenPlan="気配不足・見送り"}
            elseif($null -ne $spreadPct -and $spreadPct -gt 1){$preopenPlan="気配幅過大・見送り"}
            elseif([Math]::Abs($gapPct) -ge 5){$preopenPlan="大幅GU/GD・寄り後確認"}
            elseif($preopenScore -ge 15){$preopenPlan="買い準備"}
            elseif($preopenScore -le -15){$preopenPlan="ショート準備"}
            if($inPreopen){
                $preopenState[$ticker]=[pscustomobject]@{Quote=$quoteCenter;GapPct=$gapPct;MarketImbalance=$marketImbalance;QuoteChange5m=$quoteChange5m;Score=$preopenScore;Plan=$preopenPlan;SpecialSell=$hasSpecialSell;SpecialBuy=$hasSpecialBuy;CapturedAt=$now}
            } elseif($preopenState.ContainsKey($ticker)) {
                $savedPreopen=$preopenState[$ticker]
                $quoteCenter=$savedPreopen.Quote; $gapPct=$savedPreopen.GapPct; $marketImbalance=$savedPreopen.MarketImbalance
                $quoteChange5m=$savedPreopen.QuoteChange5m; $preopenScore=$savedPreopen.Score; $preopenPlan=$savedPreopen.Plan
                $hasSpecialSell=$savedPreopen.SpecialSell; $hasSpecialBuy=$savedPreopen.SpecialBuy
            }

            $openDecision="OR15形成待ち"
            if($clock -lt [TimeSpan]::Parse("09:00:00")){$openDecision="寄り前・発注禁止"}
            elseif($clock -lt [TimeSpan]::Parse("09:01:00")){$openDecision="寄り直後60秒待機"}
            elseif($clock -lt [TimeSpan]::Parse("09:15:00")){
                if($hasSpecialSell -or $hasSpecialBuy -or ($null -ne $gapPct -and [Math]::Abs($gapPct) -ge 5)){$openDecision="大幅窓・OR15待ち"}
                elseif($preopenPlan -eq "買い準備" -and $null -ne $openPrice -and $price -ge $openPrice -and ($vwap -le 0 -or $price -ge $vwap) -and $flowBias -ge 0.05 -and $null -ne $underChange1m -and $underChange1m -gt 0){$openDecision="初動買い候補"}
                elseif($preopenPlan -eq "ショート準備" -and $null -ne $openPrice -and $price -le $openPrice -and ($vwap -le 0 -or $price -le $vwap) -and $flowBias -le -0.05 -and $null -ne $underChange1m -and $underChange1m -lt 0){$openDecision="初動ショート候補"}
                else{$openDecision="初動不一致・見送り"}
            }
            $timeBand=Get-MarketTimeBand $now
            $orderflowState="蓄積中"
            if($historySeconds -ge 60){
                if($underRatio -ge 0.54 -and $underChange1m -ge 0.015 -and $flowBias -ge 0.05){$orderflowState="買い優勢"}
                elseif($underRatio -le 0.46 -and $underChange1m -le -0.015 -and $flowBias -le -0.05){$orderflowState="売り優勢"}
                elseif(($underChange1m -gt 0.015 -and $flowBias -lt -0.05) -or ($underChange1m -lt -0.015 -and $flowBias -gt 0.05)){$orderflowState="板・歩み値不一致"}
                else{$orderflowState="均衡"}
            }
            $score=0.0
            if ($vwap -gt 0) {$score += $(if ($price -gt $vwap) {15} else {-15})}
            $score += (Limit (($underRatio-0.5)*75) -15 15)
            $score += (Limit ($flowBias*25) -25 25)
            if ($afterOr -and $orHigh.ContainsKey($ticker) -and $price -gt $orHigh[$ticker]) {$score+=25}
            if ($afterOr -and $orLow.ContainsKey($ticker) -and $price -lt $orLow[$ticker]) {$score-=25}
            if ($barBurst -ge 1.2 -and $null -ne $lastBar) {$score += $(if ([double]$lastBar.Close -gt [double]$lastBar.Open) {10} elseif ([double]$lastBar.Close -lt [double]$lastBar.Open) {-10} else {0})}
            if($inPreopen){$score=$preopenScore}
            $whipsaw=($crosses -ge 2)
            # 条件ログ追加（2026-09-15）で判明: or5Long等はこの下のelseif分岐（$inSession -and
            # $null -ne $lastBar のとき）に到達した銘柄でしか代入されないため、初期化しないと
            # 寄り前・往復ピンタ回避等で分岐に到達しなかった銘柄に、配列上1つ前の銘柄の値が
            # 残ったまま次に読まれるバグがあった（ログ追加時に発見。売買判定ロジック自体には
            # 影響しない箇所だが、条件ログの信頼性のため明示的に初期化する）。
            # $trendLong/$trendShort/$chaseGuardはこれより前で毎回計算済みのため対象外（誤って
            # リセットすると実際の売買判定を壊すため、ここでは触らない）。
            $or5Long=$false; $or5Short=$false; $or15Long=$false; $or15Short=$false; $pullbackLong=$false; $pullbackShort=$false
            $signal="監視"
            $strategy="条件待ち"
            $rawDirection=""
            $signalBarTime=if($null -ne $lastBar){[string]$lastBar.Key}else{""}
            $entryPrice=$null; $stopPrice=$null; $target1=$null; $target2=$null
            if($inPreopen){$signal=$preopenPlan}
            elseif ($inSession -and $staleToday) {$signal="値が今日のものでない";$strategy="きのうの値の繰り返し・サインなし"}
            elseif ($inSession -and $whipsaw) {$signal="往復ピンタ回避"}
            elseif ($openDecision -eq "初動買い候補") {$signal="初動買い候補"}
            elseif ($openDecision -eq "初動ショート候補") {$signal="初動ショート候補"}
            elseif($inSession -and $null -ne $lastBar){
                $bullBar=([double]$lastBar.Close -gt [double]$lastBar.Open)
                $bearBar=([double]$lastBar.Close -lt [double]$lastBar.Open)
                $or5Long=($clock -ge [TimeSpan]::Parse("09:06:00") -and $clock -lt [TimeSpan]::Parse("09:15:00") -and $or5High.ContainsKey($ticker) -and [double]$lastBar.Close -gt [double]$or5High[$ticker] -and $bullBar -and $trendLong -and $flowBias -gt 0.05 -and $barBurst -ge 1.2)
                $or5Short=($clock -ge [TimeSpan]::Parse("09:06:00") -and $clock -lt [TimeSpan]::Parse("09:15:00") -and $or5Low.ContainsKey($ticker) -and [double]$lastBar.Close -lt [double]$or5Low[$ticker] -and $bearBar -and $trendShort -and $flowBias -lt -0.05 -and $barBurst -ge 1.2)
                $or15Long=($afterOr -and $orHigh.ContainsKey($ticker) -and [double]$lastBar.Close -gt [double]$orHigh[$ticker] -and $bullBar -and $trendLong -and $flowBias -gt 0.05 -and $barBurst -ge 1.2)
                $or15Short=($afterOr -and $orLow.ContainsKey($ticker) -and [double]$lastBar.Close -lt [double]$orLow[$ticker] -and $bearBar -and $trendShort -and $flowBias -lt -0.05 -and $barBurst -ge 1.2)
                $pullbackLong=($afterOr -and $orHigh.ContainsKey($ticker) -and [double]$lastBar.Low -le [double]$orHigh[$ticker]*1.001 -and [double]$lastBar.Close -gt [double]$orHigh[$ticker] -and $bullBar -and $trendLong -and $flowBias -gt 0.05)
                $pullbackShort=($afterOr -and $orLow.ContainsKey($ticker) -and [double]$lastBar.High -ge [double]$orLow[$ticker]*0.999 -and [double]$lastBar.Close -lt [double]$orLow[$ticker] -and $bearBar -and $trendShort -and $flowBias -lt -0.05)
                if($chaseGuard -and ($or5Long -or $or15Long)){$signal="押し目待ち";$strategy="飛び乗り防止"}
                elseif($chaseGuard -and ($or5Short -or $or15Short)){$signal="戻り待ち";$strategy="追い売り防止"}
                elseif($or5Long){$rawDirection="BUY";$strategy="OR5初動"}
                elseif($or5Short){$rawDirection="SELL";$strategy="OR5初動"}
                elseif($pullbackLong){$rawDirection="BUY";$strategy="OR15押し目"}
                elseif($pullbackShort){$rawDirection="SELL";$strategy="OR15戻り"}
                elseif($or15Long){$rawDirection="BUY";$strategy="OR15追随"}
                elseif($or15Short){$rawDirection="SELL";$strategy="OR15追随"}
                if(-not [string]::IsNullOrWhiteSpace($rawDirection)){
                    if($rawDirection -eq "BUY"){
                        $entryPrice=[Math]::Max([double]$lastBar.High+$observedTick,$ask)
                        $stopPrice=[double]$lastBar.Low-$observedTick
                    }else{
                        $entryPrice=if($bid -gt 0){[Math]::Min([double]$lastBar.Low-$observedTick,$bid)}else{[double]$lastBar.Low-$observedTick}
                        $stopPrice=[double]$lastBar.High+$observedTick
                    }
                    $risk=[Math]::Abs($entryPrice-$stopPrice)
                    if($risk -gt 0){$target1=if($rawDirection -eq "BUY"){$entryPrice+$risk}else{$entryPrice-$risk};$target2=if($rawDirection -eq "BUY"){$entryPrice+2*$risk}else{$entryPrice-2*$risk}}
                }
            }
            elseif (-not $inSession) {$signal="市場時間外"}

            if($clock -ge [TimeSpan]::Parse("12:30:00") -and $orHigh.ContainsKey($ticker) -and $price -gt $orHigh[$ticker]){
                if(-not $pmAboveSince.ContainsKey($ticker)){$pmAboveSince[$ticker]=$now}
            }else{$pmAboveSince.Remove($ticker)}
            if($clock -ge [TimeSpan]::Parse("12:30:00") -and $orLow.ContainsKey($ticker) -and $price -lt $orLow[$ticker]){
                if(-not $pmBelowSince.ContainsKey($ticker)){$pmBelowSince[$ticker]=$now}
            }else{$pmBelowSince.Remove($ticker)}

            if ($inSession) {
                for ($w=0; $w -lt 4; $w++) {
                    $tickPrice=Get-SafeNumber (Get-TableValue $values $r (15+$w*2)) 0.01 10000000
                    $tickTime=Get-TimeText (Get-TableValue $values $r (16+$w*2))
                    if ($null -eq $tickPrice -or [string]::IsNullOrWhiteSpace($tickTime)) {continue}
                    if (-not (Test-QuoteFromToday $tickTime $clock)) {continue}   # OWNER 2026-11-10: yesterday's trades are not written as today's
                    $tickKey="$ticker|$tickTime|$tickPrice"
                    if (-not $seenTicks.ContainsKey($tickKey)) {
                        $tickDir=if ($ask -gt 0 -and $tickPrice -ge $ask) {"BUY_EST"} elseif ($bid -gt 0 -and $tickPrice -le $bid) {"SELL_EST"} else {"UNKNOWN"}
                        $line=@($now.ToString("yyyy-MM-dd HH:mm:ss.fff"),$ticker,$s.Name,$tickTime,$tickPrice,$tickDir,$bid,$ask,"方向は気配との比較による推定") | ForEach-Object {Escape-Csv $_}
                        Add-RecordLines $tickCsv ($line -join ',')
                        $seenTicks[$tickKey]=$now
                    }
                }
            }

            if ($snapshotDue -and $inSession) {
                $or5HighValue=if($or5High.ContainsKey($ticker)){$or5High[$ticker]}else{0}
                $or5LowValue=if($or5Low.ContainsKey($ticker)){$or5Low[$ticker]}else{0}
                $orHighForLog=if($orHigh.ContainsKey($ticker)){$orHigh[$ticker]}else{0}
                $orLowForLog=if($orLow.ContainsKey($ticker)){$orLow[$ticker]}else{0}
                $line=@($now.ToString("yyyy-MM-dd HH:mm:ss"),$ticker,$s.Name,$price,$vwap,$ema9,$ema20,$trendLong,$trendShort,$or5HighValue,$or5LowValue,$orHighForLog,$orLowForLog,[Math]::Round($barBurst,3),[Math]::Round($flowBias,4),$whipsaw,$chaseGuard,$or5Long,$or5Short,$or15Long,$or15Short,$pullbackLong,$pullbackShort,$signal,$strategy)|ForEach-Object{Escape-Csv $_}
                Add-RecordLines $conditionCsv ($line -join ',')
                $line=@($now.ToString("yyyy-MM-dd HH:mm:ss"),$ticker,$s.Name,$price,$over,$under,[Math]::Round($underRatio,5),[Math]::Round($uoChange,5),$vwap)|ForEach-Object{Escape-Csv $_}
                Add-RecordLines $supplyCsv ($line -join ',')
                $line=@($now.ToString("yyyy-MM-dd HH:mm:ss"),$ticker,$s.Name,$price,$volume,$vwap,$bid,$ask,$bidQty,$askQty,$marketSell,$marketBuy,$over,$under)|ForEach-Object{Escape-Csv $_}
                Add-RecordLines $snapshotCsv ($line -join ',')
                if (-not $creditSaved.ContainsKey($ticker)) {
                    $line=@($now.ToString("yyyy-MM-dd HH:mm:ss"),$ticker,$s.Name,$creditSell,$creditSellChange,$creditBuy,$creditBuyChange,$creditRatio)|ForEach-Object{Escape-Csv $_}
                    Add-RecordLines $creditCsv ($line -join ',')
                    $creditSaved[$ticker]=$true
                }
            }
            if($snapshotDue -and $inPreopen){
                $line=@($now.ToString("yyyy-MM-dd HH:mm:ss"),$ticker,$s.Name,$reference,$quoteCenter,$gapPct,$bid,$ask,$bidQty,$askQty,$marketSell,$marketBuy,[Math]::Round($marketImbalance*100,2),$over,$under,[Math]::Round($underRatio*100,2),$quoteChange1m,$quoteChange5m,$specialSell,$specialBuy,[Math]::Round($preopenScore,1),$preopenPlan)|ForEach-Object{Escape-Csv $_}
                Add-RecordLines $preopenCsv ($line -join ',')
            }

            $orHighValue=if($orHigh.ContainsKey($ticker)){$orHigh[$ticker]}else{0}
            $orLowValue=if($orLow.ContainsKey($ticker)){$orLow[$ticker]}else{0}
            $sheetCode = Get-SheetSymbolCode $codeColumn $r
            $expectedCode = ([string]$ticker).Trim().ToUpperInvariant()
            $quoteTime = Get-TimeText (Get-TableValue $values $r 2)
            $rowObservation = Get-RowQuoteObservation $script:rowQuoteObservations $expectedCode $quoteTime $loopJst
            if ($diagnosticSamples.Count -lt 5) {
                $diagnosticSamples += [ordered]@{symbol=$expectedCode; current_price=$price; source_timestamp=$quoteTime; sheet_code=$sheetCode}
            }
            if ([string]::IsNullOrWhiteSpace($sheetCode) -or $sheetCode -ne $expectedCode) {
                $symbolMismatchCount++
                if ($symbolMismatchSamples.Count -lt 8) {
                    $symbolMismatchSamples += [ordered]@{symbol=$expectedCode; sheet_code=$sheetCode; current_price=$price; source_timestamp=$quoteTime; reason="WRONG_SYMBOL_MAPPING"}
                }
            }
            $results += [pscustomobject]@{
                ticker=$ticker;name=$s.Name;sector=$s.Sector;price=$price;volume=$volume;vwap=$vwap
                source_timestamp=$quoteTime;sheet_code=$sheetCode
                source_timestamp_at=$rowObservation.source_timestamp_at;source_timestamp_basis=$rowObservation.basis;source_timestamp_observed_at=$rowObservation.observed_at
                change_pct=Get-SafeNumber (Get-TableValue $values $r 4 32) -1000 1000
                bid=$bid;ask=$ask;bid_qty=$bidQty;ask_qty=$askQty;market_sell=$marketSell;market_buy=$marketBuy;over=$over;under=$under
                under_ratio=[Math]::Round($underRatio*100,1);under_change=[Math]::Round($uoChange*100,1)
                under_change_1m=if($null -eq $underChange1m){$null}else{[Math]::Round($underChange1m*100,1)}
                under_change_5m=if($null -eq $underChange5m){$null}else{[Math]::Round($underChange5m*100,1)}
                flow_bias=[Math]::Round($flowBias*100,1);buy_flow=[Math]::Round($buyFlow);sell_flow=[Math]::Round($sellFlow)
                history_seconds=[Math]::Round($historySeconds);time_band=$timeBand;orderflow_state=$orderflowState;tick_watch="常時監視中"
                volume_burst=[Math]::Round($barBurst,2);or5_high=if($or5High.ContainsKey($ticker)){$or5High[$ticker]}else{0};or5_low=if($or5Low.ContainsKey($ticker)){$or5Low[$ticker]}else{0}
                or_high=$orHighValue;or_low=$orLowValue;ema9=if($null -eq $ema9){$null}else{[Math]::Round($ema9,2)};ema20=if($null -eq $ema20){$null}else{[Math]::Round($ema20,2)};ema_ready=$emaReady
                chase_guard=$chaseGuard;whipsaw=$whipsaw;raw_direction=$rawDirection;strategy=$strategy;signal_bar_time=$signalBarTime
                entry_price=if($null -eq $entryPrice){$null}else{[Math]::Round($entryPrice,2)};stop_price=if($null -eq $stopPrice){$null}else{[Math]::Round($stopPrice,2)}
                target1=if($null -eq $target1){$null}else{[Math]::Round($target1,2)};target2=if($null -eq $target2){$null}else{[Math]::Round($target2,2)}
                day_high=if($dayHigh.ContainsKey($ticker)){$dayHigh[$ticker]}else{$price};day_low=if($dayLow.ContainsKey($ticker)){$dayLow[$ticker]}else{$price};day_range_since=if($daySince.ContainsKey($ticker)){$daySince[$ticker]}else{$null}
                pm_above_minutes=if($pmAboveSince.ContainsKey($ticker)){[Math]::Round(($now-$pmAboveSince[$ticker]).TotalMinutes,1)}else{0}
                pm_below_minutes=if($pmBelowSince.ContainsKey($ticker)){[Math]::Round(($now-$pmBelowSince[$ticker]).TotalMinutes,1)}else{0}
                credit_sell=$creditSell;credit_sell_change=$creditSellChange;credit_buy=$creditBuy;credit_buy_change=$creditBuyChange;credit_ratio=$creditRatio
                shortable_quantity=$shortableQuantity
                reference_price=$reference;preopen_quote=[Math]::Round($quoteCenter,1);preopen_gap_pct=if($null -eq $gapPct){$null}else{[Math]::Round($gapPct,2)}
                preopen_market_imbalance=[Math]::Round($marketImbalance*100,1);preopen_quote_change_5m=if($null -eq $quoteChange5m){$null}else{[Math]::Round($quoteChange5m,2)}
                preopen_score=[Math]::Round($preopenScore);preopen_plan=$preopenPlan;special_quote=if($hasSpecialSell){"特売り"}elseif($hasSpecialBuy){"特買い"}else{"なし"}
                open_price=$openPrice;open_decision=$openDecision;score=[Math]::Round($score);signal=$signal;hold_signal="持ち越し判定前";hold_score=0;data="LIVE"
            }
            $previous[$ticker]=[pscustomobject]@{Price=$price;Volume=$volume;UnderRatio=$underRatio}
        }
        Step-VoiceQueue
        Add-LoopMark 'rows_read'
        $preopenRecordingStatus=if($now.TimeOfDay -ge [TimeSpan]::Parse("08:00:00") -and $now.TimeOfDay -lt [TimeSpan]::Parse("09:00:00")){
            if($preopenQuoteCount -gt 0){"記録中 $preopenQuoteCount/100"}else{"RSS気配未取得"}
        }else{"時間外"}
        if($snapshotDue -and $preopenRecordingStatus -eq "RSS気配未取得"){
            Write-Host "警告: 寄り前の売買気配をまだ取得できません。MS2ログイン、ExcelのRSS接続、買気配・売気配セルを確認してください。" -ForegroundColor Red
        }
        if ($snapshotDue) {$lastSnapshotAt=$now}
        foreach ($key in @($seenTicks.Keys)) {if (($now-$seenTicks[$key]).TotalMinutes -gt 30) {$seenTicks.Remove($key)}}

        $sourceReasons = New-Object System.Collections.Generic.List[string]
        $loopName = ""
        $loopFull = ""
        $nameRead = Invoke-ExcelComRead -Label "ブック名確認" -Action { [pscustomobject]@{ Name = [string]$book.Name; FullName = [string]$book.FullName } }
        if ($nameRead.ok -eq $true) {
            $loopName = [string]$nameRead.value.Name
            $loopFull = [string]$nameRead.value.FullName
        }
        # A COM read that failed is reported as such, not as a wrong workbook
        # or a wrong symbol; either way this loop is fail-closed.
        $comReasons = @(@((Get-ExcelComReason $nameRead), (Get-ExcelComReason $codeRead)) | Where-Object { $_ } | Select-Object -Unique)
        foreach ($comReason in $comReasons) { [void]$sourceReasons.Add($comReason) }
        $workbookCanonical = Test-BoundWorkbookIdentity $loopName $loopFull $script:canonicalWorkbookPath $WorkbookName
        if (-not $workbookCanonical -and $nameRead.ok -eq $true) { [void]$sourceReasons.Add("WRONG_SOURCE_WORKBOOK") }
        $identityQuote = Get-IdentityQuote $results
        $script:identityQuoteObservation = Update-QuoteObservation $script:identityQuoteObservation ([string]$identityQuote.source_timestamp) (Get-JstNow)
        $identityJst = Get-JstNow
        $identityFallback = Select-IdentityFallback $results $identityQuote ((Get-MarketSession $identityJst) -ceq "OPEN_BY_CLOCK") $identityJst
        $identityObservation = $script:identityQuoteObservation
        if ($null -ne $identityFallback) {
            $identityQuote = $identityFallback
            $identityObservation = [pscustomobject]@{ source_timestamp_at = $identityFallback.source_timestamp_at; basis = $identityFallback.basis; observed_at = $identityFallback.observed_at }
        }
        $identityReason = Get-IdentitySourceReason $identityQuote
        if (-not [string]::IsNullOrEmpty($identityReason) -and $codeRead.ok -eq $true) { [void]$sourceReasons.Add($identityReason) }
        if ($symbolMismatchCount -gt 0 -and $codeRead.ok -eq $true) { [void]$sourceReasons.Add("WRONG_SYMBOL_MAPPING") }
        Step-VoiceQueue
        Add-LoopMark 'identity'
        $collectorProcessCount = Get-ScriptProcessCount "MS2_RSS_100_Collector.ps1"
        $watcherProcessCount = Get-ScriptProcessCount "Kioxia_RSS_Live_Watcher.ps1"
        if ($null -eq $collectorProcessCount) { [void]$sourceReasons.Add("DUPLICATE_PROCESS_CHECK_UNAVAILABLE") }
        elseif ($collectorProcessCount -gt 1) { [void]$sourceReasons.Add("DUPLICATE_COLLECTOR") }
        elseif ($collectorProcessCount -lt 1) { [void]$sourceReasons.Add("COLLECTOR_PROCESS_UNVERIFIED") }
        if ($null -eq $watcherProcessCount) { [void]$sourceReasons.Add("DUPLICATE_PROCESS_CHECK_UNAVAILABLE") }
        elseif ($watcherProcessCount -gt 1) { [void]$sourceReasons.Add("DUPLICATE_WATCHER") }
        Step-VoiceQueue
        Add-LoopMark 'process_check'
        $script:priceSourceMismatch = ($sourceReasons.Count -gt 0)
        $priceSourceReason = ($sourceReasons -join ",")
        if ($script:priceSourceMismatch) {
            Hide-UntrustedLivePrices $results
            Write-Host ("[PRICE] FAIL-CLOSED " + $priceSourceReason) -ForegroundColor Red
        }
        $coverageStale = ($validCount -lt 90)
        $publishLiveValues = (-not $script:priceSourceMismatch) -and (-not $coverageStale)
        $staleReason = if ($script:priceSourceMismatch) { $priceSourceReason } elseif ($coverageStale) { "INSUFFICIENT_COVERAGE" } else { "" }
        $publishedFullName = [IO.Path]::GetFileName($loopFull)
        if ($workbookCanonical) { $publishedFullName = [IO.Path]::GetFileName($script:canonicalWorkbookPath) }
        $livePriceDiagnostics = [ordered]@{
            source_timestamp = $identityQuote.source_timestamp
            source_timestamp_at = $identityObservation.source_timestamp_at
            source_timestamp_basis = $identityObservation.basis
            source_timestamp_observed_at = $identityObservation.observed_at
            source_timezone = "Asia/Tokyo"
            updated_at = $now.ToString("yyyy-MM-dd HH:mm:ss")
            symbol = $identityQuote.symbol
            account_read_fail_seconds = $accountReadFailSeconds
            identity_primary = [string]$script:IdentityTicker
            identity_fallback_active = ($null -ne $identityFallback)
            identity_fallback_reason = $(if ($null -ne $identityFallback) { "PRIMARY_UNTRADED" } else { "" })
            current_price = $identityQuote.current_price
            sheet_code = $identityQuote.sheet_code
            source_mode = $(if ($workbookCanonical) { "MS2_RSS_WORKBOOK" } else { "NONCANONICAL_WORKBOOK" })
            workbook_name = [string]$loopName
            workbook_full_name = $publishedFullName
            workbook_identity_id = $(if ($workbookCanonical) { Get-WorkbookPublicationId $script:canonicalWorkbookPath } else { "" })
            workbook_identity_verified = [bool]$workbookCanonical
            collector_pid = $PID
            collector_count = $collectorProcessCount
            watcher_count = $watcherProcessCount
            duplicate_collector = ($collectorProcessCount -gt 1)
            duplicate_watcher = ($watcherProcessCount -gt 1)
            data_conflict = [bool]$script:priceSourceMismatch
            stale_reason = $staleReason
            price_source_status = $(if ($script:priceSourceMismatch) { "PRICE_SOURCE_MISMATCH" } else { "OK" })
            live_values_available = [bool]$publishLiveValues
            real_submit_allowed = $false
            symbol_mismatch_count = $symbolMismatchCount
            excel_com = $script:excelComTelemetry
            mismatches = @($symbolMismatchSamples)
            samples = @($diagnosticSamples)
        }

        $kioxia=$results|Where-Object{$_.ticker -eq "285A.T"}|Select-Object -First 1
        if ($null -ne $kioxia) {
            $kioxiaBars = @()
            if ($minuteBars.ContainsKey("285A.T")) { $kioxiaBars += @($minuteBars["285A.T"]) }
            if ($currentMinuteBars.ContainsKey("285A.T") -and $null -ne $currentMinuteBars["285A.T"]) { $kioxiaBars += $currentMinuteBars["285A.T"] }
            $kioxia | Add-Member -NotePropertyName bars_1m -NotePropertyValue @(Convert-LiveBars $kioxiaBars 1 ([double]$kioxia.vwap)) -Force
            $kioxia | Add-Member -NotePropertyName bars_3m -NotePropertyValue @(Convert-LiveBars $kioxiaBars 3 ([double]$kioxia.vwap)) -Force
            $kioxia | Add-Member -NotePropertyName bars_5m -NotePropertyValue @(Convert-LiveBars $kioxiaBars 5 ([double]$kioxia.vwap)) -Force
            $kioxia | Add-Member -NotePropertyName bars_15m -NotePropertyValue @(Convert-LiveBars $kioxiaBars 15 ([double]$kioxia.vwap)) -Force
        }
        Step-VoiceQueue
        Add-LoopMark 'kioxia'
        $inPts = Test-JnxSession $now
        $tseIndex=@{}
        foreach($item in $results){$tseIndex[[string]$item.ticker]=$item}
        $ptsResults=@()
        for($i=0;$i -lt $stocks.Count;$i++){
            $row=$i+1; $stock=$stocks[$i]; $tseTicker=[string]$stock.Ticker
            $ptsTicker=($tseTicker -replace '\.T$','')+'.JNX'
            $ptsPrice=Get-SafeNumber (Get-TableValue $jnxValues $row 1 15) 0.01 10000000
            $ptsTime=Get-TimeText (Get-TableValue $jnxValues $row 2 15)
            $ptsVolume=Get-SafeNumber (Get-TableValue $jnxValues $row 5 15) 0 1000000000000
            $ptsVwap=Get-SafeNumber (Get-TableValue $jnxValues $row 6 15) 0 10000000
            $ptsBid=Get-SafeNumber (Get-TableValue $jnxValues $row 7 15) 0 10000000
            $ptsAsk=Get-SafeNumber (Get-TableValue $jnxValues $row 8 15) 0 10000000
            $ptsBidQty=Get-SafeNumber (Get-TableValue $jnxValues $row 9 15) 0 1000000000000
            $ptsAskQty=Get-SafeNumber (Get-TableValue $jnxValues $row 10 15) 0 1000000000000
            $ptsOver=Get-SafeNumber (Get-TableValue $jnxValues $row 11 15) 0 1000000000000
            $ptsUnder=Get-SafeNumber (Get-TableValue $jnxValues $row 12 15) 0 1000000000000
            $ptsTick=Get-SafeNumber (Get-TableValue $jnxValues $row 13 15) 0.01 10000000
            $ptsDate=Get-DateText (Get-TableValue $jnxValues $row 15 15)
            if($null -eq $ptsPrice -or $null -eq $ptsVolume -or $ptsVolume -le 0 -or [string]::IsNullOrWhiteSpace($ptsDate)){continue}
            $dateAge=999
            try{$dateAge=[Math]::Abs((([DateTime]::Parse($now.ToString("yyyy-MM-dd")))-([DateTime]::Parse($ptsDate))).TotalDays)}catch{}
            $usable=($inPts -and $ptsDate -eq $now.ToString("yyyy-MM-dd")) -or ((-not $inPts) -and $dateAge -le 4)
            if(-not $usable){continue}
            $tse=$tseIndex[$tseTicker]
            if($null -eq $tse -or [double]$tse.price -le 0){continue}
            $tseClose=[double]$tse.price; $tseVolume=[double]$tse.volume
            $ptsGap=(($ptsPrice/$tseClose)-1)*100
            $ptsUnderRatio=if($null -ne $ptsOver -and $null -ne $ptsUnder -and ($ptsOver+$ptsUnder)-gt 0){$ptsUnder/($ptsOver+$ptsUnder)*100}else{50.0}
            $ptsVolumeRatio=if($tseVolume -gt 0){$ptsVolume/$tseVolume*100}else{0}
            $turnover=$ptsPrice*$ptsVolume
            $mid=if($ptsBid -gt 0 -and $ptsAsk -gt 0){($ptsBid+$ptsAsk)/2}else{$ptsPrice}
            $spreadPct=if($mid -gt 0 -and $ptsBid -gt 0 -and $ptsAsk -gt 0){($ptsAsk-$ptsBid)/$mid*100}else{99}
            $vwapBias=if($ptsVwap -gt 0){(($ptsPrice/$ptsVwap)-1)*100}else{0}
            $directionScore=(Limit ($ptsGap*10) -35 35)+(Limit ($vwapBias*15) -15 15)+(Limit (($ptsUnderRatio-50)*1.2) -15 15)
            $activityScore=(Limit ([Math]::Log10(1+[Math]::Max(0,$turnover/1000000))*12) 0 30)+(Limit ([Math]::Log10(1+[Math]::Max(0,$ptsVolumeRatio))*10) 0 20)
            $spreadPenalty=Limit ($spreadPct*18) 0 30
            $signedActivity=if($directionScore -gt 0){$activityScore*0.55}elseif($directionScore -lt 0){-$activityScore*0.55}else{0}
            $biasScore=Limit ($directionScore+$signedActivity-($(if($directionScore -ge 0){$spreadPenalty}else{-$spreadPenalty}))) -100 100
            $expectation=[Math]::Abs($biasScore)
            $stance=if($turnover -lt 10000000){"薄商い・対象外"}elseif($spreadPct -gt 1){"スプレッド過大"}elseif($biasScore -ge 25){"翌日上方向注目"}elseif($biasScore -le -25){"翌日下方向警戒"}else{"方向確認待ち"}
            $ptsRow=[pscustomobject]@{ticker=$ptsTicker;tse_ticker=$tseTicker;name=$stock.Name;sector=$stock.Sector;pts_date=$ptsDate;exchange_time=$ptsTime;price=$ptsPrice;tse_close=$tseClose;gap_pct=[Math]::Round($ptsGap,2);volume=$ptsVolume;tse_volume=$tseVolume;pts_volume_ratio=[Math]::Round($ptsVolumeRatio,2);turnover=[Math]::Round($turnover);vwap=$ptsVwap;bid=$ptsBid;ask=$ptsAsk;spread_pct=[Math]::Round($spreadPct,3);over=$ptsOver;under=$ptsUnder;under_ratio=[Math]::Round($ptsUnderRatio,1);last_tick=$ptsTick;bias_score=[Math]::Round($biasScore);expectation_score=[Math]::Round($expectation);stance=$stance;state=if($inPts){"LIVE"}else{"前夜PTS"}}
            $ptsResults += $ptsRow
            if($snapshotDue -and $inPts){
                $line=@($now.ToString("yyyy-MM-dd HH:mm:ss"),$ptsTicker,$stock.Name,$ptsDate,$ptsTime,$ptsPrice,$tseClose,$ptsGap,$ptsVolume,$tseVolume,$ptsVolumeRatio,$turnover,$ptsVwap,$ptsBid,$ptsAsk,$spreadPct,$ptsBidQty,$ptsAskQty,$ptsOver,$ptsUnder,$ptsUnderRatio,$ptsTick,$biasScore,$expectation,$stance)|ForEach-Object{Escape-Csv $_}
                Add-RecordLines $ptsCsv ($line -join ',')
            }
        }

        if ($inPts) {
            if (-not $jnxReady) {
                $jnxStatus = "WARN / UNAVAILABLE"
            } elseif ($ptsResults.Count -eq 0) {
                $jnxStatus = "WARN / NO LIVE DATA"
            } else {
                $jnxStatus = "READY"
            }
        } else {
            $jnxStatus = "OFF / MARKET CLOSED"
        }

        # IR動的追跡枠（固定100銘柄リスト外の開示銘柄）の実データを読み取り、
        # 固定100銘柄と同じ計算式でPTSスコアを算出する。枠が未使用(0件)なら読み取り自体を省略する。
        $dynamicPtsResults=@()
        if ($irDynamicSlots.Count -gt 0) {
            $irDynamicPacket = Invoke-ExcelCom -Label "IR動的値取得" -Action {
                [pscustomobject]@{ Data = $irDynamicSheet.Range("A2:N31").Value2 }
            }
            $irDynamicValues = $irDynamicPacket.Data
            foreach ($dynCode in @($irDynamicSlots.Keys)) {
                $dynRowIdx = $irDynamicSlots[$dynCode] - 1
                $dynRowCode = Get-TableValue $irDynamicValues $dynRowIdx 1 14
                if ([string]::IsNullOrWhiteSpace([string]$dynRowCode)) { continue }
                $dynTseClose = Get-SafeNumber (Get-TableValue $irDynamicValues $dynRowIdx 2 14) 0.01 10000000
                $dynPtsPrice = Get-SafeNumber (Get-TableValue $irDynamicValues $dynRowIdx 3 14) 0.01 10000000
                $dynPtsTime = Get-TimeText (Get-TableValue $irDynamicValues $dynRowIdx 4 14)
                $dynPtsVolume = Get-SafeNumber (Get-TableValue $irDynamicValues $dynRowIdx 5 14) 0 1000000000000
                $dynPtsVwap = Get-SafeNumber (Get-TableValue $irDynamicValues $dynRowIdx 6 14) 0 10000000
                $dynPtsBid = Get-SafeNumber (Get-TableValue $irDynamicValues $dynRowIdx 7 14) 0 10000000
                $dynPtsAsk = Get-SafeNumber (Get-TableValue $irDynamicValues $dynRowIdx 8 14) 0 10000000
                $dynPtsOver = Get-SafeNumber (Get-TableValue $irDynamicValues $dynRowIdx 9 14) 0 1000000000000
                $dynPtsUnder = Get-SafeNumber (Get-TableValue $irDynamicValues $dynRowIdx 10 14) 0 1000000000000
                $dynPtsDate = Get-DateText (Get-TableValue $irDynamicValues $dynRowIdx 14 14)
                if ($null -eq $dynPtsPrice -or $null -eq $dynPtsVolume -or $dynPtsVolume -le 0) { continue }
                if ($null -eq $dynTseClose -or $dynTseClose -le 0) { continue }
                if ($dynPtsDate -ne $now.ToString("yyyy-MM-dd")) { continue }
                $dynGap = (($dynPtsPrice/$dynTseClose)-1)*100
                $dynUnderRatio = if ($null -ne $dynPtsOver -and $null -ne $dynPtsUnder -and ($dynPtsOver+$dynPtsUnder) -gt 0) { $dynPtsUnder/($dynPtsOver+$dynPtsUnder)*100 } else { 50.0 }
                $dynTurnover = $dynPtsPrice*$dynPtsVolume
                $dynMid = if ($dynPtsBid -gt 0 -and $dynPtsAsk -gt 0) { ($dynPtsBid+$dynPtsAsk)/2 } else { $dynPtsPrice }
                $dynSpreadPct = if ($dynMid -gt 0 -and $dynPtsBid -gt 0 -and $dynPtsAsk -gt 0) { ($dynPtsAsk-$dynPtsBid)/$dynMid*100 } else { 99 }
                $dynVwapBias = if ($dynPtsVwap -gt 0) { (($dynPtsPrice/$dynPtsVwap)-1)*100 } else { 0 }
                $dynDirectionScore = (Limit ($dynGap*10) -35 35)+(Limit ($dynVwapBias*15) -15 15)+(Limit (($dynUnderRatio-50)*1.2) -15 15)
                $dynActivityScore = (Limit ([Math]::Log10(1+[Math]::Max(0,$dynTurnover/1000000))*12) 0 30)
                $dynSpreadPenalty = Limit ($dynSpreadPct*18) 0 30
                $dynSignedActivity = if ($dynDirectionScore -gt 0) { $dynActivityScore*0.55 } elseif ($dynDirectionScore -lt 0) { -$dynActivityScore*0.55 } else { 0 }
                $dynBiasScore = Limit ($dynDirectionScore+$dynSignedActivity-($(if($dynDirectionScore -ge 0){$dynSpreadPenalty}else{-$dynSpreadPenalty}))) -100 100
                $dynExpectation = [Math]::Abs($dynBiasScore)
                $dynStance = if ($dynTurnover -lt 10000000) { "薄商い・対象外" } elseif ($dynSpreadPct -gt 1) { "スプレッド過大" } elseif ($dynBiasScore -ge 25) { "翌日上方向注目" } elseif ($dynBiasScore -le -25) { "翌日下方向警戒" } else { "方向確認待ち" }
                $dynDisclosureMatch = $tdnetDisclosures | Where-Object { [string]$_.code -eq $dynCode } | Select-Object -First 1
                $dynDisplayName = if ($dynDisclosureMatch -and -not [string]::IsNullOrWhiteSpace([string]$dynDisclosureMatch.name)) { "$($dynDisclosureMatch.name)（$dynCode）" } else { $dynCode }
                $dynamicPtsResults += [pscustomobject]@{ticker="$dynCode.JNX";tse_ticker="$dynCode.T";name=$dynDisplayName;sector="開示銘柄(動的追跡)";pts_date=$dynPtsDate;exchange_time=$dynPtsTime;price=$dynPtsPrice;tse_close=$dynTseClose;gap_pct=[Math]::Round($dynGap,2);volume=$dynPtsVolume;tse_volume=0;pts_volume_ratio=0;turnover=[Math]::Round($dynTurnover);vwap=$dynPtsVwap;bid=$dynPtsBid;ask=$dynPtsAsk;spread_pct=[Math]::Round($dynSpreadPct,3);over=$dynPtsOver;under=$dynPtsUnder;under_ratio=[Math]::Round($dynUnderRatio,1);last_tick=$null;bias_score=[Math]::Round($dynBiasScore);expectation_score=[Math]::Round($dynExpectation);stance=$dynStance;state="IR動的追跡"}
            }
        }
        $combinedPtsResults = @($ptsResults + $dynamicPtsResults)

        $ptsTop5=@($combinedPtsResults|Where-Object{$_.turnover -ge 10000000 -and $_.spread_pct -le 1 -and $_.stance -ne "方向確認待ち"}|Sort-Object expectation_score -Descending|Select-Object -First 5)
        $irPtsCandidates=@()
        foreach($disclosure in @($tdnetDisclosures)) {
            if([string]$disclosure.time -lt "15:30"){continue}
            $assessment=Get-IrMaterialAssessment ([string]$disclosure.title)
            if($assessment.blocked -or [double]$assessment.score -le 0){continue}
            $ptsMatch=$combinedPtsResults|Where-Object{($_.tse_ticker -replace '\.T$','') -eq [string]$disclosure.code}|Select-Object -First 1
            if($null -eq $ptsMatch){continue}
            if([double]$ptsMatch.turnover -lt 10000000 -or [double]$ptsMatch.spread_pct -gt 1.5 -or [double]$ptsMatch.gap_pct -lt 1 -or [double]$ptsMatch.bias_score -le 0){continue}
            $total=Limit (([double]$assessment.score*1.4)+[double]$ptsMatch.expectation_score) 0 100
            $judgement=if([double]$ptsMatch.gap_pct -ge 15){"急騰過熱・翌朝飛び乗り禁止"}elseif([double]$ptsMatch.gap_pct -ge 7){"高寄り警戒・押し目確認"}else{"公式材料＋PTS反応"}
            $irPtsCandidates += [pscustomobject]@{code=$disclosure.code;ticker=$ptsMatch.ticker;name=$ptsMatch.name;disclosure_time=$disclosure.time;material_label=$assessment.label;material_score=$assessment.score;title=$disclosure.title;official_url=$disclosure.url;pts_price=$ptsMatch.price;tse_close=$ptsMatch.tse_close;gap_pct=$ptsMatch.gap_pct;turnover=$ptsMatch.turnover;spread_pct=$ptsMatch.spread_pct;under_ratio=$ptsMatch.under_ratio;pts_score=$ptsMatch.expectation_score;total_score=[Math]::Round($total);judgement=$judgement;pts_date=$ptsMatch.pts_date}   # OWNER 2026-11-09 「IRの行にPTSの日付を足して」
        }
        $irPtsTop5=@($irPtsCandidates|Sort-Object total_score -Descending|Select-Object -First 5)
        if($snapshotDue -and $inPts){
            foreach($ir in $irPtsTop5){
                $line=@($now.ToString("yyyy-MM-dd HH:mm:ss"),$ir.code,$ir.ticker,$ir.name,$ir.disclosure_time,$ir.material_label,$ir.material_score,$ir.title,$ir.official_url,$ir.pts_price,$ir.tse_close,$ir.gap_pct,$ir.turnover,$ir.spread_pct,$ir.under_ratio,$ir.pts_score,$ir.total_score,$ir.judgement)|ForEach-Object{Escape-Csv $_}
                Add-RecordLines $irPtsCsv ($line -join ',')
            }
        }
        $kioxiaPts=$ptsResults|Where-Object{$_.tse_ticker -eq "285A.T"}|Select-Object -First 1
        if($null -eq $kioxiaPts){
            $defaultPtsState = if ($inPts) { "取得待ち" } else { "市場時間外" }
            $kioxiaPts=[pscustomobject]@{ticker="285A.JNX";price=$null;gap_pct=$null;volume=$null;under_ratio=$null;stance=$defaultPtsState;state=$jnxStatus}
        }
        $ptsPrice=$kioxiaPts.price; $ptsGap=$kioxiaPts.gap_pct; $ptsVolume=$kioxiaPts.volume; $ptsUnderRatio=$kioxiaPts.under_ratio; $ptsState=$kioxiaPts.stance
        if ($null -ne $kioxia) {
            $historical=$null
            if ($null -ne $kioxiaStats) {
                $condition=if($kioxia.orderflow_state -eq "買い優勢"){"買い傾斜"}elseif($kioxia.orderflow_state -eq "売り優勢"){"売り傾斜"}else{"均衡"}
                $historical=$kioxiaStats.rows|Where-Object{$_.time_band -eq $kioxia.time_band -and $_.condition -eq $condition}|Select-Object -First 1
                if ($null -eq $historical) {$historical=$kioxiaStats.rows|Where-Object{$_.time_band -eq $kioxia.time_band -and $_.condition -eq "全体"}|Select-Object -First 1}
            }
            $kioxia|Add-Member -NotePropertyName historical_prediction -NotePropertyValue $historical -Force
            $preopenHistorical=$null
            if($null -ne $kioxiaStats -and $null -ne $kioxia.preopen_gap_pct){
                $g=[double]$kioxia.preopen_gap_pct
                $gapBucket=if($g -le -5){"GD5%以上"}elseif($g -le -2){"GD2–5%"}elseif($g -lt 0){"小幅GD"}elseif($g -lt 2){"小幅GU"}elseif($g -lt 5){"GU2–5%"}else{"GU5%以上"}
                $preopenHistorical=$kioxiaStats.preopen_rows|Where-Object{$_.gap_bucket -eq $gapBucket -and $_.plan -eq $kioxia.preopen_plan}|Select-Object -First 1
            }
            $kioxia|Add-Member -NotePropertyName preopen_historical -NotePropertyValue $preopenHistorical -Force
            $kioxia|Add-Member -NotePropertyName completed_stat_days -NotePropertyValue $(if($null -ne $kioxiaStats){$kioxiaStats.completed_days}else{0}) -Force
        }
        foreach($result in $results){
            $matchedPts=$ptsResults|Where-Object{$_.tse_ticker -eq $result.ticker}|Select-Object -First 1
            $ptsBoost=0
            if($null -ne $matchedPts -and (-not $inPts) -and $now.TimeOfDay -lt [TimeSpan]::Parse("09:15:00")){
                $ptsBoost=Limit ([double]$matchedPts.bias_score*0.15) -15 15
                $result.score=[Math]::Round(([double]$result.score)+$ptsBoost)
            }
            $result|Add-Member -NotePropertyName prior_pts_gap_pct -NotePropertyValue $(if($null -ne $matchedPts){$matchedPts.gap_pct}else{$null}) -Force
            $result|Add-Member -NotePropertyName prior_pts_bias -NotePropertyValue $(if($null -ne $matchedPts){$matchedPts.bias_score}else{$null}) -Force
            $result|Add-Member -NotePropertyName prior_pts_boost -NotePropertyValue ([Math]::Round($ptsBoost)) -Force
        }

        # 地合いと業種の確認を、OR5/OR15の最終点灯条件に使う。
        # UNDER/OVERは補助情報に留め、板の見せ玉だけでサインを出さない。
        # 地合い・業種強度・TOP5は、気配時刻が新しい銘柄（FRESH）だけで計算する
        # （P0-V10-INTEGRATION-AND-LIVE-START-20261020）。判定はGatewayと同じ
        # Get-RowQuoteFreshness。古い・時刻不明の銘柄はサインを止め、集計に入れない。
        Step-VoiceQueue
        Add-LoopMark 'pts_ir_signal'
        $aggregateNow=Get-JstNow
        $aggregateBoardQuoteAt=$null
        if($null -ne $identityObservation){$aggregateBoardQuoteAt=$identityObservation.source_timestamp_at}
        $aggregateFreshCount=0
        foreach($result in $results){
            $aggregateVerdict=Get-RowQuoteFreshness -Row $result -Now $aggregateNow -BoardQuoteAt $aggregateBoardQuoteAt
            $aggregateFresh=($aggregateVerdict.fresh -eq $true)
            if($aggregateFresh){$aggregateFreshCount++}
            $result|Add-Member -NotePropertyName aggregate_row_fresh -NotePropertyValue $aggregateFresh -Force
            $result|Add-Member -NotePropertyName aggregate_row_state -NotePropertyValue ([string]$aggregateVerdict.state) -Force
        }
        $aggregateRows=@($results|Where-Object{$_.aggregate_row_fresh -eq $true})
        $breadthBase=@($aggregateRows|Where-Object{$_.vwap -gt 0})
        $breadthPct=if($breadthBase.Count -ge 20){[Math]::Round((@($breadthBase|Where-Object{$_.price -gt $_.vwap}).Count/$breadthBase.Count)*100,1)}else{$null}
        $marketState=if($null -eq $breadthPct){"地合い確認待ち"}elseif($breadthPct -ge 60){"地合い強い"}elseif($breadthPct -le 40){"地合い弱い"}else{"地合い中立"}
        Step-VoiceQueue
        Add-LoopMark 'aggregate'
        $sectorBreadth=@{}
        foreach($sectorGroup in @($aggregateRows|Where-Object{$_.vwap -gt 0}|Group-Object sector)){
            $sectorItems=@($sectorGroup.Group)
            $sectorBreadth[[string]$sectorGroup.Name]=if($sectorItems.Count -ge 2){[Math]::Round((@($sectorItems|Where-Object{$_.price -gt $_.vwap}).Count/$sectorItems.Count)*100,1)}else{$null}
        }
        foreach($result in $results){
            $sectorPct=$sectorBreadth[[string]$result.sector]
            $longSupport=($marketState -eq "地合い強い" -or ($null -ne $sectorPct -and [double]$sectorPct -ge 60))
            $shortSupport=($marketState -eq "地合い弱い" -or ($null -ne $sectorPct -and [double]$sectorPct -le 40))
            if([string]$result.raw_direction -eq "BUY"){
                if([string]$result.strategy -eq "OR5初動"){
                    $result.signal=if($longSupport){"買いサイン"}else{"OR5上抜け・地合待ち"}
                }elseif([string]$result.strategy -eq "OR15追随"){
                    $result.signal=if($longSupport){"買いサイン"}else{"OR15利確警戒"}
                }elseif([string]$result.strategy -eq "OR15押し目"){
                    $result.signal=if($marketState -eq "地合い弱い"){"押し目・地合待ち"}else{"買いサイン"}
                }
            }elseif([string]$result.raw_direction -eq "SELL"){
                if([string]$result.strategy -eq "OR5初動"){
                    $result.signal=if($shortSupport){"空売りサイン"}else{"OR5下抜け・地合待ち"}
                }elseif([string]$result.strategy -eq "OR15追随"){
                    $result.signal=if($shortSupport){"空売りサイン"}else{"OR15戻り警戒"}
                }elseif([string]$result.strategy -eq "OR15戻り"){
                    $result.signal=if($marketState -eq "地合い強い"){"戻り・地合待ち"}else{"空売りサイン"}
                }
            }
            if($validCount -lt 90){$result.signal="データ不足・売買禁止"}
            elseif([string]$result.special_quote -ne "なし"){$result.signal="特別気配・売買禁止"}
            elseif($inSession -and $result.aggregate_row_fresh -ne $true){$result.signal="鮮度不足・売買禁止"}

            $range=[double]$result.day_high-[double]$result.day_low
            $closeLocation=if($range -gt 0){Limit (([double]$result.price-[double]$result.day_low)/$range) 0 1}else{0.5}
            $longHold=0.0; $shortHold=0.0
            if([double]$result.vwap -gt 0 -and [double]$result.price -gt [double]$result.vwap){$longHold+=20}else{$shortHold+=20}
            if($result.ema_ready -and [double]$result.ema9 -gt [double]$result.ema20){$longHold+=15}
            elseif($result.ema_ready -and [double]$result.ema9 -lt [double]$result.ema20){$shortHold+=15}
            if([double]$result.pm_above_minutes -ge 30){$longHold+=15}
            if([double]$result.pm_below_minutes -ge 30){$shortHold+=15}
            if($closeLocation -ge 0.8){$longHold+=15}; if($closeLocation -le 0.2){$shortHold+=15}
            if([double]$result.flow_bias -ge 5){$longHold+=10}; if([double]$result.flow_bias -le -5){$shortHold+=10}
            if([double]$result.under_ratio -ge 52){$longHold+=10}; if([double]$result.under_ratio -le 48){$shortHold+=10}
            if($longSupport){$longHold+=10}; if($shortSupport){$shortHold+=10}
            if($result.whipsaw){$longHold-=20;$shortHold-=20}
            if($result.chase_guard){$longHold-=10;$shortHold-=10}
            $longHold=Limit $longHold 0 100; $shortHold=Limit $shortHold 0 100
            $regimeName=if($null -ne $investorRegime){[string]$investorRegime.regime.name}else{"判定不能"}
            $regimePeriod=if($null -ne $investorRegime){[string]$investorRegime.asof.period_end}else{""}
            $regimeRetrieved=if($null -ne $investorRegime){[string]$investorRegime.asof.retrieved_at}else{""}
            $regimeObservedAt=$null
            try{$regimeObservedAt=[DateTimeOffset]::Parse($regimeRetrieved)}catch{}
            $regimeUsable=($null -ne $investorRegime -and [string]$investorRegime.type_filter.status -eq "利用可" -and $null -ne $regimeObservedAt -and $regimeObservedAt -le [DateTimeOffset]$now)
            $turnover=[double]$result.price*[double]$result.volume
            $longRegimeFit=if($regimeUsable){Get-RegimeFit $regimeName "LONG" ([string]$result.sector) $turnover}else{$null}
            $shortRegimeFit=if($regimeUsable){Get-RegimeFit $regimeName "SHORT" ([string]$result.sector) $turnover}else{$null}
            if($null -ne $longRegimeFit){$longHold=Limit (($longHold*.70)+[double]$longRegimeFit) 0 100}
            if($null -ne $shortRegimeFit){$shortHold=Limit (($shortHold*.70)+[double]$shortRegimeFit) 0 100}
            $holdSignal="15時判定待ち"; $holdScore=[Math]::Max($longHold,$shortHold)
            if($now.TimeOfDay -ge [TimeSpan]::Parse("15:00:00")){
                if($longHold -ge 70 -and $longHold -ge $shortHold+15){$holdSignal="持ち越しロング候補";$holdScore=$longHold}
                elseif($shortHold -ge 70 -and $shortHold -ge $longHold+15){$holdSignal="持ち越しショート候補";$holdScore=$shortHold}
                else{$holdSignal="日中限定・持ち越し禁止"}
            }
            if($result.aggregate_row_fresh -ne $true -and $holdSignal -ne "15時判定待ち"){$holdSignal="鮮度不足・持ち越し判定不可"}
            $result.hold_signal=$holdSignal; $result.hold_score=[Math]::Round($holdScore)
            $result|Add-Member -NotePropertyName market_state -NotePropertyValue $marketState -Force
            $result|Add-Member -NotePropertyName breadth_pct -NotePropertyValue $breadthPct -Force
            $result|Add-Member -NotePropertyName sector_breadth_pct -NotePropertyValue $sectorPct -Force
            $result|Add-Member -NotePropertyName close_location_pct -NotePropertyValue ([Math]::Round($closeLocation*100,1)) -Force
            $result|Add-Member -NotePropertyName event_check_required -NotePropertyValue $true -Force
            $result|Add-Member -NotePropertyName regime_name -NotePropertyValue $regimeName -Force
            $result|Add-Member -NotePropertyName regime_period_end -NotePropertyValue $regimePeriod -Force
            $result|Add-Member -NotePropertyName regime_retrieved_at -NotePropertyValue $regimeRetrieved -Force
            $result|Add-Member -NotePropertyName regime_fit_long_20 -NotePropertyValue $longRegimeFit -Force
            $result|Add-Member -NotePropertyName regime_fit_short_20 -NotePropertyValue $shortRegimeFit -Force
            $result|Add-Member -NotePropertyName subject_sensitivity_10 -NotePropertyValue $null -Force

            $alignment=if($longSupport){'LONG'}elseif($shortSupport){'SHORT'}else{'NEUTRAL'}
            $or15Break=if($result.or_high -gt 0 -and $result.price -gt $result.or_high){'UP'}elseif($result.or_low -gt 0 -and $result.price -lt $result.or_low){'DOWN'}else{'NONE'}
            $commonDecision=Get-MS2CommonDecision @{
                price=$result.price;vwap=if($result.vwap -gt 0){$result.vwap}else{$null};ema9=$result.ema9;ema20=$result.ema20
                volume_burst=$result.volume_burst;flow_bias=$result.flow_bias;under_ratio=$result.under_ratio
                market_alignment=$alignment;or15_break=$or15Break;rebound=([string]$result.strategy -in @('OR15押し目','OR15戻り'))
            }
            $safetyGate=Get-MS2SafetyGate -DataFresh ($validCount -ge 90) -OpenOrders $null -MarginBuyingPower $null -MarginRate $null -ShortableQuantity $result.shortable_quantity -AutoOrderEnabled $AutoOrderEnabled
            $result|Add-Member -NotePropertyName common_decision -NotePropertyValue $commonDecision.decision -Force
            $result|Add-Member -NotePropertyName common_score -NotePropertyValue $commonDecision.score -Force
            $result|Add-Member -NotePropertyName common_long_score -NotePropertyValue $commonDecision.long_score -Force
            $result|Add-Member -NotePropertyName common_short_score -NotePropertyValue $commonDecision.short_score -Force
            $result|Add-Member -NotePropertyName common_coverage -NotePropertyValue $commonDecision.coverage -Force
            $result|Add-Member -NotePropertyName common_missing -NotePropertyValue @($commonDecision.missing) -Force
            $result|Add-Member -NotePropertyName safety_gate -NotePropertyValue $safetyGate -Force
            # Rows other than Kioxia carry only recent bars (cards draw the last 36 1-minute closes).
            # Full-day bars for 100 rows made live_ms2.json ~15MB by 11:00 and the 2-second cycle ~25 s.
            $rowBars=@($minuteBars[[string]$result.ticker])
            if([string]$result.ticker -ne "285A.T"){
                $rowBars1m=@(Get-LastItems $rowBars $LiveRowBars1m)
                $rowBars5m=@(Get-LastItems (Convert-LiveBars @(Get-LastItems $rowBars ($LiveRowBars5m*5+5)) 5 ([double]$result.vwap)) $LiveRowBars5m)
            } else {
                $rowBars1m=$rowBars
                $rowBars5m=@(Convert-LiveBars $rowBars 5 ([double]$result.vwap))
            }
            $result|Add-Member -NotePropertyName bars_1m -NotePropertyValue @(Convert-LiveBars $rowBars1m 1 ([double]$result.vwap)) -Force
            $result|Add-Member -NotePropertyName bars_5m -NotePropertyValue $rowBars5m -Force

            if($result.signal -in @("買いサイン","空売りサイン") -and -not [string]::IsNullOrWhiteSpace([string]$result.signal_bar_time)){
                $logKey=([string]$result.ticker+'|'+[string]$result.strategy+'|'+[string]$result.signal_bar_time)
                if(-not $loggedSignals.ContainsKey($logKey)){
                    $line=@($now.ToString("yyyy-MM-dd HH:mm:ss"),$result.ticker,$result.name,$result.signal,$result.strategy,$result.signal_bar_time,$result.entry_price,$result.stop_price,$result.target1,$result.target2,$marketState,$breadthPct,$sectorPct,$holdSignal,$result.hold_score)|ForEach-Object{Escape-Csv $_}
                    Add-RecordLines $signalCsv ($line -join ',')
                    $loggedSignals[$logKey]=$true
                }
            }
        }
        $kioxia=$results|Where-Object{$_.ticker -eq "285A.T"}|Select-Object -First 1
        Step-VoiceQueue
        Add-LoopMark 'rows_decide'
        $provisionalHoldTop5=@($results|Where-Object{$validCount -ge 90 -and $_.special_quote -eq "なし" -and $_.hold_signal -in @("持ち越しロング候補","持ち越しショート候補")}|Sort-Object hold_score -Descending|Select-Object -First 5)
        if(-not $holdFinalized -and $now.TimeOfDay -ge [TimeSpan]::Parse("15:25:00") -and $now.TimeOfDay -lt [TimeSpan]::Parse("15:26:00")){
            $rank=0
            $finalHoldTop5=@($provisionalHoldTop5|ForEach-Object{
                $rank++
                [pscustomobject]@{
                    finalized_at=$now.ToString("yyyy-MM-dd HH:mm:ss");rank=$rank;ticker=$_.ticker;name=$_.name
                    hold_signal=if($_.hold_signal -match "ロング"){"持ち越しロング確定"}else{"持ち越しショート確定"}
                    hold_score=$_.hold_score;price=$_.price;reference_price_1525=$_.price;vwap=$_.vwap
                    or_high=$_.or_high;or_low=$_.or_low;pm_above_minutes=$_.pm_above_minutes;pm_below_minutes=$_.pm_below_minutes
                    close_location_pct=$_.close_location_pct;market_state=$_.market_state;breadth_pct=$_.breadth_pct
                    sector_breadth_pct=$_.sector_breadth_pct;flow_bias=$_.flow_bias;under_ratio=$_.under_ratio
                    model_version="ms2-hold-2.0+investor-regime-1.1.0";regime_name=$_.regime_name
                    regime_period_end=$_.regime_period_end;regime_retrieved_at=$_.regime_retrieved_at
                    regime_fit_20=if($_.hold_signal -match "ロング"){$_.regime_fit_long_20}else{$_.regime_fit_short_20}
                    subject_sensitivity_10=$null;score_coverage=if($null -ne $_.regime_fit_long_20){90}else{70}
                    feature_snapshot=[ordered]@{sector=$_.sector;price=$_.price;volume=$_.volume;vwap=$_.vwap;ema9=$_.ema9;ema20=$_.ema20;or15_high=$_.or_high;or15_low=$_.or_low;day_high=$_.day_high;day_low=$_.day_low;flow_bias=$_.flow_bias;under_ratio=$_.under_ratio;pm_above_minutes=$_.pm_above_minutes;pm_below_minutes=$_.pm_below_minutes;close_location_pct=$_.close_location_pct;market_state=$_.market_state;sector_breadth_pct=$_.sector_breadth_pct}
                }
            })
            if($finalHoldTop5.Count -gt 0){
                $snapshotRows=@($finalHoldTop5|Select-Object finalized_at,rank,ticker,name,hold_signal,hold_score,reference_price_1525,vwap,@{Name='or15_high';Expression={$_.or_high}},@{Name='or15_low';Expression={$_.or_low}},pm_above_minutes,pm_below_minutes,close_location_pct,market_state,breadth_pct,sector_breadth_pct,flow_bias,under_ratio)
                Write-CsvObjects $holdFinalCsv $snapshotRows
                foreach($item in $finalHoldTop5){
                    $exists=@($holdHistory|Where-Object{$_.decision_date -eq $activeDay -and $_.ticker -eq $item.ticker}).Count -gt 0
                    if(-not $exists){
                        $holdHistory += [pscustomobject]@{decision_date=$activeDay;finalized_at=$item.finalized_at;rank=$item.rank;ticker=$item.ticker;name=$item.name;side=if($item.hold_signal -match "ロング"){"LONG"}else{"SHORT"};hold_score=$item.hold_score;reference_price_1525=$item.reference_price_1525;entry_close_price="";entry_date="";evaluation_date="";next_open="";next_close="";next_high="";next_low="";return_open_pct="";return_close_pct="";mfe_pct="";mae_pct="";result="";status="大引け値待ち"}
                    }
                }
                Write-CsvObjects $holdHistoryPath $holdHistory
            }
            $holdFinalized=$true
            $holdFinalizedAt=$now.ToString("yyyy-MM-dd HH:mm:ss")
            $immutable=[ordered]@{decision_at=$now.ToString("yyyy-MM-ddTHH:mm:sszzz");decision_price_type="15:25参照価格（実約定ではない）";model_version="ms2-hold-2.0+investor-regime-1.1.0";regime=[ordered]@{name=$regimeName;period_end=$regimePeriod;retrieved_at=$regimeRetrieved;future_boundary="retrieved_atがdecision_at以前の版のみ"};cost_assumption=[ordered]@{fee_bps=0;slippage_bps_per_side=5;round_trip_cost_bps=10};benchmark="TOPIX（未接続時は超過収益を未取得表示）";candidates=$finalHoldTop5}
            $created=Write-ImmutableJson $holdImmutableJson $immutable
            $snapshotHash=if(Test-Path $holdImmutableJson){(Get-FileHash -Algorithm SHA256 $holdImmutableJson).Hash.ToLower()}else{""}
            Write-AtomicUtf8 $holdFinalMarker (([ordered]@{finalized_at=$holdFinalizedAt;candidate_count=$finalHoldTop5.Count;immutable_created=$created;snapshot_sha256=$snapshotHash;model_version=$immutable.model_version}|ConvertTo-Json))
            # OWNER 2026-10-22 「音声はIR急騰だけ残して他は止める」: voice removed, the rest of this step is unchanged.
        }
        $holdTop5=if($holdFinalized){@($finalHoldTop5)}else{@($provisionalHoldTop5)}

        # 15:25の候補リストは固定し、15:30以降の東証終値だけを実際の持ち越し基準値として追記する。
        if($holdFinalized -and -not $holdEntryCaptured -and $now.TimeOfDay -ge [TimeSpan]::Parse("15:30:00")){
            $changed=$false
            foreach($record in $holdHistory|Where-Object{$_.decision_date -eq $activeDay -and $_.status -eq "大引け値待ち"}){
                $live=$results|Where-Object{$_.ticker -eq $record.ticker}|Select-Object -First 1
                if($null -ne $live -and [double]$live.price -gt 0){$record.entry_close_price=[Math]::Round([double]$live.price,2);$record.entry_date=$activeDay;$record.status="翌日検証待ち";$changed=$true}
            }
            if($changed){Write-CsvObjects $holdHistoryPath $holdHistory}
            $holdEntryCaptured=$true
        }

        # 次にコレクターが稼働した取引日の大引け後、方向別の終値損益とMFE/MAEを採点する。
        # OWNER 2026-11-05 「持ち越しは翌日14:00の値段を仮想の手じまいとして確定に入れて…OVERNIGHT 5の持ち越し成績も14:00で計算する」: the first loop from 14:00 keeps each waiting hold's
        # price in records\<day>\overnight_hold_1400.json (one source for the stats below and for v10_positions_live.py).
        $hold1400Path=Join-Path (Join-Path $dataRoot $activeDay) "overnight_hold_1400.json"
        if($now.TimeOfDay -ge [TimeSpan]::Parse("14:00:00") -and $now.TimeOfDay -lt [TimeSpan]::Parse("14:10:00") -and (Test-ExchangeDay $activeDay) -and -not (Test-Path -LiteralPath $hold1400Path)){
            $hold1400=[ordered]@{}
            foreach($record in $holdHistory|Where-Object{$_.status -eq "翌日検証待ち" -and $_.decision_date -lt $activeDay}){
                $live=$results|Where-Object{$_.ticker -eq $record.ticker}|Select-Object -First 1
                if($null -eq $live -or $staleTodayTickers.ContainsKey([string]$record.ticker)){continue}   # yesterday's price is not the 14:00 price
                $px=Get-SafeNumber $live.price 0.01 10000000
                if($null -ne $px){$hold1400[[string]$record.ticker]=[Math]::Round($px,2)}
            }
            if($hold1400.Count -gt 0){Write-AtomicUtf8 $hold1400Path (([pscustomobject]@{at=$now.ToString("HH:mm:ss");prices=$hold1400})|ConvertTo-Json -Depth 4)}
        }
        if($now.TimeOfDay -ge [TimeSpan]::Parse("15:30:00") -and (Test-ExchangeDay $activeDay)){
            $auditChanged=$false
            $hold1400Saved=$null;try{if(Test-Path -LiteralPath $hold1400Path){$hold1400Saved=(Get-Content -Raw -Encoding UTF8 $hold1400Path|ConvertFrom-Json).prices}}catch{}
            try{$actualFills=@(Import-Csv -Encoding UTF8 $actualFillsPath)}catch{$actualFills=@()}
            try{$auditV2=@(Import-Csv -Encoding UTF8 $auditV2Path)}catch{$auditV2=@()}
            foreach($record in $holdHistory|Where-Object{$_.status -eq "翌日検証待ち" -and $_.decision_date -lt $activeDay}){
                $live=$results|Where-Object{$_.ticker -eq $record.ticker}|Select-Object -First 1
                $entry=Get-SafeNumber $record.entry_close_price 0.01 10000000
                if($null -eq $entry -or $null -eq $live){continue}
                $open=Get-SafeNumber $live.open_price 0.01 10000000; $close=Get-SafeNumber $live.price 0.01 10000000
                $high=Get-SafeNumber $live.day_high 0.01 10000000; $low=Get-SafeNumber $live.day_low 0.01 10000000
                if($null -eq $open -or $null -eq $close -or $null -eq $high -or $null -eq $low){continue}
                $exit1400=if($null -ne $hold1400Saved){Get-SafeNumber $hold1400Saved.($record.ticker) 0.01 10000000}else{$null}
                # OWNER 2026-12-18: no price of today was seen in the session (MS2 stopped all day): the value on the sheet may be yesterday's, so UNKNOWN
                if($null -eq $exit1400 -and -not $pricedTodayTickers.ContainsKey([string]$record.ticker)){$record.status="決済不明";$record.evaluation_date=$activeDay;$auditChanged=$true;continue}
                if($null -eq $exit1400){$exit1400=$close}   # no 14:00 price (V10 was stopped): the close
                if($record.side -eq "LONG"){$retOpen=($open/$entry-1)*100;$retClose=($exit1400/$entry-1)*100;$mfe=($high/$entry-1)*100;$mae=($low/$entry-1)*100}
                else{$retOpen=($entry/$open-1)*100;$retClose=($entry/$exit1400-1)*100;$mfe=($entry/$low-1)*100;$mae=($entry/$high-1)*100}
                $record.evaluation_date=$activeDay;$record.next_open=[Math]::Round($open,2);$record.next_close=[Math]::Round($close,2);$record.next_high=[Math]::Round($high,2);$record.next_low=[Math]::Round($low,2)
                $record.return_open_pct=[Math]::Round($retOpen,2);$record.return_close_pct=[Math]::Round($retClose,2);$record.mfe_pct=[Math]::Round($mfe,2);$record.mae_pct=[Math]::Round($mae,2)
                $record.result=if($retClose -gt 0){"勝ち"}elseif($retClose -lt 0){"負け"}else{"引分"};$record.status="検証済み";$auditChanged=$true
                $already=@($auditV2|Where-Object{$_.decision_date -eq $record.decision_date -and $_.ticker -eq $record.ticker}).Count -gt 0
                if(-not $already){
                    $fill=$actualFills|Where-Object{$_.decision_date -eq $record.decision_date -and $_.ticker -eq $record.ticker -and $_.side -eq $record.side}|Select-Object -First 1
                    $actual=if($null -ne $fill){Get-SafeNumber $fill.actual_fill_price 0.01 10000000}else{$null}
                    $auditEntry=if($null -ne $actual){$actual}else{$entry}
                    $fillSource=if($null -ne $actual){"実約定入力"}else{"15:30終値代理（実約定未入力）"}
                    if($record.side -eq "LONG"){$v2Open=($open/$auditEntry-1)*100-.10;$v2Close=($close/$auditEntry-1)*100-.10;$v2Mfe=($high/$auditEntry-1)*100-.10;$v2Mae=($low/$auditEntry-1)*100-.10}
                    else{$v2Open=($auditEntry/$open-1)*100-.10;$v2Close=($auditEntry/$close-1)*100-.10;$v2Mfe=($auditEntry/$low-1)*100-.10;$v2Mae=($auditEntry/$high-1)*100-.10}
                    $daySnapshot=Join-Path (Join-Path $dataRoot $record.decision_date) "overnight_hold_finalized.json"
                    $markerV2=$null;try{if(Test-Path $daySnapshot){$markerV2=Get-Content -Raw -Encoding UTF8 $daySnapshot|ConvertFrom-Json}}catch{}
                    $auditV2 += [pscustomobject]@{decision_date=$record.decision_date;rank=$record.rank;ticker=$record.ticker;name=$record.name;side=$record.side;model_version=if($null -ne $markerV2){$markerV2.model_version}else{"legacy"};snapshot_sha256=if($null -ne $markerV2){$markerV2.snapshot_sha256}else{""};reference_price_1525=$record.reference_price_1525;actual_fill_price=if($null -ne $actual){$actual}else{""};fill_source=$fillSource;cost_bps=10;benchmark="TOPIX未接続";next_trade_date=$activeDay;next_open=$open;next_high=$high;next_low=$low;next_close=$close;return_open_pct=[Math]::Round($v2Open,2);return_close_pct=[Math]::Round($v2Close,2);excess_open_pct="";excess_close_pct="";mfe_pct=[Math]::Round($v2Mfe,2);mae_pct=[Math]::Round($v2Mae,2);result=if($v2Close -gt 0){"勝ち"}elseif($v2Close -lt 0){"負け"}else{"引分"};missing_reason=if($null -eq $actual){"実約定未入力・ベンチマーク未接続"}else{"ベンチマーク未接続"}}
                }
            }
            if($auditChanged){Write-CsvObjects $holdHistoryPath $holdHistory;Write-CsvObjects $auditV2Path $auditV2}
        }
        $holdStats=Get-OvernightHoldStats $holdHistory
        Write-AtomicUtf8 $holdStatsPath (($holdStats|ConvertTo-Json -Depth 6))
        Step-VoiceQueue
        Add-LoopMark 'hold'
        $qualified=@($results|Where-Object{$_.signal -in @("買いサイン","空売りサイン","OR5上抜け・地合待ち","OR5下抜け・地合待ち","OR15利確警戒","OR15戻り警戒","押し目待ち","戻り待ち","初動買い候補","初動ショート候補","買い準備","ショート準備","監視")}|Sort-Object @{Expression={if($_.signal -in @("買いサイン","空売りサイン")){0}elseif($_.signal -in @("OR5上抜け・地合待ち","OR5下抜け・地合待ち","OR15利確警戒","OR15戻り警戒","押し目待ち","戻り待ち")){1}elseif($_.signal -in @("初動買い候補","初動ショート候補")){2}elseif($_.signal -in @("買い準備","ショート準備")){3}else{4}}},@{Expression={[Math]::Abs($_.score)};Descending=$true}|Select-Object -First 5)
        $accountGate=Get-MS2SafetyGate -DataFresh ($validCount -ge 90) -OpenOrders $null -MarginBuyingPower $null -MarginRate $null -ShortableQuantity $null -AutoOrderEnabled $AutoOrderEnabled
        $capabilities=[ordered]@{
            market=@{status=if($validCount -ge 90){'確認済み'}else{'未確認'};fields=@('現在値','前日比','1分足','5分足','OR5','OR15','VWAP','EMA9/20','出来高加速')}
            orderflow=@{status=if($validCount -ge 90){'一部確認済み'}else{'未確認'};fields=@('最良気配','成行買数量/成行売数量','OVER/UNDER','歩み値');depth10='未実装・RSS負荷上限を実機確認後に有効化'}
            credit=@{status='一部確認済み';fields=@('信用買残','信用売残','信用倍率','売建可能数量')}
            account=@{status='未確認';fields=@('注文','約定','建玉','含み損益','信用余力','保証金率');privacy='公開JSONへ口座数値を出力しない'}
            auto_order=@{enabled=$false;status='既定で無効';implementation='発注関数なし'}
        }
        $statsMeta = if ($null -ne $kioxiaStats) {
            [ordered]@{
                status=$statsStatus
                scanned_days=$kioxiaStats.scanned_days
                completed_days=$kioxiaStats.completed_days
                incomplete_day_count=$kioxiaStats.incomplete_day_count
                last_completed_day=$kioxiaStats.last_completed_day
                minimum_days=$kioxiaStats.minimum_days
            }
        } else {
            [ordered]@{status=$statsStatus;scanned_days=0;completed_days=0;incomplete_day_count=0;last_completed_day=$null;minimum_days=10}
        }
        if ($script:priceSourceMismatch) {
            Hide-UntrustedLivePrices $ptsTop5
            Hide-UntrustedLivePrices $irPtsTop5
            Hide-UntrustedLivePrices @($kioxiaPts)
        }
        # Windows PowerShell 5.1 throws "Argument types do not match" when a
        # generic List is wrapped in @() inside a hashtable literal. Convert
        # first, outside the literal (this crashed every Collector cycle).
        $missingRowArray = [object[]]$missingRows.ToArray()
        $missingRowCount = [int]$missingRows.Count
        Step-VoiceQueue
        Add-LoopMark 'prepare'
        $payload=[ordered]@{schema_version='ms2-common-1.0';updated_at=$now.ToString("yyyy-MM-dd HH:mm:ss");observed_at_offset=$now.ToString("yyyy-MM-ddTHH:mm:sszzz");timestamp_timezone="Asia/Tokyo";source="MarketSpeed II RSS / local PC";source_mode=$livePriceDiagnostics.source_mode;universe=100;valid=$validCount;stale=(-not $publishLiveValues);stale_reason=$staleReason;data_conflict=[bool]$script:priceSourceMismatch;price_source_status=$livePriceDiagnostics.price_source_status;live_values_available=[bool]$publishLiveValues;real_submit_allowed=$false;live_price_diagnostics=$livePriceDiagnostics;preopen_quote_count=$preopenQuoteCount;preopen_recording_status=$preopenRecordingStatus;market_state=$marketState;breadth_pct=$breadthPct;aggregate_basis='FRESH_ROWS_ONLY';aggregate_fresh_count=$aggregateFreshCount;aggregate_row_count=@($results).Count;notice="共通判定は取得確認済みデータだけを使用。未取得は未確認、注文は既定で無効です。";capabilities=$capabilities;account_gate=$accountGate;tdnet_status=$tdnetStatus;jnx_status=$jnxStatus;stats_status=$statsStatus;kioxia_stats_meta=$statsMeta;kioxia=$kioxia;kioxia_pts=$kioxiaPts;pts_top5=$ptsTop5;ir_pts_top5=$irPtsTop5;hold_top5=$holdTop5;hold_finalized=$holdFinalized;hold_finalized_at=$holdFinalizedAt;hold_stats=$holdStats;top5=$qualified;all_targets=$results;missing_row_count=$missingRowCount;missing_rows=$missingRowArray}
        $jsonText=$payload|ConvertTo-Json -Depth 6 -Compress
        Write-AtomicUtf8 $jsonPath $jsonText
        Step-VoiceQueue
        Add-LoopMark 'json_write'
        if (Test-Path (Join-Path (Split-Path $PSScriptRoot -Parent) "index.html")) { $null = Publish-OptionalCockpitMirror $cockpitJsonPath $jsonText }

        $cards = if ($qualified.Count -eq 0) {'<div class="empty">発動条件を満たす候補なし</div>'} else {($qualified|ForEach-Object{
            $cls=if($_.signal -in @("買いサイン","初動買い候補","買い準備")){"buy"}elseif($_.signal -in @("空売りサイン","初動ショート候補","ショート準備")){"sell"}elseif($_.signal -eq "往復ピンタ回避"){"block"}else{"watch"}
            $priorPtsText=if($null -eq $_.prior_pts_gap_pct){"なし"}else{("{0:+0.00;-0.00;0.00}% / 加点 {1:+0;-0;0}" -f $_.prior_pts_gap_pct,$_.prior_pts_boost)}
            $orderText=if($null -eq $_.entry_price){"条件未完成"}else{("発動 {0} / 損切 {1} / 1R {2}" -f $_.entry_price,$_.stop_price,$_.target1)}
            '<article class="pick '+$cls+'"><div class="head"><span>'+ (Escape-Html $_.signal) +'</span><b>'+ (Escape-Html $_.name) +'</b><strong>'+([string]$_.score)+'</strong></div><div class="price">'+("{0:N1}" -f $_.price)+'円</div><div class="metrics"><span>戦略<br><b>'+ (Escape-Html $_.strategy) +'</b></span><span>注文目安<br><b>'+ (Escape-Html $orderText) +'</b></span><span>VWAP<br><b>'+([string]$_.vwap)+'</b></span><span>EMA9/20<br><b>'+([string]$_.ema9)+' / '+([string]$_.ema20)+'</b></span><span>地合い<br><b>'+ (Escape-Html $_.market_state) +'</b></span><span>業種強度<br><b>'+([string]$_.sector_breadth_pct)+'%</b></span><span>UNDER<br><b>'+([string]$_.under_ratio)+'%</b></span><span>約定偏り<br><b>'+([string]$_.flow_bias)+'%</b></span><span>出来高加速<br><b>'+([string]$_.volume_burst)+'倍</b></span><span>前夜PTS<br><b>'+ (Escape-Html $priorPtsText) +'</b></span></div><small>OR5 '+([string]$_.or5_low)+'–'+([string]$_.or5_high)+' / OR15 '+([string]$_.or_low)+'–'+([string]$_.or_high)+' / 確定1分足だけで判定</small></article>'
        }) -join "`n"}
        $holdCards=if($holdTop5.Count -eq 0){'<div class="empty">'+$(if($holdFinalized){'15:25確定候補なし・持ち越し禁止'}else{'15:25確定待ち、または条件未達'})+'</div>'}else{($holdTop5|ForEach-Object{
            $holdCls=if([string]$_.hold_signal -match "ロング"){"buy"}else{"sell"}
            '<article class="pick '+$holdCls+'"><div class="head"><span>'+ (Escape-Html $_.hold_signal) +'</span><b>'+ (Escape-Html $_.name) +' ('+ (Escape-Html $_.ticker) +')</b><strong>'+([string]$_.hold_score)+'</strong></div><div class="price">'+([string]$(if($null -ne $_.reference_price_1525){$_.reference_price_1525}else{$_.price}))+'円</div><div class="metrics"><span>現在値/VWAP<br><b>'+([string]$_.price)+' / '+([string]$_.vwap)+'</b></span><span>後場OR上維持<br><b>'+([string]$_.pm_above_minutes)+'分</b></span><span>後場OR下維持<br><b>'+([string]$_.pm_below_minutes)+'分</b></span><span>日中位置<br><b>'+([string]$_.close_location_pct)+'%</b></span><span>地合い<br><b>'+ (Escape-Html $_.market_state) +'</b></span></div><small>'+$(if($holdFinalized){'15:25候補固定。15:30終値取得後、翌取引日14:00の値段で採点します。'}else{'暫定候補。15:25までは注文しません。'})+'</small></article>'
        }) -join "`n"}
        $statPct={param($v) if($null -eq $v){'—'}else{([string]$v)+'%'}}
        $holdStatsCard='<article class="pick watch"><div class="head"><span>翌日14:00基準</span><b>持ち越し成績</b><strong>'+([string]$holdStats.samples)+'件'+$(if($holdStats.unknown -gt 0){'（別に決済不明'+([string]$holdStats.unknown)+'件）'}else{''})+'</strong></div><div class="metrics"><span>累積勝率<br><b>'+(& $statPct $holdStats.win_rate)+'</b></span><span>平均損益<br><b>'+(& $statPct $holdStats.avg_return_pct)+'</b></span><span>LONG勝率<br><b>'+(& $statPct $holdStats.long_win_rate)+' ('+([string]$holdStats.long_samples)+'件)</b></span><span>SHORT勝率<br><b>'+(& $statPct $holdStats.short_win_rate)+' ('+([string]$holdStats.short_samples)+'件)</b></span></div><small>当日15:30終値から翌取引日14:00の値段まで（14:00の値段が無い日は終値）。MFE・MAEもCSVへ保存。</small></article>'
        $holdRecentCards=@($holdStats.recent|Select-Object -First 5|ForEach-Object{
            $resultCls=if($_.result -eq '勝ち'){'buy'}elseif($_.result -eq '負け'){'sell'}else{'watch'}
            '<article class="pick '+$resultCls+'"><div class="head"><span>'+ (Escape-Html $_.result) +'</span><b>'+ (Escape-Html $_.name) +' ('+ (Escape-Html $_.ticker) +')</b><strong>'+([string]$_.return_close_pct)+'%</strong></div><small>'+ (Escape-Html $_.decision_date) +' '+ (Escape-Html $_.side) +' → '+ (Escape-Html $_.evaluation_date) +' / MFE '+([string]$_.mfe_pct)+'%・MAE '+([string]$_.mae_pct)+'%</small></article>'
        }) -join "`n"
        $holdStatusText=if($holdFinalized){'確定済み '+[string]$holdFinalizedAt+'。この候補と方向は翌日検証まで固定。'}else{'15:00から暫定採点、15:25に銘柄と方向を固定。'}
        $holdSection='<h2>15:25確定・翌日持ち越しTOP5</h2><p class="sub">'+(Escape-Html $holdStatusText)+' 後場OR15、VWAP、EMA、引け位置、歩み値、板、地合いを採点。</p><section class="grid">'+$holdCards+'</section><section class="grid">'+$holdStatsCard+'</section><section class="grid">'+$holdRecentCards+'</section>'
        $ptsCards=if($ptsTop5.Count -eq 0){'<div class="empty">売買代金・スプレッド条件を満たすPTS候補なし</div>'}else{($ptsTop5|ForEach-Object{
            $ptsCls=if($_.bias_score -gt 0){"buy"}elseif($_.bias_score -lt 0){"sell"}else{"watch"}
            '<article class="pick '+$ptsCls+'"><div class="head"><span>'+ (Escape-Html $_.stance) +'</span><b>'+ (Escape-Html $_.name) +'</b><strong>'+([string]$_.expectation_score)+'</strong></div><div class="price">'+("{0:N1}" -f $_.price)+'円</div><div class="metrics"><span>東証終値比<br><b>'+(("{0:+0.00;-0.00;0.00}%" -f $_.gap_pct))+'</b></span><span>PTS売買代金<br><b>'+([Math]::Round($_.turnover/1000000,1))+'百万円</b></span><span>東証出来高比<br><b>'+([string]$_.pts_volume_ratio)+'%</b></span><span>スプレッド<br><b>'+([string]$_.spread_pct)+'%</b></span><span>UNDER<br><b>'+([string]$_.under_ratio)+'%</b></span><span>状態<br><b>'+ (Escape-Html $_.state) +'</b></span></div><small>値上がり率だけで選ばず、流動性と板・VWAPの一致を採点</small></article>'
        }) -join "`n"}
        $ptsSection='<h2>夜間PTS期待TOP5</h2><p class="sub">翌日上方向注目と下方向警戒を同じ基準で表示。PTSは翌朝8:55気配で再判定します。</p><section class="grid">'+$ptsCards+'</section>'
        $irPtsCards=if($irPtsTop5.Count -eq 0){'<div class="empty">公式IR＋PTS急騰＋流動性の三条件を満たす候補なし<br><small>'+ (Escape-Html $tdnetStatus) +' / 推定銘柄は表示しません</small></div>'}else{($irPtsTop5|ForEach-Object{
            '<article class="pick buy"><div class="head"><span>'+ (Escape-Html $_.material_label) +'</span><b>'+ (Escape-Html $_.name) +' ('+ (Escape-Html $_.code) +')</b><strong>'+([string]$_.total_score)+'</strong></div><div class="price">'+("{0:N1}" -f $_.pts_price)+'円</div><div class="metrics"><span>開示時刻<br><b>'+ (Escape-Html $_.disclosure_time) +'</b></span><span>東証終値比<br><b>'+("{0:+0.00;-0.00;0.00}%" -f $_.gap_pct)+'</b></span><span>PTS売買代金<br><b>'+([Math]::Round($_.turnover/1000000,1))+'百万円</b></span><span>スプレッド<br><b>'+([string]$_.spread_pct)+'%</b></span><span>UNDER<br><b>'+([string]$_.under_ratio)+'%</b></span><span>判定<br><b>'+ (Escape-Html $_.judgement) +'</b></span></div><small>'+ (Escape-Html $_.title) +' <a href="'+ (Escape-Html $_.official_url) +'" target="_blank" rel="noopener">TDnet原文</a></small></article>'
        }) -join "`n"}
        $irPtsSection='<h2>IR急騰PTS TOP5</h2><p class="sub">15:30以降のTDnet公式開示と、JNXの上昇・売買代金・スプレッドを照合。IRタイトルだけでは採用しません。</p><section class="grid">'+$irPtsCards+'</section>'
        if ($null -eq $kioxia) {
            $kioxiaCard='<section class="focus missing"><b>キオクシア（285A）常時監視</b><strong>データ確認待ち</strong></section>'
        } else {
            $kioxiaClass=if($kioxia.signal -in @("買いサイン","初動買い候補")){"buy"}elseif($kioxia.signal -in @("空売りサイン","初動ショート候補")){"sell"}elseif($kioxia.signal -eq "往復ピンタ回避"){"block"}else{"watch"}
            $orText=if($kioxia.or_high -gt 0){'OR5 '+([string]$kioxia.or5_low)+'–'+([string]$kioxia.or5_high)+' / OR15 '+([string]$kioxia.or_low)+'–'+([string]$kioxia.or_high)}else{'OR15未取得・正式サイン待機'}
            $historyText='蓄積中 '+([string]$kioxia.completed_stat_days)+'/10日'
            if ($null -ne $kioxia.historical_prediction) {$historyText=([string]$kioxia.historical_prediction.prediction)+' 上'+([string]$kioxia.historical_prediction.up_rate_5m)+'%／下'+([string]$kioxia.historical_prediction.down_rate_5m)+'%'}
            $ptsPriceText=if($null -eq $ptsPrice){"取得待ち"}else{("{0:N1}円" -f $ptsPrice)}
            $ptsGapText=if($null -eq $ptsGap){"算出待ち"}else{("{0:+0.00;-0.00;0.00}%" -f $ptsGap)}
            $ptsUnderText=if($null -eq $ptsUnderRatio){"取得待ち"}else{("{0:0.0}%" -f $ptsUnderRatio)}
            $entryText=if($null -eq $kioxia.entry_price){"条件未完成"}else{("発動 {0} / 損切 {1} / 1R {2} / 2R {3}" -f $kioxia.entry_price,$kioxia.stop_price,$kioxia.target1,$kioxia.target2)}
            $kioxiaCard='<section class="focus '+$kioxiaClass+'"><div class="focus-title"><span>キオクシア専用・常時監視</span><b>'+ (Escape-Html $kioxia.signal) +' / '+ (Escape-Html $kioxia.strategy) +'</b><strong>'+([string]$kioxia.score)+'</strong></div><div class="focus-body"><div class="price">'+("{0:N1}" -f $kioxia.price)+'円</div><div class="metrics"><span>注文目安<br><b>'+ (Escape-Html $entryText) +'</b></span><span>地合い<br><b>'+ (Escape-Html $kioxia.market_state) +' '+([string]$kioxia.breadth_pct)+'%</b></span><span>持ち越し<br><b>'+ (Escape-Html $kioxia.hold_signal) +' '+([string]$kioxia.hold_score)+'</b></span><span>8:55作戦<br><b>'+ (Escape-Html $kioxia.preopen_plan) +'</b></span><span>寄り前気配<br><b>'+([string]$kioxia.preopen_quote)+'円</b></span><span>GU/GD<br><b>'+([string]$kioxia.preopen_gap_pct)+'%</b></span><span>特別気配<br><b>'+ (Escape-Html $kioxia.special_quote) +'</b></span><span>VWAP<br><b>'+([string]$kioxia.vwap)+'</b></span><span>EMA9/20<br><b>'+([string]$kioxia.ema9)+' / '+([string]$kioxia.ema20)+'</b></span><span>UNDER<br><b>'+([string]$kioxia.under_ratio)+'%</b></span><span>歩み値偏り<br><b>'+([string]$kioxia.flow_bias)+'%</b></span><span>時間帯統計<br><b>'+ (Escape-Html $historyText) +'</b></span><span>JNX夜間PTS<br><b>'+ (Escape-Html $ptsPriceText) +'</b></span><span>東証終値比<br><b>'+ (Escape-Html $ptsGapText) +'</b></span><span>PTS判定<br><b>'+ (Escape-Html $ptsState) +'</b></span></div></div><small>'+ (Escape-Html $orText) +' / 確定1分足で判定 / PTSは参考 / 注文は武蔵で手動 / 成行禁止</small></section>'
        }
        $html='<!doctype html><html lang="ja"><head><meta charset="utf-8"><meta http-equiv="refresh" content="3"><meta name="viewport" content="width=device-width,initial-scale=1"><title>MS2 LIVE TOP5 Ver.1</title><style>body{margin:0;background:#05090d;color:#edf5fa;font-family:Segoe UI,Yu Gothic,sans-serif}main{max-width:1300px;margin:auto;padding:22px}header{display:flex;justify-content:space-between;align-items:end;border-bottom:1px solid #253541;padding-bottom:16px}h1{margin:0;font-size:29px}h2{margin:28px 0 2px;font-size:22px}.sub{margin:0;color:#8296a5;font-size:12px}header span,.note{color:#8296a5}.status{color:#4be0b6}.focus{margin-top:16px;padding:18px;background:linear-gradient(135deg,#102433,#0b151d);border:1px solid #39708e;border-left:6px solid #42b8f5;border-radius:14px}.focus.buy{border-left-color:#36dfa9}.focus.sell{border-left-color:#ff6370}.focus.block{border-left-color:#f5c451}.focus-title{display:grid;grid-template-columns:1fr auto auto;gap:14px;align-items:center}.focus-title span{font-size:20px;font-weight:800}.focus-title b{padding:7px 12px;border-radius:99px;background:#172630}.focus-title strong{font-size:26px}.focus-body{display:grid;grid-template-columns:210px 1fr;gap:14px;align-items:center}.focus small{display:block;color:#8eb3c8;margin-top:10px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px;margin-top:16px}.pick{background:#0d161e;border:1px solid #253744;border-left:4px solid #789;border-radius:12px;padding:15px}.pick.buy{border-left-color:#36dfa9}.pick.sell{border-left-color:#ff6370}.pick.block{border-left-color:#f5c451}.head{display:grid;grid-template-columns:auto 1fr auto;gap:10px;align-items:center}.head span{font-size:11px;border-radius:99px;background:#172630;padding:5px 8px}.head b{font-size:16px}.head strong{font-size:22px}.price{font-size:29px;font-weight:800;margin:12px 0}.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(125px,1fr));gap:5px}.metrics span{background:#111f29;border-radius:7px;padding:8px;color:#8296a5;font-size:10px}.metrics b{color:#e9f3f8;font-size:14px}.pick small{display:block;color:#758895;margin-top:12px}.pick a{color:#55c8ff}.note{margin-top:18px;padding:12px;background:#10171d;border-radius:8px}.empty{padding:50px;text-align:center;color:#8ca0ae}@media(max-width:650px){header{align-items:start;flex-direction:column}.focus-body{grid-template-columns:1fr}.focus-title{grid-template-columns:1fr auto}.metrics{grid-template-columns:1fr 1fr}}</style></head><body><main><header><div><span>MARKETSPEED II RSS・試運転 Ver.1</span><h1>デイトレ100銘柄 LIVE TOP5</h1></div><div><b class="status">'+ (Escape-Html $marketState) +' / VWAP上 '+([string]$breadthPct)+'%</b><br>有効 '+$validCount+'/100<br>'+ (Escape-Html $now.ToString("yyyy-MM-dd HH:mm:ss")) +'</div></header>'+$kioxiaCard+'<section class="grid">'+$cards+'</section>'+$holdSection+$ptsSection+$irPtsSection+'<p class="note">確定1分足だけを使用。OR5は初動、OR15は地合いが弱ければ利確警戒、押し戻りは反転足を確認します。UNDER/OVER単独では売買しません。注文は武蔵で手動、特別気配・往復ピンタ・データ不足時は売買禁止です。</p></main></body></html>'
        Step-VoiceQueue
        Add-LoopMark 'html_build'
        Write-AtomicUtf8 $htmlPath $html
        # Browser launch intentionally disabled here; one-click launcher opens localhost:28581 only.

        # OWNER 2026-12-15: while a voice is still being read, the voices below wait for a later cycle and are checked again there
        # (the loop used to stand still here until the voice ended). The guard voices do not go through this.
        $voiceTailOpen = -not (Test-VoiceBacklog)
        if($inPts){
            foreach($ir in @($irPtsTop5|Select-Object -First 3)){
                if(-not $voiceTailOpen){ break }
                $irVoiceKey=[string]$ir.code+'|'+[string]$ir.disclosure_time+'|'+[string]$ir.title
                if(-not $lastIrVoiceCodes.ContainsKey($irVoiceKey)){
                    # OWNER 2026-11-11 「音声 こうより警戒ってなんかわかりにくい」: the voice says the judgement in plain words (the screen and the CSV keep the short label); 「高寄り警戒の言い方を、あすは高く始まりそう・押し目待ちに変えて」
                    $irSay=switch([string]$ir.judgement){"急騰過熱・翌朝飛び乗り禁止"{"上がりすぎです。あしたの朝は飛び乗らないでください"}"高寄り警戒・押し目確認"{"あすは高く始まりそう。押し目待ち"}"公式材料＋PTS反応"{"会社の発表に、PTSが反応しています"}default{[string]$ir.judgement}}
                    Invoke-SerializedSpeak $speaker ("IR急騰PTS候補。"+$ir.name+"、"+$ir.material_label+"。PTSは東証終値比プラス"+[Math]::Round([double]$ir.gap_pct,2)+"パーセント。"+$irSay+"。")
                    $lastIrVoiceCodes[$irVoiceKey]=$now
                }
            }
        }

        # Only signals matching rule ①②④⑤ (Brain observer), each setup once, at most one
        # voice per issue per 10 minutes and $MaxRuleVoicesPerCycle per cycle. Before each
        # read-out (audit 6325885133): this cycle published live values, the Brain file is
        # at most 30 s old by its own generated_at, and the issue's current row is still
        # fresh with the same signal and strategy. A setup skipped by the 10-minute rule is
        # marked, so it is never read out later at an old price.
        $ruleVoices=0
        if ($publishLiveValues) {
            # audit 6326225807: the Brain rewrites its file every 5 s from the live data this
            # cycle just published, so its generated_at is normally later than the cycle start;
            # the current clock is the reference, not $now.
            foreach ($x in (Get-BrainRuleSignals $brainPickPath (Get-Date))) {
                if (-not $voiceTailOpen) { break }
                if ($ruleVoices -ge $MaxRuleVoicesPerCycle) { break }
                $key=[string]$x.ticker+'|'+[string]$x.strategy+'|'+[string]$x.signal+'|'+[string]$x.signal_bar+'|'+[string]$x.rule
                if ($spokenRuleSignals.ContainsKey($key)) { continue }
                $row=@($results | Where-Object { $_.ticker -eq $x.ticker } | Select-Object -First 1)
                if ($row.Count -eq 0 -or $row[0].aggregate_row_fresh -ne $true -or [string]$row[0].signal -ne [string]$x.signal -or [string]$row[0].strategy -ne [string]$x.strategy) { continue }
                # the same bar and entry price as now: a re-lit setup on a new bar is a new key
                if ([string]$row[0].signal_bar_time -ne [string]$x.signal_bar -or $null -eq $row[0].entry_price -or
                    [Math]::Abs([double]$row[0].entry_price - [double]$x.entry) -gt 1e-6) { continue }
                $spokenRuleSignals[$key]=$now
                $spokenAt=$lastSpoken[[string]$x.ticker]
                if ($null -ne $spokenAt -and ($now-$spokenAt).TotalMinutes -lt 10) { continue }
                if (-not (Test-RuleSignalStillListed $brainPickPath $key)) { continue }
                $ruleName=@{R1='ルール1';R2='ルール2';R4='ルール4';R5='ルール5'}[[string]$x.rule]
                $side=if($x.signal -eq "買いサイン"){"買い"}else{"空売り"}
                Invoke-SerializedSpeak $speaker ("注目、検証中。"+$ruleName+"に該当。"+$x.name+"、"+$side+"。発動"+[Math]::Round([double]$x.entry,1)+"円。損切り"+[Math]::Round([double]$x.stop,1)+"円。目標"+[Math]::Round([double]$x.target,1)+"円。仮想検証中の数字です。注文は武蔵で手動です。")
                $lastSpoken[[string]$x.ticker]=$now
                $ruleVoices++
            }
        }
        # OWNER 2026-10-23: holdings read out once at 08:50-08:55 and once at 15:30-15:35 (virtual
        # only). Not tied to live prices (before the open none are published); the pick file must
        # be fresh. A window without a valid file stays silent and is retried next cycle.
        $clockNow = (Get-Date).TimeOfDay
        if (-not $holdingVoiceMorningDone -and $clockNow -ge $HoldingVoiceMorningFrom -and $clockNow -lt $HoldingVoiceMorningUntil -and $voiceTailOpen) {
            $positions = Get-BrainPositions $brainPickPath (Get-Date)
            if ($null -ne $positions) {
                $holdingVoiceMorningDone = $true
                Invoke-SerializedSpeak $speaker (Format-HoldingVoice $positions "朝")
            }
        }
        if (-not $holdingVoiceCloseDone -and $clockNow -ge $HoldingVoiceCloseFrom -and $clockNow -lt $HoldingVoiceCloseUntil -and $voiceTailOpen) {
            $positions = Get-BrainPositions $brainPickPath (Get-Date)
            if ($null -ne $positions) {
                $holdingVoiceCloseDone = $true
                Invoke-SerializedSpeak $speaker (Format-HoldingVoice $positions "引け")
            }
        }
        # OWNER 2026-10-23 「新しく載った時は『検証中』付きで音声で1回知らせる」: each stock's first
        # entry into the Brain ranking, once a day, within the same one-voice-per-cycle cap and
        # current-row check. If a rule voice named the stock in the last 10 minutes, the
        # OWNER has already heard it: marked as told, not read again.
        if ($publishLiveValues) {
            foreach ($x in (Get-BrainNewPicks $brainPickPath (Get-Date))) {
                if (-not $voiceTailOpen) { break }
                if ($ruleVoices -ge $MaxRuleVoicesPerCycle) { break }
                $key=[string]$x.ticker
                if ($spokenNewPicks.ContainsKey($key)) { continue }
                $row=@($results | Where-Object { $_.ticker -eq $x.ticker } | Select-Object -First 1)
                if ($row.Count -eq 0 -or $row[0].aggregate_row_fresh -ne $true -or [string]$row[0].signal -ne [string]$x.signal -or [string]$row[0].strategy -ne [string]$x.strategy) { continue }
                $spokenNewPicks[$key]=$now
                $spokenAt=$lastSpoken[[string]$x.ticker]
                if ($null -ne $spokenAt -and ($now-$spokenAt).TotalMinutes -lt 10) { continue }
                $side=if($x.signal -eq "買いサイン"){"買い"}else{"空売り"}
                Invoke-SerializedSpeak $speaker ("注目、検証中。ブレインのランキングに新しく入りました。"+$x.name+"、"+$side+"。発動"+[Math]::Round([double]$x.entry,1)+"円。仮想検証中の数字です。注文は武蔵で手動です。")
                $lastSpoken[[string]$x.ticker]=$now
                $ruleVoices++
            }
        }
        # OWNER 2026-10-22 「キオクシアの8時55分の判定より、寄りの気配で期待値のある銘柄を読み上げて」:
        # before the open the only rule the opening quote decides is ⑤ (shorts on a day that
        # opens >= 1 % below 前日終値). Once at 08:55-09:00: up to five issues whose pre-open
        # quote implies such a gap (split-sized gaps left out), largest first.
        # Audit 6325885133: only when at least $PreopenMinCoverage issues have a pre-open gap
        # (quote and 基準値) and the price source agrees; otherwise silent this cycle and the
        # flag stays unset. A per-row 120 s check cannot work before the open.
        $preopenCovered=@($results | Where-Object { $null -ne $_.preopen_gap_pct }).Count
        # Audit 6326225807: also $publishLiveValues, and the window 08:55:00-08:59:30 is
        # re-checked on the current clock right before speaking (never at or after the open).
        # Inside the window it retries every cycle until the gates pass; a skip is logged
        # once a minute with the reason. With 80-99 covered issues the voice says so.
        $gapVoiceDoneBeforeCycle=$preopenGapSpoken
        $inPreopenWindow=($voiceTailOpen -and $now.TimeOfDay -ge $PreopenVoiceFrom -and $now.TimeOfDay -lt $PreopenVoiceUntil)
        if (-not $preopenGapSpoken -and $inPreopenWindow) {
            $preopenReady=($preopenCovered -ge $PreopenMinCoverage -and -not $script:priceSourceMismatch -and $publishLiveValues)
            if (-not $preopenReady) {
                if (((Get-Date)-$preopenSkipLoggedAt).TotalSeconds -ge 60) {
                    Write-Host ("[VOICE] 08:55 gap voice skipped: covered=" + $preopenCovered + "/" + $PreopenMinCoverage + " live=" + [bool]$publishLiveValues + " mismatch=" + [bool]$script:priceSourceMismatch) -ForegroundColor Yellow
                    $preopenSkipLoggedAt=Get-Date
                }
            } else {
                $gapDown=@($results | Where-Object { $null -ne $_.preopen_gap_pct -and [double]$_.preopen_gap_pct -le -1 -and [double]$_.preopen_gap_pct -gt -20 } |
                    Sort-Object { [double]$_.preopen_gap_pct } | Select-Object -First 5)
                $scope=if($preopenCovered -ge 100){"寄り前の気配で"}else{"寄り前の気配が取得済みの"+$preopenCovered+"銘柄では"}
                $clock=(Get-Date).TimeOfDay
                if ($clock -ge $PreopenVoiceFrom -and $clock -lt $PreopenVoiceUntil) {
                    if ($gapDown.Count -eq 0) {
                        Invoke-SerializedSpeak $speaker ("8時55分。"+$scope+"、窓下げ1パーセント以上の銘柄はありません。ルール5の対象候補はなしです。")
                    } else {
                        $names=($gapDown | ForEach-Object { $_.name+"、マイナス"+[Math]::Abs([Math]::Round([double]$_.preopen_gap_pct,0))+"パーセント" }) -join "。"
                        Invoke-SerializedSpeak $speaker ("8時55分。"+$scope+"窓下げ1パーセント以上、ルール5の対象候補です。"+$names+"。寄った後にルール5のサインが出た時だけ有効です。気配は始値ではありません。")
                    }
                    $preopenGapSpoken=$true
                }
            }
        }
        # OWNER 2026-10-30: the PTS badge voice, once, in a cycle after the 08:55 gap voice (one
        # read-out per cycle) and still before 08:59:30. Silent when no badge row matches its gap band.
        if (-not $ptsBadgeSpoken -and $gapVoiceDoneBeforeCycle -and $inPreopenWindow) {
            $ptsBadgeSpoken=$true
            $ptsHits=@(Get-PtsBadgeMatches $ptsPickupPath $results (Get-Date))
            $clock=(Get-Date).TimeOfDay
            if ($ptsHits.Count -gt 0 -and $clock -ge $PreopenVoiceFrom -and $clock -lt $PreopenVoiceUntil) {
                $names=($ptsHits | ForEach-Object {
                    $sideText=if($_.side -eq 'BUY'){"買い"}else{"空売り"}
                    $sign=if($_.gap -ge 0){"プラス"}else{"マイナス"}
                    $evText=""
                    if($null -ne $_.ev_pct){ $evText="、期待値"+$(if([double]$_.ev_pct -ge 0){"プラス"}else{"マイナス"})+[Math]::Abs([Math]::Round([double]$_.ev_pct,1))+"パーセント" }
                    $_.name+"、気配"+$sign+[Math]::Abs([Math]::Round($_.gap,0))+"パーセントで"+$sideText+"の札"+$evText }) -join "。"
                Invoke-SerializedSpeak $speaker ("PTSの札が気配でもそろった銘柄です。"+$names+"。検証中の数字です。気配は始値ではありません。注文は武蔵で手動です。")
            }
        }
        if($now.TimeOfDay -ge [TimeSpan]::Parse("15:00:00") -and $now.TimeOfDay -lt [TimeSpan]::Parse("15:25:00")){
            foreach($x in @($holdTop5|Select-Object -First 3)){
                $holdKey=[string]$x.ticker+'|'+[string]$x.hold_signal
                $holdAt=$lastHoldSpoken[$holdKey]
                if($null -eq $holdAt -or ($now-$holdAt).TotalMinutes -ge 20){
                    # OWNER 2026-10-22 「音声はIR急騰だけ残して他は止める」: voice removed, the rest of this step is unchanged.
                    $lastHoldSpoken[$holdKey]=$now
                }
            }
        }
        if ($null -ne $kioxia) {
            if($inPts -and $null -ne $ptsGap -and $null -ne $ptsUnderRatio -and $ptsVolume -ge 1000){
                $ptsBand=if($ptsGap -ge 2){2}elseif($ptsGap -ge 1){1}elseif($ptsGap -le -2){-2}elseif($ptsGap -le -1){-1}else{0}
                if($ptsBand -ne 0 -and ($ptsBand -ne $lastPtsBand -or ($now-$lastPtsVoiceAt).TotalMinutes -ge 30)){
                    $ptsDirection=if($ptsBand -gt 0){"上昇"}else{"下落"}
                    # OWNER 2026-10-22 「音声はIR急騰だけ残して他は止める」: voice removed, the rest of this step is unchanged.
                    $lastPtsBand=$ptsBand
                    $lastPtsVoiceAt=$now
                }
            }
            if($now.TimeOfDay -ge [TimeSpan]::Parse("09:01:00") -and $now.TimeOfDay -lt [TimeSpan]::Parse("09:15:00") -and $kioxia.open_decision -in @("初動買い候補","初動ショート候補") -and $lastOpenDecisionVoice -ne [string]$kioxia.open_decision){
                # OWNER 2026-10-22 「音声はIR急騰だけ残して他は止める」: voice removed, the rest of this step is unchanged.
                $lastOpenDecisionVoice=[string]$kioxia.open_decision
            }
            $flowState=[string]$kioxia.orderflow_state
            if ($flowState -in @("買い優勢","売り優勢")) {
                if ($kioFlowCandidate -ne $flowState) {
                    $kioFlowCandidate=$flowState
                    $kioFlowCandidateSince=$now
                } elseif (($now-$kioFlowCandidateSince).TotalSeconds -ge 30 -and ($lastKioFlowSpoken -ne $flowState -or ($now-$lastKioFlowSpokenAt).TotalMinutes -ge 5)) {
                    $directionText=if($flowState -eq "買い優勢"){"買い優勢です"}else{"売り優勢です"}
                    $oneMinuteText=if($null -eq $kioxia.under_change_1m){"変化未算出"}else{"1分変化"+$kioxia.under_change_1m+"ポイント"}
                    $statText="過去統計は蓄積中です"
                    if ($null -ne $kioxia.historical_prediction -and $kioxia.historical_prediction.ready) {
                        $statText="同時間帯の過去統計は"+$kioxia.historical_prediction.prediction+"。5分後の上昇率"+$kioxia.historical_prediction.up_rate_5m+"パーセント、下落率"+$kioxia.historical_prediction.down_rate_5m+"パーセントです"
                    }
                    # OWNER 2026-10-22 「音声はIR急騰だけ残して他は止める」: voice removed, the rest of this step is unchanged.
                    $lastKioFlowSpoken=$flowState
                    $lastKioFlowSpokenAt=$now
                }
            } else {
                $kioFlowCandidate=""
            }
        }
        Test-StartupVoiceJob   # OWNER 2026-11-24: only looks at the startup voice job's state (no wait)
        Step-VoiceQueue
        Add-LoopMark 'voice_tail'
        Write-Host ('[TIMING] ' + $now.ToString('HH:mm:ss') + ' total=' + $script:loopTimer.ElapsedMilliseconds + ' ' + ($script:loopMarks -join ' '))
        # OWNER 2026-11-08 「1周の内訳の記録」: the same line goes to records/<day>/collector_timing.csv (measurement only).
        $loopBusyMs = $script:loopTimer.ElapsedMilliseconds
        $loopMarkText = ($script:loopMarks -join ' ')
        # OWNER 2026-11-08 「SCALP8を2秒おき」: wait in short steps and run the SCALP8 read again whenever 2 s have passed.
        $waitStarted = Get-Date
        $waitUntil = $waitStarted.AddSeconds($IntervalSeconds)
        $waitReads = 0
        # OWNER 2026-12-15: the theme stocks outside the 100 (display only, see THEME_OUT above), inside the wait; no error leaves it
        try {
            Invoke-ThemeOutsideStep $PSScriptRoot $dayDir $loopBusyMs
            if ($null -ne $script:themeOut.StepMs) { $loopMarkText = $loopMarkText + ' theme_out=' + [string][int]$script:themeOut.StepMs }
        } catch { }
        while ((Get-Date) -lt $waitUntil) {
            Step-VoiceQueue
            if ($null -ne $scalp8ReadBlock -and ((Get-Date) - $scalp8LastReadAt).TotalMilliseconds -ge $Scalp8ReadEveryMs) {
                $beforeRead = $scalp8LastReadAt
                . $scalp8ReadBlock
                if ($scalp8LastReadAt -ne $beforeRead) { $waitReads++ }
            }
            $waitLeft = ($waitUntil - (Get-Date)).TotalMilliseconds
            if ($waitLeft -gt 0) { Start-Sleep -Milliseconds ([int][Math]::Min(250, [Math]::Ceiling($waitLeft))) }
        }
        try {
            $timingCsv = Join-Path $dayDir "collector_timing.csv"
            Ensure-Csv $timingCsv "captured_at,busy_ms,wait_ms,wait_reads_s8,marks"
            Add-RecordLines $timingCsv @((@($now.ToString("yyyy-MM-dd HH:mm:ss.fff"), [string]$loopBusyMs, [string][int]((Get-Date) - $waitStarted).TotalMilliseconds, [string]$waitReads, $loopMarkText) -join ","))
        } catch { }
    }
} finally {
    if ($null -ne $bridgeJob) { Stop-Job $bridgeJob -ErrorAction SilentlyContinue; Remove-Job $bridgeJob -Force -ErrorAction SilentlyContinue }
    Close-VoiceQueue
    if ($null -ne $script:startupVoiceJob) { Stop-Job $script:startupVoiceJob -ErrorAction SilentlyContinue; Remove-Job $script:startupVoiceJob -Force -ErrorAction SilentlyContinue }
    Write-Host "監視を停止しました。日別CSVは records フォルダーに残っています。" -ForegroundColor Yellow
}
