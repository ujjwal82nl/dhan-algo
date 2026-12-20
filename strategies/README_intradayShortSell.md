# Strategy: `intradayShortSell`

> **Source:** [strategy_intradayShortSell.py](strategy_intradayShortSell.py) · **Config:** [../configs/intradayShortSell.py](../configs/intradayShortSell.py)

A **time-based, 3-phase intraday hedged options-selling strategy**. It trades **one index per weekday** using `MIS` (intraday) orders — starting wide in the morning (OTM-6 strangle with far-OTM hedges), tightening to an ATM straddle for afternoon theta decay, and squaring off flat before market close.

---

## 1. Daily Lifecycle

```mermaid
flowchart LR
    A["09:16-09:20 IST (Phase 1)"] --> B["14:15 IST (Phase 2)"]
    B --> C["15:25 IST (Phase 3)"]
    C --> D["Next Cycle / 15:30 IST"]
    A -. "SL-M BUY per short" .-> A1["min(50%, Rs.2000/qty)"]
    B -. "SL-M BUY per short" .-> B1["min(50%, Rs.2000/qty)"]
```

| Phase | Trigger Time (IST) | Actions |
|---|---|---|
| **Phase 1 — Morning Strangle** | `09:16`–`09:20` *(once/day)* | **BUY** far-OTM CE & PE hedges (placed first for protection/margin), then **SELL** OTM-6 CE & PE. On the first monitor cycle, places `STOPMARKET` BUY (`MIS`) SL orders on both shorts and immediately persists phase state + SL IDs to `data/open_positions.csv`. |
| **Phase 2 — Afternoon Straddle** | `>= 14:15` | Cancels Phase-1 SL orders and buys back any open OTM-6 shorts. **SELL**s ATM CE & PE at the current ATM strike (`context["atm_strike"]`, chain midpoint fallback) and places fresh `STOPMARKET` BUY (`MIS`) SL orders on both ATM legs. |
| **Phase 3 — Unwind** | `>= 15:25` | Cancels Phase-2 SL orders and buys back any open ATM shorts. **SELL**s the morning far-OTM CE & PE hedges to flatten the position intraday. |
| **Trade Close / Hard Stop** | Next cycle after Phase 3 *(or `>= 15:30`)* | Marks the trade `CLOSED` into `data/trade_history.csv` (`intradayShortSell_phase3_complete`), or force-closes any remaining open legs at `SQUAREOFF_TIME` (`intradayShortSell_squareoff_1530`). |

---

## 2. Instrument & Expiry Routing

| Days | Underlying | Order Exchange | Strike Step | OTM-6 Distance |
|---|---|---|---|---|
| **Mon, Tue, Fri** | `NIFTY` | `NFO` | 50 pts | ±300 pts from ATM |
| **Wed, Thu** | `SENSEX` | `BFO` | 100 pts | ±600 pts from ATM |
| **Sat, Sun** | *None* | — | — | Strategy stays idle |

---

## 3. Configuration (`configs/intradayShortSell.py`)

| Parameter | Default | Description |
|---|---|---|
| `ENABLED` | `True` | Enable/disable this strategy in the multi-strategy bot |
| `PRODUCT_TYPE` | `"MIS"` | Intraday product type used across all entries, SL-M orders, and exits |
| `EXPIRY_INDEX` | `1` | `0` = current/nearest expiry · `1` = next expiry |
| `NUM_STRIKES` | `30` | Strikes either side of ATM fetched from option chain |
| `MAX_LOTS_PER_TRADE` | `2` | Lots per leg |
| `UNDERLYINGS_BY_WEEKDAY` | Mon/Tue/Fri `NIFTY`, Wed/Thu `SENSEX` | Weekday → list of `(instrument, exchange)` pairs |
| `OTM_STEPS` | `6` | Strike steps from ATM for Phase-1 shorts |
| `FAR_OTM_LTP` | `5.0` | Target LTP (₹) for far-OTM hedges |
| `FAR_OTM_RANGE` | `(3.0, 8.0)` | Acceptable LTP band (₹) when scanning OTM-10 to OTM-24 |
| `SL_PCT` | `0.50` | Per-leg SL percentage (50% of entry price) |
| `SL_MAX_INR` | `2000` | Absolute SL cap per short leg (₹) |
| `PHASE1_TIME` / `PHASE1_END` | `(9, 16)` / `(9, 20)` | Phase-1 entry window (IST), safe for 120s scan intervals |
| `PHASE2_TIME` | `(14, 15)` | Phase-2 transition time (IST) |
| `PHASE3_TIME` | `(15, 25)` | Phase-3 unwind time (IST) |
| `SQUAREOFF_TIME` | `(15, 30)` | Hard square-off safety net (IST) |

