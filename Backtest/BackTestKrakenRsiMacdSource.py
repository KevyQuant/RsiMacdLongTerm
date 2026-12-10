import datetime
import json
import os
from pathlib import Path
import backtrader as bt
import yfinance as yf
import pandas as pd
import numpy as np

# --- MASTER CONFIGURATION & PATHS ---
TRADE_ASSET = "ETH"
BASE_VOLUME = 50.0  # 50 ETH per tranche
FEE_RATE = 0.0012   # 0.12% single-leg commission (0.24% round trip)
ROUND_TRIP_FEE_MARGIN = 0.0024
INITIAL_CAPITAL = 1_000_000.0

SCRIPT_DIR = Path(__file__).resolve().parent
BASE_DIR = os.getcwd()
DB_FOLDER = os.path.join(BASE_DIR, "db_data")
JSON_STATE_FILE = os.path.join(DB_FOLDER, f"conditional_trades_{TRADE_ASSET.lower()}.json")

if not os.path.exists(DB_FOLDER):
    os.makedirs(DB_FOLDER, exist_ok=True)

def log(message, error=False, silent=False):
    prefix = "❌" if error else "ℹ️"
    if not silent:
        print(f"{prefix} {message}", flush=True)

# --- JSON PERSISTENCE & PROFITABILITY CHECKER ---
def save_condition_to_json(condition_data):
    try:
        data_list = []
        if os.path.exists(JSON_STATE_FILE):
            with open(JSON_STATE_FILE, 'r') as f:
                try:
                    data_list = json.load(f)
                except json.JSONDecodeError:
                    data_list = []
        data_list.append(condition_data)
        with open(JSON_STATE_FILE, 'w') as f:
            json.dump(data_list, f, indent=4)
        log(f"💾 [JSON SAVE] Recorded Action={condition_data.get('action')}, Price=${condition_data.get('close'):.2f}", silent=True)
    except Exception as e:
        log(f"⚠️ Failed to save condition to JSON: {e}", error=True)


