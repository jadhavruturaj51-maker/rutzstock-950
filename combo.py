#!/usr/bin/env python3
"""Daily paper-test result for the two options combinations (Raj, 25 Dec 2026).

Runs after market close (GitHub Actions ~15:20 IST). Reads today's Yahoo
top-3 picks from data.json, fetches 5m bars, and computes estimated option
P&L for both combinations. Premium is ESTIMATED (ATM ~1.5% of spot,
delta ~0.5, Rs150 charges/trade) — labelled as such on the page.
Paper test only: no orders, no real money.

Combination A: entry 10:30, exit 12:45, SL Rs2,500, CTC after +Rs1,500, no target.
Combination B: entry 10:30, exit 15:15, SL Rs2,500, CTC after +Rs5,000, target Rs15,000.
Budget Rs15,000 premium per stock, 3 stocks/day.
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

from fno_tickers import yahoo_ticker

IST = timezone(timedelta(hours=5, minutes=30))
HERE = os.path.dirname(os.path.abspath(__file__))


def trade_pnl(bars, side, exit_t, ctc_rs, target_rs):
    """bars: list of dicts t/open/high/low/close for one day."""
    entry_bar = [b for b in bars if b["t"] == "10:30"]
    if not entry_bar:
        return None
    entry = entry_bar[0]["open"]
    sgn = 1 if side == "LONG" else -1
    window = [b for b in bars if "10:30" <= b["t"] <= exit_t]
    if not window:
        return None
    ret = (window[-1]["close"] / entry - 1) * 100 * sgn
    reason = exit_t
    armed = False
    for b in window:
        fav = max((b["high"] / entry - 1) * 100 * sgn,
                  (b["low"] / entry - 1) * 100 * sgn)
        adv = min((b["high"] / entry - 1) * 100 * sgn,
                  (b["low"] / entry - 1) * 100 * sgn)
        if adv <= -0.5:            # SL Rs2,500
            ret, reason = -0.5, "SL"
            break
        if armed and adv <= 0:     # CTC
            ret, reason = 0.0, "CTC"
            break
        if target_rs and fav >= target_rs / 5000:
            ret, reason = target_rs / 5000, "TARGET"
            break
        if fav >= ctc_rs / 5000:
            armed = True
    pnl = max(-15000, 5000 * ret - 150)
    return {"pnl": round(pnl), "reason": reason, "ret_pct": round(ret, 2)}


def fetch_bars(stock, date_str):
    import yfinance as yf
    df = yf.download(yahoo_ticker(stock) + ".NS", period="60d",
                     interval="5m", auto_adjust=False, progress=False)
    if df.empty:
        return []
    if hasattr(df.columns, "levels"):
        df.columns = df.columns.get_level_values(0)
    df.index = df.index.tz_convert("Asia/Kolkata")
    day = df[df.index.strftime("%Y-%m-%d") == date_str]
    return [{"t": ts.strftime("%H:%M"), "open": float(b["Open"]),
             "high": float(b["High"]), "low": float(b["Low"]),
             "close": float(b["Close"])} for ts, b in day.iterrows()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="YYYY-MM-DD (default today IST)")
    ap.add_argument("--out-dir", default=HERE)
    args = ap.parse_args()
    date_str = args.date or datetime.now(IST).strftime("%Y-%m-%d")

    with open(os.path.join(args.out_dir, "data.json")) as f:
        data = json.load(f)
    if data.get("date") != date_str:
        print(f"data.json is for {data.get('date')}, not {date_str}; "
              "nothing to compute.")
        return 0
    picks = data.get("picks") or []
    if not picks:
        print("No picks today; nothing to compute.")
        return 0

    rows = []
    for p in picks:
        bars = fetch_bars(p["stock"], date_str)
        a = trade_pnl(bars, p["side"], "12:45", 1500, None)
        b = trade_pnl(bars, p["side"], "15:15", 5000, 15000)
        if a is None or b is None:
            print(f"{p['stock']}: bars missing, skipping day.")
            return 0
        rows.append({"stock": p["stock"], "side": p["side"], "a": a, "b": b})
        print(p["stock"], p["side"], "A", a, "B", b)

    day = {"date": date_str,
           "a_total": sum(r["a"]["pnl"] for r in rows),
           "b_total": sum(r["b"]["pnl"] for r in rows),
           "trades": rows}
    path = os.path.join(args.out_dir, "combo.json")
    combo = {"days": []}
    if os.path.exists(path):
        try:
            with open(path) as f:
                combo = json.load(f)
        except (ValueError, OSError):
            combo = {"days": []}
    days = [d for d in combo.get("days", []) if d.get("date") != date_str]
    days.append(day)
    days.sort(key=lambda d: d["date"])
    with open(path, "w") as f:
        json.dump({"days": days}, f, indent=2)
    print(f"Wrote combo.json: {date_str} A {day['a_total']} B {day['b_total']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