---

## 4. Strike Selection Rules

- **Far-OTM hedges (BUY at Phase 1):** Scans outward from **OTM-10 to OTM-24** (`500–1,200` pts on `NIFTY`; `1,000–2,400` pts on `SENSEX`) and selects the **first** strike with LTP inside `FAR_OTM_RANGE` (`₹3.00–₹8.00`). If either side is not found, entry is skipped for that cycle.
- **Phase-1 shorts (SELL):** Fixed `ATM ± (OTM_STEPS × step)`.
- **Phase-2 shorts (SELL):** Current **ATM** strike (`context["atm_strike"]`, with option-chain midpoint fallback).

---

## 5. Stop-Loss Rule (Per Short Leg)

Each short CE and short PE receives its own independent `STOPMARKET` BUY (`MIS`) order:

$$\text{sl\_points} = \min\!\left(\text{SL\_PCT} \times \text{entry\_price},\; \frac{\text{SL\_MAX\_INR}}{\text{quantity}}\right)$$

$$\text{sl\_trigger} = \text{round}(\text{entry\_price} + \text{sl\_points},\; 1)$$

- Caps per-leg risk at **50% of entry premium** for cheap options or **₹2,000 per leg** for higher-premium options (e.g., ATM straddle legs in Phase 2).
- On each monitor cycle, `_sync_sl_status()` checks if either SL order reached `TRADED` and marks that leg `CLOSED`, leaving the surviving leg running until Phase 2/3.
- Before manually closing any open short leg in Phase 2 or Phase 3, the bot cancels its pending SL order first.

---

## 6. State Persistence & Trade Tracking

- Trade ID format: `<IN>-ISS-<YYYYMMDDHHMM>` (e.g. `NI-ISS-202612210917`, `SE-ISS-202612230917`).
- All legs (4 in Phase 1, 6 after Phase 2) including `role`, `transaction`, `status`, and `exit_premium` are saved in `legs_json` inside `data/open_positions.csv`.
- Strategy state (`iss_phase`, `iss_phase2_done`, `iss_phase3_done`, `iss_squared_off`, `iss_short_ce_sl_id`, `iss_short_pe_sl_id`) is persisted in `meta_json` so restarts cleanly rebuild leg references and avoid duplicate SL orders or duplicate same-day entries.
- Signed P&L subtracts `BUY` hedge costs from `SELL` credits across all legs.

---

## 7. Notes & Paper-Mode Caveats

- **Paper mode does not simulate SL fills:** When `PAPER_TRADING = True`, `broker.get_order_status()` returns `"PENDING"`. Paper test runs validate entries, phase transitions, CSV persistence, restarts, and P&L tracking — **not** SL-M trigger execution.
- **Timezone:** `manage_bot.sh` forces `TZ="Asia/Kolkata"`. If running `options_bot.py` manually, ensure the host clock is set to IST.
- **Before live trading:** Verify Dhan static IP whitelisting, test SL-M order behavior separately, and consider starting with `MAX_LOTS_PER_TRADE = 1`.
