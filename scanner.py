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
    python scanner.py                 # today (IST), Angel One data, Yahoo fallback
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


# ---------------------------------------------------------------------------
# Angel One SmartAPI (primary live source; Yahoo is fallback).
# Credentials come only from environment variables (GitHub Actions secrets:
# ANGEL_API_KEY, ANGEL_CLIENT_ID, ANGEL_PIN, ANGEL_TOTP_SECRET). They are
# never printed. Data-only use: login + historical candles, no orders.
# ---------------------------------------------------------------------------
ANGEL_LOGIN_URL = ("https://apiconnect.angelone.in/rest/auth/angelbroking/"
                   "user/v1/loginByPassword")
ANGEL_CANDLE_URL = ("https://apiconnect.angelone.in/rest/secure/angelbroking/"
                    "historical/v1/getCandleData")
ANGEL_SCRIP_URL = ("https://margincalculator.angelbroking.com/OpenAPI_File/"
                   "files/OpenAPIScripMaster.json")


def totp_code(secret, timestamp=None, digits=6):
    """RFC 6238 TOTP (SHA-1, 30s step) with stdlib only."""
    key = base64.b32decode(secret.replace(" ", "").upper()
                           + "=" * (-len(secret.replace(" ", "")) % 8))
    counter = int((time.time() if timestamp is None else timestamp) // 30)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0]
            & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def _angel_headers(api_key, jwt=None):
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-UserType": "USER",
        "X-SourceID": "WEB",
        "X-ClientLocalIP": "127.0.0.1",
        "X-ClientPublicIP": "127.0.0.1",
        "X-MACAddress": "00:00:00:00:00:00",
        "X-PrivateKey": api_key,
        "User-Agent": "Mozilla/5.0 (compatible; RutzStockScanner/1.0)",
    }
    if jwt:
        headers["Authorization"] = "Bearer " + jwt
    return headers


def _post_json(url, payload, headers, timeout=15):
    return _post_json_status(url, payload, headers, timeout)[1]


def _post_json_status(url, payload, headers, timeout=15):
    """POST JSON; return (http_status, parsed_json). Raises on HTTP error
    or unparseable body (Angel's rate-limit reply is plain text)."""
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers=headers,
        method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode())


def _angel_symbol_variants(ticker):
    """Candidate Angel/NSE symbols for a universe ticker, best first.

    Covers renames (LIC->LICI, ZOMATO->ETERNAL, TATAMOTORS->TMPV, ... via
    YAHOO_MAP, which tracks current NSE symbols) and '&' spellings
    (M&M, M&MFIN). BAJAJ-AUTO keeps its hyphen in the scrip master.
    """
    variants = [ticker, yahoo_ticker(ticker)]
    for v in list(variants):
        if "&" in v:
            variants.append(v.replace("&", "AND"))
            variants.append(v.replace("&", ""))
    seen, out = set(), []
    for v in variants:
        if v not in seen:
            seen.add(v)
            out.append(v)
    return out


