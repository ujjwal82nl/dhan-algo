# ─────────────────────────────────────────────────────────────────
#  Strategy Config: hniStrategy (Weekly NIFTY 1:3:2 Call Ratio Spread)
# ─────────────────────────────────────────────────────────────────

# Set ENABLED       = True
PAPER_TRADING = True         # True = paper trading | False = live orders for this strategy when ready to run in paper/live mode
ENABLED       = True
PAPER_TRADING = True         # True = paper trading | False = live orders for this strategy

# ── Broker / Instrument ───────────────────────────────────────────
PRODUCT_TYPE       = "MARGIN"
UNDERLYINGS        = [("NIFTY", "INDEX")]
EXPIRY_INDEX       = 1        # Next week's weekly expiry (~8 DTE on Monday)
NUM_STRIKES        = 30       # Strikes either side of ATM to fetch

# ── Capital & Sizing ──────────────────────────────────────────────
BASE_LOTS            = 1        # 1x = 1 lot (BUY 1x, SELL 3x, BUY 2x)
CAPITAL_PER_BASE_LOT = 150000   # Rs. 1,50,000 per 1x

# ── Entry Timing (IST) ────────────────────────────────────────────
ENTRY_WEEKDAY      = 0          # Monday (0=Mon ... 4=Fri)
ENTRY_TIME_START   = (9, 45)    # 09:45 IST
ENTRY_TIME_END     = (9, 48)    # 09:48 IST (safe for 120s scan cycles)

# ── Strike & Credit Constraints ───────────────────────────────────
LEG_OFFSETS        = (200, 400, 600)   # (BUY 1x, SELL 3x, BUY 2x) from rounded ATM
SHIFT_STEP         = 100               # Shift entire 1:3:2 structure outward by +100 pts
MAX_CREDIT_PCT     = 0.006             # Max net credit: 0.6% of deployed capital (Rs. 900/lot)

# ── Exit Rules ────────────────────────────────────────────────────
TARGET_PCT         = 0.01              # +1.0% of deployed capital (Rs. 1,500/lot)
SL_PCT             = 0.01              # -1.0% of deployed capital (-Rs. 1,500/lot)
FRIDAY_EXIT_TIME   = (15, 20)          # Force close on Friday at 15:20 IST
