from __future__ import annotations
import pdb
import time

"""
broker.py
Dhan-Tradehull connector — API calls match reference code (my_robo.py).
"""

import logging
import random
from pathlib import Path
import json
import pandas as pd

logger = logging.getLogger(__name__)

PAUSE_BETWEEN_CALLS = 1.2   # seconds — Dhan quote/option-chain APIs are capped at 1 req/sec

# ── Paper trading helpers ───────────────────────────────────────────

def generate_random():
    """Generate a 9-digit random string to use as a fake orderId."""
    return "".join([str(random.randint(0, 9)) for _ in range(9)])


def generate_bool():
    """Return True/False randomly — used to simulate SL/TG hits in paper mode."""
    return int(generate_random()) % 2 == 1


def load_config():
    import config
    config_file = Path(config.CONFIG_FILE)
    if not config_file.exists():
        raise FileNotFoundError("Missing config.json in {}".format(config_file.parent))
    with open(config_file, "r") as f:
        return json.load(f)


def get_tsl_client(method="pin_totp"):
    """Create and return authenticated Tradehull client."""
    from Dhan_Tradehull import Tradehull

    # 1. Dynamically find the folder where THIS script is running
    # This works on Windows, Mac, and Linux perfectly
    #current_dir = Path(__file__).parent.parent
    config_file = Path(".env")
    
    # 2. Check if file exists before reading (Prevent crashes)
    if not config_file.exists():
        raise FileNotFoundError(f"Missing .env in {config_file.parent}")

    # 3. Read the JSON
    with open(config_file, "r") as f:
        config = json.load(f)
    
    if method == "pin_totp":
        creds = config["dhan_config"]
        last_err = None
        for attempt in (1, 2):
            try:
                tsl = Tradehull(
                    ClientCode=creds["client_code"],
                    totp_secret=creds["totp_secret"],
                    pin=creds["pin"],
                    mode="pin_totp",
                )
                if hasattr(tsl, "instrument_df") and tsl.instrument_df is not None:
                    return tsl
                logger.warning("Dhan login attempt %d incomplete (missing instrument_df)", attempt)
            except Exception as e:
                last_err = e
                logger.warning("Dhan login attempt %d failed: %s", attempt, e)
            if attempt == 1:
                time.sleep(5)

        try:
            import telegram_notifier as tg
            tg.send_message("🚨 <b>Dhan Login Failed</b>\nCheck logs/options_bot.log — bot exiting.")
        except Exception:
            pass
        raise RuntimeError(f"Dhan pin_totp login failed after 2 attempts: {last_err}")
    elif method == "access_token":
        creds = config["dhan_token"]
        return Tradehull(ClientCode=creds["client_code"], access_token=creds["access_token"])
   


