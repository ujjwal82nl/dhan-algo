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
import telegram_notifier as tg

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
    today = date.today()
    if today.weekday() >= 5:
        return False
    if today.strftime("%Y-%m-%d") in getattr(config, "MARKET_HOLIDAYS", set()):
        return False
    now = datetime.now().strftime("%H:%M")
    print(f"Now: {now} | Market Hours: {config.MARKET_OPEN} - {config.MARKET_CLOSE}")
    return config.MARKET_OPEN <= now <= config.MARKET_CLOSE


def _strategy_is_paper(strategy) -> bool:
    return bool(strategy.cfg.get("PAPER_TRADING", config.PAPER_TRADING))


def _strategy_mode(strategy) -> str:
    return "PAPER" if _strategy_is_paper(strategy) else "LIVE"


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

        active_names = config.get_active_strategy_names()
        if not active_names:
            raise ValueError(
                "No enabled strategies found. Set ENABLED = True in at least one configs/<name>.py file."
            )
        self.strategies = {name: get_strategy(name) for name in active_names}

        tracker.create_tracker()

        resumed = tracker.load_open_positions()
        if resumed:
            self.open_trades.extend(resumed)
            logger.info(
                "Resumed %d open position(s) from CSV tracker.", len(resumed),
            )

        for name, strategy in self.strategies.items():
            underlyings = [item[0] for item in strategy.get_active_underlyings(self.broker)]
            logger.info(
                "Loaded strategy: %s | product=%s | expiry_index=%s | lots=%s | instruments=%s",
                name,
                strategy.cfg.get("PRODUCT_TYPE", getattr(strategy, "PRODUCT_TYPE", config.ORDER_PRODUCT_TYPE)),
                strategy.cfg.get("EXPIRY_INDEX", config.EXPIRY_INDEX),
                strategy.cfg.get("MAX_LOTS_PER_TRADE", config.MAX_LOTS_PER_TRADE),
                underlyings,
            )

    def show_open_positions(self, trade, ltp_map, strategy_name=None):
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
                        strategy_name or trade.strategy,
                        table_output)

    def _make_trade_id(self, instrument, strategy_name=""):
        """Instrument prefix + strategy tag + timestamp (collision-safe across strategies)."""
        ts = datetime.now().strftime("%Y%m%d%H%M")
        if strategy_name:
            tag = "".join(
                ch.upper()
                for idx, ch in enumerate(strategy_name)
                if idx == 0 or ch.isupper() or strategy_name[idx - 1] in ("_", "-")
            )
            tag = tag[:6] or "STR"
            base = "{}-{}-{}".format(instrument[:2].upper(), tag, ts)
        else:
            base = "{}-{}".format(instrument[:2].upper(), ts)

        existing = {t.trade_id for t in self.open_trades + self.closed_trades}
        if base not in existing:
            return base
        counter = 2
        while "{}-{}".format(base, counter) in existing:
            counter += 1
        return "{}-{}".format(base, counter)

    # ── Entry ──────────────────────────────────────────────────────────

    def try_entry(self, strategy, instrument, exchange, expiry_index=None, extra_context=None):
        """
        Fetch market data for *instrument* on *exchange* using *strategy*'s own
        config file, call strategy.entry_criteria(), and place orders.
        """
        cfg = strategy.cfg
        idx = expiry_index if expiry_index is not None else cfg.get("EXPIRY_INDEX", config.EXPIRY_INDEX)
        num_strikes = cfg.get("NUM_STRIKES", config.NUM_STRIKES)

        # Check entry eligibility BEFORE fetching option chain to avoid wasted API calls
        daily_loss = compute_daily_loss(self.closed_trades)
        ef = EntryFilter(self.open_trades, daily_loss)
        ok, reason = ef.can_enter(instrument, strategy.NAME)
        if not ok:
            logger.info("[%s][%s] SKIP: %s", instrument, strategy.NAME, reason)
            return

        # Option chain: exchange string comes from strategy config
        result = self.broker.get_option_chain(
            underlying  = instrument,
            exchange    = exchange,
            expiry      = idx,
            num_strikes = num_strikes,
        )
        if not isinstance(result, tuple) or len(result) != 2:
            logger.warning("[%s/%s][%s] Option chain unavailable (got %s) — skipping cycle",
                           instrument, exchange, strategy.NAME, type(result).__name__)
            return
        atm_strike, oc = result
        if oc is None or not hasattr(oc, "columns") or oc.empty:
            logger.warning("[%s/%s][%s] Option chain is empty — skipping cycle",
                           instrument, exchange, strategy.NAME)
            return
        if "Strike Price" not in oc.columns:
            logger.warning(
                "[%s/%s][%s] Option chain missing 'Strike Price' column (got %s) — skipping cycle",
                instrument, exchange, strategy.NAME, list(oc.columns),
            )
            return

        exp_list = self.broker.get_expiry_list(instrument, exchange)
        if not exp_list:
            logger.warning("[%s/%s][%s] Expiry list unavailable — skipping cycle",
                           instrument, exchange, strategy.NAME)
            return
        expiry   = exp_list[idx] if idx < len(exp_list) else exp_list[-1]
        lot_size = self.broker.get_lot_size_from_chain(
            instrument, oc, exchange=exchange, expiry=expiry
        )

        logger.info("[%s/%s][%s] ATM=%s | Expiry=%s (idx=%d)",
                    instrument, exchange, strategy.NAME, atm_strike, expiry, idx)

        context = {
            "instrument":    instrument,
            "exchange":      exchange,
            "atm_strike":    atm_strike,
            "expiry":        expiry,
            "option_chain":  oc,
            "lot_size":      lot_size,
            "open_trades":   self.open_trades,
            "closed_trades": self.closed_trades,
            "broker":        self.broker,
            "config":        cfg,
        }
        if extra_context:
            context.update(extra_context)

        signal = strategy.entry_criteria(context)
        if signal is None:
            logger.info("[%s][%s] No entry signal this cycle",
                        instrument, strategy.NAME)
            return

        trade = Trade(
            trade_id     = self._make_trade_id(instrument, strategy.NAME),
            instrument   = instrument,
            exchange     = exchange,
            strategy     = strategy.NAME,
            expiry_index = idx,
        )

        strategy_product_type = cfg.get("PRODUCT_TYPE", getattr(strategy, "PRODUCT_TYPE", None))
        is_paper = _strategy_is_paper(strategy)
        mode_str = "PAPER" if is_paper else "LIVE"

        for leg_def in signal.legs:
            if leg_def.get("strike") is not None:
                strike = int(leg_def["strike"])
                sec_id, symbol = self.broker.resolve_option_contract(
                    instrument, exchange, expiry, strike, leg_def["option_type"]
                )
            else:
                # Backwards compatibility if a custom strategy passes security_id directly
                sec_id = leg_def["security_id"]
                symbol = self.broker.get_security_name(sec_id)
                strike = 0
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
                                                        trade_type=ttype,
                                                        paper_trading=is_paper)
            else:
                order_id = self.broker.place_buy_order(symbol, qty,
                                                       exchange=order_exchange,
                                                       trade_type=ttype,
                                                       paper_trading=is_paper)
            time.sleep(1)

            if not order_id:
                logger.error("[%s] Order failed for %s — aborting trade",
                             instrument, symbol)
                return

            fill = self.broker.get_executed_price(order_id, paper_ltp=ltp, paper_trading=is_paper)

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
        tracker.add_open_position(trade, mode=mode_str)
        tg.notify_trade_opened(trade, mode=mode_str)
        logger.info("[%s/%s][%s] Trade opened: %s | Credit Rs.%.0f",
                    instrument, exchange, strategy.NAME,
                    trade.trade_id, trade.total_premium_collected)

    # ── Exit monitoring ────────────────────────────────────────────

    def monitor_exits(self):
        """Call the owning strategy's exit/adjustment logic per open trade."""

        for trade in list(self.open_trades):
            strategy = self.strategies.get(trade.strategy)
            if strategy is None:
                logger.warning("[%s] Strategy '%s' is not enabled — skipping monitoring",
                               trade.trade_id, trade.strategy)
                continue
            cfg = strategy.cfg
            is_paper = _strategy_is_paper(strategy)
            mode_str = "PAPER" if is_paper else "LIVE"

            symbols = [leg.symbol for leg in trade.legs if leg.status == "OPEN"]
            if not symbols:
                should_exit, reason = strategy.exit_criteria({
                    "trade":        trade,
                    "ltps":         {},
                    "instrument":   trade.instrument,
                    "exchange":     trade.exchange,
                    "atm_strike":   0,
                    "option_chain": None,
                    "broker":       self.broker,
                    "config":       cfg,
                })
                if should_exit:
                    trade.status = "CLOSED"
                    trade.exit_date = date.today()
                    self.open_trades.remove(trade)
                    self.closed_trades.append(trade)
                    tracker.close_position(trade, exit_reason=reason)
                    tg.notify_trade_closed(trade, exit_reason=reason, mode=mode_str)
                    logger.info("[%s][%s] Closed trade with no open legs: %s | P&L Rs.%.0f",
                                trade.trade_id, strategy.NAME, reason, trade.pnl)
                continue

            ltps = self.broker.get_ltp(symbols)
            if not ltps:
                logger.warning("[%s] LTP unavailable — skipping cycle", trade.trade_id)
                continue

            # Option chain refresh: match the trade's own expiry when available
            oc         = None
            atm_strike = 0
            expiry_idx = (
                trade.expiry_index
                if trade.expiry_index is not None
                else cfg.get("EXPIRY_INDEX", config.EXPIRY_INDEX)
            )
            num_strikes = cfg.get("NUM_STRIKES", config.NUM_STRIKES)
            try:
                if trade.legs and trade.legs[0].expiry:
                    exp_list = self.broker.get_expiry_list(trade.instrument, trade.exchange)
                    if isinstance(exp_list, list) and trade.legs[0].expiry in exp_list:
                        expiry_idx = exp_list.index(trade.legs[0].expiry)
                        trade.expiry_index = expiry_idx
                result = self.broker.get_option_chain(
                    underlying  = trade.instrument,
                    exchange    = trade.exchange,
                    expiry      = expiry_idx,
                    num_strikes = num_strikes,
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
            self.show_open_positions(trade, ltps, strategy_name=strategy.NAME)

            exit_context = {
                "trade":        trade,
                "ltps":         ltps,
                "instrument":   trade.instrument,
                "exchange":     trade.exchange,
                "atm_strike":   atm_strike,
                "option_chain": oc,
                "broker":       self.broker,
                "config":       cfg,
            }

            # Adjustment check before exit check
            if hasattr(strategy, "check_and_adjust"):
                adj_result = strategy.check_and_adjust(exit_context)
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
                        tg.notify_adjustment(
                            trade, closed_leg, new_leg,
                            adj_count   = getattr(trade, "adj_count", 1),
                            is_straddle = getattr(trade, "adj_straddle", False),
                            mode        = mode_str,
                        )
                    elif not reset_signal:
                        tg.notify_phase_update(trade, mode=mode_str)
                    if reset_signal:
                        trade.status = "CLOSED"
                        trade.exit_date = date.today()
                        self.open_trades.remove(trade)
                        self.closed_trades.append(trade)
                        tracker.close_position(
                            trade, exit_reason="straddle_reset_next_expiry"
                        )
                        tg.notify_trade_closed(
                            trade, exit_reason="straddle_reset_next_expiry", mode=mode_str
                        )
                        next_idx = reset_signal.get("expiry_index", expiry_idx + 1)
                        logger.info(
                            "[%s][%s] Straddle reset recorded | re_entry=%s | "
                            "next expiry index=%d",
                            trade.trade_id, strategy.NAME,
                            reset_signal.get("re_entry"),
                            next_idx,
                        )

                        if reset_signal.get("re_entry", False):
                            self.try_entry(
                                strategy,
                                reset_signal["instrument"],
                                reset_signal["exchange"],
                                expiry_index=next_idx,
                            )
                        else:
                            logger.info(
                                "[%s] Re-entry blocked (blocked weekday)",
                                reset_signal["instrument"],
                            )
                    else:
                        logger.info(
                            "[%s][%s] Adjustment applied and recorded",
                            trade.trade_id, strategy.NAME,
                        )
                    continue
            should_exit, reason = strategy.exit_criteria(exit_context)

            if not should_exit:
                continue

            logger.info("[%s][%s] EXIT triggered: %s | P&L Rs.%.0f",
                        trade.trade_id, strategy.NAME, reason, trade.pnl)

            adj_context = dict(exit_context)
            adj_context["exit_reason"] = reason
            if strategy.adjustment_done(adj_context):
                logger.info("[%s][%s] Adjustment applied — skipping close this cycle",
                            trade.trade_id, strategy.NAME)
                continue

            # Close all open legs
            order_exchange = "BFO" if trade.instrument == "SENSEX" else ("NFO" if trade.exchange == "INDEX" else trade.exchange)
            strategy_product_type = cfg.get("PRODUCT_TYPE", getattr(strategy, "PRODUCT_TYPE", None))

            # Close transaction is always the opposite of the entry transaction:
            # Close SELL legs first (BUY to cover) before BUY hedges (SELL to close)
            # to avoid temporary naked-short margin spikes.
            all_closed = True
            legs_to_close = sorted(
                (leg for leg in trade.legs if leg.status == "OPEN"),
                key=lambda l: 0 if l.transaction == "SELL" else 1,
            )
            for leg in legs_to_close:
                close_txn = "BUY" if leg.transaction == "SELL" else "SELL"
                if close_txn == "BUY":
                    order_id = self.broker.place_buy_order(
                        leg.symbol, leg.quantity,
                        exchange=order_exchange, trade_type=strategy_product_type,
                        paper_trading=is_paper,
                    )
                else:
                    order_id = self.broker.place_sell_order(
                        leg.symbol, leg.quantity,
                        exchange=order_exchange, trade_type=strategy_product_type,
                        paper_trading=is_paper,
                    )

                if order_id:
                    leg.exit_premium = self.broker.get_executed_price(
                        order_id,
                        paper_ltp=ltps.get(leg.symbol, leg.entry_price),
                        paper_trading=is_paper,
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
                tg.notify_trade_closed(trade, exit_reason=reason, mode=mode_str)

                # Roll into next expiry immediately when closed by a time exit
                if any(tag in reason for tag in ("friday_expiry_close", "thursday_pre_holiday_close", "expiry_day_close")):
                    next_exp_idx = expiry_idx + 1
                    logger.info("[%s][%s] Time exit rollover -> entering next expiry (idx=%d)",
                                trade.trade_id, strategy.NAME, next_exp_idx)
                    self.try_entry(
                        strategy,
                        trade.instrument,
                        trade.exchange,
                        expiry_index=next_exp_idx,
                        extra_context={"allow_reentry_on_time_exit": True},
                    )

    # ── Daily summary ──────────────────────────────────────────────

    def update_daily(self):
        today = date.today()
        for name in self.strategies:
            today_closed = [
                t for t in self.closed_trades
                if t.strategy == name and (t.exit_date or t.entry_date) == today
            ]
            today_opened = [
                t for t in self.open_trades
                if t.strategy == name and t.entry_date == today
            ]
            if not today_closed:
                continue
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
                strategy      = name,
            )

    # ── Main loop ──────────────────────────────────────────────────

    def run(self):
        modes_summary = [f"{name} ({_strategy_mode(s)})" for name, s in self.strategies.items()]
        logger.info("=" * 60)
        logger.info("  Options Selling Bot STARTED")
        logger.info("  Strategies : %s", modes_summary)
        for name, strategy in self.strategies.items():
            logger.info("    - %s [%s]: %s | underlyings=%s",
                        name, _strategy_mode(strategy), strategy.DESCRIPTION,
                        strategy.get_active_underlyings(self.broker))
        logger.info("=" * 60)
        tg.notify_bot_started(modes_summary, mode="MIXED" if len({_strategy_mode(s) for s in self.strategies.values()}) > 1 else _strategy_mode(next(iter(self.strategies.values()))))

        while True:
            try:
                if not is_market_open():
                    logger.info("Market closed. Sleeping 60s...")
                    time.sleep(60)
                    continue

                # Run entry scan for every enabled strategy using its own config
                for strategy in self.strategies.values():
                    for instrument, exchange in strategy.get_active_underlyings(self.broker):
                        self.try_entry(strategy, instrument, exchange)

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