def fetch_angel(date_str=None):
    """Fetch ~7 days of 5m bars from Angel One SmartAPI.

    Returns {stock: {date_str: [bars...]}} like fetch_yahoo(), or None if
    credentials are missing / login or scrip master fails (caller then
    falls back to Yahoo). Partial data is returned as-is; the caller
    decides on coverage.
    """
    api_key = os.environ.get("ANGEL_API_KEY", "").strip()
    client_id = os.environ.get("ANGEL_CLIENT_ID", "").strip()
    pin = os.environ.get("ANGEL_PIN", "").strip()
    totp_secret = os.environ.get("ANGEL_TOTP_SECRET", "").strip()
    if not (api_key and client_id and pin and totp_secret):
        print("Angel One credentials not set; using Yahoo.", flush=True)
        return None

    # --- login (TOTP generated locally; nothing secret is printed) ---
    try:
        resp = _post_json(ANGEL_LOGIN_URL, {
            "clientcode": client_id,
            "password": pin,
            "totp": totp_code(totp_secret),
        }, _angel_headers(api_key))
        jwt = (resp.get("data") or {}).get("jwtToken")
        if not jwt:
            print(f"Angel One login failed: {resp.get('message', 'no token')}",
                  file=sys.stderr, flush=True)
            return None
    except Exception as e:
        print(f"Angel One login error: {e}", file=sys.stderr, flush=True)
        return None
    print("Angel One login OK.", flush=True)

    # --- scrip master: NSE equity symbol -> token ---
    try:
        req = urllib.request.Request(ANGEL_SCRIP_URL,
                                     headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            scrips = json.loads(resp.read().decode())
    except Exception as e:
        print(f"Angel One scrip master error: {e}", file=sys.stderr, flush=True)
        return None
    token_by_symbol = {}
    for s in scrips:
        sym = s.get("symbol", "")
        if s.get("exch_seg") == "NSE" and sym.endswith("-EQ"):
            token_by_symbol[sym[:-3]] = s.get("token")
    tokens, unmapped = {}, []
    for ticker in TICKERS:
        for variant in _angel_symbol_variants(ticker):
            if variant in token_by_symbol:
                tokens[ticker] = token_by_symbol[variant]
                break
        else:
            unmapped.append(ticker)
    print(f"Angel One symbol mapping: {len(tokens)}/{len(TICKERS)} mapped"
          + (f"; unmapped: {', '.join(unmapped)}" if unmapped else ""),
          flush=True)

    # --- historical 5m candles, paced to ~70 requests/minute ---
    # Hard 230s budget for the whole candle fetch: whatever is fetched by
    # then is returned and the caller's coverage logic decides on Yahoo
    # fallback. Without this, slow/timeout responses x 197 stocks x
    # retries hung a live compare run for 16+ minutes with no output.
    # Daily run starts ~09:45-09:50 and waits until 09:51, so 230s ends
    # ~09:54:50 at worst; the caller's 09:53:30 deadline logic then
    # publishes Angel partial (>=30 stocks) instead of starting a Yahoo
    # fallback that cannot finish by 09:55.
    end_day = (datetime.strptime(date_str, "%Y-%m-%d") if date_str
               else datetime.now(IST).replace(tzinfo=None))
    from_str = (end_day - timedelta(days=7)).strftime("%Y-%m-%d 09:15")
    to_str = end_day.strftime("%Y-%m-%d 15:30")
    headers = _angel_headers(api_key, jwt)
    print(f"Angel One candle request: interval=FIVE_MINUTE "
          f"fromdate={from_str} todate={to_str}", flush=True)
    fetch_start = time.monotonic()
    fetch_deadline = fetch_start + 230.0
    pace_lock = threading.Lock()
    last_start = [0.0]
    diag_lock = threading.Lock()
    diag = {"first_printed": False, "errors": defaultdict(int)}

    def note_error(key):
        with diag_lock:
            diag["errors"][key] += 1

    def note_first(msg):
        with diag_lock:
            if not diag["first_printed"]:
                diag["first_printed"] = True
                print(msg, file=sys.stderr, flush=True)

    def fetch_one(item):
        ticker, token = item
        payload = {"exchange": "NSE", "symboltoken": str(token),
                   "interval": "FIVE_MINUTE",
                   "fromdate": from_str, "todate": to_str}
        # Angel reports rate limiting as HTTP 200 with status=false and
        # errorcode AB1004 (or a plain-text "exceeding access rate" body),
        # and live runs also showed HTTP 403 x110 once requests piled up.
        # Retry ONCE, only for rate-limit/5xx (8s backoff for 403, 2s
        # otherwise); never retry a timeout. Pacing 0.85s (~70/min) plus
        # a single worker thread keeps concurrency low enough to avoid
        # tripping the limiter in the first place (live 18 Dec: 2 threads
        # at 0.6s still drew HTTP 403 x45 + AB1021).
        for attempt in range(2):
            remaining = fetch_deadline - time.monotonic()
            if remaining <= 0:
                return ticker, [], "budget exceeded"
            with pace_lock:  # space request starts >=0.85s apart
                wait = last_start[0] + 0.85 - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                last_start[0] = time.monotonic()
            remaining = fetch_deadline - time.monotonic()
            if remaining <= 0:
                return ticker, [], "budget exceeded"
            try:
                status, resp = _post_json_status(
                    ANGEL_CANDLE_URL, payload, headers,
                    timeout=min(6.0, remaining))
            except urllib.error.HTTPError as e:
                body = ""
                try:
                    body = e.read().decode(errors="replace")[:200]
                except Exception:
                    pass
                note_first(f"Angel One first candle response: "
                           f"HTTP {e.code} body={body!r}")
                note_error(f"HTTP {e.code}")
                backoff = 8.0 if e.code == 403 else 2.0
                if attempt == 0 and e.code in (403, 429, 500, 502, 503, 504) \
                        and time.monotonic() + backoff < fetch_deadline:
                    time.sleep(backoff)
                    continue
                return ticker, [], f"HTTP {e.code}"
            except Exception as e:
                # Plain-text rate-limit body -> JSONDecodeError: retry once.
                # Timeouts and everything else: no retry.
                note_first(f"Angel One first candle response: "
                           f"error {type(e).__name__}: {e}")
                note_error(f"{type(e).__name__}: {e}"[:120])
                if attempt == 0 and isinstance(e, json.JSONDecodeError) \
                        and time.monotonic() + 2.0 < fetch_deadline:
                    time.sleep(2.0)
                    continue
                return ticker, [], f"{type(e).__name__}: {e}"
            candles = resp.get("data") or []
            with diag_lock:
                if not diag["first_printed"]:
                    diag["first_printed"] = True
                    print(f"Angel One first candle response: HTTP {status} "
                          f"status={resp.get('status')} "
                          f"message={resp.get('message')!r} "
                          f"errorcode={resp.get('errorcode')!r} "
                          f"candles={len(candles)}", flush=True)
            if candles:
                return ticker, candles, None
            err = (f"{resp.get('errorcode') or 'no-errorcode'}: "
                   f"{resp.get('message') or 'empty data'}")
            note_error(err[:120])
            # Retry once only on transient/rate-limit failures; a hard
            # auth or parameter error fails identically for every stock.
            if attempt == 0 and (resp.get("errorcode") in ("AB1004", "AB1009")
                                 or "rate" in err.lower()
                                 or "try after" in err.lower()) \
                    and time.monotonic() + 2.0 < fetch_deadline:
                time.sleep(2.0)
                continue
            return ticker, [], err
        return ticker, [], "retries exhausted"

    # Fail fast: if the first 5 candle responses are all errors with the
    # same message (e.g. "Invalid API Key"), every remaining stock will
    # fail the same way; abort now and let Yahoo fallback take over
    # instead of pacing through all 197.
    items = list(tokens.items())
    probe = [fetch_one(item) for item in items[:5]]
    probe_errs = [err for _, candles, err in probe if not candles and err]
    if len(probe) == 5 and len(probe_errs) == 5 \
            and len(set(probe_errs)) == 1:
        print(f"Angel One candle fetch aborted: first 5 responses all "
              f"failed with same error ({probe_errs[0]}); "
              f"falling back to Yahoo.", file=sys.stderr, flush=True)
        return None

    results = list(probe)
    done = len(results)
    print(f"Angel One candle progress: {done}/{len(items)} stocks, "
          f"{time.monotonic() - fetch_start:.0f}s elapsed", flush=True)
    aborted = 0
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        futures = {pool.submit(fetch_one, item): item[0]
                   for item in items[5:]}
        pending = set(futures)
        while pending:
            remaining = fetch_deadline - time.monotonic()
            if remaining <= 0:
                break
            finished, pending = wait(pending, timeout=remaining,
                                     return_when=FIRST_COMPLETED)
            if not finished:
                break
            for fut in finished:
                results.append(fut.result())
                done += 1
                if done % 50 == 0:
                    print(f"Angel One candle progress: {done}/{len(items)} "
                          f"stocks, "
                          f"{time.monotonic() - fetch_start:.0f}s elapsed",
                          flush=True)
        aborted = len(pending)
        for fut in pending:
            fut.cancel()
    finally:
        # Do not block on in-flight requests past the budget; each is
        # capped by the 6s per-request timeout and its result is dropped.
        pool.shutdown(wait=False, cancel_futures=True)
    if aborted:
        print(f"Angel One candle fetch budget (230s) hit: returning "
              f"{done}/{len(items)} stocks fetched, {aborted} aborted.",
              file=sys.stderr, flush=True)

    data = defaultdict(lambda: defaultdict(list))
    for ticker, candles, _err in results:
        for c in candles:
            try:
                ts = c[0]  # "2026-12-18T09:15:00+05:30"
                data[ticker][ts[:10]].append({
                    "t": ts[11:16],
                    "open": float(c[1]), "high": float(c[2]),
                    "low": float(c[3]), "close": float(c[4]),
                    "volume": float(c[5] or 0),
                })
            except (TypeError, ValueError, IndexError):
                continue
    for stock in data:
        for d in data[stock]:
            data[stock][d].sort(key=lambda b: b["t"])
    got = sum(1 for s in TICKERS if data.get(s))
    print(f"Angel One candles: {got}/{len(TICKERS)} stocks returned data "
          f"in {time.monotonic() - fetch_start:.0f}s.", flush=True)
    if diag["errors"]:
        print("Angel One candle failures by error: "
              + "; ".join(f"{k} x{v}" for k, v in
                          sorted(diag["errors"].items(),
                                 key=lambda kv: -kv[1])),
              file=sys.stderr, flush=True)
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
            and existing.get("status") in ("pick", "no_trade"))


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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="YYYY-MM-DD (default: today IST)")
    ap.add_argument("--csv", help="offline 5m CSV instead of Yahoo")
    ap.add_argument("--out-dir", default=HERE)
    args = ap.parse_args()

    now_ist = datetime.now(IST)
    date_str = args.date or now_ist.strftime("%Y-%m-%d")
    is_today = date_str == now_ist.strftime("%Y-%m-%d")

    data_source = "csv" if args.csv else "yahoo"
    if args.csv:
        data = load_csv(args.csv)
    else:
        # Live mode only: backup trigger no-ops if today already published;
        # early (09:45) primary waits until 09:51 so data is complete.
        if is_today and already_published(args.out_dir, date_str):
            print(f"{date_str} list already published; nothing to do.")
            return 0
        if is_today and now_ist.weekday() < 5:
            wait_until_0951(now_ist)
        # Hard deadline: Raj wants the list by 09:55. Never start another
        # wait/fallback after 09:53:30, so build + commit + Pages deploy
        # still fit before 09:55.
        deadline = now_ist.replace(hour=9, minute=53, second=30,
                                   microsecond=0)
        # Primary: Angel One SmartAPI (real-time, no Yahoo lag). Fall back
        # to Yahoo if credentials/login fail, or 09:45 coverage is under
        # 50% while there is still time before the deadline.
        data = fetch_angel(date_str)
        if data is not None:
            have = coverage_0945(data, date_str)
            print(f"Angel One 09:45 bar coverage: {have}/{len(TICKERS)}", flush=True)
            if have >= 0.5 * len(TICKERS):
                data_source = "angelone"
            elif have >= 30 and is_today and now_ist.weekday() < 5 \
                    and datetime.now(IST) >= deadline:
                print("09:53:30 deadline hit; publishing Angel One data "
                      "with available coverage to meet 09:55.", flush=True)
                data_source = "angelone"
            else:
                print("Angel One coverage too low; falling back to Yahoo.", flush=True)
                data = None
        if data is None:
            data = fetch_yahoo()
            data_source = "yahoo"
            # At 09:50 sharp the 09:45 bar may not be published yet for
            # all stocks. Wait and refetch a few times before giving up.
            if is_today and now_ist.weekday() < 5:
                for wait in range(10):
                    have = coverage_0945(data, date_str)
                    print(f"09:45 bar coverage: {have}/{len(TICKERS)}")
                    if have >= 0.5 * len(TICKERS):
                        break
                    if datetime.now(IST) >= deadline:
                        print("09:53:30 deadline hit; publishing with "
                              "available coverage to meet 09:55.")
                        break
                    print("waiting 30s for Yahoo to publish morning bars...")
                    time.sleep(30)
                    data = fetch_yahoo()

    day = build_day(data, date_str)
    print(f"{date_str}: scanned {day['scanned_count']} stocks, "
          f"status={day['status']}")
    for r in day["picks"]:
        print(f"  {r['rank']}. {r['stock']} {r['side']} "
              f"{r['move_pct']:+.2f}% passed {r['passed']}/{r['total_checks']}"
              f" failed: {', '.join(r['failed']) or 'none'}")

    # Weekend/holiday/Yahoo-down guard: no real scan -> keep previous files.
    if day["scanned_count"] < 30:
        print("Too few stocks scanned (holiday or data failure). "
              "Keeping previous data.json/history.json unchanged.")
        return 0

    snapshot = datetime.now(IST).strftime("%Y-%m-%d %H:%M IST")
    payload = {
        "date": date_str,
        "status": day["status"],
        "snapshot": snapshot,
        "scanned_count": day["scanned_count"],
        "universe_count": len(TICKERS),
        "data_source": data_source,
        "checks": CHECKS,
        "picks": day["picks"],
    }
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
        "status": day["status"],
        "picks": day["picks"],
    })
    days.sort(key=lambda d: d["date"])
    with open(hist_path, "w") as f:
        json.dump({"days": days}, f, indent=2)

    print("Wrote data.json and history.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
