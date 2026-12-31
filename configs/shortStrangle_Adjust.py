# ─────────────────────────────────────────────────────────────────
#  Strategy Config: shortStrangle_Adjust (Positional + Adjustments)
# ─────────────────────────────────────────────────────────────────

# Set ENABLED       = True
PAPER_TRADING = True         # True = paper trading | False = live orders for this strategy to run alongside intradayShortSell in the same bot process
ENABLED       = True
PAPER_TRADING = True         # True = paper trading | False = live orders for this strategy

# ── Broker / Instrument ───────────────────────────────────────────
PRODUCT_TYPE       = "MARGIN"  # Positional F&O product type
UNDERLYINGS        = [("NIFTY", "INDEX")]
EXPIRY_INDEX       = 1         # 0 = current/nearest expiry | 1 = next expiry
NUM_STRIKES        = 30        # Strikes either side of ATM to fetch
MAX_LOTS_PER_TRADE = 2         # Lots per leg

# ── Entry Rules ───────────────────────────────────────────────────
TARGET_DELTA              = 0.18   # Sell strikes near this delta
MAX_DELTA                 = 0.20   # Reject strike if abs(delta) exceeds this
MIN_PREMIUM               = 50     # Minimum combined CE + PE premium (Rs.)
STRADDLE_NO_ENTRY_WEEKDAY = 4      # Skip new entries on Friday (Mon=0 ... Fri=4)

# ── Adjustment Rules ──────────────────────────────────────────────
ADJUST_THRESHOLD = 0.40            # Roll profitable leg when imbalance > 40% credit
STRADDLE_ACTION  = "hold"          # "hold" | "reset_next_expiry"

# ── Exit Rules ────────────────────────────────────────────────────
PROFIT_TARGET_PCT    = 0.70        # Close at 70% of credit collected
STOP_LOSS_MULTIPLIER = 1.5         # Close if loss >= 1.5x credit collected
