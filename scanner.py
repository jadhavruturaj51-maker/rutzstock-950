#!/usr/bin/env python3
"""
Rutz criteria - 09:50 list scanner.

Runs on GitHub Actions on weekdays: primary cron 04:15 UTC (09:45 IST)
starts early and waits until 09:51 IST before fetching, backup cron
04:22 UTC (09:52 IST) covers a delayed/dropped primary. It computes
strictly "as of 09:50 IST" from 5-minute bars (bars starting 09:15..09:45;
the 09:45 bar's close is the 09:50 price). A late run therefore still uses
09:50 data. If today's list is already published, a run exits as a no-op.

For every F&O stock it decides a side (LONG if up vs previous close, SHORT
if down), runs 13 checks using only data available by 09:50, ranks by checks
passed (tie-break: bigger |move|), and writes the top 3 to data.json and
history.json. A day is a "pick" day only if at least one of the top 3 passes
all 13 checks; otherwise it is "no_trade" (same idea as the original site).

Reference levels only: entry = 09:50 close, SL 1% against, T1 2% in favour.
This is information only, not advice. Own risk.

Usage:
    python scanner.py                 # today (IST), Yahoo list
    python scanner.py --date 2026-12-11
    python scanner.py --date 2026-12-11 --csv path/to/5m.csv   # offline test
"""
import argparse
import base64
import csv
import hashlib
import hmac
import json
import os
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict
from concurrent.futures import (FIRST_COMPLETED,
                                ThreadPoolExecutor, wait)
from datetime import datetime, timedelta, timezone

from fno_tickers import TICKERS, yahoo_ticker

IST = timezone(timedelta(hours=5, minutes=30))
HERE = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------------------
# The 13 checks. Names are shown on the page in "failed:" notes.
# Two names come from Raj's original site ("move under 2.5%", "opening
# range"); the other eleven are defined here (originals were not published).
# ---------------------------------------------------------------------------
CHECKS = [
    "move under 2.5%",        # |move vs prev close at 09:50| < 2.5% (not chasing)
    "opening range",          # LONG: close above 09:15-09:30 high; SHORT: below low
    "move at least 0.8%",     # |move vs prev close| >= 0.8% (a real move, not noise)
    "VWAP side",              # LONG: price above day VWAP so far; SHORT: below
    "20 EMA side",            # LONG: price above 20-EMA (5m); SHORT: below
    "volume surge",           # 09:15-09:50 volume >= 2x average of prior days
    "gap agrees",             # open gapped in the side direction vs prev close
    "last 15m momentum",      # close moved in side direction over last 15 minutes
    "prev day break",         # LONG: close above prev day high; SHORT: below prev day low
    "RSI zone",               # LONG: RSI(14,5m) 60-72; SHORT: 28-40 (strong, not exhausted)
    "range expansion",        # today's range so far >= 75% of previous day's range
    "close position",         # LONG: close in top 15% of day range; SHORT: bottom 15%
    "bar majority",           # at least 5 of the 7 morning bars closed in side direction
]
TOTAL_CHECKS = len(CHECKS)


# ---------------------------------------------------------------------------
# Indicators (plain python, no pandas needed for the core logic)
# ---------------------------------------------------------------------------
def ema_last(values, period=20):
    if len(values) < period:
        return None
    k = 2.0 / (period + 1)
    ema = sum(values[:period]) / period
    for v in values[period:]:
        ema = v * k + ema * (1 - k)
    return ema


