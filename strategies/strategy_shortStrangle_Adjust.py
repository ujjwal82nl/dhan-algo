from __future__ import annotations

"""
strategy_shortStrangle_Adjust.py — Strategy: "shortStrangle_Adjust"

Moved to strategies/ folder.

Entry  : sell OTM CE + PE near TARGET_DELTA
Exit   : 70% of max profit, or Friday 3:16 PM
Adjust : when |CE_ltp - PE_ltp| * qty > adj_entry_premium (the Rs. threshold)

State stored on the Trade object:
  trade.adj_entry_premium  — Rs. threshold = ADJUST_THRESHOLD * total_premium_collected
                              Recalculated after every adjustment from all open legs.
  trade.adj_count          — number of adjustments completed
  trade.adj_ce_strike_low  — lowest CE strike allowed (= original PE strike)
  trade.adj_pe_strike_high — highest PE strike allowed (= original CE strike)
  trade.adj_straddle       — True once CE strike == PE strike
"""

import logging
import time
from datetime import datetime, date, timedelta

# strategy_base is a sibling file inside this package
from strategies.strategy_base import BaseStrategy, EntrySignal

import config

logger = logging.getLogger(__name__)

STRATEGY_NAME    = "shortStrangle_Adjust"
ADJUST_THRESHOLD = 0.40


