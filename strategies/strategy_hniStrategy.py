from __future__ import annotations

"""
strategy_hniStrategy.py — Strategy: "hniStrategy"

Weekly NIFTY 1:3:2 Call Ratio Spread (positional, 8 DTE).
Entry  : Monday 09:45–09:48 IST (Tuesday fallback if Monday was a holiday).
         If spot/ATM is x50, round up to next x100.
         BUY 1x (ATM+200) CE, SELL 3x (ATM+400) CE, BUY 2x (ATM+600) CE.
         Requires 0 < Net Credit <= 0.6% of capital (Rs.900 per 1x lot);
         otherwise shifts the entire 1:3:2 structure outward in +100 pt steps.
Exit   : +1% TP on capital, -1% SL on capital, or Friday 15:20 IST.
"""

import logging
from datetime import datetime, date, timedelta

from strategies.strategy_base import BaseStrategy, EntrySignal
import config

logger = logging.getLogger(__name__)

STRATEGY_NAME = "hniStrategy"


class HniStrategy(BaseStrategy):

    NAME         = STRATEGY_NAME
    PRODUCT_TYPE = "MARGIN"
    UNDERLYINGS  = [("NIFTY", "INDEX")]
    DESCRIPTION  = "Weekly NIFTY 1:3:2 Call Ratio Spread (8 DTE, +1% TP / -1% SL / Fri 15:20)"

    # ── Helpers ────────────────────────────────────────────────────────

    @staticmethod
    def _round_atm_x100(atm_strike: int) -> int:
        """If ATM is x50, round up to next x100."""
        atm = int(atm_strike)
        if atm % 100 == 50:
            return atm + 50
        return atm

    def _is_entry_day(self, today: date) -> bool:
        entry_wd = self.cfg.get("ENTRY_WEEKDAY", 0)
        if today.weekday() == entry_wd:
            return True
        # Tuesday fallback if Monday was a market holiday
        if today.weekday() == entry_wd + 1:
            prev_day = (today - timedelta(days=1)).strftime("%Y-%m-%d")
            if prev_day in getattr(config, "MARKET_HOLIDAYS", set()):
                return True
        return False

    @staticmethod
    def _is_in_window(start_hm, end_hm, now: datetime) -> bool:
        return start_hm <= (now.hour, now.minute) <= end_hm

    # ── Entry ──────────────────────────────────────────────────────────

    def entry_criteria(self, context):
        instrument  = context["instrument"]
        oc          = context["option_chain"]
        atm_strike  = context["atm_strike"]
        lot_size    = context["lot_size"]
        open_trades = context["open_trades"]

        if instrument != "NIFTY":
            return None

        today = date.today()
        if not self._is_entry_day(today):
            return None

        now = datetime.now()
        t_start = self.cfg.get("ENTRY_TIME_START", (9, 45))
        t_end   = self.cfg.get("ENTRY_TIME_END", (9, 48))
        if not self._is_in_window(t_start, t_end, now):
            return None

        already_in = any(
            t.instrument == instrument and t.strategy == self.NAME and t.status == "OPEN"
            for t in open_trades
        )
        if already_in:
            logger.info("[%s][%s] Already in position — skip entry", instrument, STRATEGY_NAME)
            return None

        base_lots  = self.cfg.get("BASE_LOTS", 1)
        cap_per    = self.cfg.get("CAPITAL_PER_BASE_LOT", 150000)
        capital    = cap_per * base_lots
        max_credit = capital * self.cfg.get("MAX_CREDIT_PCT", 0.006)
        offsets    = self.cfg.get("LEG_OFFSETS", (200, 400, 600))
        shift_step = self.cfg.get("SHIFT_STEP", 100)

        base_atm = self._round_atm_x100(atm_strike)
        max_chain_strike = int(oc["Strike Price"].max())

        shift = 0
        chosen = None
        while base_atm + offsets[2] + shift <= max_chain_strike:
            k1 = base_atm + offsets[0] + shift
            k2 = base_atm + offsets[1] + shift
            k3 = base_atm + offsets[2] + shift

            r1 = oc[oc["Strike Price"] == k1]
            r2 = oc[oc["Strike Price"] == k2]
            r3 = oc[oc["Strike Price"] == k3]

            if not r1.empty and not r2.empty and not r3.empty:
                ltp1 = float(r1.iloc[0]["CE LTP"])
                ltp2 = float(r2.iloc[0]["CE LTP"])
                ltp3 = float(r3.iloc[0]["CE LTP"])

                if ltp1 > 0 and ltp2 > 0 and ltp3 > 0:
                    net_credit_unit = (3.0 * ltp2) - (1.0 * ltp1) - (2.0 * ltp3)
                    net_credit_rs = net_credit_unit * base_lots * lot_size

                    if 0 < net_credit_rs <= max_credit:
                        chosen = (k1, ltp1, k2, ltp2, k3, ltp3, net_credit_rs, shift)
                        break

            shift += shift_step

        if chosen is None:
            logger.info(
                "[%s][%s] No 1:3:2 Call Ratio strikes satisfy 0 < credit <= Rs.%.0f — skip week",
                instrument, STRATEGY_NAME, max_credit,
            )
            return None

        k1, ltp1, k2, ltp2, k3, ltp3, net_credit_rs, used_shift = chosen
        logger.info(
            "[%s][%s] Entry signal (ATM=%d->%d, shift=+%d): "
            "BUY %dx %dCE@%.1f | SELL %dx %dCE@%.1f | BUY %dx %dCE@%.1f | Net Credit=Rs.%.0f",
            instrument, STRATEGY_NAME, atm_strike, base_atm, used_shift,
            1 * base_lots, k1, ltp1,
            3 * base_lots, k2, ltp2,
            2 * base_lots, k3, ltp3,
            net_credit_rs,
        )

        # Place BUY legs first for margin benefit / protection
        return EntrySignal(
            strategy_name=self.NAME,
            legs=[
                {
                    "strike":      k1,
                    "option_type": "CE",
                    "transaction": "BUY",
                    "ltp":         ltp1,
                    "lots":        1 * base_lots,
                    "role":        "ratio_buy_near",
                },
                {
                    "strike":      k3,
                    "option_type": "CE",
                    "transaction": "BUY",
                    "ltp":         ltp3,
                    "lots":        2 * base_lots,
                    "role":        "ratio_buy_far",
                },
                {
                    "strike":      k2,
                    "option_type": "CE",
                    "transaction": "SELL",
                    "ltp":         ltp2,
                    "lots":        3 * base_lots,
                    "role":        "ratio_sell_mid",
                },
            ],
        )

    # ── Exit ───────────────────────────────────────────────────────────

    def exit_criteria(self, context):
        trade = context["trade"]
        ltps  = context["ltps"]

        for leg in trade.legs:
            if leg.symbol in ltps and leg.status == "OPEN":
                leg.exit_premium = ltps[leg.symbol]

        base_lots = self.cfg.get("BASE_LOTS", 1)
        capital   = self.cfg.get("CAPITAL_PER_BASE_LOT", 150000) * base_lots
        target_rs = capital * self.cfg.get("TARGET_PCT", 0.01)
        sl_rs     = -(capital * self.cfg.get("SL_PCT", 0.01))
        pnl       = trade.pnl

        if pnl >= target_rs:
            return True, "{}_target_hit ({:.0f} >= {:.0f})".format(STRATEGY_NAME, pnl, target_rs)

        if pnl <= sl_rs:
            return True, "{}_sl_hit ({:.0f} <= {:.0f})".format(STRATEGY_NAME, pnl, sl_rs)

        fri_time = self.cfg.get("FRIDAY_EXIT_TIME", (15, 20))
        now = datetime.now()
        if now.weekday() == 4 and (now.hour, now.minute) >= fri_time:
            return True, "{}_friday_close".format(STRATEGY_NAME)

        return False, ""

    # ── Adjustment ─────────────────────────────────────────────────────

    def adjustment_done(self, context):
        return False
