import ccxt, time, requests, numpy as np, pandas as pd
import pandas_ta as ta
from datetime import datetime, timezone, timedelta
from scipy.signal import argrelextrema

# ================= إعدادات تلغرام (تم إدخال بياناتك) =================
TELEGRAM_TOKEN = "8994039921:AAE31s9TGdXONwFb4PxO_ioHzrHGNP0zdIw"
CHAT_ID = "6581115505"
# ====================================================================

# الأزواج المطلوبة
SYMBOLS = ['XAU/USD', 'BTC/USD', 'XAG/USD']

# الفريمات المطلوبة
TIMEFRAMES = ['1m', '5m', '15m', '30m', '1h', '4h', '1d']

# عدد الشموع المسترجعة لكل فريم
LIMITS = {
    '1m': 150,
    '5m': 100,
    '15m': 100,
    '30m': 80,
    '1h': 70,
    '4h': 50,
    '1d': 50,
}

# الفلاتر (يمكنك تعديلها لاحقاً)
USE_EMA          = True
USE_RSI          = True
USE_VOLUME       = False
USE_STRICT_TREND = True
USE_STRICT_ZONES = True
USE_SESSION      = True
SESSION_START    = "08:00"   # UTC
SESSION_END      = "22:00"
EMA_PERIOD       = 200
RSI_PERIOD       = 14
ATR_PERIOD       = 14

# بدء الاتصال بمنصة Kraken (مجاني تماماً)
exchange = ccxt.kraken()

# حالة خاصة بكل زوج + فريم
state = {}

def send_telegram(text):
    url = f'https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage'
    try:
        requests.post(url, data={'chat_id': CHAT_ID, 'text': text}, timeout=10)
    except Exception as e:
        print(f"خطأ في الإرسال: {e}")

def in_session():
    if not USE_SESSION:
        return True
    now = datetime.now(timezone.utc)
    start = datetime.strptime(SESSION_START, "%H:%M").time()
    end = datetime.strptime(SESSION_END, "%H:%M").time()
    return start <= now.time() <= end

def detect_swings(high, low, order=5):
    local_highs = argrelextrema(high, np.greater_equal, order=order)[0]
    local_lows = argrelextrema(low, np.less_equal, order=order)[0]
    return local_highs, local_lows