# --- KRAKEN WILDER RSI + MACD STRATEGY CLASS ---
class KrakenWilderRsiMacdStrategy(bt.Strategy):
    params = (
        ('rsi_period', 14),
        ('macd_fast', 12),
        ('macd_slow', 26),
        ('macd_signal', 9),
        ('rsi_threshold', 30.0),
        ('fee_margin', ROUND_TRIP_FEE_MARGIN),      # 0.24% round-trip fee margin constraint
        ('trade_volume', BASE_VOLUME),      # 50 ETH per tranche
        ('printlog', True),
    )

    def log_strat(self, txt, dt=None):
        if self.params.printlog:
            dt = dt or self.datas[0].datetime.datetime(0)
            print(f'{dt.strftime("%Y-%m-%d %H:%M:%S")} | {txt}')

    def __init__(self):
        self.data_close = self.datas[0].close

        # Using WilderMA (Backtrader's correct identifier for Wilder's MA)
        self.rsi = bt.indicators.RSI(
            self.data_close,
            period=self.p.rsi_period,
            movav=bt.indicators.WilderMA
        )

        # MACD Indicator setup
        self.macd = bt.indicators.MACD(
            self.data_close,
            period_me1=self.p.macd_fast,
            period_me2=self.p.macd_slow,
            period_signal=self.p.macd_signal
        )
        self.macd_hist = self.macd.macd - self.macd.signal

        self.rsi_buy_armed = False
        self.order = None
        self.entry_prices = []

    def notify_order(self, order):
        if order.status in [order.Submitted, order.Accepted]:
            return

        if order.status in [order.Completed]:
            timestamp_str = self.datas[0].datetime.datetime(0).strftime("%Y-%m-%d %H:%M:%S")
            macd_hist_val = float(self.macd_hist[0])

            if order.isbuy():
                self.log_strat(f'🚀 BUY EXECUTED | Price: ${order.executed.price:,.2f} | Cost: ${order.executed.value:,.2f} | Fee: ${order.executed.comm:,.2f}')
                self.entry_prices.append(order.executed.price)

                avg_entry = sum(self.entry_prices) / len(self.entry_prices)
                self.log_strat(f'📊 [POSITION UPDATE] Total Tranches: {len(self.entry_prices)} | Weighted Avg Entry: ${avg_entry:,.2f}')

                save_condition_to_json({
                    "timestamp": timestamp_str,
                    "action": "BUY",
                    "close": order.executed.price,
                    "rsi": float(self.rsi[0]),
                    "macd_hist": macd_hist_val,
                    "kraken_fee": order.executed.comm
                })
            elif order.issell():
                avg_entry = sum(self.entry_prices) / len(self.entry_prices) if self.entry_prices else 0.0
                self.log_strat(f'🎯 SELL EXECUTED | Price: ${order.executed.price:,.2f} | Avg Entry Was: ${avg_entry:,.2f} | Revenue: ${order.executed.value:,.2f} | Fee: ${order.executed.comm:,.2f}')
                self.entry_prices.clear()
                save_condition_to_json({
                    "timestamp": timestamp_str,
                    "action": "SELL",
                    "close": order.executed.price,
                    "rsi": float(self.rsi[0]),
                    "macd_hist": macd_hist_val,
                    "kraken_fee": order.executed.comm
                })

        elif order.status in [order.Canceled, order.Margin, order.Rejected]:
            self.log_strat(f'⚠️ Order Canceled / Margin / Rejected')

        self.order = None

    def next(self):
        if self.order:
            return  # Wait for pending orders

        required_bars = max(self.p.rsi_period, self.p.macd_slow + self.p.macd_signal) + 5
        if len(self) < required_bars:
            return

        current_rsi = self.rsi[0]
        current_price = self.data_close[0]

        hist_curr = self.macd_hist[0]
        hist_prev1 = self.macd_hist[-1]
        hist_prev2 = self.macd_hist[-2]

        def get_sign(val):
            return 0 if val == 0 else (1 if val > 0 else -1)

        s_prev1 = get_sign(hist_prev1)
        s_prev2 = get_sign(hist_prev2)

        macd_cross_up = (s_prev1 in (0, 1) and s_prev2 == -1) or (s_prev1 == 1 and s_prev2 in (-1, 0))
        macd_cross_down = (s_prev1 in (0, -1) and s_prev2 == 1) or (s_prev1 == -1 and s_prev2 in (1, 0))

        position_size = self.position.size

        # 1. Arming Logic: Wilder RSI < 30
        if current_rsi < self.p.rsi_threshold and not self.rsi_buy_armed:
            self.rsi_buy_armed = True
            self.log_strat(f'🔎 [WILDER RSI ARMED] RSI dropped to {current_rsi:.2f} (< 30). Waiting for MACD Cross Up.')

        # 2. Buy Execution: Armed + MACD Cross Up
        elif self.rsi_buy_armed and macd_cross_up:
            self.rsi_buy_armed = False
            self.log_strat(f'📈 [BUY SIGNAL] Wilder RSI Armed & MACD Cross UP triggered at ${current_price:,.2f}')
            self.buy(size=self.p.trade_volume)

        # 3. Sell Execution: Position Active + MACD Cross Down + Fee Clearance Check
        elif position_size > 0 and macd_cross_down:
            avg_buy = sum(self.entry_prices) / len(self.entry_prices) if self.entry_prices else current_price
            required_clearance = avg_buy * (1.0 + self.p.fee_margin)

            if current_price >= required_clearance:
                self.log_strat(f'🎯 [SELL SIGNAL] MACD Cross Down & Price (${current_price:,.2f}) >= Required Clearance (${required_clearance:,.2f})')
                self.sell(size=position_size)
            else:
                self.log_strat(f'🛡️ [SELL BLOCKED] MACD cross down met, but price (${current_price:,.2f}) is below fee clearance threshold (${required_clearance:,.2f}). Holding position.')

