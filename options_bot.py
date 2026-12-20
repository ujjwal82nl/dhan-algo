from __future__ import annotations
from tabulate import tabulate

"""
options_bot.py — Main entry point.
Run: python options_bot.py

Flow every scan cycle:
  1. Check market hours
  2. Fetch index spot prices
  3. Scan for entry conditions on NIFTY / BANKNIFTY
  4. Place orders if conditions met
  5. Monitor open positions for exit
  6. Update CSV tracker
"""

import logging
import os
import time
from datetime import datetime, date
from typing import List

import config
from broker import DhanBroker, get_tsl_client, generate_bool
from strategies import (
    OptionLeg, Trade, StrikeSelector, EntryFilter, ExitManager, get_strategy
)
import csv_tracker as tracker

# ── Logging setup ──────────────────────────────────────────────────
os.makedirs("logs", exist_ok=True)
logging.basicConfig(
    level=getattr(logging, config.LOG_LEVEL),
    format="%(asctime)s | %(levelname)-8s | %(message)s",
    handlers=[
        logging.FileHandler(config.LOG_FILE),
        logging.StreamHandler(),
    ]
)
logger = logging.getLogger(__name__)


# ── Helpers ────────────────────────────────────────────────────────

def is_market_open():
    now = datetime.now().strftime("%H:%M")
    print (f"Now: {now} | Market Hours: {config.MARKET_OPEN} - {config.MARKET_CLOSE}")
    return config.MARKET_OPEN <= now <= config.MARKET_CLOSE


def compute_daily_loss(closed_trades):
    today = date.today()
    today_closed = [t for t in closed_trades if (t.exit_date or t.entry_date) == today]
    return sum(max(0, -t.pnl) for t in today_closed)


# ── Core logic ─────────────────────────────────────────────────────