def analyze_pair_timeframe(symbol, tf):
    if tf not in LIMITS:
        return []
    limit = LIMITS[tf]

    ohlcv = exchange.fetch_ohlcv(symbol, tf, limit=limit)
    df = pd.DataFrame(ohlcv, columns=['time', 'open', 'high', 'low', 'close', 'volume'])
    times = df['time'].values
    high = df['high'].values
    low = df['low'].values
    close = df['close'].values
    volume = df['volume'].values

    ema200 = ta.ema(close, length=EMA_PERIOD)[-1] if USE_EMA else 0
    rsi_val = ta.rsi(close, length=RSI_PERIOD)[-1] if USE_RSI else 50
    atr = ta.atr(high, low, close, length=ATR_PERIOD)[-1]
    avg_vol = ta.sma(volume, length=20)[-1] if len(volume) >= 20 else volume.mean()
    vol_spike = volume[-1] > avg_vol * 1.5
    tr = np.maximum(high[-1] - low[-1], np.abs(high[-1] - close[-2]), np.abs(low[-1] - close[-2])) if len(close) > 1 else high[-1]-low[-1]
    is_news_spike = tr > atr * 3.0

    swing_len = max(10, int(limit * 0.4))
    top = np.max(high[-swing_len:])
    bottom = np.min(low[-swing_len:])
    eq_level = (top + bottom) / 2
    discount = close[-1] <= eq_level
    premium = close[-1] >= eq_level

    key = (symbol, tf)
    s = state.setdefault(key, {
        'order_blocks_bull': [],
        'order_blocks_bear': [],
        'last_swing_high': None,
        'last_swing_low': None
    })

    high_idx, low_idx = detect_swings(high, low, order=3)
    if len(high_idx) > 0:
        s['last_swing_high'] = high[high_idx[-1]]
    if len(low_idx) > 0:
        s['last_swing_low'] = low[low_idx[-1]]

    if len(close) > swing_len and close[-1] > top:
        s['order_blocks_bull'].append({'high': top, 'low': np.min(low[-5:]), 'time': times[-1]})
    if len(close) > swing_len and close[-1] < bottom:
        s['order_blocks_bear'].append({'high': np.max(high[-5:]), 'low': bottom, 'time': times[-1]})

    s['order_blocks_bull'] = [ob for ob in s['order_blocks_bull'] if ob['low'] < close[-1]]
    s['order_blocks_bear'] = [ob for ob in s['order_blocks_bear'] if ob['high'] > close[-1]]

    trend_ok_buy = (s['last_swing_high'] and s['last_swing_low'] and s['last_swing_high'] > s['last_swing_low']) if USE_STRICT_TREND else True
    trend_ok_sell = (s['last_swing_high'] and s['last_swing_low'] and s['last_swing_high'] < s['last_swing_low']) if USE_STRICT_TREND else True
    rsi_ok_buy = rsi_val >= 50
    rsi_ok_sell = rsi_val <= 50
    ema_ok_buy = close[-1] > ema200
    ema_ok_sell = close[-1] < ema200
    volume_ok = vol_spike if USE_VOLUME else True
    news_ok = not is_news_spike

    signals = []

    for ob in s['order_blocks_bull']:
        if low[-1] <= ob['high'] and close[-1] > ob['high']:
            if discount or not USE_STRICT_ZONES:
                if trend_ok_buy and ema_ok_buy and rsi_ok_buy and news_ok and volume_ok:
                    sl = min(low[-1], ob['low']) - atr * 1.5
                    risk = close[-1] - sl
                    tp1 = close[-1] + risk * 1.5
                    tp2 = close[-1] + risk * 3.0
                    signals.append(('BUY', close[-1], sl, tp1, tp2))
                    break

    for ob in s['order_blocks_bear']:
        if high[-1] >= ob['low'] and close[-1] < ob['low']:
            if premium or not USE_STRICT_ZONES:
                if trend_ok_sell and ema_ok_sell and rsi_ok_sell and news_ok and volume_ok:
                    sl = max(high[-1], ob['high']) + atr * 1.5
                    risk = sl - close[-1]
                    tp1 = close[-1] - risk * 1.5
                    tp2 = close[-1] - risk * 3.0
                    signals.append(('SELL', close[-1], sl, tp1, tp2))
                    break

    return signals

print("بدء مراقبة جميع الأزواج والفريمات...")
while True:
    try:
        if not in_session():
            print("خارج الجلسة، انتظار...")
            time.sleep(60)
            continue

        for sym in SYMBOLS:
            for tf in TIMEFRAMES:
                try:
                    sigs = analyze_pair_timeframe(sym, tf)
                    for sig in sigs:
                        direction, entry, sl, tp1, tp2 = sig
                        if direction == 'BUY':
                            msg = f"🟢 إشارة شراء Sniper\nالزوج: {sym}\nالإطار: {tf}\nالسعر: {entry:.2f}\nوقف: {sl:.2f}\nهدف1: {tp1:.2f}\nهدف2: {tp2:.2f}"
                        else:
                            msg = f"🔴 إشارة بيع Sniper\nالزوج: {sym}\nالإطار: {tf}\nالسعر: {entry:.2f}\nوقف: {sl:.2f}\nهدف1: {tp1:.2f}\nهدف2: {tp2:.2f}"
                        send_telegram(msg)
                        print(msg)
                except Exception as e:
                    print(f"خطأ أثناء معالجة {sym} {tf}: {e}")

        time.sleep(90)

    except Exception as e:
        print(f"خطأ رئيسي: {e}")
        time.sleep(120)