def run_backtest():
    # Wipe old JSON execution log for a fresh backtest run
    if os.path.exists(JSON_STATE_FILE):
        os.remove(JSON_STATE_FILE)

    # 1. Initialize Cerebro Engine & Analyzers
    cerebro = bt.Cerebro()
    cerebro.addstrategy(KrakenWilderRsiMacdStrategy)

    cerebro.addanalyzer(bt.analyzers.SharpeRatio, _name='sharpe', riskfreerate=0.0)
    cerebro.addanalyzer(bt.analyzers.DrawDown, _name='drawdown')
    cerebro.addanalyzer(bt.analyzers.TradeAnalyzer, _name='trades')
    cerebro.addanalyzer(bt.analyzers.Returns, _name='returns')

    # 2. Fetch Historical Hourly Data via yfinance (Max 730-day window limit for hourly data)
    print("📥 Downloading historical hourly data for ETH-USD (Max 730-day window)...")
    df = yf.download("ETH-USD", period="730d", interval="1d", progress=False, auto_adjust=True)

    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.dropna()

    # 3. Load Data into Backtrader Feed
    data = bt.feeds.PandasData(
        dataname=df,
        datetime=None,
        open='Open',
        high='High',
        low='Low',
        close='Close',
        volume='Volume',
        openinterest=None
    )
    cerebro.adddata(data)

    # 4. Set Institutional Portfolio Settings & VIP Fee Model
    cerebro.broker.setcash(INITIAL_CAPITAL)
    cerebro.broker.setcommission(commission=FEE_RATE)

    print(f'🚀 Starting Portfolio Value: ${INITIAL_CAPITAL:,.2f}\n')

    # 5. Run Backtest
    results = cerebro.run()
    strat = results[0]

    final_value = cerebro.broker.getvalue()
    net_profit = final_value - INITIAL_CAPITAL
    return_pct = (net_profit / INITIAL_CAPITAL) * 100

    # 6. Extract Quantitative Analyzer Metrics
    sharpe_analysis = strat.analyzers.sharpe.get_analysis()
    sharpe_ratio = sharpe_analysis.get('sharperatio', None)
    sharpe_str = f"{sharpe_ratio:.3f}" if (sharpe_ratio is not None and not np.isnan(sharpe_ratio)) else "N/A"

    dd_analysis = strat.analyzers.drawdown.get_analysis()
    max_drawdown = dd_analysis.get('max', {}).get('drawdown', 0.0)
    max_dd_money = dd_analysis.get('max', {}).get('moneydown', 0.0)

    trade_analysis = strat.analyzers.trades.get_analysis()
    total_trades = trade_analysis.get('total', {}).get('total', 0)
    won_trades = trade_analysis.get('won', {}).get('total', 0)
    lost_trades = trade_analysis.get('lost', {}).get('total', 0)
    win_rate = (won_trades / total_trades * 100) if total_trades > 0 else 0.0

    # 7. Print Detailed Quantitative Performance Report
    print(f'\n{"="*50}')
    print(f'📊 === DETAILED HOURLY BACKTEST PERFORMANCE REPORT ===')
    print(f'{"="*50}')
    print(f'💰 Starting Capital:        ${INITIAL_CAPITAL:,.2f}')
    print(f'💰 Ending Portfolio Value:  ${final_value:,.2f}')
    print(f'📈 Cumulative Net Profit:   ${net_profit:+,.2f} ({return_pct:+.2f}%)')
    print(f'-'*50)
    print(f'📉 Max Drawdown (%):        {max_drawdown:.2f}%')
    print(f'📉 Max Drawdown ($):        ${max_dd_money:,.2f}')
    print(f'⚡ Sharpe Ratio:            {sharpe_str}')
    print(f'-'*50)
    print(f'📋 Total Completed Trades:  {total_trades}')
    print(f'✅ Winning Trades:          {won_trades}')
    print(f'❌ Losing Trades:           {lost_trades}')
    print(f'🎯 Win Rate:                {win_rate:.1f}%')
    print(f'💾 State Ledger Saved To:   {JSON_STATE_FILE}')
    print(f'{"="*50}\n')

if __name__ == '__main__':
    run_backtest()
