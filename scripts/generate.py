#!/usr/bin/env python3
"""
VP V3.1 Data Generator — Resilient multi-source BTC Volume Profile Sentinel.
Computes 168h Value Area (POC/VAH/VAL), HVN/LVN, ADX(14), developing POC,
spot/perp order-flow metrics, 6-verdict scoring, and verdict-matched setups.
"""
import argparse
import json
import os
import tempfile
import time
import urllib.request
from datetime import datetime, timezone

BIN_STEP = 50
NOISE_BUFFER = 50  # $50 or 0.05% of price — whichever larger
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUTPUT = os.path.join(REPO_ROOT, "data", "vp_card.json")
STATE_FILE = os.path.join(tempfile.gettempdir(), "vp_sentinel_state.json")

SPOT_BASE_URLS = [
    ("https://data-api.binance.vision", "binance_vision"),
    ("https://api.binance.com", "binance_spot"),
]


def fetch(url, timeout=15):
    """Fetch JSON from a URL with a standard User-Agent header."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


# ── DATA FETCHING ──────────────────────────────────


def fetch_klines(limit=168):
    """Fetch 1h BTCUSDT spot klines with fallback across Binance endpoints."""
    last_err = None
    for base_url, source_label in SPOT_BASE_URLS:
        try:
            url = f"{base_url}/api/v3/klines?symbol=BTCUSDT&interval=1h&limit={limit}"
            klines = fetch(url, timeout=10)
            if isinstance(klines, list) and klines:
                return klines, source_label
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"All spot kline endpoints failed: {last_err}")


def get_btc_price(klines=None):
    """Fetch latest BTCUSDT spot price, falling back to last kline close."""
    for base_url, _ in SPOT_BASE_URLS:
        try:
            data = fetch(f"{base_url}/api/v3/ticker/price?symbol=BTCUSDT", timeout=6)
            return float(data["price"])
        except Exception:
            continue
    if klines:
        return float(klines[-1][4])
    return None


def fetch_spot_metrics(klines):
    """Compute 24h spot volume and taker buy/sell delta from spot klines."""
    recent = klines[-24:] if len(klines) >= 24 else klines
    buy_vol = sum(float(k[9]) for k in recent)
    total_vol = sum(float(k[5]) for k in recent)
    sell_vol = max(0.0, total_vol - buy_vol)
    spot_delta_pct = round((buy_vol - sell_vol) / max(total_vol, 1e-6) * 100, 2)

    spot_24h_vol = total_vol
    spot_quote_vol = sum(float(k[7]) for k in recent)
    for base_url, _ in SPOT_BASE_URLS:
        try:
            ticker = fetch(f"{base_url}/api/v3/ticker/24hr?symbol=BTCUSDT", timeout=6)
            spot_24h_vol = float(ticker["volume"])
            spot_quote_vol = float(ticker["quoteVolume"])
            break
        except Exception:
            continue

    return {
        "spot_delta_pct": spot_delta_pct,
        "spot_buy_vol": round(buy_vol),
        "spot_sell_vol": round(sell_vol),
        "spot_24h_vol": round(spot_24h_vol),
        "spot_quote_vol": round(spot_quote_vol),
        "spot_ok": True,
    }


def _fetch_binance_perp_metrics():
    """Fetch BTCUSDT perpetual futures metrics from Binance FAPI."""
    taker = fetch(
        "https://fapi.binance.com/futures/data/takerlongshortRatio?symbol=BTCUSDT&period=1h&limit=24",
        timeout=6,
    )
    buy_vol = sum(float(t["buyVol"]) for t in taker)
    sell_vol = sum(float(t["sellVol"]) for t in taker)
    total_vol = buy_vol + sell_vol
    perp_delta_pct = round((buy_vol - sell_vol) / max(total_vol, 1e-6) * 100, 2)

    oi = fetch("https://fapi.binance.com/fapi/v1/openInterest?symbol=BTCUSDT", timeout=6)
    oi_current = float(oi["openInterest"])

    oi_hist = fetch(
        "https://fapi.binance.com/futures/data/openInterestHist?symbol=BTCUSDT&period=1h&limit=2",
        timeout=6,
    )
    if len(oi_hist) >= 2:
        oi_1h_ago = float(oi_hist[0]["sumOpenInterest"])
        oi_change_pct = round((oi_current - oi_1h_ago) / max(oi_1h_ago, 1e-6) * 100, 2)
    else:
        oi_change_pct = 0.0

    prem = fetch("https://fapi.binance.com/fapi/v1/premiumIndex?symbol=BTCUSDT", timeout=6)
    funding_rate = float(prem["lastFundingRate"])
    mark_price = float(prem["markPrice"])

    ticker = fetch("https://fapi.binance.com/fapi/v1/ticker/24hr?symbol=BTCUSDT", timeout=6)
    perp_24h_vol = float(ticker["volume"])

    return {
        "perp_delta_pct": perp_delta_pct,
        "perp_buy_vol": round(buy_vol),
        "perp_sell_vol": round(sell_vol),
        "oi_current": round(oi_current),
        "oi_change_pct": oi_change_pct,
        "funding_rate": round(funding_rate * 100, 4),
        "mark_price": round(mark_price),
        "perp_24h_vol": round(perp_24h_vol),
        "perp_ok": True,
        "perp_source": "binance_fapi",
    }


def _fetch_okx_perp_metrics():
    """Fallback perpetual futures metrics from OKX BTC-USDT-SWAP."""
    # OKX Rubik taker-volume rows are [ts, sellVol, buyVol]
    taker_resp = fetch(
        "https://www.okx.com/api/v5/rubik/stat/taker-volume?ccy=BTC&instType=CONTRACTS&period=1H",
        timeout=8,
    )
    taker_rows = taker_resp.get("data", [])[:24]
    if not taker_rows:
        raise ValueError("OKX taker-volume returned empty data")
    sell_vol = sum(float(row[1]) for row in taker_rows)
    buy_vol = sum(float(row[2]) for row in taker_rows)
    total_vol = buy_vol + sell_vol
    perp_delta_pct = round((buy_vol - sell_vol) / max(total_vol, 1e-6) * 100, 2)

    oi_resp = fetch(
        "https://www.okx.com/api/v5/public/open-interest?instType=SWAP&instId=BTC-USDT-SWAP",
        timeout=8,
    )
    oi_current = float(oi_resp["data"][0]["oiCcy"])

    oi_hist_resp = fetch(
        "https://www.okx.com/api/v5/rubik/stat/contracts/open-interest-volume?ccy=BTC&period=1H",
        timeout=8,
    )
    oi_hist = oi_hist_resp.get("data", [])
    if len(oi_hist) >= 2:
        oi0 = float(oi_hist[0][1])
        oi1 = float(oi_hist[1][1])
        oi_change_pct = round((oi0 - oi1) / max(oi1, 1e-6) * 100, 2)
    else:
        oi_change_pct = 0.0

    fund_resp = fetch(
        "https://www.okx.com/api/v5/public/funding-rate?instId=BTC-USDT-SWAP",
        timeout=8,
    )
    funding_rate = float(fund_resp["data"][0]["fundingRate"])

    mark_resp = fetch(
        "https://www.okx.com/api/v5/public/mark-price?instType=SWAP&instId=BTC-USDT-SWAP",
        timeout=8,
    )
    mark_price = float(mark_resp["data"][0]["markPx"])

    ticker_resp = fetch(
        "https://www.okx.com/api/v5/market/ticker?instId=BTC-USDT-SWAP",
        timeout=8,
    )
    perp_24h_vol = float(ticker_resp["data"][0]["volCcy24h"])

    return {
        "perp_delta_pct": perp_delta_pct,
        "perp_buy_vol": round(buy_vol),
        "perp_sell_vol": round(sell_vol),
        "oi_current": round(oi_current),
        "oi_change_pct": oi_change_pct,
        "funding_rate": round(funding_rate * 100, 4),
        "mark_price": round(mark_price),
        "perp_24h_vol": round(perp_24h_vol),
        "perp_ok": True,
        "perp_source": "okx_swap",
    }


def fetch_perp_metrics():
    """Fetch perpetual futures metrics with Binance -> OKX fallback."""
    try:
        return _fetch_binance_perp_metrics()
    except Exception as binance_err:
        print(f"  ⚠ Binance FAPI failed ({binance_err}), trying OKX swap...")
        try:
            return _fetch_okx_perp_metrics()
        except Exception as okx_err:
            print(f"  ⚠ OKX swap fallback failed ({okx_err})")
            return {
                "perp_delta_pct": None,
                "perp_buy_vol": None,
                "perp_sell_vol": None,
                "oi_current": None,
                "oi_change_pct": None,
                "funding_rate": None,
                "mark_price": None,
                "perp_24h_vol": None,
                "perp_ok": False,
                "perp_source": "unavailable",
            }


# ── VOLUME PROFILE & INDICATORS ────────────────────


def build_bins(klines):
    """Distribute each candle's volume uniformly across $50 price bins."""
    bins = {}
    for k in klines:
        high, low, vol = float(k[2]), float(k[3]), float(k[5])
        lo_bin = int(low // BIN_STEP) * BIN_STEP
        hi_bin = int(high // BIN_STEP) * BIN_STEP
        if hi_bin <= lo_bin:
            bins[lo_bin] = bins.get(lo_bin, 0.0) + vol
        else:
            n_bins = (hi_bin - lo_bin) // BIN_STEP + 1
            vol_per_bin = vol / n_bins
            for lvl in range(lo_bin, hi_bin + BIN_STEP, BIN_STEP):
                bins[lvl] = bins.get(lvl, 0.0) + vol_per_bin
    return bins


def compute_va(bins, total_vol):
    """Compute POC and 70% Value Area (VAL, VAH) expanding from POC."""
    sorted_prices = sorted(bins.keys())
    sorted_by_vol = sorted(bins.items(), key=lambda x: x[1], reverse=True)
    poc = sorted_by_vol[0][0]

    va_target = total_vol * 0.7
    va_vol = bins[poc]
    va_low, va_high = poc, poc
    poc_idx = sorted_prices.index(poc)
    lo_i, hi_i = poc_idx, poc_idx

    while va_vol < va_target:
        expand_lo = bins.get(sorted_prices[lo_i - 1], 0) if lo_i > 0 else 0
        expand_hi = bins.get(sorted_prices[hi_i + 1], 0) if hi_i < len(sorted_prices) - 1 else 0
        if expand_lo == 0 and expand_hi == 0:
            break
        if expand_lo >= expand_hi:
            lo_i -= 1
            va_low = sorted_prices[lo_i]
            va_vol += expand_lo
        else:
            hi_i += 1
            va_high = sorted_prices[hi_i]
            va_vol += expand_hi

    if va_low > va_high:
        va_low, va_high = va_high, va_low
    return poc, va_low, va_high


def select_hvn_lvn(bins, poc):
    """Identify High Volume Nodes and interior Low Volume Nodes."""
    if not bins:
        return [], []
    max_vol = max(bins.values())
    non_poc = [(p, v) for p, v in bins.items() if p != poc]
    non_poc_desc = sorted(non_poc, key=lambda x: x[1], reverse=True)

    hvn_threshold = max_vol * 0.65
    hvn_candidates = [item for item in non_poc_desc if item[1] >= hvn_threshold][:5]
    if not hvn_candidates:
        hvn_candidates = non_poc_desc[:3]
    hvns = [{"price": p, "volume": round(v)} for p, v in hvn_candidates]

    min_p, max_p = min(bins.keys()), max(bins.keys())
    interior_pos = sorted(
        [(p, v) for p, v in bins.items() if min_p + BIN_STEP <= p <= max_p - BIN_STEP and v > 0],
        key=lambda x: x[1],
    )
    if interior_pos:
        q25_idx = max(0, (len(interior_pos) - 1) // 4)
        q25_val = interior_pos[q25_idx][1]
        lvn_candidates = [item for item in interior_pos if item[1] <= q25_val][:5]
        if not lvn_candidates:
            lvn_candidates = interior_pos[:3]
    else:
        lvn_candidates = []
    lvns = [{"price": p, "volume": round(v)} for p, v in lvn_candidates]
    return hvns, lvns


def classify_bin_types(bins, poc, vah, val, hvns, lvns):
    """Tag each price bin for histogram coloring."""
    hvn_prices = {h["price"] for h in hvns}
    lvn_prices = {l["price"] for l in lvns}
    result = []
    for price in sorted(bins.keys()):
        vol = round(bins[price])
        if price == poc:
            btype = "poc"
        elif price == vah:
            btype = "vah"
        elif price == val:
            btype = "val"
        elif price in hvn_prices:
            btype = "hvn"
        elif price in lvn_prices:
            btype = "lvn"
        else:
            btype = "normal"
        result.append({"price": price, "volume": vol, "type": btype})
    return result


def count_touches(klines, vah, val):
    """Count hourly candles whose high-low range touched VAH or VAL."""
    vah_t, val_t = 0, 0
    for k in klines:
        high, low = float(k[2]), float(k[3])
        if low <= vah <= high:
            vah_t += 1
        if low <= val <= high:
            val_t += 1
    return vah_t, val_t


def compute_adx(klines, period=14):
    """Compute Wilder-smoothed ADX(period) on closed hourly candles."""
    closed = klines[:-1] if len(klines) > 1 else klines
    if len(closed) < period * 2 + 1:
        return 0.0

    trs, plus_dms, minus_dms = [], [], []
    for i in range(1, len(closed)):
        high = float(closed[i][2])
        low = float(closed[i][3])
        prev_high = float(closed[i - 1][2])
        prev_low = float(closed[i - 1][3])
        prev_close = float(closed[i - 1][4])

        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        up_move = high - prev_high
        down_move = prev_low - low
        plus_dm = up_move if (up_move > down_move and up_move > 0) else 0.0
        minus_dm = down_move if (down_move > up_move and down_move > 0) else 0.0

        trs.append(tr)
        plus_dms.append(plus_dm)
        minus_dms.append(minus_dm)

    if len(trs) < period * 2:
        return 0.0

    sm_tr = sum(trs[:period])
    sm_plus = sum(plus_dms[:period])
    sm_minus = sum(minus_dms[:period])

    dx_list = []
    for i in range(period, len(trs)):
        sm_tr = sm_tr - (sm_tr / period) + trs[i]
        sm_plus = sm_plus - (sm_plus / period) + plus_dms[i]
        sm_minus = sm_minus - (sm_minus / period) + minus_dms[i]

        if sm_tr <= 0:
            dx_list.append(0.0)
            continue
        plus_di = 100.0 * (sm_plus / sm_tr)
        minus_di = 100.0 * (sm_minus / sm_tr)
        denom = plus_di + minus_di
        dx = 100.0 * abs(plus_di - minus_di) / denom if denom > 0 else 0.0
        dx_list.append(dx)

    if len(dx_list) < period:
        return 0.0

    adx = sum(dx_list[:period]) / period
    for dx in dx_list[period:]:
        adx = ((adx * (period - 1)) + dx) / period
    return round(adx, 1)


def compute_close_stats(klines, vah, val, price=None):
    """
    Analyze confirmed closed hourly candles outside VA and recent 6h excursions.
    Excludes the currently forming candle from confirmed close counts.
    """
    closed = klines[:-1] if len(klines) > 1 else klines
    closes = [float(k[4]) for k in closed]

    closes_above_vah = 0
    for c in reversed(closes):
        if c > vah:
            closes_above_vah += 1
        else:
            break

    closes_below_val = 0
    for c in reversed(closes):
        if c < val:
            closes_below_val += 1
        else:
            break

    last_5 = closes[-5:]
    closes_above_last_5 = sum(1 for c in last_5 if c > vah)
    closes_below_last_5 = sum(1 for c in last_5 if c < val)

    ref_price = price if price is not None else float(klines[-1][4])
    buffer = max(NOISE_BUFFER, ref_price * 0.0005)
    recent = klines[-6:] if len(klines) >= 6 else klines

    last_excursion = None
    for k in reversed(recent):
        above = float(k[2]) > vah + buffer
        below = float(k[3]) < val - buffer
        if above and below:
            last_excursion = "BOTH"
            break
        if above:
            last_excursion = "ABOVE"
            break
        if below:
            last_excursion = "BELOW"
            break

    return {
        "closes_above_vah": closes_above_vah,
        "closes_below_val": closes_below_val,
        "closes_above_last_5": closes_above_last_5,
        "closes_below_last_5": closes_below_last_5,
        "consecutive_closes_outside_va": max(closes_above_vah, closes_below_val),
        "last_excursion": last_excursion,
        "excursion_high": max(float(k[2]) for k in recent),
        "excursion_low": min(float(k[3]) for k in recent),
    }


def get_session(now=None):
    """Return active trading session label in UTC (LONDON / NY / ASIA / WEEKEND)."""
    now = now or datetime.now(timezone.utc)
    if now.weekday() >= 5:
        return "WEEKEND"
    hour = now.hour
    if 7 <= hour < 13:
        return "LONDON"
    if 13 <= hour < 21:
        return "NY"
    return "ASIA"


def detect_shape(bins, poc, vah, val, verdict):
    """Classify the Volume Profile distribution as B (bimodal), P, b, or D."""
    sorted_prices = sorted(bins.keys())
    if len(sorted_prices) >= 5:
        max_vol = max(bins.values())
        peaks = []
        for idx in range(1, len(sorted_prices) - 1):
            p_prev, p_cur, p_next = sorted_prices[idx - 1], sorted_prices[idx], sorted_prices[idx + 1]
            v_cur = bins[p_cur]
            if v_cur > bins[p_prev] and v_cur > bins[p_next] and v_cur >= max_vol * 0.45:
                peaks.append((idx, p_cur, v_cur))

        for i in range(len(peaks)):
            for j in range(i + 1, len(peaks)):
                idx1, p1, v1 = peaks[i]
                idx2, p2, v2 = peaks[j]
                if (p2 - p1) >= 4 * BIN_STEP and idx2 - idx1 >= 2:
                    valley = min(bins[sorted_prices[k]] for k in range(idx1 + 1, idx2))
                    if valley < 0.40 * min(v1, v2):
                        return "B"

    verdict_name = verdict.get("verdict")
    bias = verdict.get("bias")
    min_p, max_p = sorted_prices[0], sorted_prices[-1]
    span = max(max_p - min_p, 1)
    poc_pos = (poc - min_p) / span

    if verdict_name == "BULLISH_ACCEPTANCE" or (poc_pos >= 0.65 and bias == "LONG"):
        return "P"
    if verdict_name == "BEARISH_ACCEPTANCE" or (poc_pos <= 0.35 and bias == "SHORT"):
        return "b"
    return "D"


# ── DEVELOPING POC ─────────────────────────────────


def track_developing_poc(poc, klines=None, state_file=STATE_FILE, now_ts=None):
    """Compare current POC vs 15m/5m snapshot history (with kline fallback)."""
    now_ts = time.time() if now_ts is None else now_ts
    state = {}
    if os.path.exists(state_file):
        try:
            with open(state_file, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                state = loaded
        except Exception:
            state = {}

    history = [
        item for item in state.get("history", [])
        if isinstance(item, dict) and "ts" in item and "poc" in item and (now_ts - item["ts"]) <= 7200
    ]

    if not history or (now_ts - history[-1]["ts"]) >= 60 or poc != history[-1]["poc"]:
        history.append({"ts": now_ts, "poc": poc})

    state["history"] = history
    state["poc"] = poc

    try:
        os.makedirs(os.path.dirname(os.path.abspath(state_file)), exist_ok=True)
        with open(state_file, "w", encoding="utf-8") as f:
            json.dump(state, f)
    except Exception:
        pass

    # Look for most recent sample at least 15m old, else at least 5m old
    ref_poc = None
    for threshold in (900, 300):
        eligible = [item for item in history if (now_ts - item["ts"]) >= threshold]
        if eligible:
            ref_poc = eligible[-1]["poc"]
            break

    # Stateless fallback using 4h-ago profile when running fresh (e.g., CI / first run)
    if ref_poc is None and klines and len(klines) >= 24:
        older_bins = build_bins(klines[:-4])
        if older_bins:
            ref_poc, _, _ = compute_va(older_bins, sum(older_bins.values()))

    if ref_poc is not None:
        if poc > ref_poc:
            return "rising"
        if poc < ref_poc:
            return "falling"
    return "flat"


# ── VERDICT ENGINE ─────────────────────────────────


def _score_acceptance(direction, price, boundary, close_stats, perp, spot, developing_poc, adx, buffer):
    """Score bullish (ABOVE_VAH) or bearish (BELOW_VAL) acceptance uniformly."""
    is_long = direction == "LONG"
    edge_name = "VAH" if is_long else "VAL"
    side_word = "above" if is_long else "below"
    sign = 1 if is_long else -1

    evidence = [f"Price {side_word} {edge_name}{' +' if is_long else ' −'}${int(buffer)} buffer"]
    warnings = []
    confirmation_needed = []
    pos = 20
    neg = 0

    consec = close_stats["closes_above_vah"] if is_long else close_stats["closes_below_val"]
    last5 = close_stats["closes_above_last_5"] if is_long else close_stats["closes_below_last_5"]

    if consec >= 3:
        pos += 25
        evidence.append(f"3+ consecutive 1h closes {side_word} {edge_name}")
    elif consec == 2:
        pos += 20
        evidence.append(f"2 consecutive 1h closes {side_word} {edge_name}")
    elif last5 >= 3:
        pos += 15
        evidence.append(f"3+ of last 5 closed 1h candles {side_word} {edge_name}")
    elif consec == 1:
        pos += 10
        evidence.append(f"1 closed 1h candle {side_word} {edge_name}")
    else:
        confirmation_needed.append(f"Wait for 1–2 hourly closes {side_word} {edge_name}")

    perp_ok = bool(perp.get("perp_ok"))
    spot_ok = bool(spot.get("spot_ok"))
    if not perp_ok:
        warnings.append("Futures feed unavailable — perp delta, OI, and funding excluded from scoring")

    if perp_ok and perp.get("perp_delta_pct") is not None:
        pdelta = perp["perp_delta_pct"] * sign
        if pdelta > 2:
            pos += 10
            evidence.append(f"Perpetual delta {'positive' if is_long else 'negative'} ({perp['perp_delta_pct']:+.1f}%)")
        elif pdelta < -2:
            neg += 15
            warnings.append(f"Perpetual delta {'negative' if is_long else 'positive'} despite price {side_word} {edge_name}")

    if spot_ok and spot.get("spot_delta_pct") is not None:
        sdelta = spot["spot_delta_pct"] * sign
        if sdelta > 2:
            pos += 15
            evidence.append(f"Spot delta {'positive' if is_long else 'negative'} ({spot['spot_delta_pct']:+.1f}%)")
        elif sdelta < -2:
            neg += 20
            warnings.append(
                "Spot delta is negative — futures-led move, vulnerable"
                if is_long else
                "Spot delta is positive — divergence, shorts vulnerable"
            )

    if perp_ok and perp.get("oi_change_pct") is not None:
        oi_chg = perp["oi_change_pct"]
        if is_long:
            if 0 < oi_chg < 3:
                pos += 5
                evidence.append(f"OI rising moderately ({oi_chg:+.1f}%)")
            elif oi_chg > 5:
                neg += 10
                warnings.append(f"OI surging rapidly ({oi_chg:+.1f}%) — leverage building fast")
        else:
            if oi_chg < -1:
                pos += 5
                evidence.append(f"OI declining ({oi_chg:+.1f}%) — longs unwinding")
            elif oi_chg > 5:
                neg += 10
                warnings.append(f"OI rising during breakdown ({oi_chg:+.1f}%) — short squeeze risk")

    if perp_ok and perp.get("funding_rate") is not None:
        fr = perp["funding_rate"]
        if abs(fr) < 0.02:
            pos += 5
        elif (is_long and fr >= 0.02) or (not is_long and fr <= -0.02):
            neg += 10
            crowd = "longs" if is_long else "shorts"
            warnings.append(f"Funding elevated ({fr:.4f}%) — crowded {crowd} risk")

    if (is_long and developing_poc == "rising") or (not is_long and developing_poc == "falling"):
        pos += 5
        evidence.append(f"Developing POC {developing_poc}")
    elif (is_long and developing_poc == "falling") or (not is_long and developing_poc == "rising"):
        neg += 5
        warnings.append(f"Developing POC migrating against move ({developing_poc})")

    if adx >= 25:
        pos += 5
        evidence.append(f"ADX {adx:.1f} confirms trending conditions")

    dist_pct = ((price - boundary) if is_long else (boundary - price)) / max(boundary, 1) * 100
    if dist_pct > 2:
        neg += 10
        warnings.append(f"Price extended {dist_pct:.1f}% {side_word} {edge_name} — late to enter")
        confirmation_needed.append(f"Pullback to {edge_name} retest before entry")

    return pos, neg, evidence, warnings, confirmation_needed


def _score_rejection(kind, poc, vah, val, perp, spot, developing_poc):
    """Score UPPER_REJECTION or LOWER_REJECTION after a verified recent excursion."""
    is_upper = kind == "UPPER_REJECTION"
    edge_name = "VAH" if is_upper else "VAL"
    exc_word = "above" if is_upper else "below"
    sign = -1 if is_upper else 1  # upper rejection wants negative delta; lower wants positive

    pos = 25
    neg = 0
    evidence = [f"Breakout {exc_word} {edge_name} failed — price back inside value"]
    warnings = []

    perp_ok = bool(perp.get("perp_ok"))
    spot_ok = bool(spot.get("spot_ok"))
    if not perp_ok:
        warnings.append("Futures feed unavailable — perp flow excluded from rejection score")

    if perp_ok and perp.get("perp_delta_pct") is not None:
        pdelta = perp["perp_delta_pct"] * sign
        if pdelta > 1:
            pos += 15
            evidence.append(f"Perpetual delta ({perp['perp_delta_pct']:+.1f}%) confirms rejection")
        elif pdelta < -2:
            neg += 15
            warnings.append(f"Perpetual delta ({perp['perp_delta_pct']:+.1f}%) opposes rejection")

    if spot_ok and spot.get("spot_delta_pct") is not None:
        sdelta = spot["spot_delta_pct"] * sign
        if sdelta > 1:
            pos += 15
            evidence.append(f"Spot delta ({spot['spot_delta_pct']:+.1f}%) reinforces rejection")
        elif sdelta < -2:
            neg += 15
            warnings.append(f"Spot delta ({spot['spot_delta_pct']:+.1f}%) opposes rejection")

    if (is_upper and developing_poc == "falling") or (not is_upper and developing_poc == "rising"):
        pos += 5
        evidence.append(f"Developing POC {developing_poc} toward value")

    net = pos - neg
    if net < 40:
        return None

    return {
        "verdict": kind,
        "status": "CONFIRMED" if net >= 60 else "DEVELOPING",
        "confidence": min(85, net),
        "bias": "SHORT" if is_upper else "LONG",
        "summary": (
            "Breakout above VAH failed. Price has returned inside value."
            if is_upper else
            "Breakdown below VAL failed. Price has returned inside value."
        ),
        "evidence": evidence,
        "warnings": warnings,
        "confirmation_needed": [f"{edge_name} reclaim attempt must fail"],
        "invalidation": f"Two hourly closes {exc_word} {edge_name} {'+' if is_upper else '−'} buffer",
        "target": f"POC (${poc:,}) → {'VAL' if is_upper else 'VAH'} (${val if is_upper else vah:,})",
    }


def compute_verdict(price, poc, vah, val, close_stats, perp, spot, developing_poc="flat", adx=0.0):
    """
    6-verdict decision engine:
    BULLISH_ACCEPTANCE, BEARISH_ACCEPTANCE, UPPER_REJECTION,
    LOWER_REJECTION, BALANCED_ROTATION, NO_TRADE.
    """
    buffer = max(NOISE_BUFFER, price * 0.0005)

    if price > vah + buffer:
        location = "ABOVE_VAH"
    elif price < val - buffer:
        location = "BELOW_VAL"
    elif val <= price <= vah:
        location = "INSIDE_VALUE"
    else:
        location = "NEAR_BOUNDARY"

    if location == "ABOVE_VAH":
        pos, neg, evidence, warnings, conf_needed = _score_acceptance(
            "LONG", price, vah, close_stats, perp, spot, developing_poc, adx, buffer
        )
        net = pos - neg
        if net >= 50:
            return {
                "verdict": "BULLISH_ACCEPTANCE",
                "status": "CONFIRMED" if net >= 70 else "DEVELOPING",
                "confidence": min(95, net),
                "bias": "LONG",
                "price_location": location,
                "summary": "Price is holding above value with evidence of acceptance.",
                "evidence": evidence,
                "warnings": warnings,
                "confirmation_needed": conf_needed or ["VAH must hold on pullback"],
                "invalidation": "Two hourly closes back inside value",
                "target": "VAH + 0.5×VA / 1.0×VA expansion",
            }
        return {
            "verdict": "NO_TRADE",
            "status": "UNCERTAIN",
            "confidence": max(0, min(49, net)),
            "bias": "NEUTRAL",
            "price_location": location,
            "summary": "Price is above VAH but confirmation is insufficient or conflicting.",
            "evidence": evidence,
            "warnings": warnings or ["Insufficient acceptance confirmation"],
            "confirmation_needed": conf_needed or ["Wait for consecutive closes and positive delta above VAH"],
            "invalidation": "N/A",
            "target": "N/A",
        }

    if location == "BELOW_VAL":
        pos, neg, evidence, warnings, conf_needed = _score_acceptance(
            "SHORT", price, val, close_stats, perp, spot, developing_poc, adx, buffer
        )
        net = pos - neg
        if net >= 50:
            return {
                "verdict": "BEARISH_ACCEPTANCE",
                "status": "CONFIRMED" if net >= 70 else "DEVELOPING",
                "confidence": min(95, net),
                "bias": "SHORT",
                "price_location": location,
                "summary": "Price is holding below value with evidence of acceptance.",
                "evidence": evidence,
                "warnings": warnings,
                "confirmation_needed": conf_needed or ["VAL must hold as resistance"],
                "invalidation": "Two hourly closes back inside value",
                "target": "VAL − 0.5×VA / 1.0×VA expansion",
            }
        return {
            "verdict": "NO_TRADE",
            "status": "UNCERTAIN",
            "confidence": max(0, min(49, net)),
            "bias": "NEUTRAL",
            "price_location": location,
            "summary": "Price is below VAL but confirmation is insufficient or conflicting.",
            "evidence": evidence,
            "warnings": warnings or ["Insufficient breakdown confirmation"],
            "confirmation_needed": conf_needed or ["Wait for consecutive closes and negative delta below VAL"],
            "invalidation": "N/A",
            "target": "N/A",
        }

    # INSIDE_VALUE or NEAR_BOUNDARY: check verified prior excursion for rejection
    last_exc = close_stats.get("last_excursion")
    if last_exc == "ABOVE" and close_stats["closes_above_vah"] < 2 and poc < price <= vah:
        rej = _score_rejection("UPPER_REJECTION", poc, vah, val, perp, spot, developing_poc)
        if rej is not None:
            rej["price_location"] = location
            return rej

    if last_exc == "BELOW" and close_stats["closes_below_val"] < 2 and val <= price < poc:
        rej = _score_rejection("LOWER_REJECTION", poc, vah, val, perp, spot, developing_poc)
        if rej is not None:
            rej["price_location"] = location
            return rej

    warnings = []
    evidence = ["Price inside value area (VAL–VAH)"]
    if last_exc == "BOTH":
        warnings.append("Whipsaw outside both VA boundaries in last 6h — unstable structure")
    if not perp.get("perp_ok"):
        warnings.append("Futures feed unavailable — rotation assessed from spot structure")

    poc_distance_pct = abs(price - poc) / max(poc, 1) * 100
    if poc_distance_pct < 0.5:
        evidence.append("Price near POC — choppy two-way auction")
        warnings.append("Near POC — poor entry location, wait for direction")

    return {
        "verdict": "BALANCED_ROTATION",
        "status": "ONGOING",
        "confidence": 0,
        "bias": "NEUTRAL",
        "price_location": location,
        "summary": "Price is rotating inside the value area — no directional edge.",
        "evidence": evidence,
        "warnings": warnings or ["Range-bound conditions — wait for boundary test or breakout"],
        "confirmation_needed": ["Wait for clear acceptance outside VA or confirmed boundary rejection"],
        "invalidation": "N/A — no trade setup active",
        "target": "N/A — no trade setup active",
    }


# ── TRADE SETUPS ───────────────────────────────────


def _calc_rr(direction, entry, target, stop):
    risk = abs(entry - stop)
    reward = (target - entry) if direction == "LONG" else (entry - target)
    return round(max(0.0, reward) / max(risk, 1), 2)


def compute_trade_setups(price, poc, vah, val, verdict):
    """Generate verdict-matched trade setups (breakout retest vs. failed-breakout fade)."""
    vname = verdict.get("verdict")
    if vname in ("NO_TRADE", "BALANCED_ROTATION"):
        return []

    va_width = max(vah - val, BIN_STEP * 4)
    buffer = max(NOISE_BUFFER, round(price * 0.0005))

    if vname == "BULLISH_ACCEPTANCE":
        direction, setup_type = "LONG", "BREAKOUT_RETEST"
        entry = round(vah + buffer * 0.25)
        stop_loss = round(vah - max(va_width * 0.25, buffer * 3))
        invalidation = round(vah - buffer)
        t1 = round(vah + va_width * 0.5)
        t2 = round(vah + va_width * 1.0)
        t1_label, t2_label = "VAH + 0.5×VA", "VAH + 1.0×VA"
    elif vname == "BEARISH_ACCEPTANCE":
        direction, setup_type = "SHORT", "BREAKDOWN_RETEST"
        entry = round(val - buffer * 0.25)
        stop_loss = round(val + max(va_width * 0.25, buffer * 3))
        invalidation = round(val + buffer)
        t1 = round(val - va_width * 0.5)
        t2 = round(val - va_width * 1.0)
        t1_label, t2_label = "VAL − 0.5×VA", "VAL − 1.0×VA"
    elif vname == "UPPER_REJECTION":
        direction, setup_type = "SHORT", "FAILED_BREAKOUT_FADE"
        entry = round(vah - buffer * 0.25)
        t1, t2 = round(poc), round(val)
        stop_loss = round(vah + max(buffer * 2.5, BIN_STEP * 3))
        invalidation = round(vah + buffer)
        t1_label, t2_label = "POC", "VAL"
    elif vname == "LOWER_REJECTION":
        direction, setup_type = "LONG", "FAILED_BREAKDOWN_FADE"
        entry = round(val + buffer * 0.25)
        t1, t2 = round(poc), round(vah)
        stop_loss = round(val - max(buffer * 2.5, BIN_STEP * 3))
        invalidation = round(val - buffer)
        t1_label, t2_label = "POC", "VAH"
    else:
        return []

    return [{
        "direction": direction,
        "setup_type": setup_type,
        "entry": entry,
        "t1": t1,
        "t2": t2,
        "t1_label": t1_label,
        "t2_label": t2_label,
        "stop_loss": stop_loss,
        "invalidation": invalidation,
        "rr_t1": _calc_rr(direction, entry, t1, stop_loss),
        "rr_t2": _calc_rr(direction, entry, t2, stop_loss),
        "status": "ACTIVE",
    }]


def compute_size_recommendation(verdict):
    """Map verdict and confidence score to a position sizing tier."""
    vname = verdict.get("verdict")
    conf = verdict.get("confidence", 0)
    if vname in ("NO_TRADE", "BALANCED_ROTATION") or conf < 50:
        return "SKIP"
    if conf >= 75:
        return "FULL"
    if conf >= 60:
        return "STANDARD"
    return "50_PERCENT"


# ── MAIN ───────────────────────────────────────────


def main():
    parser = argparse.ArgumentParser(description="Generate Volume Profile V3.1 JSON payload.")
    parser.add_argument("--output", default=DEFAULT_OUTPUT, help="Output path for vp_card.json")
    parser.add_argument("--state-file", default=STATE_FILE, help="State path for developing POC snapshots")
    args = parser.parse_args()

    print("Fetching spot klines...")
    klines, spot_source = fetch_klines(limit=168)
    print(f"  {len(klines)} hourly candles ({spot_source})")

    print("Fetching futures metrics (delta, OI, funding)...")
    perp = fetch_perp_metrics()
    if perp["perp_ok"]:
        print(
            f"  [{perp['perp_source']}] Perp Δ: {perp['perp_delta_pct']:+.2f}% | "
            f"OI Δ: {perp['oi_change_pct']:+.2f}% | Funding: {perp['funding_rate']:.4f}%"
        )
    else:
        print("  ⚠ Futures metrics unavailable")

    print("Computing spot metrics...")
    spot = fetch_spot_metrics(klines)
    print(f"  Spot Δ (24h): {spot['spot_delta_pct']:+.2f}% | 24h vol: {spot['spot_24h_vol']:,} BTC")

    print("Building volume profile...")
    bins = build_bins(klines)
    total_vol = sum(bins.values())
    poc, val, vah = compute_va(bins, total_vol)
    hvns, lvns = select_hvn_lvn(bins, poc)
    print(f"  POC: ${poc:,} | VAH: ${vah:,} | VAL: ${val:,} | Bins: {len(bins)}")

    btc_price = get_btc_price(klines)
    print(f"  BTC price: ${btc_price:,.0f}")

    vah_t, val_t = count_touches(klines, vah, val)
    close_stats = compute_close_stats(klines, vah, val, price=btc_price)
    adx = compute_adx(klines, period=14)
    session = get_session()
    developing_poc = track_developing_poc(poc, klines=klines, state_file=args.state_file)

    print("Computing verdict...")
    verdict = compute_verdict(btc_price, poc, vah, val, close_stats, perp, spot, developing_poc, adx)
    shape = detect_shape(bins, poc, vah, val, verdict)
    setups = compute_trade_setups(btc_price, poc, vah, val, verdict)
    size_rec = compute_size_recommendation(verdict)
    print(f"  Verdict: {verdict['verdict']} | Confidence: {verdict['confidence']}% | Shape: {shape} | ADX: {adx}")

    hvn_prices = sorted(h["price"] for h in hvns)
    hvn_range = f"{min(hvn_prices)}-{max(hvn_prices)}" if len(hvn_prices) >= 2 else (
        str(hvn_prices[0]) if hvn_prices else "N/A"
    )
    chart_bins = classify_bin_types(bins, poc, vah, val, hvns, lvns)
    max_volume = max((b["volume"] for b in chart_bins), default=0)

    now_iso = datetime.now(timezone.utc).isoformat()
    output = {
        "schema_version": "3.1",
        "vp_card": {
            "schema_version": "3.1",
            "btc_price": round(btc_price),
            "poc": poc,
            "vah": vah,
            "val": val,
            "consecutive_closes_outside_va": close_stats["consecutive_closes_outside_va"],
            "closes_above_vah": close_stats["closes_above_vah"],
            "closes_below_val": close_stats["closes_below_val"],
            "last_excursion": close_stats["last_excursion"],
            "shape": shape,
            "direction": verdict["bias"] if verdict["bias"] in ("LONG", "SHORT") else "DUAL",
            "strategy_bias": {"LONG": "FOLLOW", "SHORT": "FOLLOW", "NEUTRAL": "WAIT"}.get(verdict["bias"], "WAIT"),
            "trade_setups": setups,
            "session": session,
            "touch_count_vah": vah_t,
            "touch_count_val": val_t,
            "hvn_range": hvn_range,
            "adx": adx,
            "size_recommendation": size_rec,
            "amt_lockout": False,
            "profile_window_hours": len(klines),
            "last_updated": now_iso,
            "generated_at": now_iso,
            "verdict": verdict,
            "developing_poc": developing_poc,
            "perp_delta_pct": perp["perp_delta_pct"],
            "perp_buy_vol": perp["perp_buy_vol"],
            "perp_sell_vol": perp["perp_sell_vol"],
            "spot_delta_pct": spot["spot_delta_pct"],
            "spot_buy_vol": spot["spot_buy_vol"],
            "spot_sell_vol": spot["spot_sell_vol"],
            "oi_current": perp["oi_current"],
            "oi_change_pct": perp["oi_change_pct"],
            "funding_rate": perp["funding_rate"],
            "mark_price": perp["mark_price"],
            "noise_buffer": max(NOISE_BUFFER, round(btc_price * 0.0005)),
            "spot_24h_vol": spot["spot_24h_vol"],
            "perp_24h_vol": perp["perp_24h_vol"],
            "data_sources": {
                "spot": spot_source,
                "perp": perp["perp_source"],
            },
        },
        "chart_data": {
            "bins": chart_bins,
            "bin_size": BIN_STEP,
            "max_volume": max_volume,
        },
    }

    out_path = os.path.abspath(args.output)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    tmp_path = out_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2)
    os.replace(tmp_path, out_path)

    print(f"\n✓ Written to {out_path}")
    print(f"  Verdict: {verdict['verdict']} ({verdict['confidence']}% confidence) | Size: {size_rec}")
    print(f"  Developing POC: {developing_poc} | Sources: {spot_source} / {perp['perp_source']}")


if __name__ == "__main__":
    main()