class ShortStrangleAdjustStrategy(BaseStrategy):

    NAME         = STRATEGY_NAME
    DESCRIPTION  = "Short strangle with rolling adjustment on premium imbalance"
    PRODUCT_TYPE = "MARGIN"

    @staticmethod
    def _step(instrument):
        return 50 if instrument == "NIFTY" else 100

    # ── Entry ──────────────────────────────────────────────────────────

    def entry_criteria(self, context):
        instrument  = context["instrument"]
        oc          = context["option_chain"]
        open_trades = context["open_trades"]

        no_entry_day = self.cfg.get("STRADDLE_NO_ENTRY_WEEKDAY", 4)
        if not context.get("allow_reentry_on_time_exit") and datetime.now().weekday() == no_entry_day:
            logger.info("[%s][%s] Skipping new entry on blocked weekday (%s)",
                        instrument, STRATEGY_NAME, datetime.now().strftime("%A"))
            return None

        already_in = any(
            t.instrument == instrument and t.strategy == self.NAME and t.status == "OPEN"
            for t in open_trades
        )
        if already_in:
            logger.info("[%s][%s] Already in position — skip entry",
                        instrument, STRATEGY_NAME)
            return None

        target_delta = self.cfg.get("TARGET_DELTA", config.TARGET_DELTA)
        max_delta    = self.cfg.get("MAX_DELTA", config.MAX_DELTA)
        min_premium  = self.cfg.get("MIN_PREMIUM", config.MIN_PREMIUM)
        lots         = self.cfg.get("MAX_LOTS_PER_TRADE", config.MAX_LOTS_PER_TRADE)

        ce_candidates = oc[
            (oc["CE Delta"] >= target_delta - 0.05) &
            (oc["CE Delta"] <= min(target_delta + 0.05, max_delta))
        ]
        pe_candidates = oc[
            (oc["PE Delta"].abs() >= target_delta - 0.05) &
            (oc["PE Delta"].abs() <= min(target_delta + 0.05, max_delta))
        ]

        if ce_candidates.empty or pe_candidates.empty:
            logger.info("[%s][%s] No strikes in delta range — skip",
                        instrument, STRATEGY_NAME)
            return None

        ce_row = ce_candidates.sort_values("CE OI").iloc[-1]
        pe_row = pe_candidates.sort_values("PE OI").iloc[-1]

        ce_ltp = float(ce_row["CE LTP"])
        pe_ltp = float(pe_row["PE LTP"])

        if (ce_ltp + pe_ltp) < min_premium:
            logger.info("[%s][%s] Combined premium Rs.%.1f below MIN — skip",
                        instrument, STRATEGY_NAME, ce_ltp + pe_ltp)
            return None

        logger.info("[%s][%s] Entry signal: CE %d @ Rs.%.1f | PE %d @ Rs.%.1f",
                    instrument, STRATEGY_NAME,
                    int(ce_row["Strike Price"]), ce_ltp,
                    int(pe_row["Strike Price"]), pe_ltp)

        return EntrySignal(
            strategy_name=self.NAME,
            legs=[
                {
                    "strike":      int(ce_row["Strike Price"]),
                    "option_type": "CE",
                    "transaction": "SELL",
                    "ltp":         ce_ltp,
                    "lots":        lots,
                },
                {
                    "strike":      int(pe_row["Strike Price"]),
                    "option_type": "PE",
                    "transaction": "SELL",
                    "ltp":         pe_ltp,
                    "lots":        lots,
                },
            ],
        )

    # ── Exit ───────────────────────────────────────────────────────────

    def exit_criteria(self, context):
        trade = context["trade"]
        ltps  = context["ltps"]

        for leg in trade.legs:
            if leg.symbol in ltps:
                leg.exit_premium = ltps[leg.symbol]

        collected     = trade.total_premium_collected
        pnl           = trade.pnl
        profit_target = collected * self.cfg.get("PROFIT_TARGET_PCT", config.PROFIT_TARGET_PCT)

        if collected > 0 and pnl >= profit_target:
            return True, "{}_target_hit ({:.0f} >= {:.0f})".format(
                STRATEGY_NAME, pnl, profit_target)

        stop_loss_limit = -(collected * self.cfg.get("STOP_LOSS_MULTIPLIER", config.STOP_LOSS_MULTIPLIER))
        if collected > 0 and pnl <= stop_loss_limit:
            return True, "{}_sl_hit ({:.0f} <= {:.0f})".format(
                STRATEGY_NAME, pnl, stop_loss_limit)

        now = datetime.now()
        if now.weekday() == 4 and (now.hour, now.minute) >= (15, 16):
            return True, "{}_friday_expiry_close".format(STRATEGY_NAME)

        # If Friday is a market holiday, move the Friday time exit to Thursday (>= 15:16)
        if now.weekday() == 3 and (now.hour, now.minute) >= (15, 16):
            tomorrow_str = (now.date() + timedelta(days=1)).strftime("%Y-%m-%d")
            if tomorrow_str in getattr(config, "MARKET_HOLIDAYS", set()):
                return True, "{}_thursday_pre_holiday_close".format(STRATEGY_NAME)

        # Also close on the contract's own expiry day (>= 15:16) or if past expiry
        for leg in trade.legs:
            if leg.status != "OPEN" or not leg.expiry:
                continue
            exp_date = None
            for fmt in ("%Y-%m-%d", "%d%b%Y"):
                try:
                    exp_date = datetime.strptime(leg.expiry.strip(), fmt).date()
                    break
                except ValueError:
                    continue
            if exp_date is not None:
                if now.date() > exp_date or (now.date() == exp_date and (now.hour, now.minute) >= (15, 16)):
                    return True, "{}_expiry_day_close".format(STRATEGY_NAME)

        return False, ""

    def adjustment_done(self, context):
        return False

    # ── Check and adjust ───────────────────────────────────────────────

    def check_and_adjust(self, context):
        """
        Called every scan cycle BEFORE exit_criteria.

        Returns (adjusted, closed_leg, new_leg, reset_signal).
        reset_signal is a dict when a full straddle reset is triggered,
        None for normal single-leg adjustments and no-ops.
        """
        trade  = context["trade"]
        ltps   = context["ltps"]
        oc     = context["option_chain"]
        broker = context["broker"]

        adj_threshold = self.cfg.get("ADJUST_THRESHOLD", ADJUST_THRESHOLD)
        straddle_action = self.cfg.get("STRADDLE_ACTION", "hold")
        product_type = self.cfg.get("PRODUCT_TYPE", self.PRODUCT_TYPE)
        is_paper = self.cfg.get("PAPER_TRADING", config.PAPER_TRADING)

        # ── Initialise state on first call ─────────────────────────────
        if not hasattr(trade, "adj_entry_premium"):
            ce_leg = self._ce_leg(trade)
            pe_leg = self._pe_leg(trade)
            if ce_leg is None or pe_leg is None:
                return False, None, None, None

            trade.adj_entry_premium  = adj_threshold * trade.total_premium_collected
            trade.adj_count          = 0
            trade.adj_straddle       = False
            trade.adj_ce_strike_low  = pe_leg.strike
            trade.adj_pe_strike_high = ce_leg.strike

            logger.info(
                "[%s][%s] Adjustment state initialised | "
                "total_premium=Rs.%.0f | threshold=Rs.%.0f",
                trade.trade_id, STRATEGY_NAME,
                trade.total_premium_collected,
                trade.adj_entry_premium,
            )

        # ── Already at straddle — act on STRADDLE_ACTION ───────────────
        if trade.adj_straddle:
            if straddle_action == "reset_next_expiry":
                return self._straddle_reset(context)
            logger.info("[%s][%s] Already at straddle — holding (action=%s)",
                        trade.trade_id, STRATEGY_NAME, straddle_action)
            return False, None, None, None

        ce_leg = self._ce_leg(trade)
        pe_leg = self._pe_leg(trade)
        if ce_leg is None or pe_leg is None:
            return False, None, None, None

        ce_ltp = ltps.get(ce_leg.symbol, ce_leg.entry_price)
        pe_ltp = ltps.get(pe_leg.symbol, pe_leg.entry_price)
        qty    = ce_leg.quantity

        # ── Trigger check (all values in total Rs.) ────────────────────
        imbalance_total = abs(ce_ltp - pe_ltp) * qty
        if imbalance_total <= trade.adj_entry_premium:
            logger.info(
                "[%s][%s] NO Adjustment: CE=%.1f PE=%.1f imbalance=Rs.%d threshold=Rs.%d",
                trade.trade_id, STRATEGY_NAME,
                ce_ltp, pe_ltp,
                round(imbalance_total), round(trade.adj_entry_premium),
            )
            return False, None, None, None

        logger.info(
            "[%s][%s] Adjustment triggered: "
            "CE_ltp=%.1f PE_ltp=%.1f imbalance_Rs=%.0f threshold_Rs=%.0f (adj#%d)",
            trade.trade_id, STRATEGY_NAME,
            ce_ltp, pe_ltp, imbalance_total, trade.adj_entry_premium,
            trade.adj_count + 1,
        )

        # ── Identify profitable leg ────────────────────────────────────
        if ce_ltp < pe_ltp:
            profit_leg = ce_leg
            target_ltp = pe_ltp
            roll_side  = "CE"
        else:
            profit_leg = pe_leg
            target_ltp = ce_ltp
            roll_side  = "PE"

        # ── Find new strike ────────────────────────────────────────────
        new_row = self._find_strike_by_ltp(
            oc                = oc,
            option_type       = roll_side,
            target_ltp        = target_ltp,
            ce_floor          = trade.adj_ce_strike_low,
            pe_ceiling        = trade.adj_pe_strike_high,
            current_ce_strike = ce_leg.strike,
            current_pe_strike = pe_leg.strike,
            roll_side         = roll_side,
        )

        if new_row is None:
            logger.warning("[%s][%s] No valid strike for roll — skip adjustment",
                           trade.trade_id, STRATEGY_NAME)
            return False, None, None, None

        new_strike = int(new_row["Strike Price"])
        new_ltp    = float(new_row["{} LTP".format(roll_side)])
        _, new_symbol = broker.resolve_option_contract(
            trade.instrument, trade.exchange, profit_leg.expiry, new_strike, roll_side
        )

        # ── Straddle guard — dispatch to STRADDLE_ACTION ───────────────
        if roll_side == "CE":
            will_be_straddle = (new_strike <= pe_leg.strike)
        else:
            will_be_straddle = (new_strike >= ce_leg.strike)

        if will_be_straddle:
            trade.adj_straddle = True
            if straddle_action == "reset_next_expiry":
                logger.info(
                    "[%s][%s] Straddle boundary reached — dispatching reset_next_expiry",
                    trade.trade_id, STRATEGY_NAME,
                )
                return self._straddle_reset(context)
            # "hold" — clamp to the straddle strike
            logger.info("[%s][%s] Straddle boundary reached — clamping (action=%s)",
                        trade.trade_id, STRATEGY_NAME, straddle_action)
            straddle_strike = pe_leg.strike if roll_side == "CE" else ce_leg.strike
            straddle_row    = oc[oc["Strike Price"] == straddle_strike]
            if straddle_row.empty:
                logger.warning("[%s][%s] Straddle strike %d not in chain",
                               trade.trade_id, STRATEGY_NAME, straddle_strike)
                return False, None, None, None
            row_data   = straddle_row.iloc[0]
            new_strike = straddle_strike
            new_ltp    = float(row_data["{} LTP".format(roll_side)])
            _, new_symbol = broker.resolve_option_contract(
                trade.instrument, trade.exchange, profit_leg.expiry, new_strike, roll_side
            )

        # ── Exchange for order placement ───────────────────────────────
        order_exchange = (
            "BFO" if trade.instrument == "SENSEX"
            else ("NFO" if trade.exchange == "INDEX" else trade.exchange)
        )

        # ── Close profitable leg ───────────────────────────────────────
        logger.info("[%s][%s] Closing profitable %s leg %s @ Rs.%.1f",
                    trade.trade_id, STRATEGY_NAME,
                    roll_side, profit_leg.symbol, ltps.get(profit_leg.symbol, 0))

        close_order_id = broker.place_buy_order(
            profit_leg.symbol, profit_leg.quantity,
            exchange=order_exchange, trade_type=product_type,
            paper_trading=is_paper,
        )
        if not close_order_id:
            logger.error("[%s][%s] Failed to close %s leg — aborting adjustment",
                         trade.trade_id, STRATEGY_NAME, roll_side)
            return False, None, None, None

        profit_leg.exit_premium = broker.get_executed_price(
            close_order_id,
            paper_ltp=ltps.get(profit_leg.symbol, profit_leg.entry_price),
            paper_trading=is_paper,
        )
        profit_leg.status = "CLOSED"
        time.sleep(1)

        # ── Sell new strike ────────────────────────────────────────────
        logger.info("[%s][%s] Selling new %s strike %d @ Rs.%.1f",
                    trade.trade_id, STRATEGY_NAME, roll_side, new_strike, new_ltp)

        new_order_id = broker.place_sell_order(
            new_symbol, profit_leg.quantity,
            exchange=order_exchange, trade_type=product_type,
            paper_trading=is_paper,
        )
        if not new_order_id:
            logger.error("[%s][%s] Failed to open new %s leg — adjustment incomplete",
                         trade.trade_id, STRATEGY_NAME, roll_side)
            return False, None, None, None

        new_fill = broker.get_executed_price(new_order_id, paper_ltp=new_ltp, paper_trading=is_paper)
        time.sleep(1)

        # ── Append new leg (retain closed leg so booked P&L is preserved) ─
        from strategies import OptionLeg

        new_leg = OptionLeg(
            symbol        = new_symbol,
            instrument    = trade.instrument,
            exchange      = trade.exchange,
            expiry        = profit_leg.expiry,
            strike        = new_strike,
            option_type   = roll_side,
            transaction   = "SELL",
            lots          = profit_leg.lots,
            quantity      = profit_leg.quantity,
            entry_price   = new_fill,
            entry_premium = new_fill * profit_leg.quantity,
            order_id      = new_order_id,
        )

        trade.legs.append(new_leg)
        trade.adj_count += 1

        # ── Recalculate threshold from all currently open legs ─────────
        new_total_premium       = sum(
            l.entry_premium for l in trade.legs if l.status == "OPEN"
        )
        trade.adj_entry_premium = adj_threshold * new_total_premium

        logger.info(
            "[%s][%s] Adjustment #%d complete: new %s %s strike=%d "
            "entry_price=Rs.%.1f entry_premium=Rs.%.0f | "
            "new_total_premium=Rs.%.0f | new_threshold=Rs.%.0f | Straddle=%s",
            trade.trade_id, STRATEGY_NAME, trade.adj_count,
            roll_side, new_symbol, new_strike,
            new_fill, new_fill * profit_leg.quantity,
            new_total_premium, trade.adj_entry_premium,
            trade.adj_straddle,
        )

        return True, profit_leg, new_leg, None

    # ── Straddle reset ─────────────────────────────────────────────────

    def _straddle_reset(self, context):
        """
        Close ALL open legs, then return a reset_signal dict so
        options_bot.py can attempt a fresh entry on the next expiry.
        """
        trade  = context["trade"]
        ltps   = context["ltps"]
        broker = context["broker"]

        order_exchange = (
            "BFO" if trade.instrument == "SENSEX"
            else ("NFO" if trade.exchange == "INDEX" else trade.exchange)
        )
        product_type   = self.cfg.get("PRODUCT_TYPE", self.PRODUCT_TYPE)
        is_paper       = self.cfg.get("PAPER_TRADING", config.PAPER_TRADING)
        no_entry_day   = self.cfg.get("STRADDLE_NO_ENTRY_WEEKDAY", 4)
        is_blocked_day = (datetime.now().weekday() == no_entry_day)

        logger.info(
            "[%s][%s] Straddle reset: closing all %d open leg(s)%s",
            trade.trade_id, STRATEGY_NAME,
            sum(1 for l in trade.legs if l.status == "OPEN"),
            " | re-entry BLOCKED (blocked weekday)" if is_blocked_day else "",
        )

        all_closed = True
        for leg in trade.legs:
            if leg.status != "OPEN":
                continue
            order_id = broker.place_buy_order(
                leg.symbol, leg.quantity,
                exchange=order_exchange, trade_type=product_type,
                paper_trading=is_paper,
            )
            if order_id:
                leg.exit_premium = broker.get_executed_price(
                    order_id,
                    paper_ltp=ltps.get(leg.symbol, leg.entry_price),
                    paper_trading=is_paper,
                )
                leg.status = "CLOSED"
                logger.info(
                    "[%s][%s] Reset: closed %s %s @ Rs.%.1f",
                    trade.trade_id, STRATEGY_NAME,
                    leg.option_type, leg.symbol,
                    leg.exit_premium or 0,
                )
            else:
                all_closed = False
                logger.error(
                    "[%s][%s] Reset: failed to close leg %s — aborting reset",
                    trade.trade_id, STRATEGY_NAME, leg.symbol,
                )

        if not all_closed:
            trade.adj_straddle = False
            return False, None, None, None

        base_expiry_idx = (
            trade.expiry_index
            if getattr(trade, "expiry_index", None) is not None
            else self.cfg.get("EXPIRY_INDEX", config.EXPIRY_INDEX)
        )
        reset_signal = {
            "instrument":   trade.instrument,
            "exchange":     trade.exchange,
            "expiry_index": base_expiry_idx + 1,
            "lots":         max(l.lots for l in trade.legs) if trade.legs
                            else self.cfg.get("MAX_LOTS_PER_TRADE", config.MAX_LOTS_PER_TRADE),
            "re_entry":     not is_blocked_day,
        }

        logger.info(
            "[%s][%s] Reset complete | re_entry=%s | next expiry index=%d",
            trade.trade_id, STRATEGY_NAME,
            reset_signal["re_entry"], reset_signal["expiry_index"],
        )

        return True, None, None, reset_signal

    # ── Helpers ────────────────────────────────────────────────────────

    @staticmethod
    def _ce_leg(trade):
        return next(
            (l for l in trade.legs if l.option_type == "CE" and l.status == "OPEN"),
            None,
        )

    @staticmethod
    def _pe_leg(trade):
        return next(
            (l for l in trade.legs if l.option_type == "PE" and l.status == "OPEN"),
            None,
        )

    @staticmethod
    def _find_strike_by_ltp(oc, option_type, target_ltp,
                             ce_floor, pe_ceiling,
                             current_ce_strike, current_pe_strike,
                             roll_side):
        ltp_col = "{} LTP".format(option_type)

        if roll_side == "CE":
            candidates = oc[
                (oc["Strike Price"] <  current_ce_strike) &
                (oc["Strike Price"] >= ce_floor) &
                (oc[ltp_col].notna()) &
                (oc[ltp_col] > 0)
            ].copy()
        else:
            candidates = oc[
                (oc["Strike Price"] >  current_pe_strike) &
                (oc["Strike Price"] <= pe_ceiling) &
                (oc[ltp_col].notna()) &
                (oc[ltp_col] > 0)
            ].copy()

        if candidates.empty:
            return None

        candidates["_ltp_dist"] = (candidates[ltp_col] - target_ltp).abs()
        return candidates.loc[candidates["_ltp_dist"].idxmin()]
