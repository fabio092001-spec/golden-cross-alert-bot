import os
import re
import json
import time
import logging
from pathlib import Path
from datetime import datetime, timezone

import requests
import pandas as pd
import yfinance as yf

LOG = logging.getLogger("golden-cross-bot")
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(message)s")

STATE_PATH = Path(os.getenv("STATE_PATH", "state.json"))
CONFIG_PATH = Path(os.getenv("CONFIG_PATH", "config.json"))

DEFAULT_CONFIG = {
    "universe": "all_us_listed",
    "max_tickers": 0,
    "batch_size": 80,
    "pause_seconds": 2,
    "history_period": "18mo",
    "interval": "1d",
    "distance_thresholds": [5.0, 3.0, 1.0],
    "rsi_period": 14,
    "volume_period": 20,
    "min_price": 1.0,
    "min_avg_volume": 100000,
    "exclude_etfs": True,
    "include_otc": False
}

NASDAQ_TRADED = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqtraded.txt"
OTHER_LISTED = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"
HEADERS = {"User-Agent": "Mozilla/5.0 GoldenCrossAlertBot/1.0"}

def load_config():
    cfg = DEFAULT_CONFIG.copy()
    if CONFIG_PATH.exists():
        cfg.update(json.loads(CONFIG_PATH.read_text()))
    return cfg

def clean_symbol(symbol):
    # Yahoo uses '-' for share classes; NasdaqTrader uses '/'.
    return str(symbol).strip().replace("/", "-").replace(".", "-")

def fetch_symbol_universe(cfg):
    symbols = set()
    for url, delimiter in [(NASDAQ_TRADED, "|"), (OTHER_LISTED, "|")]:
        response = requests.get(url, headers=HEADERS, timeout=30)
        response.raise_for_status()
        lines = response.text.splitlines()
        if not lines:
            continue
        header = lines[0].split(delimiter)
        for raw in lines[1:]:
            if not raw or raw.startswith("File Creation"):
                continue
            values = raw.split(delimiter)
            if len(values) != len(header):
                continue
            row = dict(zip(header, values))
            sym = row.get("NASDAQ Symbol") or row.get("ACT Symbol")
            if not sym or sym == "Symbol" or sym.startswith("$"):
                continue
            if row.get("Test Issue", "N") == "Y":
                continue
            if cfg.get("exclude_etfs", True) and row.get("ETF", "N") == "Y":
                continue
            if row.get("NextShares", "N") == "Y":
                continue
            if not cfg.get("include_otc", False) and sym.upper().endswith(("W", "WS", "U", "R")):
                # Best-effort exclusion of warrants, units and rights.
                continue
            symbols.add(clean_symbol(sym))
    result = sorted(symbols)
    max_tickers = int(cfg.get("max_tickers", 0) or 0)
    if max_tickers > 0 and len(result) > max_tickers:
        # Campionamento uniforme sull'elenco ordinato, evitando di prendere solo ticker A-B.
        if max_tickers == 1:
            result = [result[0]]
        else:
            positions = [round(i * (len(result) - 1) / (max_tickers - 1)) for i in range(max_tickers)]
            result = [result[i] for i in positions]
    return result

def calc_rsi(close, period=14):
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1/period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1/period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.where(avg_loss != 0)
    rsi = 100 - (100 / (1 + rs))
    return rsi.fillna(100).where(avg_loss == 0, rsi)

