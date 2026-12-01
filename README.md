# Volume Profile V3.1 Sentinel

BTC/USDT Volume Profile & Order-Flow trading dashboard and methodology reference.

## Overview

- **Backend ([`scripts/generate.py`](scripts/generate.py))**: Pure Python 3 standard-library generator that fetches 168h (7-day) hourly BTCUSDT candles, 24h spot taker delta, perpetual futures delta/OI/funding (with automatic Binance FAPI → OKX Swap fallback), computes the 70% Value Area (`POC`, `VAH`, `VAL`), HVNs/LVNs, Wilder `ADX(14)`, developing POC migration, a 6-verdict scoring engine, and verdict-matched trade setups into [`data/vp_card.json`](data/vp_card.json).
- **Frontend ([`index.html`](index.html), [`js/vp-card.js`](js/vp-card.js), [`js/vp-chart.js`](js/vp-chart.js), [`css/vp-card.css`](css/vp-card.css))**: Zero-dependency dark-mode Sentinel card and beginner guide that polls `data/vp_card.json` every 60 seconds and renders an HTML/CSS histogram with `VAL`/`POC`/`VAH` and `NOW` markers.
- **Methodology ([`SKILL.md`](SKILL.md))**: Complete 12-module Volume Profile V3.0 framework (shapes `D`/`P`/`b`/`B`, acceptance vs. rejection, AMT confluence, and 5-step decision tree).

## Quickstart

### 1. Generate live `data/vp_card.json`

```bash
python scripts/generate.py
```

Optional flags:

```bash
python scripts/generate.py --output data/vp_card.json --state-file /tmp/vp_sentinel_state.json
```

### 2. Preview locally

```bash
python -m http.server 8000
```

Then open `http://localhost:8000/` in a browser.

### 3. Run unit tests

```bash
python -m unittest discover -s tests -v
```

## Architecture & Data Sources

| Component | Source / Behavior |
|---|---|
| **Spot Klines & Price** | `data-api.binance.vision` → fallback `api.binance.com` (`BTCUSDT`, `1h`, 168 bars) |
| **Spot Taker Delta** | 24h taker buy vs. sell base volume from spot hourly klines |
| **Perp Metrics (Δ, OI, Funding)** | `fapi.binance.com` → automatic fallback to OKX `BTC-USDT-SWAP` |
| **Verdicts** | `BULLISH_ACCEPTANCE`, `BEARISH_ACCEPTANCE`, `UPPER_REJECTION`, `LOWER_REJECTION`, `BALANCED_ROTATION`, `NO_TRADE` |
| **Trade Setups** | Acceptance verdicts emit breakout/breakdown retest setups; rejection verdicts emit failed-breakout fade setups toward `POC` / opposite VA edge |

## Built For

Pipeline Dashboard V3 integration at [pipeline-dashboard-v3](https://aikeluargalee-tech.github.io/pipeline-dashboard-v3/dashboard/).
