#!/usr/bin/env python3
"""Collect market-regime data from nikkei225jp.com.

This feed is deliberately limited to indices, futures, FX, rates and risk
gauges.  It must never be used as an individual Japanese equity quote.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "world_market.json"
URL = "https://nikkei225jp.com/"
JST = timezone(timedelta(hours=9))


def market_session_state(kind: str, now: datetime) -> str:
    """Describe session availability separately from feed quality."""
    if now.weekday() >= 5: return "CLOSED_KNOWN"
    minute = now.hour * 60 + now.minute
    if kind == "japan":
        if 9*60 <= minute <= 11*60+30 or 12*60+30 <= minute <= 15*60+30: return "OPEN"
        if 11*60+30 < minute < 12*60+30: return "BREAK"
        return "NOT_OPEN_YET" if minute < 9*60 else "CLOSED_KNOWN"
    if kind == "us_close": return "CLOSED_KNOWN"
    if kind == "realtime": return "OPEN"
    return "INVALID"

INSTRUMENTS = {
    "111": ("日経225", "japan"),
    "112": ("TOPIX", "japan"),
    "121": ("グロース250", "japan"),
    "751": ("DEX日経225", "realtime"),
    "511": ("ドル円", "realtime"),
    "151": ("日本10年金利", "realtime"),
    "211": ("NYダウ", "us_close"),
    "212": ("NASDAQ", "us_close"),
    "214": ("NASDAQ100", "us_close"),
    "213": ("S&P500", "us_close"),
    "611": ("SOX", "us_close"),
    "621": ("VIX", "us_close"),
    "811": ("米国10年金利", "realtime"),
}

# OWNER 2026-11-16 「world_market.pyの日本指数の鮮度を1営業日以内に変える…本当に古い値は止めたまま」: a Japanese index close
# dated "MM/DD" is fresh when it is today's or the previous Tokyo trading day's (weekends and these exchange holidays skipped),
# so Friday's close counts on Monday morning and the last close counts the morning after a holiday. Anything older is not fresh.
JP_EXCHANGE_HOLIDAYS = frozenset({
    "2026-01-01", "2026-01-02", "2026-01-12", "2026-02-11", "2026-02-23", "2026-03-20", "2026-04-29", "2026-05-04",
    "2026-05-05", "2026-05-06", "2026-07-20", "2026-08-11", "2026-09-21", "2026-09-22", "2026-09-23", "2026-10-12",
    "2026-11-03", "2026-11-23", "2026-12-31",
    "2027-01-01", "2027-01-11", "2027-02-11", "2027-02-23", "2027-03-22", "2027-04-29", "2027-05-03", "2027-05-04",
    "2027-05-05", "2027-07-19", "2027-08-11", "2027-09-20", "2027-09-23", "2027-10-11", "2027-11-03", "2027-11-23",
    "2027-12-31", "2028-01-03",
})


def previous_trading_day(day):
    d = day - timedelta(days=1)
    while d.weekday() >= 5 or d.isoformat() in JP_EXCHANGE_HOLIDAYS:
        d -= timedelta(days=1)
    return d


class IdTextParser(HTMLParser):
    """Collect rendered text held by the small quote nodes (N/V/T/Z/P)."""

    def __init__(self) -> None:
        super().__init__()
        self.targets: dict[str, list[str]] = {}
        self.stack: list[str | None] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        element_id = dict(attrs).get("id")
        target = element_id if element_id and re.fullmatch(r"[NVTZP]\d{3}", element_id) else None
        self.stack.append(target or (self.stack[-1] if self.stack else None))
        if target:
            self.targets.setdefault(target, [])

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        return

    def handle_endtag(self, tag: str) -> None:
        if self.stack:
            self.stack.pop()

    def handle_data(self, data: str) -> None:
        if self.stack and self.stack[-1]:
            self.targets.setdefault(self.stack[-1], []).append(data)

    def text(self, element_id: str) -> str | None:
        value = "".join(self.targets.get(element_id, [])).strip()
        return value or None


def number(text: str | None) -> float | None:
    if not text:
        return None
    cleaned = re.sub(r"[^0-9+\-.]", "", text.replace(",", ""))
    try:
        return float(cleaned)
    except (TypeError, ValueError):
        return None


def percent(text: str | None) -> float | None:
    value = number(text)
    if value is None:
        return None
    if text and ("▼" in text or "▽" in text):
        return -abs(value)
    if text and ("▲" in text or "△" in text):
        return abs(value)
    return value


def freshness(stamp: str, kind: str, now: datetime) -> tuple[bool, str]:
    stamp = stamp.strip()
    if re.fullmatch(r"\d{1,2}:\d{2}", stamp):
        hh, mm = map(int, stamp.split(":"))
        observed = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        age = (now - observed).total_seconds() / 60
        return -2 <= age <= 90, observed.isoformat()
    if re.fullmatch(r"\d{2}/\d{2}", stamp):
        month, day = map(int, stamp.split("/"))
        observed = datetime(now.year, month, day, tzinfo=JST)
        if observed > now + timedelta(days=2):
            observed = observed.replace(year=now.year - 1)
        if kind == "japan":   # today's close or the previous Tokyo trading day's (1営業日以内)
            return observed.date() in (now.date(), previous_trading_day(now.date())), observed.date().isoformat()
        # US closes can legitimately be one calendar day behind in Japan.
        limit = 4 if kind == "us_close" else 1
        return 0 <= (now.date() - observed.date()).days <= limit, observed.date().isoformat()
    return False, stamp or "時刻なし"


def narration_availability(row: dict) -> str:
    if row.get("verified"): return "AVAILABLE"
    if row.get("session_state") in {"NOT_OPEN_YET","CLOSED_KNOWN","BREAK"}: return "EXPECTED_INACTIVE"
    return "DATA_INVALID"


def parse(html: str, now: datetime) -> dict:
    parser = IdTextParser()
    parser.feed(html)
    rows = {}
    for code, (label, kind) in INSTRUMENTS.items():
        source_name = parser.text(f"N{code}")
        stamp = parser.text(f"T{code}") or ""
        value = number(parser.text(f"V{code}"))
        fresh, observed_at = freshness(stamp, kind, now)
        verified = bool(source_name and value is not None and value > 0 and fresh)
        session_state = market_session_state(kind, now)
        rows[code] = {
            "code": code,
            "name": label,
            "source_name": source_name,
            "value": value,
            "change": number(parser.text(f"Z{code}")),
            "change_pct": percent(parser.text(f"P{code}")),
            "source_stamp": stamp or None,
            "observed_at": observed_at,
            "verified": verified,
            "session_state": session_state,
            "data_quality": "VALID" if verified else "INVALID",
            "status": ("表示可" if verified else ("市場未開場・異常ではありません" if session_state == "NOT_OPEN_YET" else "未取得または時刻不整合・売買利用禁止")),
        }
        rows[code]["narration_availability"] = narration_availability(rows[code])
    verified_count = sum(bool(x["verified"]) for x in rows.values())
    return {
        "updated_at": now.isoformat(),
        "source": "世界の株価リアルタイムチャート",
        "source_url": URL,
        "usage": "市場環境専用。個別株価・個別チャートには使用禁止。",
        "verified_count": verified_count,
        "expected_count": len(rows),
        "feed_verified": verified_count >= 8,
        "rows": rows,
    }


def main() -> None:
    now = datetime.now(JST)
    result = {
        "updated_at": now.isoformat(),
        "source": "世界の株価リアルタイムチャート",
        "source_url": URL,
        "usage": "市場環境専用。個別株価・個別チャートには使用禁止。",
        "verified_count": 0,
        "expected_count": len(INSTRUMENTS),
        "feed_verified": False,
        "rows": {},
        "error": None,
    }
    try:
        request = Request(URL, headers={"User-Agent": "Mozilla/5.0 AI-Trade-Cockpit/1.0"})
        with urlopen(request, timeout=20) as response:
            charset = response.headers.get_content_charset() or "utf-8"
            html = response.read().decode(charset, errors="replace")
        result = parse(html, now)
        # Quotes are injected by the site's JavaScript.  If the initial HTML
        # is only a shell, render it once and parse the resulting DOM.
        if not result["feed_verified"]:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page()
                page.goto(URL, wait_until="domcontentloaded", timeout=30_000)
                page.wait_for_function("document.querySelector('#V111')?.innerText", timeout=15_000)
                page.wait_for_timeout(2_000)
                result = parse(page.content(), now)
                browser.close()
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    # A market-wide page cannot pass an intraday freshness gate while the
    # relevant markets are closed.  Publish an explicit non-tradable state so
    # the rest of the cockpit (official catalysts, calendar and audits) can
    # still refresh; never reuse stale values as if they were current.
    decision_window = now.weekday() < 5 and 7 <= now.hour <= 16
    if not result["feed_verified"] and not decision_window:
        result["refresh_status"] = "取引時間外・市場休場のため更新停止"
        result["usage"] += " 休場・取引時間外の値は当日方向判定に使用禁止。"
        for row in result.get("rows", {}).values():
            row["verified"] = False
            row["status"] = "取引時間外・売買利用禁止"
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if not result["feed_verified"] and decision_window:
        raise SystemExit("world market feed failed freshness/coverage validation")


if __name__ == "__main__":
    main()
