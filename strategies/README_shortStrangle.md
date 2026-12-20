# Strategy: `shortStrangle`

> **Source:** [strategy_shortStrangle.py](strategy_shortStrangle.py) · **Config:** [../configs/shortStrangle.py](../configs/shortStrangle.py)

A simple **delta-based short strangle with no mid-trade adjustments**. It sells an OTM CE and an OTM PE near `TARGET_DELTA` (picking the highest-OI strike on each side) and holds until hitting the profit target, stop loss, or expiry-day close.

---

## 1. Configuration (`configs/shortStrangle.py`)

| Parameter | Default | Description |
|---|---|---|
| `ENABLED` | `False` | Enable/disable this strategy in the multi-strategy bot |
| `PRODUCT_TYPE` | `"MARGIN"` | Positional F&O product type |
| `UNDERLYINGS` | `[("NIFTY", "INDEX")]` | Instruments to scan (`NFO` for `NIFTY`, `BFO` for `SENSEX`) |
| `EXPIRY_INDEX` | `1` | `0` = current/nearest expiry · `1` = next expiry |
| `NUM_STRIKES` | `30` | Strikes either side of ATM fetched from option chain |
| `MAX_LOTS_PER_TRADE` | `2` | Lots per leg |
| `TARGET_DELTA` | `0.18` | Center target delta for each short leg |
| `MAX_DELTA` | `0.20` | Hard cap on `abs(delta)` (effective band: **`0.13–0.20`**) |
| `MIN_PREMIUM` | `50` | Minimum combined `CE LTP + PE LTP` (₹/unit) required to enter |
| `PROFIT_TARGET_PCT` | `0.70` | Close when `pnl >= 0.70 × total_premium_collected` |
| `STOP_LOSS_MULTIPLIER` | `1.5` | Close when `current_premium >= 1.5 × total_premium_collected` |

---

## 2. Entry Rules

1. No `OPEN` position already exists for `(instrument, shortStrangle)` (and global `EntryFilter` passes `MAX_OPEN_POSITIONS` and `MAX_DAILY_LOSS_INR`).
2. Both CE and PE have at least one strike with `TARGET_DELTA - 0.05 <= |delta| <= min(TARGET_DELTA + 0.05, MAX_DELTA)` (`0.13–0.20`).
3. Selects the **highest-OI strike** on each side inside that band.
4. Combined `CE_LTP + PE_LTP >= MIN_PREMIUM` (`₹50`).
5. Places **2 `SELL` `MARGIN` orders** (`CE` + `PE`).

---

## 3. Exit Rules

1. **Profit target:** `trade.pnl >= total_premium_collected × PROFIT_TARGET_PCT` (`70%` of credit collected).
2. **Stop loss:** `trade.current_premium >= total_premium_collected × STOP_LOSS_MULTIPLIER` *(i.e., cost to buy back reaches `1.5×` credit — a loss of `0.5×` credit collected)*.
3. **Expiry-day close:** On expiry date (`leg.expiry`), closes at **`hour >= 15`** (`15:00` IST).

---

## 4. Adjustments & Persistence

- **Adjustments:** None (`adjustment_done()` always returns `False`).
- **Trade ID format:** `<IN>-SS-<YYYYMMDDHHMM>` (e.g. `NI-SS-202612210917`).
- Full leg snapshot is saved in `legs_json` inside `data/open_positions.csv` and closed trades are appended to `data/trade_history.csv`.