class OptionsBot:

    def __init__(self):
        tsl                = get_tsl_client("pin_totp")
        self.broker        = DhanBroker(tsl)
        self.open_trades:   List[Trade] = []
        self.closed_trades: List[Trade] = []
        self.strategy = get_strategy(config.ACTIVE_STRATEGY)

        tracker.create_tracker()

        resumed = tracker.load_open_positions()
        if resumed:
            self.open_trades.extend(resumed)
            logger.info(
                "Resumed %d open position(s) from CSV tracker — "
                "skipping new entry until these are resolved.", len(resumed),
            )

        logger.info(
            "OptionsBot initialised — strategy: %s | instruments: %s",
            self.strategy.NAME,
            [item[0] for item in self.strategy.get_active_underlyings(self.broker)],
        )

    def show_open_positions(self, trade, ltp_map):
        """
        Formats and logs open legs using already fetched LTP data.
        """
        # 1. Extract only the legs that are currently OPEN
        open_legs = [leg for leg in trade.legs if leg.status == "OPEN"]
        
        if not open_legs:
            return

        # 2. Build the table rows using the provided ltp_map
        table_data = []
        for leg in open_legs:
            # Use .get() to avoid crashes if a symbol is missing from the map
            ltp = ltp_map.get(leg.symbol, leg.entry_price)
            pnl = (
                (leg.entry_price - ltp) * leg.quantity
                if leg.transaction == "SELL"
                else (ltp - leg.entry_price) * leg.quantity
            )
            
            table_data.append([
                leg.symbol, 
                leg.quantity, 
                f"{leg.entry_price:.2f}", 
                f"{ltp:.2f}",
                f"{pnl:.2f}"
            ])

        # 3. Create the table string
        table_output = tabulate(
            table_data, 
            headers=["SYMBOL", "QTY", "ENTRY", "LTP", "PNL"], 
            tablefmt="pipe",
            numalign="right"
        )

        # 4. Log the output
        logger.info("[%s][%s] Strategy Snapshot:\n%s",
                        trade.trade_id, 
                        self.strategy.NAME, 
                        table_output)

    def _make_trade_id(self, instrument):
        """Two-letter prefix from instrument + timestamp."""
        ts = datetime.now().strftime("%Y%m%d%H%M")
        return "{}-{}".format(instrument[:2].upper(), ts)

    # ── Entry ──────────────────────────────────────────────────────────

    def try_entry(self, instrument, exchange, expiry_index=None):
        """
        Fetch market data for *instrument* on *exchange*, build context,
        call strategy.entry_criteria(), place orders.
        exchange is always taken from config.INSTRUMENTS — never hardcoded.
        """
        idx = expiry_index if expiry_index is not None else config.EXPIRY_INDEX

        # Option chain: exchange string comes from config, not hardcoded
        atm_strike, oc = self.broker.get_option_chain(
            underlying  = instrument,
            exchange    = exchange,
            expiry      = idx,
            num_strikes = config.NUM_STRIKES,
        )
        expiry   = self.broker.get_expiry_list(instrument, exchange)[idx]
        lot_size = self.broker.get_lot_size_from_chain(instrument, oc)

        logger.info("[%s/%s][%s] ATM=%s | Expiry=%s",
                    instrument, exchange, self.strategy.NAME, atm_strike, expiry)

        daily_loss = compute_daily_loss(self.closed_trades)
        ef = EntryFilter(self.open_trades, daily_loss)
        ok, reason = ef.can_enter(instrument, self.strategy.NAME)
        if not ok:
            logger.info("[%s] SKIP: %s", instrument, reason)
            return

        context = {
            "instrument":    instrument,
            "exchange":      exchange,        # ← now in context for strategies
            "atm_strike":    atm_strike,
            "expiry":        expiry,
            "option_chain":  oc,
            "lot_size":      lot_size,
            "open_trades":   self.open_trades,
            "closed_trades": self.closed_trades,
            "broker":        self.broker,
        }

        signal = self.strategy.entry_criteria(context)
        if signal is None:
            logger.info("[%s][%s] No entry signal this cycle",
                        instrument, self.strategy.NAME)
            return

        trade = Trade(
            trade_id     = self._make_trade_id(instrument),
            instrument   = instrument,
            exchange     = exchange,            # ← stored on Trade
            strategy     = self.strategy.NAME,
            expiry_index = idx,
        )

        strategy_product_type = getattr(self.strategy, "PRODUCT_TYPE", None)

        for leg_def in signal.legs:
            sec_id = leg_def["security_id"]
            symbol = self.broker.get_security_name(sec_id)
            qty    = leg_def["lots"] * lot_size
            ltp    = leg_def.get("ltp", 0.0)
            txn    = leg_def["transaction"]   # "SELL" or "BUY"
            ttype  = leg_def.get("trade_type") or strategy_product_type

            # Order placement: exchange for F&O legs is the instrument's own exchange.
            # INDEX options trade on NFO (or BFO for SENSEX); MCX options trade on MCX.
            order_exchange = "BFO" if instrument == "SENSEX" else ("NFO" if exchange == "INDEX" else exchange)
            if txn == "SELL":
                order_id = self.broker.place_sell_order(symbol, qty,
                                                        exchange=order_exchange,
                                                        trade_type=ttype)
            else:
                order_id = self.broker.place_buy_order(symbol, qty,
                                                       exchange=order_exchange,
                                                       trade_type=ttype)
            time.sleep(1)

            if not order_id:
                logger.error("[%s] Order failed for %s — aborting trade",
                             instrument, symbol)
                return

            fill = self.broker.get_executed_price(order_id, paper_ltp=ltp)

            col_sid = "CE SECURITY_ID" if leg_def["option_type"] == "CE" \
                      else "PE SECURITY_ID"
            match  = oc[oc[col_sid] == sec_id]
            strike = int(match["Strike Price"].iloc[0]) if not match.empty else 0

            trade.legs.append(OptionLeg(
                symbol        = symbol,
                instrument    = instrument,
                exchange      = exchange,     # ← stored on OptionLeg
                expiry        = expiry,
                strike        = strike,
                option_type   = leg_def["option_type"],
                transaction   = txn,              # ← stored on every leg
                lots          = leg_def["lots"],
                quantity      = qty,
                entry_price   = fill,
                entry_premium = fill * qty,
                order_id      = order_id,
                role          = leg_def.get("role", ""),
            ))

        self.open_trades.append(trade)
        tracker.add_open_position(trade)
        logger.info("[%s/%s][%s] Trade opened: %s | Credit Rs.%.0f",
                    instrument, exchange, self.strategy.NAME,
                    trade.trade_id, trade.total_premium_collected)

    # ── Exit monitoring ────────────────────────────────────────────

    def monitor_exits(self):
        """Call strategy exit/adjustment logic per open trade."""

        for trade in list(self.open_trades):
            if trade.strategy != self.strategy.NAME:
                continue

            symbols = [leg.symbol for leg in trade.legs if leg.status == "OPEN"]
            if not symbols:
                should_exit, reason = self.strategy.exit_criteria({
                    "trade":        trade,
                    "ltps":         {},
                    "instrument":   trade.instrument,
                    "exchange":     trade.exchange,
                    "atm_strike":   0,
                    "option_chain": None,
                    "broker":       self.broker,
                })
                if should_exit:
                    trade.status = "CLOSED"
                    trade.exit_date = date.today()
                    self.open_trades.remove(trade)
                    self.closed_trades.append(trade)
                    tracker.close_position(trade, exit_reason=reason)
                    logger.info("[%s][%s] Closed trade with no open legs: %s | P&L Rs.%.0f",
                                trade.trade_id, self.strategy.NAME, reason, trade.pnl)
                continue

            ltps = self.broker.get_ltp(symbols)
            if not ltps:
                logger.warning("[%s] LTP unavailable — skipping cycle", trade.trade_id)
                continue

            # Option chain refresh: match the trade's own expiry when available
            oc         = None
            atm_strike = 0
            expiry_idx = trade.expiry_index if trade.expiry_index is not None else config.EXPIRY_INDEX
            try:
                if trade.legs and trade.legs[0].expiry:
                    exp_list = self.broker.get_expiry_list(trade.instrument, trade.exchange)
                    if isinstance(exp_list, list) and trade.legs[0].expiry in exp_list:
                        expiry_idx = exp_list.index(trade.legs[0].expiry)
                        trade.expiry_index = expiry_idx
                result = self.broker.get_option_chain(
                    underlying  = trade.instrument,
                    exchange    = trade.exchange,   # ← from Trade, not hardcoded
                    expiry      = expiry_idx,
                    num_strikes = config.NUM_STRIKES,
                )
                if result is None or result[1] is None or result[1].empty:
                    logger.warning("[%s] Option chain unavailable — skipping cycle",
                                   trade.trade_id)
                    continue
                atm_strike, oc = result
            except Exception as e:
                logger.warning("[%s] Option chain refresh failed — skipping | %s",
                               trade.trade_id, e)
                continue

            # Show open legs with current LTPs for better visibility in logs
            self.show_open_positions(trade, ltps)

            exit_context = {
                "trade":        trade,
                "ltps":         ltps,
                "instrument":   trade.instrument,
                "exchange":     trade.exchange,     # ← available to strategies
                "atm_strike":   atm_strike,
                "option_chain": oc,
                "broker":       self.broker,
            }

            # Adjustment check before exit check
            if hasattr(self.strategy, "check_and_adjust"):
                adj_result = self.strategy.check_and_adjust(exit_context)
                if not isinstance(adj_result, tuple):
                    adj_result = (adj_result, None, None)
                # Unpack first 3 values — absorb any extra values gracefully
                adjusted     = adj_result[0]
                closed_leg   = adj_result[1] if len(adj_result) > 1 else None
                new_leg      = adj_result[2] if len(adj_result) > 2 else None
                reset_signal = adj_result[3] if len(adj_result) > 3 else None

                if adjusted:
                    tracker.update_open_position(trade)
                    if closed_leg and new_leg:
                        tracker.record_adjustment(
                            trade, closed_leg, new_leg,
                            adj_count   = getattr(trade, "adj_count", 1),
                            is_straddle = getattr(trade, "adj_straddle", False),
                        )
                    # ── Straddle reset ─────────────────────────────────────────
                    # _straddle_reset already closed all legs and got fills.
                    # We only need to: mark trade closed in memory + tracker,
                    # then optionally re-enter on the next expiry.
                    if reset_signal:
                        trade.status = "CLOSED"
                        trade.exit_date = date.today()
                        self.open_trades.remove(trade)
                        self.closed_trades.append(trade)
                        tracker.close_position(
                            trade, exit_reason="straddle_reset_next_expiry"
                        )
                        logger.info(
                            "[%s][%s] Straddle reset recorded | re_entry=%s | "
                            "next expiry index=%d",
                            trade.trade_id, self.strategy.NAME,
                            reset_signal.get("re_entry"),
                            reset_signal.get("expiry_index", config.EXPIRY_INDEX + 1),
                        )
 
                        if reset_signal.get("re_entry", False):
                            self.try_entry(
                                reset_signal["instrument"],
                                reset_signal["exchange"],
                                expiry_index=reset_signal["expiry_index"],
                            )
                        else:
                            logger.info(
                                "[%s] Re-entry blocked (blocked weekday)",
                                reset_signal["instrument"],
                            )
                    else:
                        logger.info(
                            "[%s][%s] Adjustment applied and recorded",
                            trade.trade_id, self.strategy.NAME,
                        )
                    continue
            should_exit, reason = self.strategy.exit_criteria(exit_context)

            # Ujjwal: commented out for not closing the positions.
            # if not should_exit and config.PAPER_TRADING and ltps and oc is not None:
            #     if generate_bool():
            #         should_exit = True
            #         reason      = "paper_sl_simulation"
            #         logger.info("[PAPER] Random SL simulation triggered for %s",
            #                     trade.trade_id)

            if not should_exit:
                continue

            logger.info("[%s][%s] EXIT triggered: %s | P&L Rs.%.0f",
                        trade.trade_id, self.strategy.NAME, reason, trade.pnl)

            adj_context = dict(exit_context)
            adj_context["exit_reason"] = reason
            if self.strategy.adjustment_done(adj_context):
                logger.info("[%s][%s] Adjustment applied — skipping close this cycle",
                            trade.trade_id, self.strategy.NAME)
                continue

            # Close all open legs
            order_exchange = "BFO" if trade.instrument == "SENSEX" else ("NFO" if trade.exchange == "INDEX" else trade.exchange)
            strategy_product_type = getattr(self.strategy, "PRODUCT_TYPE", None)

            # Close transaction is always the opposite of the entry transaction:
            # SELL leg → BUY to close  |  BUY leg → SELL to close
            all_closed = True
            for leg in trade.legs:
                if leg.status == "OPEN":
                    close_txn = "BUY" if leg.transaction == "SELL" else "SELL"
                    if close_txn == "BUY":
                        order_id = self.broker.place_buy_order(
                            leg.symbol, leg.quantity,
                            exchange=order_exchange, trade_type=strategy_product_type,
                        )
                    else:
                        order_id = self.broker.place_sell_order(
                            leg.symbol, leg.quantity,
                            exchange=order_exchange, trade_type=strategy_product_type,
                        )

                    if order_id:
                        leg.exit_premium = self.broker.get_executed_price(
                            order_id,
                            paper_ltp=ltps.get(leg.symbol, leg.entry_price),
                        )
                        leg.status = "CLOSED"
                    else:
                        all_closed = False
                        logger.error("Failed to close leg %s", leg.symbol)
                    time.sleep(1)

            if all_closed:
                trade.status = "CLOSED"
                trade.exit_date = date.today()
                self.open_trades.remove(trade)
                self.closed_trades.append(trade)
                tracker.close_position(trade, exit_reason=reason)

    # ── Daily summary ──────────────────────────────────────────────

    def update_daily(self):
        today = date.today()
        today_closed = [t for t in self.closed_trades if (t.exit_date or t.entry_date) == today]
        today_opened = [t for t in self.open_trades   if t.entry_date == today]
        if not today_closed:
            return
        gross  = sum(t.total_premium_collected for t in today_closed)
        cost   = sum(t.current_premium         for t in today_closed)
        wins   = sum(1 for t in today_closed if t.pnl >= 0)
        losses = sum(1 for t in today_closed if t.pnl < 0)
        tracker.update_daily_summary(
            trades_opened = len(today_opened),
            trades_closed = len(today_closed),
            gross_credit  = gross,
            exit_cost     = cost,
            winning       = wins,
            losing        = losses,
        )

    # ── Main loop ──────────────────────────────────────────────────

    def run(self):
        logger.info("=" * 60)
        logger.info("  Options Selling Bot STARTED")
        logger.info("  Mode        : %s",
                    "*** PAPER TRADING ***" if config.PAPER_TRADING else "LIVE")
        logger.info("  Active Instruments : %s", self.strategy.get_active_underlyings(self.broker))
        logger.info("  Strategy    : %s — %s",
                    self.strategy.NAME, self.strategy.DESCRIPTION)
        logger.info("  Profit Tgt  : %.0f%% | SL: %.1fx",
                    config.PROFIT_TARGET_PCT * 100, config.STOP_LOSS_MULTIPLIER)
        logger.info("=" * 60)

        while True:
            try:
                if not is_market_open():
                    logger.info("Market closed. Sleeping 60s...")
                    time.sleep(60)
                    continue

                # Iterate over the strategy-defined active underlyings
                for instrument, exchange in self.strategy.get_active_underlyings(self.broker):
                    self.try_entry(instrument, exchange)

                self.monitor_exits()
                self.update_daily()

                logger.info("Cycle complete. Open positions: %d | Sleeping %ds",
                            len(self.open_trades), config.SCAN_INTERVAL_SECONDS)
                time.sleep(config.SCAN_INTERVAL_SECONDS)
                logger.info("=" * 60)

            except KeyboardInterrupt:
                logger.info("Bot stopped by user.")
                break
            except Exception as e:
                logger.error("Unexpected error: %s", e, exc_info=True)
                time.sleep(30)

        tracker.shutdown()


if __name__ == "__main__":
    bot = OptionsBot()
    bot.run()