def calculate_indicators(df, cfg):
    if df is None or df.empty:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        return None
    required = {"Close", "Volume"}
    if not required.issubset(set(df.columns)):
        return None
    data = df.copy().dropna(subset=["Close"])
    if len(data) < 205:
        return None

    close = data["Close"].astype(float)
    volume = data["Volume"].astype(float)
    data["EMA50"] = close.ewm(span=50, adjust=False).mean()
    data["EMA200"] = close.ewm(span=200, adjust=False).mean()
    data["SMA200"] = close.rolling(200).mean()
    data["RSI"] = calc_rsi(close, int(cfg["rsi_period"]))
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    data["MACD"] = ema12 - ema26
    data["MACD_SIGNAL"] = data["MACD"].ewm(span=9, adjust=False).mean()
    data["VOL_AVG20"] = volume.rolling(int(cfg["volume_period"])).mean()
    data["EMA50_SLOPE5"] = (data["EMA50"] / data["EMA50"].shift(5) - 1) * 100
    data["EMA200_SLOPE20"] = (data["EMA200"] / data["EMA200"].shift(20) - 1) * 100

    latest = data.iloc[-1]
    previous = data.iloc[-2]
    if pd.isna(latest["EMA200"]) or pd.isna(latest["RSI"]) or pd.isna(latest["VOL_AVG20"]):
        return None
    price = float(latest["Close"])
    open_price = float(latest["Open"]) if "Open" in data.columns and pd.notna(latest["Open"]) else price
    day_low = float(latest["Low"]) if "Low" in data.columns and pd.notna(latest["Low"]) else price
    day_high = float(latest["High"]) if "High" in data.columns and pd.notna(latest["High"]) else price
    ema50 = float(latest["EMA50"])
    ema200 = float(latest["EMA200"])
    sma200 = float(latest["SMA200"])
    gap = (ema200 - ema50) / ema200 * 100  # positive = EMA50 still below EMA200
    cross_up = float(previous["EMA50"]) <= float(previous["EMA200"]) and ema50 > ema200
    volume_ratio = float(latest["Volume"] / latest["VOL_AVG20"]) if latest["VOL_AVG20"] else 0
    sma_distance_pct = (price / sma200 - 1) * 100 if sma200 else float("inf")
    sma_near_pct = float(cfg.get("sma200_near_pct", 1.0))
    sma_touch_tolerance_pct = float(cfg.get("sma200_touch_tolerance_pct", 0.3))
    # Il range della candela interseca la SMA200, con una tolleranza configurabile.
    sma_touch = (day_low <= sma200 * (1 + sma_touch_tolerance_pct / 100) and
                 day_high >= sma200 * (1 - sma_touch_tolerance_pct / 100))
    sma_bounce = sma_touch and price > sma200 and price > open_price
    return {
        "date": str(data.index[-1].date()),
        "price": price,
        "ema50": ema50,
        "ema200": ema200,
        "sma200": sma200,
        "sma200_distance_pct": sma_distance_pct,
        "sma200_near": abs(sma_distance_pct) <= sma_near_pct,
        "sma200_touch": sma_touch,
        "sma200_bounce": sma_bounce,
        "open": open_price,
        "day_low": day_low,
        "day_high": day_high,
        "gap_pct": gap,
        "rsi": float(latest["RSI"]),
        "macd": float(latest["MACD"]),
        "macd_signal": float(latest["MACD_SIGNAL"]),
        "volume": int(latest["Volume"]),
        "avg_volume20": float(latest["VOL_AVG20"]),
        "volume_ratio": volume_ratio,
        "ema50_slope5": float(latest["EMA50_SLOPE5"]),
        "ema200_slope20": float(latest["EMA200_SLOPE20"]),
        "above_ema200": price > ema200,
        "above_sma200": price > float(latest["SMA200"]),
        "cross_up": cross_up,
        "price_cross_ema200": float(previous["Close"]) <= float(previous["EMA200"]) and price > ema200,
        "price_cross_sma200": float(previous["Close"]) <= float(previous["SMA200"]) and price > float(latest["SMA200"]),
    }

def load_state():
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text())
        except Exception:
            LOG.exception("Impossibile leggere state.json; riparto con stato vuoto.")
    return {}

def save_state(state):
    STATE_PATH.write_text(json.dumps(state, indent=2, sort_keys=True))

def telegram_send(text):
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        raise RuntimeError("Mancano TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID nei secrets.")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    response = requests.post(url, json={
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": True
    }, timeout=30)
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API error: {payload}")

def fmt_money(value):
    return f"${value:,.2f}"

def build_message(symbol, m, event):
    macd_state = "rialzista" if m["macd"] > m["macd_signal"] else "non rialzista"
    vol = f"{m['volume_ratio']:.2f}x media 20g"
    return (
        f"{event}\n"
        f"Ticker: {symbol} | Data: {m['date']}\n"
        f"Prezzo: {fmt_money(m['price'])}\n"
        f"EMA50: {fmt_money(m['ema50'])} | EMA200: {fmt_money(m['ema200'])}\n"
        f"Distanza EMA50-EMA200: {m['gap_pct']:.2f}%\n"
        f"SMA200: {fmt_money(m['sma200'])} | distanza prezzo-SMA200: {m['sma200_distance_pct']:+.2f}%\n"
        f"RSI(14): {m['rsi']:.1f} | MACD: {macd_state}\n"
        f"Volume: {vol}\n"
        f"Pendenza EMA50 (5g): {m['ema50_slope5']:.2f}% | EMA200 (20g): {m['ema200_slope20']:.2f}%\n"
        f"Prezzo sopra EMA200: {'sì' if m['above_ema200'] else 'no'} | sopra SMA200: {'sì' if m['above_sma200'] else 'no'}\n"
        "Nota: segnale tecnico, non garanzia di rialzo."
    )

def event_for(symbol, m, state, thresholds):
    old = state.get(symbol, {})
    # Notify once when entering each distance band. Re-arm only if gap widens above threshold + 0.5%.
    if m["cross_up"] and not old.get("cross_confirmed_for_date") == m["date"]:
        return "cross", "✅ GOLDEN CROSS CONFERMATA"
    if m["price_cross_ema200"] and old.get("ema200_reclaim_date") != m["date"]:
        return "ema200_reclaim", "📈 PREZZO HA RECUPERATO LA EMA 200"
    if m["price_cross_sma200"] and old.get("sma200_reclaim_date") != m["date"]:
        return "sma200_reclaim", "📈 PREZZO HA RECUPERATO LA SMA 200"
    if m["sma200_touch"] and old.get("sma200_touch_armed", True):
        if m["sma200_bounce"]:
            return "sma200_touch", "📍 TEST SMA 200 – POSSIBILE RIMBALZO RIALZISTA"
        return "sma200_touch", "📍 PREZZO HA TESTATO LA SMA 200"
    if m["sma200_near"] and old.get("sma200_near_armed", True):
        side = "sopra" if m["sma200_distance_pct"] > 0 else "sotto"
        return "sma200_near", f"👀 PREZZO VICINO ALLA SMA 200 ({side})"
    if m["gap_pct"] <= 0:
        return None, None
    for threshold in sorted(thresholds, reverse=True):
        key = f"band_{int(threshold)}"
        armed = old.get(key, True)
        if m["gap_pct"] <= threshold and armed:
            return key, f"🔔 GOLDEN CROSS IN AVVICINAMENTO – soglia {threshold:.0f}%"
    return None, None

