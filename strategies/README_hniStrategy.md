# Strategy: `hniStrategy` (Weekly HNI)

> **Source:** [strategy_hniStrategy.py](strategy_hniStrategy.py) · **Config:** [../configs/hniStrategy.py](../configs/hniStrategy.py)

A **weekly positional NIFTY 1:3:2 Call Ratio Spread** (8 DTE, next week's weekly expiry) designed for `₹1,50,000` deployed capital per base lot.

---

## 1. Configuration (`configs/hniStrategy.py`)

| Parameter | Default | Description |
|---|---|---|
| `ENABLED` | `False` | Enable/disable this strategy in the multi-strategy bot |
| `PRODUCT_TYPE` | `"MARGIN"` | Positional F&O margin |
| `UNDERLYINGS` | `[("NIFTY", "INDEX")]` | Trades `NIFTY` on `NFO` |
| `EXPIRY_INDEX` | `1` | Next week's weekly expiry (~8 DTE on Monday) |
| `BASE_LOTS` | `1` | `1x` multiplier (`BUY 1`, `SELL 3`, `BUY 2` lots) |
| `CAPITAL_PER_BASE_LOT` | `150000` | `₹1,50,000` deployed capital per `1x` |
| `ENTRY_WEEKDAY` | `0` | Monday (`09:45–09:48` IST; Tuesday fallback if Monday was a holiday) |
| `LEG_OFFSETS` | `(200, 400, 600)` | Initial CE strikes from rounded ATM |
| `SHIFT_STEP` | `100` | Outward shift step if net credit exceeds cap |
| `MAX_CREDIT_PCT` | `0.006` | `0.6%` of capital (`₹900` per `1x` lot) |
| `TARGET_PCT` | `0.01` | `+1.0%` of capital (`+₹1,500` per `1x` lot) |
| `SL_PCT` | `0.01` | `-1.0%` of capital (`-₹1,500` per `1x` lot) |
| `FRIDAY_EXIT_TIME` | `(15, 20)` | Force close on Friday at `15:20` IST |

---

## 2. Entry & Strike Shifting Rules

1. **Timing:** Runs on **Monday `09:45–09:48` IST** (or **Tuesday `09:45–09:48` IST** if Monday was in `config.MARKET_HOLIDAYS`).
2. **ATM Rounding:** If `ATM % 100 == 50` (i.e. `x50`), rounds up to the next `x100`.
3. **1:3:2 Call Ratio Structure:**
   - **BUY 1×** `ATM + 200 CE`
   - **SELL 3×** `ATM + 400 CE`
   - **BUY 2×** `ATM + 600 CE`
4. **Credit Constraint (`0 < Net Credit <= 0.6%` of capital):**
   - Rejects net debit positions (`Net Credit <= 0`).
   - If `Net Credit > ₹900` per `1x` lot, shifts the **entire 1:3:2 structure** outward by `+100` pts (`+300/+500/+700`, `+400/+600/+800`, ...) until `0 < Net Credit <= ₹900`.
   - If no valid strike combination satisfies the cap, skips the week.

---

## 3. Exit Rules

1. **Target:** `trade.pnl >= +1%` of deployed capital (`+₹1,500` per `1x` lot).
2. **Stop Loss:** `trade.pnl <= -1%` of deployed capital (`-₹1,500` per `1x` lot).
3. **Time Exit:** Friday at **`15:20` IST** (`hniStrategy_friday_close`).
