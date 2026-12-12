# Rutz criteria — 9:50 list

Daily 09:50 IST stock list, running free and independently on GitHub.
No server, no cost, nobody has to press anything each morning.

## How it works

1. **GitHub Actions** runs `scanner.py` every weekday — primary start
   04:15 UTC (= 09:45 IST), backup start 04:22 UTC (= 09:52 IST) — see
   `.github/workflows/daily-0950.yml` and "Timing" below.
2. The scanner downloads 5-minute bars for ~197 NSE F&O stocks (Yahoo
   Finance via `yfinance`), decides LONG/SHORT by the move vs previous
   close, runs **13 checks** using only data available by 09:50, ranks by
   checks passed, and keeps the **top 3**.
3. Results are committed back as `data.json` (today) and `history.json`
   (all past days). A day is a **PICK** day only if a top-3 stock passes
   all 13 checks; otherwise it shows **no_trade / no pick**.
4. **GitHub Pages** serves `index.html`: PIN lock, then Today + History
   tables (STOCK / SIDE / MOVE / PASSED / REF LEVELS entry·SL·T1, with
   "failed:" check notes). Add it to the phone home screen for an
   app-like icon (`manifest.json` + `icon.png`).

Reference levels only: entry = 09:50 price, SL 1% against, T1 2% in
favour. Information only, not advice. Own risk. Paper-test first.

## Timing

The list must be visible by ~09:55 IST, so the workflow starts early:

- **09:45 IST primary start** — the runner boots, installs dependencies
  (pip cache makes this fast), and `scanner.py` waits until **09:51 IST**
  before fetching, so the 09:50 data is complete. It then computes
  strictly as of 09:50, commits `data.json`/`history.json` around
  **09:52 IST**, and GitHub Pages typically serves the fresh list by
  **~09:53–09:55 IST**.
- **09:52 IST backup start** — if the primary was delayed or dropped,
  this run publishes instead; if today's list is already published, it
  exits immediately as a no-op.
- **Honest note:** GitHub cron is best-effort. It can occasionally be
  delayed beyond 09:55 (busy times, queued runs). Starting early plus
  the backup makes that rare, but nobody can guarantee 09:55 on free
  infrastructure. The list itself is always computed as of 09:50.

## The 13 checks

Defined at the top of `scanner.py` (`CHECKS`). Two names come from the
original site — "move under 2.5%" and "opening range"; the original
other eleven were never published, so these are defined here:

1. move under 2.5% — |move vs prev close| < 2.5% (not chasing)
2. opening range — close beyond the 09:15–09:30 high (LONG) / low (SHORT)
3. move at least 0.8% — a real move, not noise
4. VWAP side — price above day VWAP (LONG) / below (SHORT)
5. 20 EMA side — price above/below 20-EMA on 5-minute bars
6. volume surge — morning volume ≥ 2× average of prior days
7. gap agrees — opened gapping in the side direction
8. last 15m momentum — still moving in side direction
9. prev day break — beyond previous day's high/low
10. RSI zone — RSI(14) 60–72 LONG / 28–40 SHORT (strong, not exhausted)
11. range expansion — today's range ≥ 75% of previous day's range
12. close position — close in top/bottom 15% of today's range
13. bar majority — ≥5 of 7 morning bars closed in side direction

To change checks, edit `CHECKS` and `evaluate()` in `scanner.py`.
`backtest.py` re-tests the rule on cached 5-minute data
(see `backtest-summary.md` for honest numbers — read before trusting).

## Change the PIN

In `index.html`, find `const PIN = "000000";` and set your own PIN
**before publishing**. The PIN is only a screen lock: in a public repo
anyone can read the page source, so do not reuse an important PIN.

## Setup (one time)

1. Create a **public** GitHub repo and push these files to `main`.
2. Repo → Settings → Pages → Deploy from branch `main`, folder `/ (root)`.
3. Repo → Settings → Actions → General → Workflow permissions →
   **Read and write permissions**.
4. Actions tab → "Daily 09:50 list" → Run workflow (test once manually).
5. Open the Pages link on the phone → browser menu → Add to Home screen.

## Honest limits

- **Cron can run late.** GitHub scheduled runs may start minutes late
  (busy times). Early primary start + 09:52 backup keep the list
  visible by ~09:55 on normal days, but an occasional longer delay is
  possible — see "Timing". The scanner still computes as of 09:50 from
  5-minute bars, so the list is correct for 09:50 even if it appears
  late.
- **Yahoo data can fail.** Free data has no guarantee; the scanner
  retries, and on a holiday/data failure it keeps the previous list
  instead of overwriting it.
- **Public repo = public code.** Free Actions minutes + Pages need a
  public repo on the free plan. Criteria and PIN are visible in source.
- **No lifetime guarantee.** This is free GitHub infrastructure; it has
  run for years, but GitHub can change free-tier terms. Nothing here
  depends on any person or paid service.
- Scheduled workflows in public repos are auto-disabled after 60 days
  of repo inactivity — the daily result commits count as activity, so
  this should not trigger while the scanner runs.