def update_arming(symbol, m, state, thresholds, cfg):
    old = state.setdefault(symbol, {})
    for threshold in thresholds:
        key = f"band_{int(threshold)}"
        if m["gap_pct"] > threshold + 0.5:
            old[key] = True
        elif key not in old:
            old[key] = True
    if m["cross_up"]:
        old["cross_confirmed_for_date"] = m["date"]
    # Riattiva gli alert SMA solo dopo che il prezzo si è allontanato dalla media.
    sma_rearm_pct = float(cfg.get("sma200_rearm_pct", 1.5))
    if not m["sma200_touch"] and abs(m["sma200_distance_pct"]) > sma_rearm_pct:
        old["sma200_touch_armed"] = True
    if abs(m["sma200_distance_pct"]) > sma_rearm_pct:
        old["sma200_near_armed"] = True
    old["last_date"] = m["date"]
    old["last_gap_pct"] = m["gap_pct"]

def download_batch(symbols, period, interval):
    # yfinance may return MultiIndex columns for batches; handle each ticker separately below.
    try:
        raw = yf.download(
            tickers=" ".join(symbols), period=period, interval=interval,
            group_by="ticker", auto_adjust=True, progress=False,
            threads=True, timeout=45
        )
        return raw
    except Exception:
        LOG.exception("Errore download batch.")
        return pd.DataFrame()

def get_symbol_frame(raw, symbol, batch_size):
    if raw is None or raw.empty:
        return pd.DataFrame()
    if isinstance(raw.columns, pd.MultiIndex):
        if symbol not in raw.columns.get_level_values(0):
            return pd.DataFrame()
        frame = raw[symbol].copy()
    else:
        frame = raw.copy()
    return frame.dropna(how="all")

def main():
    cfg = load_config()
    symbols = fetch_symbol_universe(cfg)
    LOG.info("Ticker caricati: %d", len(symbols))
    state = load_state()
    thresholds = [float(x) for x in cfg["distance_thresholds"]]
    batch_size = int(cfg["batch_size"])
    processed = 0
    alerts = 0
    failures = 0

    for start in range(0, len(symbols), batch_size):
        batch = symbols[start:start + batch_size]
        raw = download_batch(batch, cfg["history_period"], cfg["interval"])
        for symbol in batch:
            try:
                frame = get_symbol_frame(raw, symbol, len(batch))
                metrics = calculate_indicators(frame, cfg)
                if metrics is None:
                    failures += 1
                    continue
                # Liquidity filters reduce noisy/illiquid microcaps; set to 0 to disable.
                if metrics["price"] < float(cfg["min_price"]) or metrics["avg_volume20"] < float(cfg["min_avg_volume"]):
                    update_arming(symbol, metrics, state, thresholds, cfg)
                    processed += 1
                    continue
                event_key, event_text = event_for(symbol, metrics, state, thresholds)
                if event_key:
                    telegram_send(build_message(symbol, metrics, event_text))
                    alerts += 1
                    if event_key == "cross":
                        state.setdefault(symbol, {})["cross_confirmed_for_date"] = metrics["date"]
                    elif event_key == "ema200_reclaim":
                        state.setdefault(symbol, {})["ema200_reclaim_date"] = metrics["date"]
                    elif event_key == "sma200_reclaim":
                        state.setdefault(symbol, {})["sma200_reclaim_date"] = metrics["date"]
                        state.setdefault(symbol, {})["sma200_touch_armed"] = False
                        state.setdefault(symbol, {})["sma200_near_armed"] = False
                    elif event_key == "sma200_touch":
                        state.setdefault(symbol, {})["sma200_touch_armed"] = False
                        state.setdefault(symbol, {})["sma200_near_armed"] = False
                    elif event_key == "sma200_near":
                        state.setdefault(symbol, {})["sma200_near_armed"] = False
                    else:
                        state.setdefault(symbol, {})[event_key] = False
                update_arming(symbol, metrics, state, thresholds, cfg)
                processed += 1
            except Exception:
                failures += 1
                LOG.exception("Errore ticker %s", symbol)
        save_state(state)
        time.sleep(float(cfg["pause_seconds"]))

    save_state(state)
    LOG.info("Completato. processati=%d alert=%d errori/senza dati=%d", processed, alerts, failures)

if __name__ == "__main__":
    main()
