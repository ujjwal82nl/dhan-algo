from __future__ import annotations

"""
Strategy engine — strike selection & entry/exit logic
for NIFTY and BANKNIFTY weekly options selling.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, date
from typing import Optional, List, Tuple

import config

logger = logging.getLogger(__name__)


@dataclass
class OptionLeg:
    symbol:        str
    instrument:    str          # NIFTY | BANKNIFTY
    exchange:      str          # INDEX
    expiry:        str          # e.g. '25JAN2025'
    strike:        int
    option_type:   str          # CE | PE
    transaction:   str          # SELL | BUY  ← new field
    lots:          int
    quantity:      int          # lots * lot_size
    entry_price:   float        # positive per-unit fill price at execution
    entry_premium: float        # total Rs. premium (entry_price * quantity)
    entry_time:    datetime           = field(default_factory=datetime.now)
    exit_premium:  Optional[float]    = None   # per-unit exit price
    exit_time:     Optional[datetime] = None
    order_id:      str                = ""
    status:        str                = "OPEN"   # OPEN | CLOSED | EXPIRED
    role:          str                = ""       # optional strategy role (e.g. hedge_ce, short_ce)


@dataclass
class Trade:
    trade_id:     str
    instrument:   str
    exchange:     str
    strategy:     str
    legs:         List[OptionLeg] = field(default_factory=list)
    status:       str             = "OPEN"
    entry_date:   date            = field(default_factory=date.today)
    exit_date:    Optional[date]  = None
    expiry_index: Optional[int]   = None

    @property
    def total_premium_collected(self):
        """
        For SELL legs: premium collected = entry_premium (positive credit)
        For BUY  legs: premium paid      = entry_premium (negative credit)
        Net credit = sum over all legs with sign.
        """
        total = 0.0
        for leg in self.legs:
            val = leg.entry_premium
            total += val if leg.transaction == "SELL" else -val
        return total

    @property
    def current_premium(self):
        """
        Current mark-to-market cost to close all legs (including already-closed legs
        at their realized exit price, so booked P&L is preserved).
        SELL legs: cost to buy back  = (exit_premium or entry_price) * quantity
        BUY  legs: value received    = (exit_premium or entry_price) * quantity
        """
        total = 0.0
        for leg in self.legs:
            unit_price = leg.exit_premium if leg.exit_premium is not None else leg.entry_price
            price = unit_price * leg.quantity
            total += price if leg.transaction == "SELL" else -price
        return total

    @property
    def pnl(self):
        return self.total_premium_collected - self.current_premium

    @property
    def pnl_pct(self):
        if self.total_premium_collected == 0:
            return 0.0
        return self.pnl / self.total_premium_collected * 100


class StrikeSelector:
    """Select strikes based on delta or % OTM from spot."""

    @staticmethod
    def nearest_otm_strike(spot, instrument, option_type, delta_target=None):
        step    = 50 if instrument == "NIFTY" else 100
        otm_pct = 0.025
        raw     = spot * (1 + otm_pct) if option_type == "CE" else spot * (1 - otm_pct)
        return int(round(raw / step) * step)

    @staticmethod
    def select_strike_by_delta(chain, option_type, target_delta):
        delta_col  = "CE Delta" if option_type == "CE" else "PE Delta"
        candidates = chain[chain[delta_col].notna()].copy()
        if candidates.empty:
            return None
        candidates["_delta_dist"] = (candidates[delta_col].abs() - target_delta).abs()
        best = candidates.loc[candidates["_delta_dist"].idxmin()]
        if abs(best[delta_col]) > config.MAX_DELTA:
            logger.warning("Best strike delta %.2f exceeds MAX_DELTA %.2f",
                           best[delta_col], config.MAX_DELTA)
            return None
        return best


class EntryFilter:
    """Pre-trade checks before placing any order."""

    def __init__(self, open_positions, daily_loss):
        self.open_positions = open_positions
        self.daily_loss     = daily_loss

    def can_enter(self, instrument, strategy_name):
        open_count = len([t for t in self.open_positions if t.strategy == strategy_name and t.status == "OPEN"])
        if open_count >= config.MAX_OPEN_POSITIONS:
            return False, "Max open positions ({}) reached".format(
                config.MAX_OPEN_POSITIONS)
        
        if self.daily_loss >= config.MAX_DAILY_LOSS_INR:
            return False, "Daily loss limit Rs.{} hit".format(config.MAX_DAILY_LOSS_INR)

        already_in = any(
            t.instrument == instrument and t.strategy == strategy_name and t.status == "OPEN"
            for t in self.open_positions
        )
        if already_in:
            return False, "Already have an open position in {}".format(instrument)
        return True, "OK"


class ExitManager:
    """Decide whether an open trade should be closed."""

    @staticmethod
    def should_exit(trade, current_premiums):
        for leg in trade.legs:
            if leg.symbol in current_premiums:
                leg.exit_premium = current_premiums[leg.symbol]

        collected = trade.total_premium_collected
        pnl       = trade.pnl

        profit_target = collected * config.PROFIT_TARGET_PCT
        if pnl >= profit_target:
            return True, "Profit target hit ({:.0f} >= {:.0f})".format(pnl, profit_target)

        stop_loss = collected * config.STOP_LOSS_MULTIPLIER
        if trade.current_premium >= stop_loss:
            return True, "Stop loss hit (current {:.0f} >= SL {:.0f})".format(
                trade.current_premium, stop_loss)

        for leg in trade.legs:
            try:
                expiry_date = datetime.strptime(leg.expiry, "%d%b%Y").date()
                if expiry_date == date.today() and datetime.now().hour >= 15:
                    return True, "Expiry day — closing before 3 PM"
            except ValueError:
                pass

        return False, ""


def build_symbol(instrument, strike, option_type, expiry):
    dt      = datetime.strptime(expiry, "%d%b%Y")
    compact = dt.strftime("%d%b%y").upper()
    return "{}{}{}{}".format(instrument, compact, strike, option_type)


# ── Strategy Registry ──────────────────────────────────────────────────────
#
# Strategy files live in strategies/ (a Python package).
# Import using the package prefix: strategies.strategy_<name>
#
# To add a new strategy:
#   1. Create  strategies/strategy_myNew.py
#   2. Add one line in _build_registry() below
#   3. Set ACTIVE_STRATEGY = "myNew" in config.py  — nothing else changes
#
def _build_registry():
    from strategies.strategy_shortStrangle        import ShortStrangleStrategy
    from strategies.strategy_shortStrangle_Adjust import ShortStrangleAdjustStrategy
    from strategies.strategy_intradayShortSell    import IntradayShortSellStrategy
    from strategies.strategy_hniStrategy          import HniStrategy
    return {
        ShortStrangleStrategy.NAME:       ShortStrangleStrategy,
        ShortStrangleAdjustStrategy.NAME: ShortStrangleAdjustStrategy,
        IntradayShortSellStrategy.NAME:   IntradayShortSellStrategy,
        HniStrategy.NAME:                 HniStrategy,
    }


def get_strategy(name):
    registry = _build_registry()
    if name not in registry:
        raise ValueError(
            "Unknown strategy '{}'. Registered: {}".format(name, list(registry.keys()))
        )
    return registry[name]()
