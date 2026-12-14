# SMI India — NSE smart-money accumulation desk

Research dashboard that scans every liquid NSE stock each evening and estimates **institutional accumulation,
distribution and exit risk**, with an always-on live monitor during market hours. It's the India edition of the SMI engine:
same signals and ML downside model, with Indian inputs and two rule fixes.

> Institutional accumulation is **estimated** from observable footprints. It is not observed. Research tool, not advice.

## How it runs (free, never sleeps)

| What | Where | When (IST) |
|---|---|---|
| Live monitor: watchlist prices, alerts (zone entry, breakout, volume spike, support break, exit trigger, Nifty / VIX moves) | Cloudflare Worker cron → D1 | every minute 9:15–15:30, every 5 min pre/post, every 30 min otherwise |
| Full scan: universe, prices, NSE flows, signals, ML, backtest | GitHub Actions (public repo = free minutes) | weekdays 20:00 |
| Refresh (late NSE files) | GitHub Actions | weekdays 23:00 |
| Forced ML retrain + full scan | GitHub Actions | Sunday 09:00 |

The dashboard and all data sit behind a login on the Worker. Scan output is never committed to this repo; it goes straight
to Cloudflare. The backtest runs every full scan to choose the live rule set, and its results stay private.

## Inputs (all free)

- **Universe**: NSE `EQUITY_L` (EQ/BE/BZ series), NSE industry and size bucket from Nifty index lists. Liquid filter: price ≥ ₹20,
  median daily turnover ≥ ₹3 crore, ≥ 150 bars.
- **Prices**: Yahoo Finance (`.NS`), 3 years daily; Nifty 500 (`^CRSLDX`) is the benchmark; India VIX.
- **Delivery %**: NSE `sec_bhavdata_full` (delivery vs 20-day average, high-delivery up/down days, average trade size).
- **Bulk & block deals**: NSE; institutional clients classified, HFT/prop-desk same-day churn removed.
- **FII / DII cash flows** and **participant-wise OI** (FII index-futures long share).
- **F&O bhavcopy**: stock futures OI buildup (long buildup / short covering / short buildup / long unwinding), PCR.
- **SEBI PIT** promoter / director / KMP market trades, **SAST Reg 29** acquisitions, **shareholding pattern + pledge**.

NSE's JSON API sometimes blocks cloud IPs. Every source degrades on its own, and its status is shown on the Method tab.

## Rules (vs the US engine)

1. ACCUMULATE score band capped at 55–60. The US backtest showed scores of 60+ under-performing.
2. Regime gate: no new ACCUMULATE calls unless Nifty 500 is above its 50- and 200-day averages and ≥ 45% of liquid stocks are
   above their 50-day.
3. STRONG ACCUMULATE now needs NSE flow confirmation (flow score ≥ 25) and P(−10% in 60d) ≤ 35%.
4. Round-trip costs 0.3% (STT, stamp duty, exchange charges, brokerage).

The fixed and original rules are backtested side by side every full scan. The fixed set stays live unless India's own history
shows it clearly worse.

## Setup

Repository secrets (Settings → Secrets and variables → Actions):

- `CLOUDFLARE_API_TOKEN`: token with *Workers Scripts: Edit* and *D1: Edit*
- `CLOUDFLARE_ACCOUNT_ID`
- `INDIA_LOGIN_PASSWORD`: dashboard password (username `abhinav`). Changing it updates the login on the next run.

## Local

```bash
pip install -r requirements.txt
python -m pytest -q tests && node tests/worker.test.mjs   # offline, synthetic NSE files
python -m india.run                                       # real run (needs network)
cd web && python -m http.server 8000
```