class DhanBroker:
    """
    Wrapper around Tradehull (tsl) using exact API signatures from reference code.
    Pass in an already-authenticated tsl object.
    """

    def __init__(self, tsl):
        self.tsl = tsl
        self._instrument_df = None   # cached instrument master

    # ── Instrument master (cached) ─────────────────────────────────

    def _get_instrument_df(self):
        if self._instrument_df is None:
            self._instrument_df = self.tsl.get_instrument_file()
        return self._instrument_df

    @staticmethod
    def _normalize_expiry(expiry):
        """Convert expiry string (YYYY-MM-DD, DDMMMYYYY, etc.) to YYYY-MM-DD."""
        raw = str(expiry).strip()
        try:
            return pd.to_datetime(raw).strftime("%Y-%m-%d")
        except Exception:
            return raw[:10]

    @staticmethod
    def _resolve_exm_id(underlying, exchange):
        exch = str(exchange).upper()
        if str(underlying).upper() in ("SENSEX", "BANKEX") or exch == "BFO":
            return "BSE"
        if exch == "MCX":
            return "MCX"
        return "NSE"

    def resolve_option_contract(self, underlying, exchange, expiry, strike, option_type):
        """
        Resolve (security_id: int, custom_symbol: str) directly from Dhan's instrument
        master — no dependency on custom CE/PE SECURITY_ID columns in get_option_chain().
        """
        df = self._get_instrument_df()
        sym = str(underlying).upper()
        exm_id = self._resolve_exm_id(sym, exchange)
        opt_type = str(option_type).upper()
        exp_iso = self._normalize_expiry(expiry)
        strike_f = float(strike)

        opt_df = df[
            (df["SEM_EXM_EXCH_ID"] == exm_id)
            & (df["SEM_INSTRUMENT_NAME"].isin(["OPTIDX", "OPTFUT", "OPTSTK"]))
            & (df["SEM_OPTION_TYPE"] == opt_type)
            & (df["SEM_TRADING_SYMBOL"].str.startswith(sym + "-", na=False))
        ]
        if opt_df.empty:
            raise ValueError(
                "No option contracts in instrument master for {}/{} {}".format(sym, exm_id, opt_type)
            )

        # Match expiry date (YYYY-MM-DD prefix of SEM_EXPIRY_DATE) and strike price
        exp_match = opt_df[opt_df["SEM_EXPIRY_DATE"].astype(str).str.slice(0, 10) == exp_iso]
        if exp_match.empty:
            raise ValueError(
                "No contracts for {} {} expiry={} in instrument master".format(sym, opt_type, exp_iso)
            )

        strikes_num = pd.to_numeric(exp_match["SEM_STRIKE_PRICE"], errors="coerce")
        strike_match = exp_match[(strikes_num - strike_f).abs() < 0.01]
        if strike_match.empty:
            raise ValueError(
                "Strike {} not found for {} {} expiry={}".format(strike, sym, opt_type, exp_iso)
            )

        row = strike_match.iloc[-1]
        return int(row["SEM_SMST_SECURITY_ID"]), str(row["SEM_CUSTOM_SYMBOL"])

    def get_security_name(self, security_id):
        """Convert numeric security ID → tradingSymbol string."""
        df    = self._get_instrument_df()
        match = df[df["SEM_SMST_SECURITY_ID"] == security_id]
        if match.empty:
            raise ValueError("Security ID {} not found in instrument master".format(security_id))
        return match.iloc[-1]["SEM_CUSTOM_SYMBOL"]

    # ── Account ────────────────────────────────────────────────────

    def get_available_balance(self):
        """
        Live: tsl.Dhan.get_fund_limits()
        Paper: returns a fixed simulated balance so the bot can start without auth.
        Note: 'availabelBalance' is a typo in the Dhan API — kept as-is.
        """
        time.sleep(PAUSE_BETWEEN_CALLS)
        response = self.tsl.Dhan.get_fund_limits()
        if response["status"] != "success":
            err = response["remarks"]
            raise ConnectionError("{}: {}".format(err["error_type"], err["error_message"]))
        return float(response["data"]["availabelBalance"])

    def get_live_pnl(self):
        """Live: tsl.get_live_pnl(). Paper: returns 0.0 (P&L tracked via trade objects)."""
        time.sleep(PAUSE_BETWEEN_CALLS)
        return float(self.tsl.get_live_pnl())

    def kill_switch(self, state="ON"):
        """Emergency stop. state: 'ON' to activate, 'OFF' to deactivate."""
        logger.critical("KILL SWITCH %s triggered!", state)
        self.tsl.kill_switch(state)

    def cancel_all_orders(self):
        return self.tsl.cancel_all_orders()

    # ── Market data ────────────────────────────────────────────────

    def get_ltp(self, names):
        """
        Returns {symbol_name: ltp_float} for each name in the list.
        Returns None if the library returns a failure response.
        Caller must check for None and skip processing accordingly.
        """
        time.sleep(PAUSE_BETWEEN_CALLS)
        result = self.tsl.get_ltp_data(names=names)
        if not result or (isinstance(result, dict) and result.get("status") == "failure"):
            logger.warning("get_ltp returned failure response for %s — skipping", names)
            return None
        return result

    def get_lot_size_from_chain(self, underlying, oc, exchange="INDEX", expiry=None):
        """
        Derive lot size for *underlying* using the instrument master + option chain.
        Works with stock Dhan_Tradehull (does NOT require CE/PE SECURITY_ID columns).
        """
        if oc is None or not isinstance(oc, pd.DataFrame) or oc.empty:
            raise ValueError("Empty or invalid option chain for {}".format(underlying))
        if "Strike Price" not in oc.columns:
            raise ValueError(
                "Option chain missing 'Strike Price' column for {} (columns: {})".format(
                    underlying, list(oc.columns)
                )
            )

        strike = float(oc["Strike Price"].dropna().iloc[0])
        if expiry:
            _, symbol = self.resolve_option_contract(underlying, exchange, expiry, strike, "CE")
        else:
            # Fallback if called without expiry: pick first active contract for this underlying
            df = self._get_instrument_df()
            sym = str(underlying).upper()
            exm_id = self._resolve_exm_id(sym, exchange)
            match = df[
                (df["SEM_EXM_EXCH_ID"] == exm_id)
                & (df["SEM_INSTRUMENT_NAME"].isin(["OPTIDX", "OPTFUT", "OPTSTK"]))
                & (df["SEM_TRADING_SYMBOL"].str.startswith(sym + "-", na=False))
            ]
            if match.empty:
                raise ValueError("No option contracts found for {}".format(underlying))
            symbol = str(match.iloc[0]["SEM_CUSTOM_SYMBOL"])

        time.sleep(PAUSE_BETWEEN_CALLS)
        return int(self.tsl.get_lot_size(tradingsymbol=symbol))

    def get_historical_data(self, tradingsymbol, exchange, timeframe):
        """
        exchange:  'INDEX' for NIFTY/BANKNIFTY spot | 'NFO' for F&O
        timeframe: '1' | '5' | '15' | '60' | 'DAY'
        """
        time.sleep(PAUSE_BETWEEN_CALLS)
        return self.tsl.get_historical_data(
            tradingsymbol=tradingsymbol,
            exchange=exchange,
            timeframe=timeframe,
        )

    def get_option_chain(self, underlying, exchange="INDEX", expiry=1, num_strikes=40):
        """
        Returns (atm_strike: int, option_chain_df: DataFrame).
        expiry: integer — 1=nearest, 2=next, etc.
        Kwarg is capital 'U': Underlying= (exact library requirement).
        DataFrame columns: Strike Price, CE/PE Delta, CE/PE OI, CE/PE LTP (stock Dhan_Tradehull)
        """
        time.sleep(PAUSE_BETWEEN_CALLS)
        return self.tsl.get_option_chain(
            Underlying=underlying,
            exchange=exchange,
            expiry=expiry,
            num_strikes=num_strikes,
        )

    def get_expiry_list(self, underlying, exchange="NFO"):
        """
        Returns list of expiry strings. [0]=current, [1]=next, etc.
        Reference: tsl.get_expiry_list('NIFTY', 'NFO')[1]
        """
        time.sleep(PAUSE_BETWEEN_CALLS)
        return self.tsl.get_expiry_list(underlying, exchange)

    def get_lot_size(self, tradingsymbol):
        time.sleep(PAUSE_BETWEEN_CALLS)
        return int(self.tsl.get_lot_size(tradingsymbol=tradingsymbol))

    # ── Order placement ────────────────────────────────────────────

    DERIVATIVE_EXCHANGES = {"NFO", "BFO", "MCX", "CUR"}

    @classmethod
    def _resolve_trade_type(cls, exchange, trade_type=None):
        """Resolve and validate product type for the target exchange."""
        exch = str(exchange).upper()
        if trade_type is None:
            import config
            default_deriv = getattr(config, "ORDER_PRODUCT_TYPE", "MARGIN")
            trade_type = default_deriv if exch in cls.DERIVATIVE_EXCHANGES else "CNC"
        tt = str(trade_type).upper()
        if exch in cls.DERIVATIVE_EXCHANGES and tt in {"CNC", "MTF"}:
            raise ValueError(
                "Invalid product type '{}' for derivative exchange '{}'. Use 'MIS' or 'MARGIN'.".format(tt, exch)
            )
        return tt

    def place_order(self, tradingsymbol, transaction_type, quantity,
                    order_type="MARKET", price=0, trigger_price=0,
                    exchange="NFO", trade_type=None, paper_trading=None):
        """
        Live: sends order via tsl.order_placement(), returns real orderId.
        Paper: returns a random 9-digit fake orderId, no order sent.
        """
        import config
        is_paper = config.PAPER_TRADING if paper_trading is None else bool(paper_trading)
        resolved_trade_type = self._resolve_trade_type(exchange, trade_type)

        if is_paper:
            fake_id = generate_random()
            logger.info("[PAPER] %s %s qty=%d (%s/%s) -> fake orderId=%s",
                        transaction_type, tradingsymbol, quantity, exchange, resolved_trade_type, fake_id)
            return fake_id

        logger.info("ORDER -> %s | %s | qty=%d | %s | %s | price=%.1f",
                    transaction_type, tradingsymbol, quantity, order_type, resolved_trade_type, price)
        time.sleep(PAUSE_BETWEEN_CALLS)
        order_id = self.tsl.order_placement(
            tradingsymbol=tradingsymbol,
            exchange=exchange,
            quantity=quantity,
            price=price,
            trigger_price=trigger_price,
            order_type=order_type,
            transaction_type=transaction_type,
            trade_type=resolved_trade_type,
        )
        logger.info("Placed -> orderId: %s", order_id)
        return order_id

    def place_sell_order(self, tradingsymbol, quantity,
                         order_type="MARKET", price=0, trigger_price=0, exchange="NFO",
                         trade_type=None, paper_trading=None):
        """Convenience wrapper: sell (write) an option."""
        time.sleep(PAUSE_BETWEEN_CALLS)
        return self.place_order(tradingsymbol, "SELL", quantity,
                                order_type=order_type, price=price, trigger_price=trigger_price,
                                exchange=exchange, trade_type=trade_type, paper_trading=paper_trading)

    def place_buy_order(self, tradingsymbol, quantity,
                        order_type="MARKET", price=0, trigger_price=0, exchange="NFO",
                        trade_type=None, paper_trading=None):
        """Convenience wrapper: buy back (close) a short option."""
        time.sleep(PAUSE_BETWEEN_CALLS)
        return self.place_order(tradingsymbol, "BUY", quantity,
                                order_type=order_type, price=price, trigger_price=trigger_price,
                                exchange=exchange, trade_type=trade_type, paper_trading=paper_trading)

    def cancel_order(self, order_id, paper_trading=None):
        """Cancel a pending order by ID."""
        import config
        is_paper = config.PAPER_TRADING if paper_trading is None else bool(paper_trading)
        if is_paper:
            logger.info("[PAPER] Cancelled orderId=%s", order_id)
            return "CANCELLED"
        time.sleep(PAUSE_BETWEEN_CALLS)
        try:
            return self.tsl.cancel_order(OrderID=order_id)
        except Exception as e:
            logger.error("Got error in cancel_order for %s: %s", order_id, e)
            return None

    def get_order_status(self, order_id, paper_trading=None):
        """Get the status of an order (e.g. TRADED, CANCELLED)."""
        import config
        is_paper = config.PAPER_TRADING if paper_trading is None else bool(paper_trading)
        if is_paper:
            return "PENDING"
        time.sleep(PAUSE_BETWEEN_CALLS)
        try:
            status = self.tsl.get_order_status(orderid=order_id)
            if isinstance(status, str):
                return status.upper()
            elif isinstance(status, dict) and status.get("status") == "failure":
                logger.warning("get_order_status returned failure for %s", order_id)
                return "FAILED"
            return str(status).upper()
        except Exception as e:
            logger.error("Got error in get_order_status for %s: %s", order_id, e)
            return "ERROR"

    def get_executed_price(self, order_id, paper_ltp=None, paper_trading=None):
        """
        Live: tsl.get_executed_price(orderid=...) — kwarg is 'orderid', no underscore.
        Paper: returns paper_ltp (the LTP we already have from the option chain),
               so fill price = the last known market price at order time.
        """
        import config
        is_paper = config.PAPER_TRADING if paper_trading is None else bool(paper_trading)
        if is_paper:
            fill = paper_ltp if paper_ltp is not None else 0.0
            logger.info("[PAPER] Simulated fill for orderId=%s: Rs.%.2f", order_id, fill)
            return fill
        time.sleep(PAUSE_BETWEEN_CALLS)
        return float(self.tsl.get_executed_price(orderid=order_id))

    # ── Positions / Orders ─────────────────────────────────────────

    def get_positions(self):
        """Returns DataFrame of open/CF positions, filters out CLOSED."""
        time.sleep(PAUSE_BETWEEN_CALLS)
        df = self.tsl.get_positions()
        df = df[df["positionType"] != "CLOSED"].copy()
        df["P&L"] = df["unrealizedProfit"] - df["carryForwardSellValue"]
        return df

    def get_orderbook(self):
        time.sleep(PAUSE_BETWEEN_CALLS)
        return self.tsl.get_orderbook()