def rsi_last(values, period=14):
    if len(values) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(values)):
        d = values[i] - values[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


# ---------------------------------------------------------------------------
# Core evaluation for one stock on one day.
#   bars: today's 5m bars with start time < 09:50, list of dicts
#         {t: "HH:MM", open, high, low, close, volume} sorted by time
#   prev: {"close": float, "high": float, "low": float} of previous trading day
#   prior_closes: 5m closes before today (for EMA/RSI), oldest first
#   prior_window_volumes: total 09:15-09:50 volume for each prior day
# Returns a result dict, or None if there is not enough data.
# ---------------------------------------------------------------------------
def evaluate(stock, bars, prev, prior_closes, prior_window_volumes):
    if not bars or not prev or not prev.get("close"):
        return None
    # Need the 09:45 bar (its close = 09:50 price) and most morning bars.
    if bars[-1]["t"] != "09:45" or len(bars) < 5:
        return None

    prev_close = prev["close"]
    day_open = bars[0]["open"]
    close = bars[-1]["close"]
    day_high = max(b["high"] for b in bars)
    day_low = min(b["low"] for b in bars)
    move_pct = (close - prev_close) / prev_close * 100.0
    if move_pct == 0:
        return None
    side = "LONG" if move_pct > 0 else "SHORT"
    sgn = 1 if side == "LONG" else -1

    or_bars = [b for b in bars if b["t"] in ("09:15", "09:20", "09:25")]
    or_high = max(b["high"] for b in or_bars) if or_bars else None
    or_low = min(b["low"] for b in or_bars) if or_bars else None

    # VWAP so far (typical price weighted by volume)
    vol_sum = sum(b["volume"] for b in bars)
    vwap = None
    if vol_sum > 0:
        vwap = sum(((b["high"] + b["low"] + b["close"]) / 3.0) * b["volume"]
                   for b in bars) / vol_sum

    closes = list(prior_closes) + [b["close"] for b in bars]
    ema = ema_last(closes, 20)
    rsi = rsi_last(closes, 14)

    gap_pct = (day_open - prev_close) / prev_close * 100.0
    close_15m_ago = bars[-4]["close"] if len(bars) >= 4 else bars[0]["close"]

    avg_prior_vol = (sum(prior_window_volumes) / len(prior_window_volumes)
                     if len(prior_window_volumes) >= 3 else None)

    prev_range = prev["high"] - prev["low"]
    today_range = day_high - day_low
    range_pos = ((close - day_low) / today_range) if today_range > 0 else 0.5

    # Bars closing in side direction vs previous bar close (first vs prev close)
    dir_bars = 0
    prev_bar_close = prev_close
    for b in bars:
        if (b["close"] - prev_bar_close) * sgn > 0:
            dir_bars += 1
        prev_bar_close = b["close"]

    results = {}
    results["move under 2.5%"] = abs(move_pct) < 2.5
    results["opening range"] = (
        (close > or_high) if side == "LONG" else (close < or_low)
    ) if or_high is not None else False
    results["move at least 0.8%"] = abs(move_pct) >= 0.8
    results["VWAP side"] = (
        (close > vwap) if side == "LONG" else (close < vwap)
    ) if vwap is not None else False
    results["20 EMA side"] = (
        (close > ema) if side == "LONG" else (close < ema)
    ) if ema is not None else False
    results["volume surge"] = (
        avg_prior_vol is not None and avg_prior_vol > 0
        and vol_sum >= 2.0 * avg_prior_vol
    )
    results["gap agrees"] = gap_pct * sgn > 0
    results["last 15m momentum"] = (close - close_15m_ago) * sgn > 0
    results["prev day break"] = (
        close > prev["high"] if side == "LONG" else close < prev["low"]
    )
    results["RSI zone"] = (
        (60 <= rsi <= 72) if side == "LONG" else (28 <= rsi <= 40)
    ) if rsi is not None else False
    results["range expansion"] = (
        prev_range > 0 and today_range >= 0.75 * prev_range
    )
    results["close position"] = (
        range_pos >= 0.85 if side == "LONG" else range_pos <= 0.15
    )
    results["bar majority"] = dir_bars >= 5

    passed = sum(1 for name in CHECKS if results[name])
    failed = [name for name in CHECKS if not results[name]]

    entry = round(close, 2)
    sl = round(entry * (1 - 0.01 * sgn), 2)
    t1 = round(entry * (1 + 0.02 * sgn), 2)

    return {
        "stock": stock,
        "side": side,
        "move_pct": round(move_pct, 2),
        "passed": passed,
        "total_checks": TOTAL_CHECKS,
        "failed": failed,
        "entry": entry,
        "sl": sl,
        "t1": t1,
        "is_pick": passed == TOTAL_CHECKS,
        "_abs_move": abs(move_pct),
    }


def rank_top3(results):
    ranked = sorted(results, key=lambda r: (r["passed"], r["_abs_move"]),
                    reverse=True)
    top = ranked[:3]
    for i, r in enumerate(top, 1):
        r["rank"] = i
        r.pop("_abs_move", None)
    return top


# ---------------------------------------------------------------------------
# Data loading: live Yahoo (yfinance) or offline CSV with columns
# symbol,dt,Open,High,Low,Close,Adj Close,Volume  (dt like 2026-12-11 09:15:00+05:30)
# Both produce: {stock: {date_str: [bars...]}} with bars {t,open,high,low,close,volume}
# ---------------------------------------------------------------------------
def load_csv(path):
    data = defaultdict(lambda: defaultdict(list))
    rev_map = {yahoo_ticker(t): t for t in TICKERS}
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            sym = row["symbol"].replace(".NS", "")
            stock = rev_map.get(sym)
            if stock is None:
                continue
            dt = row["dt"]
            date_str, time_str = dt[:10], dt[11:16]
            try:
                bar = {
                    "t": time_str,
                    "open": float(row["Open"]), "high": float(row["High"]),
                    "low": float(row["Low"]), "close": float(row["Close"]),
                    "volume": float(row["Volume"] or 0),
                }
            except (ValueError, TypeError):
                continue
            data[stock][date_str].append(bar)
    for stock in data:
        for d in data[stock]:
            data[stock][d].sort(key=lambda b: b["t"])
    return data


def fetch_yahoo():
    """Fetch 10 days of 5m bars for the universe. Retries per chunk."""
    import yfinance as yf  # imported lazily so offline mode needs no yfinance

    data = defaultdict(lambda: defaultdict(list))
    stocks = list(TICKERS)
    chunk_size = 50
    for start in range(0, len(stocks), chunk_size):
        chunk = stocks[start:start + chunk_size]
        symbols = [yahoo_ticker(t) + ".NS" for t in chunk]
        df = None
        for attempt in range(3):
            try:
                df = yf.download(symbols, period="10d", interval="5m",
                                 group_by="ticker", auto_adjust=False,
                                 threads=True, progress=False)
                if df is not None and len(df) > 0:
                    break
            except Exception as e:  # Yahoo hiccup: wait and retry
                print(f"fetch attempt {attempt + 1} failed for chunk "
                      f"{start}: {e}", file=sys.stderr)
            time.sleep(10 * (attempt + 1))
        if df is None or len(df) == 0:
            print(f"WARNING: no data for chunk starting {chunk[0]}",
                  file=sys.stderr)
            continue
        for stock, sym in zip(chunk, symbols):
            try:
                sub = df[sym].dropna(subset=["Close"])
            except Exception:
                continue
            for ts, row in sub.iterrows():
                ts_ist = ts.tz_convert(IST) if ts.tzinfo else ts
                date_str = ts_ist.strftime("%Y-%m-%d")
                data[stock][date_str].append({
                    "t": ts_ist.strftime("%H:%M"),
                    "open": float(row["Open"]), "high": float(row["High"]),
                    "low": float(row["Low"]), "close": float(row["Close"]),
                    "volume": float(row["Volume"] or 0),
                })
    for stock in data:
        for d in data[stock]:
            data[stock][d].sort(key=lambda b: b["t"])
    return data


def coverage_0945(data, date_str):
    """How many universe stocks have today's 09:45 bar."""
    return sum(1 for s in TICKERS
               if any(b["t"] == "09:45"
                      for b in data.get(s, {}).get(date_str, [])))


# ---------------------------------------------------------------------------
# Build one day's result from loaded data.
# ---------------------------------------------------------------------------
def build_day(data, date_str):
    results = []
    for stock in TICKERS:
        days = data.get(stock, {})
        if date_str not in days:
            continue
        prior_dates = sorted(d for d in days if d < date_str)
        if not prior_dates:
            continue
        prev_bars = days[prior_dates[-1]]
        if not prev_bars:
            continue
        prev = {
            "close": prev_bars[-1]["close"],
            "high": max(b["high"] for b in prev_bars),
            "low": min(b["low"] for b in prev_bars),
        }
        prior_closes = []
        prior_window_volumes = []
        for d in prior_dates[-10:]:
            prior_closes.extend(b["close"] for b in days[d])
            prior_window_volumes.append(
                sum(b["volume"] for b in days[d] if b["t"] < "09:50"))
        morning = [b for b in days[date_str] if b["t"] < "09:50"]
        r = evaluate(stock, morning, prev, prior_closes, prior_window_volumes)
        if r:
            results.append(r)
    top = rank_top3(results)
    status = "pick" if any(r["is_pick"] for r in top) else "no_trade"
    return {
        "date": date_str,
        "status": status,
        "scanned_count": len(results),
        "picks": top,
    }


def already_published(out_dir, today_str):
    """True if data.json already holds today's completed list.

    Makes the 09:52 backup trigger a no-op when the 09:45 primary run
    already published. Requires both the list date and the snapshot date
    to be today, so a stale seed file never blocks a real run.
    """
    path = os.path.join(out_dir, "data.json")
    if not os.path.exists(path):
        return False
    try:
        with open(path) as f:
            existing = json.load(f)
    except (ValueError, OSError):
        return False
    snapshot_date = str(existing.get("snapshot", ""))[:10]
    return (existing.get("date") == today_str
            and snapshot_date == today_str
            and existing.get("status") in ("pick", "no_trade", "unavailable")
            and isinstance(existing.get("yahoo"), dict))


def wait_until_0951(now_ist):
    """Sleep until 09:51 IST (max 20 min) so an early cron start still
    computes strictly as of 09:50. Weekdays only; caller checks that."""
    target = now_ist.replace(hour=9, minute=51, second=0, microsecond=0)
    wait_s = (target - now_ist).total_seconds()
    if wait_s <= 0:
        return
    wait_s = min(wait_s, 1200)  # cap: never sleep more than 20 minutes
    print(f"Early start {now_ist.strftime('%H:%M:%S IST')}: waiting "
          f"{wait_s:.0f}s until 09:51 IST before fetching...")
    time.sleep(wait_s)
    print(f"Woke at {datetime.now(IST).strftime('%H:%M:%S IST')}, fetching.")



def section_from_day(day, source):
    """Yahoo scanner section for data.json/history."""
    return {
        "date": day["date"],
        "status": day["status"],
        "scanned_count": day["scanned_count"],
        "picks": day["picks"],
        "data_source": source,
    }


def unavailable_section(date_str, source):
    return {"date": date_str, "status": "unavailable",
            "scanned_count": 0, "picks": [], "data_source": source}


def print_section(label, section):
    print(f"{label}: {section['date']} scanned "
          f"{section['scanned_count']} stocks, status={section['status']}",
          flush=True)
    for r in section["picks"]:
        print(f"  {r['rank']}. {r['stock']} {r['side']} "
              f"{r['move_pct']:+.2f}% passed {r['passed']}/{r['total_checks']}"
              f" failed: {', '.join(r['failed']) or 'none'}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="YYYY-MM-DD (default: today IST)")
    ap.add_argument("--csv", help="offline 5m CSV instead of Yahoo")
    ap.add_argument("--out-dir", default=HERE)
    args = ap.parse_args()

    now_ist = datetime.now(IST)
    date_str = args.date or now_ist.strftime("%Y-%m-%d")
    is_today = date_str == now_ist.strftime("%Y-%m-%d")
    weekday = now_ist.weekday() < 5

    # Yahoo scanner only (Angel One scanner deleted 25 Dec 2026 per Raj).
    if args.csv:
        yahoo_section = section_from_day(
            build_day(load_csv(args.csv), date_str), "csv")
    else:
        # Live mode only: backup trigger no-ops if today already
        # published; early (09:45) primary waits until 09:51.
        if is_today and already_published(args.out_dir, date_str):
            print(f"{date_str} list already published; nothing to do.")
            return 0
        if is_today and weekday:
            wait_until_0951(now_ist)
        # Hard deadline: list by 09:55. No new wait after 09:53:30.
        deadline = now_ist.replace(hour=9, minute=53, second=30,
                                   microsecond=0)

        # --- Yahoo list (independent; retries while bars publish) ---
        yahoo_section = unavailable_section(date_str, "yahoo")
        try:
            yahoo_data = fetch_yahoo()
            if is_today and weekday:
                for _ in range(10):
                    have = coverage_0945(yahoo_data, date_str)
                    print(f"Yahoo 09:45 bar coverage: {have}/{len(TICKERS)}",
                          flush=True)
                    if have >= 0.5 * len(TICKERS):
                        break
                    if datetime.now(IST) >= deadline:
                        print("09:53:30 deadline hit; Yahoo publishing "
                              "with available coverage.", flush=True)
                        break
                    print("waiting 30s for Yahoo morning bars...", flush=True)
                    time.sleep(30)
                    yahoo_data = fetch_yahoo()
            day = build_day(yahoo_data, date_str)
            if day["scanned_count"] > 0:
                yahoo_section = section_from_day(day, "yahoo")
            else:
                print("Yahoo: no stocks evaluated; section unavailable.",
                      file=sys.stderr, flush=True)
        except Exception as e:
            print(f"Yahoo fetch error: {e}", file=sys.stderr, flush=True)

    print_section("Yahoo", yahoo_section)

    # Weekend/holiday guard: no real scan -> keep previous files.
    if yahoo_section["scanned_count"] < 30:
        print("Too few stocks scanned (holiday or data failure). "
              "Keeping previous files unchanged.")
        return 0

    snapshot = datetime.now(IST).strftime("%Y-%m-%d %H:%M IST")
    # Top-level fields mirror the Yahoo section.
    payload = {
        "date": date_str,
        "status": yahoo_section["status"],
        "snapshot": snapshot,
        "generated_at": snapshot,
        "scanned_count": yahoo_section["scanned_count"],
        "universe_count": len(TICKERS),
        "data_source": yahoo_section["data_source"],
        "checks": CHECKS,
        "picks": yahoo_section["picks"],
        "yahoo": yahoo_section,
    }
    os.makedirs(args.out_dir, exist_ok=True)
    with open(os.path.join(args.out_dir, "data.json"), "w") as f:
        json.dump(payload, f, indent=2)

    hist_path = os.path.join(args.out_dir, "history.json")
    history = {"days": []}
    if os.path.exists(hist_path):
        try:
            with open(hist_path) as f:
                history = json.load(f)
        except (ValueError, OSError):
            history = {"days": []}
    days = [d for d in history.get("days", []) if d.get("date") != date_str]
    days.append({
        "date": date_str,
        "status": yahoo_section["status"],
        "picks": yahoo_section["picks"],
        "yahoo": yahoo_section,
    })
    days.sort(key=lambda d: d["date"])
    with open(hist_path, "w") as f:
        json.dump({"days": days}, f, indent=2)

    print("Wrote data.json and history.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
