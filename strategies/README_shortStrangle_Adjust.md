# Strategy: `shortStrangle_Adjust`

> **Source:** [strategy_shortStrangle_Adjust.py](strategy_shortStrangle_Adjust.py) · **Config:** [../configs/shortStrangle_Adjust.py](../configs/shortStrangle_Adjust.py)

A **delta-based positional short strangle with an active leg-rolling adjustment engine**. Whenever one side becomes strongly tested, it **books profit on the untested (cheaper) leg and rolls it inward** to collect more credit and re-balance premiums — converging toward a short straddle until hitting profit target, stop loss, or Friday close.

---

## 1. Lifecycle Overview

```mermaid
flowchart TD
    A["Scan Cycle (Mon-Thu, NIFTY)"] --> B["Entry: SELL OTM CE + PE (delta 0.13-0.20, highest OI)"]
    B --> C{"Imbalance > 40% of open credit?"}
    C -- Yes --> D{"Reaches opposite strike (straddle)?"}
    D -- No --> E["Buy back cheaper leg, SELL closer strike matching losing LTP"]
    E --> F["Recalc threshold & log to adjustments.csv"]
    F --> C
    D -- Yes --> G["Clamp to straddle (hold) or reset_next_expiry"]
    G --> H
    C -- No --> H{"Exit? (70% target / -1.5x SL / Fri 15:16)"}
    H -- No --> C
    H -- Yes --> I["Close all open legs & log to trade_history.csv"]
```

---

## 2. Configuration (`configs/shortStrangle_Adjust.py`)

