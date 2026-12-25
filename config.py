# ─────────────────────────────────────────────────────────────────
#  Options Selling Bot — Configuration
#  Platform : Dhan (via Dhan-Tradehull)
#  Instruments: NIFTY | BANKNIFTY (NSE)
# ─────────────────────────────────────────────────────────────────
 
# ── Credentials file path ─────────────────────────────────────────
# Local / Windows development:
# CONFIG_FILE = "C:/src/dhan/algo/config.json"
# Docker / VPS examples (uncomment and adjust as needed):
# CONFIG_FILE = "/app/config.json"
CONFIG_FILE = ".env"

# ── Instruments ───────────────────────────────────────────────────
# Map each instrument name to its exchange string as required by
# the Dhan-Tradehull API.
#
# Supported exchanges:
#   "INDEX"  — NSE equity index options (NIFTY, BANKNIFTY, FINNIFTY …)
#   "NFO"    — NSE F&O (stock futures/options)
#   "MCX"    — Multi Commodity Exchange (CRUDEOIL, GOLD, SILVER …)
#
# (Instruments are now defined directly inside individual strategy classes)

# ── Option Chain ──────────────────────────────────────────────────
# expiry index passed to get_option_chain():
#   0 = current/nearest expiry (weekly or monthly)
#   1 = next expiry
#   2 = 2 expiries out, etc.
EXPIRY_INDEX  = 1
NUM_STRIKES   = 30    # number of strikes either side of ATM to fetch

# ── Strategy Parameters ───────────────────────────────────────────
TARGET_DELTA          = 0.18   # Sell strikes near this delta
MAX_DELTA             = 0.20   # Reject strike if delta exceeds this
MIN_DAYS_TO_EXPIRY    = 1      # Avoid same-day expiry entries
MAX_DAYS_TO_EXPIRY    = 7      # Weekly expiry window
MIN_PREMIUM           = 50     # Minimum premium (Rs.) to collect per lot
PROFIT_TARGET_PCT     = 0.70   # Close at 70% of premium collected
STOP_LOSS_MULTIPLIER  = 1.5    # Close if premium rises to 1.5x collected

# ── Position Sizing ───────────────────────────────────────────────
MAX_LOTS_PER_TRADE    = 2      # Max lots per single order
MAX_OPEN_POSITIONS    = 6      # Total open positions at one time
MAX_DAILY_LOSS_INR    = 10000  # Hard stop for the day (Rs.)

# ── Active Strategies ─────────────────────────────────────────────
# Each strategy has its own config file in configs/<name>.py with an
# ENABLED = True/False toggle and strategy-specific overrides.
# Multiple enabled strategies run safely inside ONE bot process
# (shared Dhan session, zero CSV race conditions, unified rate limiting).
ACTIVE_STRATEGIES = [
    "intradayShortSell",
    "shortStrangle_Adjust",
    "shortStrangle",
    "hniStrategy",
]

# Legacy single-strategy reference (kept for backwards compatibility)
ACTIVE_STRATEGY = "intradayShortSell"


def load_strategy_config(strategy_name: str) -> dict:
    """
    Return merged configuration dict for *strategy_name*:
    global uppercase settings from config.py, overridden by any
    uppercase settings defined in configs/<strategy_name>.py.
    """
    import importlib

    merged = {
        k: v for k, v in globals().items()
        if k.isupper() and not k.startswith("_")
    }
    try:
        mod = importlib.import_module(f"configs.{strategy_name}")
        for k, v in vars(mod).items():
            if k.isupper() and not k.startswith("_"):
                merged[k] = v
    except ModuleNotFoundError:
        pass
    return merged


def get_active_strategy_names() -> list:
    """Return enabled strategy names from ACTIVE_STRATEGIES."""
    names = list(ACTIVE_STRATEGIES) if ACTIVE_STRATEGIES else [ACTIVE_STRATEGY]
    enabled = []
    for name in names:
        cfg = load_strategy_config(name)
        if cfg.get("ENABLED", True):
            enabled.append(name)
    return enabled

# ── Excel Tracker ─────────────────────────────────────────────────
EXCEL_FILE = "options_tracker.xlsx"

# ── Straddle Reset / Product Defaults ─────────────────────────────
STRADDLE_ACTION    = "hold"      # "hold" | "reset_next_expiry"
ORDER_PRODUCT_TYPE = "MARGIN"    # Default product type for F&O orders ("MARGIN" | "MIS")

# ── Timing (IST) ──────────────────────────────────────────────────
MARKET_OPEN            = "09:15"   # Wait for NSE live market open before scanning option chains
MARKET_CLOSE           = "15:32"   # Extended past 15:30 so Phase-3 (15:25) & square-off (15:30) run
SCAN_INTERVAL_SECONDS  = 120

# NSE / BSE market holidays (YYYY-MM-DD) — bot skips all API/LTP calls on these dates
MARKET_HOLIDAYS = {
    "2026-12-25",  # Christmas
    "2027-01-26",  # Republic Day (Tue)
    "2027-03-10",  # Eid-Ul-Fitr / Ramzan Eid (Wed)
    "2027-03-22",  # Holi (Mon)
    "2027-03-26",  # Good Friday (Fri)
    "2027-04-14",  # Dr. Baba Saheb Ambedkar Jayanti (Wed)
    "2027-04-15",  # Shri Ram Navami (Thu)
    "2027-04-19",  # Shri Mahavir Jayanti (Mon)
    "2027-05-17",  # Bakri Eid (Mon)
    "2027-06-16",  # Moharram (Wed)
    "2027-10-29",  # Diwali Laxmi Pujan - Muhurat Trading (Fri)
}

# ── Paper Trading ─────────────────────────────────────────────────
PAPER_TRADING = True

# ── Logging ───────────────────────────────────────────────────────
LOG_LEVEL = "INFO"                    # DEBUG | INFO | WARNING | ERROR
LOG_FILE  = "logs/options_bot.log"

# ── Telegram Notifications ────────────────────────────────────────
# Reads bot_token and chat_id from `telegram_bot` inside CONFIG_FILE (.env)
TELEGRAM_ENABLED = True
