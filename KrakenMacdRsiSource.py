import datetime
import json
import os
from pathlib import Path
from dotenv import load_dotenv
import pandas as pd
import requests

KRAKEN_REST_URL = "https://api.kraken.com/0/public"
PROJECT_ROOT = Path(__file__).resolve().parent
DB_FOLDER = PROJECT_ROOT / "db_data"
PAPER_LEDGER_FILE = DB_FOLDER / "paper_trades_eth.json"

load_dotenv(PROJECT_ROOT / ".env")


def is_paper_mode() -> bool:
    return os.getenv("KRAKEN_PAPER_MODE", "true").strip().lower() in ("1", "true", "yes")


def fetch_kraken_ohlc(pair: str = "ETHUSD", interval: int = 1440) -> pd.DataFrame:
    """Fetch OHLCV candles from Kraken public REST API (interval in minutes; 1440 = 1 day)."""
    resp = requests.get(
        f"{KRAKEN_REST_URL}/OHLC",
        params={"pair": pair, "interval": interval},
        timeout=15,
    )
    resp.raise_for_status()
    payload = resp.json()

    if payload.get("error"):
        raise RuntimeError(f"Kraken API error: {payload['error']}")

    result = payload.get("result", {})
    series_key = next((k for k in result.keys() if k != "last"), None)
    if not series_key:
        raise RuntimeError("No OHLC series returned by Kraken")

    # Kraken OHLC rows: [time, open, high, low, close, vwap, volume, count]
    rows = result[series_key]
    df = pd.DataFrame(
        rows,
        columns=["time", "Open", "High", "Low", "Close", "vwap", "Volume", "count"],
    )
    df["datetime"] = pd.to_datetime(df["time"], unit="s", utc=True).dt.tz_convert(None)
    df = df.set_index("datetime").sort_index()

    for col in ("Open", "High", "Low", "Close", "Volume"):
        df[col] = pd.to_numeric(df[col], errors="coerce")

    return df[["Open", "High", "Low", "Close", "Volume"]].dropna()


def compute_wilder_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Calculate Wilder's smoothed RSI (alpha = 1 / period)."""
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)

    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False).mean()

    rs = avg_gain / avg_loss.replace(0.0, float("nan"))
    rsi = 100.0 - (100.0 / (1.0 + rs))
    rsi = rsi.where(avg_loss != 0.0, 100.0)
    rsi = rsi.where((avg_gain != 0.0) | (avg_loss != 0.0), 50.0)
    return rsi


def compute_macd(
    close: pd.Series,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> pd.DataFrame:
    """Calculate MACD line, signal line, and histogram from a close-price series."""
    ema_fast = close.ewm(span=fast, adjust=False).mean()
    ema_slow = close.ewm(span=slow, adjust=False).mean()
    macd_line = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=signal, adjust=False).mean()
    histogram = macd_line - signal_line
    return pd.DataFrame(
        {
            "Close": close,
            "macd": macd_line,
            "signal": signal_line,
            "histogram": histogram,
        },
        index=close.index,
    )


def compute_indicators(
    close: pd.Series,
    rsi_period: int = 14,
    macd_fast: int = 12,
    macd_slow: int = 26,
    macd_signal: int = 9,
) -> pd.DataFrame:
    """Return combined Close, Wilder RSI, and MACD columns aligned by timestamp."""
    macd_df = compute_macd(close, fast=macd_fast, slow=macd_slow, signal=macd_signal)
    macd_df["rsi"] = compute_wilder_rsi(close, period=rsi_period)
    return macd_df[["Close", "rsi", "macd", "signal", "histogram"]]


def detect_latest_crossover(macd_df: pd.DataFrame) -> str:
    """Inspect the prior two bars to report a bullish, bearish, or neutral MACD histogram state."""
    if len(macd_df) < 3:
        return "INSUFFICIENT_DATA"

    def sign(val: float) -> int:
        if val > 0:
            return 1
        if val < 0:
            return -1
        return 0

    prev2 = sign(float(macd_df["histogram"].iloc[-3]))
    prev1 = sign(float(macd_df["histogram"].iloc[-2]))

    if (prev2 == -1 and prev1 in (0, 1)) or (prev2 == 0 and prev1 == 1):
        return "BULLISH_CROSS_UP"
    if (prev2 == 1 and prev1 in (0, -1)) or (prev2 == 0 and prev1 == -1):
        return "BEARISH_CROSS_DOWN"
    return "NO_CROSSOVER"


def record_paper_trade(
    action: str,
    price: float,
    volume: float,
    fee_rate: float = 0.0012,
    rsi: float | None = None,
    macd_hist: float | None = None,
) -> dict:
    """Persist a simulated paper trade locally when KRAKEN_PAPER_MODE is enabled."""
    if not is_paper_mode():
        raise RuntimeError("Live order path blocked: set KRAKEN_PAPER_MODE=true for paper trading.")

    PAPER_LEDGER_FILE.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "timestamp": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "PAPER",
        "action": action.upper(),
        "price": float(price),
        "volume": float(volume),
        "fee": float(price * volume * fee_rate),
    }
    if rsi is not None:
        entry["rsi"] = float(rsi)
    if macd_hist is not None:
        entry["macd_hist"] = float(macd_hist)

    records = []
    if PAPER_LEDGER_FILE.exists():
        try:
            records = json.loads(PAPER_LEDGER_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            records = []

    records.append(entry)
    PAPER_LEDGER_FILE.write_text(json.dumps(records, indent=4), encoding="utf-8")
    return entry


if __name__ == "__main__":
    pair = os.getenv("KRAKEN_PAIR", "ETHUSD")
    interval = int(os.getenv("KRAKEN_INTERVAL", "1440"))
    rsi_period = int(os.getenv("RSI_PERIOD", "14"))

    print(f"Paper mode enabled: {is_paper_mode()}")
    print(f"Fetching Kraken OHLCV data for {pair} (interval={interval}m)...")

    ohlc_df = fetch_kraken_ohlc(pair=pair, interval=interval)
    indicators_df = compute_indicators(ohlc_df["Close"], rsi_period=rsi_period)
    signal_state = detect_latest_crossover(indicators_df)
    latest_rsi = float(indicators_df["rsi"].iloc[-1])

    print(f"Rows fetched: {len(ohlc_df)}")
    print(f"Date range: {ohlc_df.index.min()} -> {ohlc_df.index.max()}")
    print("\nLatest 5 OHLCV bars:")
    print(ohlc_df.tail(5))
    print(f"\nLatest 5 RSI ({rsi_period}) & MACD (12, 26, 9) readings:")
    print(indicators_df.tail(5))
    print(f"\nLatest RSI: {latest_rsi:.2f} | Latest confirmed bar signal: {signal_state}")