| Parameter | Default | Description |
|---|---|---|
| `ENABLED` | `True` | Enable/disable this strategy in the multi-strategy bot |
| `PRODUCT_TYPE` | `"MARGIN"` | Positional F&O margin (separate from intraday `MIS`) |
| `UNDERLYINGS` | `[("NIFTY", "INDEX")]` | Trades `NIFTY` on `NFO` *(routes `BFO` automatically if `SENSEX` is added)* |
| `EXPIRY_INDEX` | `1` | `0` = current/nearest expiry · `1` = next expiry |
| `NUM_STRIKES` | `30` | Strikes either side of ATM fetched from option chain |
| `MAX_LOTS_PER_TRADE` | `2` | Lots per leg |
| `TARGET_DELTA` | `0.18` | Center target delta for initial entry |
| `MAX_DELTA` | `0.20` | Hard cap on `abs(delta)` (effective band: **`0.13–0.20`**) |
| `MIN_PREMIUM` | `50` | Minimum combined `CE LTP + PE LTP` (₹/unit) required to enter |
| `STRADDLE_NO_ENTRY_WEEKDAY` | `4` | Weekday blocked from new entries (`4` = Friday) |
| `ADJUST_THRESHOLD` | `0.40` | Roll trigger ratio (40% of open legs' credit in ₹) |
| `STRADDLE_ACTION` | `"hold"` | Behavior when reaching straddle: `"hold"` or `"reset_next_expiry"` |
| `PROFIT_TARGET_PCT` | `0.70` | Take profit at 70% of cumulative credit collected |
| `STOP_LOSS_MULTIPLIER` | `1.5` | Stop loss when loss reaches 1.5× cumulative credit collected |

---

## 3. Entry Rules

A new trade opens only when **all** checks pass:
1. Today is not `STRADDLE_NO_ENTRY_WEEKDAY` (Friday).
2. No `OPEN` trade already exists for `(instrument, shortStrangle_Adjust)` (and global `EntryFilter` passes `MAX_OPEN_POSITIONS` and `MAX_DAILY_LOSS_INR`).
3. Both CE and PE have at least one strike with `TARGET_DELTA - 0.05 <= |delta| <= min(TARGET_DELTA + 0.05, MAX_DELTA)` (`0.13–0.20`).
4. Selects the **highest-OI strike** on each side within that band (liquidity preference).
5. Combined `CE_LTP + PE_LTP >= MIN_PREMIUM` (`₹50`).
6. Places **2 `SELL` `MARGIN` orders** (`CE` + `PE`).

---

## 4. Adjustment Engine (`check_and_adjust`)

Runs on every scan cycle **before** `exit_criteria()`.

### Trigger Condition (all values in total ₹)
$$\text{imbalance} = |\text{CE}_{\text{ltp}} - \text{PE}_{\text{ltp}}| \times \text{quantity}$$

Triggers when:
$$\text{imbalance} > \text{adj\_entry\_premium}$$

where `adj_entry_premium = ADJUST_THRESHOLD × sum(entry_premium of OPEN legs)` (recalculated after every adjustment).

### Roll Action
1. **Profitable (untested) leg:** whichever leg has the **lower** current LTP (`ce_ltp < pe_ltp` → roll CE; else roll PE).
2. **Target premium:** `target_ltp` = the losing leg's current LTP.
3. **New strike search (`_find_strike_by_ltp`):**
   - **CE rolls downward only:** `adj_ce_strike_low <= strike < current_ce_strike`
   - **PE rolls upward only:** `current_pe_strike < strike <= adj_pe_strike_high`
   - Picks the strike with `LTP > 0` closest to `target_ltp`.
4. **Execution & bookkeeping:**
   - **BUY back** the profitable leg and mark it `CLOSED` *(kept inside `trade.legs` so booked P&L is preserved in `trade.pnl`)*.
   - **SELL** the new closer strike (`OPEN`, same expiry and quantity).
   - Increment `adj_count`, log the roll and `booked_pnl` to `data/adjustments.csv`, and recalculate `adj_entry_premium` from the new open legs.

### Straddle Guard (`CE == PE`)
Once a roll would reach or cross the opposite leg's strike, `adj_straddle` is set to `True`:
- **`"hold"` *(default)*:** Clamps the roll onto the opposite leg's strike (forms a short straddle) and makes **no further adjustments**.
- **`"reset_next_expiry"`:** Closes all open legs and attempts a fresh entry on `expiry_index + 1` (blocked if today is `STRADDLE_NO_ENTRY_WEEKDAY`).

---

## 5. Worked Example

Suppose `NIFTY` lot size = `75`, trading `2 lots` (`qty = 150`):
- **Entry:** Sell `24500 CE @ ₹40` + `23500 PE @ ₹40` → open credit = `₹12,000`, threshold = `0.40 × 12,000 = ₹4,800`.
- **Bounds:** `CE floor = 23500`, `PE ceiling = 24500`.
- **Rally:** `24500 CE` rises to `₹60`, `23500 PE` falls to `₹20`.
  - Imbalance = `|60 - 20| × 150 = ₹6,000 > ₹4,800` → **Adjustment triggers!**
  - Profitable leg = `23500 PE` (`₹20`). Bot buys it back (books **`+₹3,000`** in `adjustments.csv`) and sells a higher PE closest to `₹60` (e.g., `24000 PE @ ₹58`).
  - New open credit = `(40 + 58) × 150 = ₹14,700` → new threshold = `0.40 × 14,700 = ₹5,880`.

---

## 6. Exit Rules (`exit_criteria`)

Checked on every cycle where no adjustment fired:
1. **Profit target:** `trade.pnl >= total_premium_collected × PROFIT_TARGET_PCT` (`70%`).
2. **Stop loss:** `trade.pnl <= -(total_premium_collected × STOP_LOSS_MULTIPLIER)` (`-1.5×`).
3. **Time exits (`>= 15:16` IST):**
   - **Friday** `>= 15:16` IST (`shortStrangle_Adjust_friday_expiry_close`).
   - **Thursday** `>= 15:16` IST if Friday is in `config.MARKET_HOLIDAYS` (`shortStrangle_Adjust_thursday_pre_holiday_close`).
   - **Contract's own expiry day** `>= 15:16` IST (`shortStrangle_Adjust_expiry_day_close`).
   - On any of these time exits, the bot immediately rolls into a fresh position on the **next expiry (`expiry_index + 1`)** (bypassing the Friday entry skip for that rollover).

---

## 7. State Persistence & Behavioral Notes

- Trade ID format: `<IN>-SSA-<YYYYMMDDHHMM>` (e.g. `NI-SSA-202612210917`).
- Persists all open and closed legs in `legs_json` and adjustment state (`adj_entry_premium`, `adj_count`, `adj_ce_strike_low`, `adj_pe_strike_high`, `adj_straddle`) in `meta_json` inside `data/open_positions.csv`.
- **No weekend carry:** The Friday `15:16` close rule exits all open positions before the weekend even when `EXPIRY_INDEX = 1`.
- **Target/SL after multiple rolls:** Because closed rolled legs remain in `trade.legs` to preserve booked P&L in `trade.pnl`, `total_premium_collected` equals the *cumulative gross credit* of all legs ever sold in that trade — so both the `70%` target and `-1.5×` SL scale upward after rolls. Review `data/adjustments.csv` alongside `data/trade_history.csv`.
- **Inward-only convergence:** Strikes never roll outward away from ATM.
