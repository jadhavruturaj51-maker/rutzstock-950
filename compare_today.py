#!/usr/bin/env python3
"""
One-off comparison: today's 09:50 scanner top-3 from Yahoo vs Angel One.

Raj asked which stocks each data source would have produced today.
Runs the exact same build_day() logic on both datasets and prints both
top-3 lists plus the overlap. Read-only: writes no files, publishes nothing.

Usage:
    python compare_today.py                 # today (IST)
    python compare_today.py --date 2026-12-18

Angel One credentials come from env vars ANGEL_API_KEY, ANGEL_CLIENT_ID,
ANGEL_PIN, ANGEL_TOTP_SECRET (GitHub repo secrets in Actions). Without
them fetch_angel() returns None and that is reported plainly.
Credentials/tokens are never printed.
"""
import argparse
from datetime import datetime

from scanner import IST, build_day, fetch_angel, fetch_yahoo


def print_day(label, day):
    print(f"=== {label} ===")
    print(f"date={day['date']} status={day['status']} "
          f"scanned_count={day['scanned_count']}")
    if not day["picks"]:
        print("  (no picks — not enough data for this date)")
    for r in day["picks"]:
        print(f"  {r['rank']}. {r['stock']} {r['side']} "
              f"{r['move_pct']:+.2f}% passed {r['passed']}/{r['total_checks']}"
              f" entry={r['entry']} failed: {', '.join(r['failed']) or 'none'}")
    print()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="YYYY-MM-DD (default: today IST)")
    args = ap.parse_args()
    date_str = args.date or datetime.now(IST).strftime("%Y-%m-%d")
    print(f"Comparing 09:50 top-3 for {date_str}: Yahoo vs Angel One\n")

    yahoo_day = build_day(fetch_yahoo(), date_str)
    print_day("YAHOO", yahoo_day)

    angel_data = fetch_angel(date_str)
    if angel_data is None:
        print("=== ANGEL ONE ===")
        print("fetch_angel returned None — credentials missing or login/"
              "scrip-master failed. No Angel One comparison available.")
        angel_day = None
    else:
        angel_day = build_day(angel_data, date_str)
        print_day("ANGEL ONE", angel_day)

    print("=== OVERLAP ===")
    if angel_day is None:
        print("Cannot compare: Angel One data unavailable (see above).")
        return 0
    yahoo_stocks = [r["stock"] for r in yahoo_day["picks"]]
    angel_stocks = [r["stock"] for r in angel_day["picks"]]
    both = [s for s in yahoo_stocks if s in angel_stocks]
    print(f"Yahoo top-3:     {', '.join(yahoo_stocks) or '(none)'}")
    print(f"Angel One top-3: {', '.join(angel_stocks) or '(none)'}")
    print(f"In both lists ({len(both)}): {', '.join(both) or '(none)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
