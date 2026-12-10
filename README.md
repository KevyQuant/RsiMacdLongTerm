# Multi-Tranche ETH-USD Strategy with Wilder RSI & MACD in Backtrader

## Overview

This project evaluates a rules-based **ETH-USD** accumulation and exit strategy in **`backtrader`** using **Kraken** OHLCV candle data. Entries combine **Wilder RSI** oversold arming with **MACD (`12, 26, 9`)** histogram crossovers in **50 ETH** tranches, while exits require a **MACD histogram cross-down** plus a **0.24%** round-trip fee-clearance threshold above the weighted average entry price. Executions and condition snapshots are persisted to JSON alongside portfolio performance metrics.

> **Disclaimer:** This repository is for educational, research, and software-engineering purposes only. **Nothing in this codebase or documentation is financial, investment, tax, or legal advice.** Cryptocurrency trading carries substantial risk, including loss of principal, slippage, liquidity gaps, and exchange or API disruptions. Always conduct your own research and consult a qualified financial professional before making real-capital decisions.

---

## Strategy Mechanics

### 1. Indicators & Parameters
* **Wilder RSI (`period = 14`):** Uses Wilder smoothing (`WilderMA` / `alpha = 1 / 14`) on closing prices to detect oversold conditions below **`30.0`**.
* **MACD (`fast = 12`, `slow = 26`, `signal = 9`):** Computes the MACD line (`EMA(12) - EMA(26)`), signal line (`EMA(9)` of MACD), and histogram (`macd - signal`).
* **Tranche Sizing (`BASE_VOLUME = 50.0`):** Buys in fixed **50 ETH** increments per triggered entry signal, tracking individual fill prices and computing a running weighted average entry price across open tranches.
* **Fee Model & Clearance Rule (`FEE_RATE = 0.0012`, `ROUND_TRIP_FEE_MARGIN = 0.0024`):** Models a **0.12%** per-side commission (**0.24%** round-trip). A sell exit is blocked unless the current price is at or above `weighted_avg_entry * (1 + 0.0024)`.

### 2. Entry & Exit State Machine
1. **Oversold Arming (`RSI < 30`):** When Wilder RSI drops below `30.0` while not already armed, the strategy arms a buy setup (`rsi_buy_armed = True`).
2. **Tranche Accumulation (`Armed + MACD Histogram Cross-Up`):** Once armed, a bullish MACD histogram cross-up triggers a **50 ETH** buy order and resets `rsi_buy_armed = False`. Multiple tranches can accumulate if fresh oversold + bullish cross-up cycles occur while holding inventory.
3. **Fee-Cleared Exit (`Position > 0 + MACD Histogram Cross-Down + Clearance Met`):** When holding ETH and the MACD histogram crosses down:
   * If `current_price >= weighted_avg_entry * 1.0024`, the strategy exits the open position (`sell(size=position_size)`).
   * If `current_price < weighted_avg_entry * 1.0024`, the exit is **blocked** so momentum dips do not lock in a sub-fee-clearance sale.

---

## Data Source & Repository Structure

### Kraken OHLCV Integration
* Fetches historical `Open`, `High`, `Low`, `Close`, and `Volume` candles from Kraken's public `/0/public/OHLC` endpoint for the configured pair (default `ETHUSD`) and interval in minutes (default `1440` for daily bars; Kraken's public OHLC response typically returns up to ~720 committed bars plus the active bar).
* Normalizes timestamps and numeric columns into a clean `pandas.DataFrame` fed into `bt.feeds.PandasData`.

### Project Layout
```text
macd-long-term-investment/
├── .env                          # Local secrets & runtime settings (git-ignored)
├── .env.example                  # Template of environment variables
├── .gitignore                    # Excludes .env, .venv/, db_data/, cache files
├── kraken_source.py              # Kraken OHLC fetcher, RSI/MACD helpers & paper ledger
├── README.md                     # Strategy documentation
├── requirements.txt              # Python dependencies
└── BackTest/
    └── BackTestKrakenRsiMacdSource.py   # Backtrader strategy, runner & JSON state logger

Logging & Performance Metrics
JSON Execution Logs (db_data/)
Each completed BUY or SELL order appends a structured record to db_data/conditional_trades_eth.json (and paper ledger records when paper mode is used), capturing:

timestamp (UTC/bar timestamp)

action (BUY or SELL)

close (executed price)

rsi (Wilder RSI value at execution)

macd_hist (MACD histogram value at execution)

kraken_fee / fee (commission cost)

Backtest Summary Metrics
At the end of a Cerebro run, the runner reports:

Starting Capital & Ending Portfolio Value

Cumulative Net Profit ($ and %)

Maximum Drawdown (% and $)

Sharpe Ratio

Trade Statistics: Total completed trades, winning trades, losing trades, and win rate (%)

Long-Term Benefits of This Architecture
Disciplined Oversold + Momentum Entries: Combining RSI < 30 with a MACD histogram cross-up helps avoid catching a falling knife on the very first oversold tick while still participating when downward momentum begins turning.

Staged Accumulation Over All-In Entries: Splitting entries into 50 ETH tranches reduces single-bar timing risk and allows position sizing to scale with repeated setups.

Explicit Cost & Fee Awareness: Enforcing a 0.24% round-trip clearance threshold prevents frequent low-edge whipsaw trades from eroding returns through trading fees.

Auditable State & Reproducible Runs: Writing trade events to JSON and computing standard risk/return analyzers (SharpeRatio, DrawDown, TradeAnalyzer) makes runs inspectable, comparable across parameter tweaks, and easy to extend toward paper or live execution workflows.

Modular Separation of Concerns: Keeping market data fetching, indicator helpers, and backtrader simulation logic cleanly separated makes it straightforward to swap intervals, test parameter grids, or add unit tests.


Quick Start

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env

# Verify Kraken OHLC fetch and indicator calculations
python3 kraken_source.py

# Run Backtrader backtest
python3 BackTest/BackTestKrakenRsiMacdSource.py

