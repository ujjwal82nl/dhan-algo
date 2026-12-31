# ─────────────────────────────────────────────────────────────────
#  Strategy Config: intradayShortSell (Intraday 3-Phase Short Sell)
# ─────────────────────────────────────────────────────────────────

ENABLED       = True
PAPER_TRADING = True         # True = paper trading | False = live orders for this strategy

# ── Broker / Instrument ───────────────────────────────────────────
PRODUCT_TYPE       = "MIS"    # Intraday orders (hedges, shorts, SL-M, exits)
EXPIRY_INDEX       = 1        # 0 = current/nearest expiry | 1 = next expiry
NUM_STRIKES        = 30       # Strikes either side of ATM to fetch
MAX_LOTS_PER_TRADE = 2        # Lots per leg

# Weekday routing (Python weekday: Mon=0, Tue=1, Wed=2, Thu=3, Fri=4)
UNDERLYINGS_BY_WEEKDAY = {
    0: [("NIFTY", "INDEX")],   # Monday
    1: [("NIFTY", "INDEX")],   # Tuesday
    2: [("SENSEX", "INDEX")],  # Wednesday
    3: [("SENSEX", "INDEX")],  # Thursday
    4: [("NIFTY", "INDEX")],   # Friday
}

# ── Strike Selection ──────────────────────────────────────────────
OTM_STEPS = 6                  # Steps from ATM for Phase-1 short legs
FAR_OTM_RANGE_BY_INSTRUMENT = {
    "NIFTY":  (3.0, 8.0),
    "SENSEX": (15.0, 20.0),
}

# ── Risk / Stop-Loss ──────────────────────────────────────────────
SL_PCT     = 0.50              # SL = 50% of entry premium per unit
SL_MAX_INR = 2000              # Absolute SL cap per short leg (Rs.)

# ── Phase Timings (IST) ───────────────────────────────────────────
PHASE1_TIME    = (9, 16)       # Entry window start (09:16 IST)
PHASE1_END     = (9, 20)       # Entry window end (safe for 120s scan cycles)
PHASE2_TIME    = (14, 15)      # Close OTM shorts, open ATM straddle
PHASE3_TIME    = (15, 25)      # Close ATM shorts, close far-OTM hedges
SQUAREOFF_TIME = (15, 30)      # Hard square-off for any remaining open legs
