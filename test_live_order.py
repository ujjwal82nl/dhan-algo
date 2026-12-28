from __future__ import annotations

"""
test_live_order.py — Safe live-order smoke test for Dhan (1 lot, zero-fill LIMIT).

Verifies:
  1. pin_totp login + available balance
  2. Instrument-master contract resolution (NIFTY/NFO and SENSEX/BFO)
  3. Real Dhan order placement (BUY 1 lot far-OTM NIFTY CE LIMIT @ Rs. 0.50 — will not fill)
  4. Order status check + immediate cancellation
  5. Optional (--test-slm): STOPMARKET (SL-M) order placement + immediate cancellation

Usage:
  .venv/bin/python test_live_order.py
  .venv/bin/python test_live_order.py --test-slm
"""

import argparse
import sys
import time

import config
from broker import DhanBroker, get_tsl_client


def main():
    parser = argparse.ArgumentParser(description="Safe live-order smoke test (zero-fill LIMIT)")
    parser.add_argument("--instrument", choices=["NIFTY", "SENSEX"], default="NIFTY", help="Index to test (default: NIFTY)")
    parser.add_argument("--test-slm", action="store_true", help="Also test STOPMARKET (SL-M) order + cancel")
    parser.add_argument("--product", choices=["MIS", "MARGIN"], default="MIS", help="Product type (default: MIS)")
    args = parser.parse_args()

    print("=" * 60)
    print("  DHAN LIVE ORDER SMOKE TEST (1 lot, LIMIT @ Rs. 0.50)")
    print("=" * 60)
    confirm = input("Type YES to place & immediately cancel a real test order on Dhan: ").strip()
    if confirm != "YES":
        print("Aborted.")
        sys.exit(0)

    # Enable live order path in memory only (never modifies config.py)
    config.PAPER_TRADING = False

    tsl = get_tsl_client("pin_totp")
    broker = DhanBroker(tsl)

    bal = broker.get_available_balance()
    print(f"[1/4] Login OK | Available Balance: Rs. {bal:,.2f}")

    # Resolve option chain & pick a far-OTM CE (retry on transient rate limit)
    inst = args.instrument
    order_exch = "BFO" if inst == "SENSEX" else "NFO"
    result = None
    for attempt in range(1, 4):
        result = broker.get_option_chain(inst, "INDEX", expiry=1, num_strikes=20)
        if isinstance(result, tuple) and len(result) == 2 and result[1] is not None and not result[1].empty:
            break
        print(f"      Option chain attempt {attempt}/3 returned None, retrying in 2s...")
        time.sleep(2)
    if not isinstance(result, tuple) or len(result) != 2 or result[1] is None or result[1].empty:
        print("FAILED: Option chain unavailable after 3 attempts.")
        sys.exit(1)
    atm, oc = result
    exp_list = broker.get_expiry_list(inst, "INDEX")
    expiry = exp_list[1] if len(exp_list) > 1 else exp_list[0]
    lot_size = broker.get_lot_size_from_chain(inst, oc, exchange="INDEX", expiry=expiry)

    far_strike = int(oc["Strike Price"].max())
    sec_id, symbol = broker.resolve_option_contract(inst, "INDEX", expiry, far_strike, "CE")
    print(f"[2/4] Resolved {inst}: {symbol} (sec_id={sec_id}, lot_size={lot_size}, expiry={expiry}, exch={order_exch})")

    # Test 1: Zero-fill LIMIT BUY @ Rs. 0.50
    order_id = None
    try:
        order_id = broker.place_buy_order(
            tradingsymbol=symbol,
            quantity=lot_size,
            order_type="LIMIT",
            price=0.50,
            exchange=order_exch,
            trade_type=args.product,
        )
        if not order_id:
            print("[3/4] FAILED: LIMIT order returned None/empty")
            sys.exit(1)

        print(f"[3/4] LIMIT order placed: order_id={order_id}")
        time.sleep(1.5)
        status = broker.get_order_status(order_id)
        print(f"      Order status: {status}")
    finally:
        if order_id:
            cancel_res = broker.cancel_order(order_id)
            print(f"[4/4] Cancelled LIMIT order {order_id}: {cancel_res}")

    # Test 2 (optional): STOPMARKET (SL-M) syntax check
    if args.test_slm:
        ltps = broker.get_ltp([symbol]) or {}
        cur_ltp = float(ltps.get(symbol, 5.0))
        safe_trigger = round(max(cur_ltp * 5.0, 50.0), 1)
        sl_id = None
        try:
            sl_id = broker.place_buy_order(
                tradingsymbol=symbol,
                quantity=lot_size,
                order_type="STOPMARKET",
                trigger_price=safe_trigger,
                exchange="NFO",
                trade_type="MIS",
            )
            print(f"[SL-M] STOPMARKET order placed: sl_id={sl_id} (trigger={safe_trigger})")
            time.sleep(1.5)
            print(f"       Order status: {broker.get_order_status(sl_id)}")
        finally:
            if sl_id:
                print(f"[SL-M] Cancelled {sl_id}: {broker.cancel_order(sl_id)}")

    print("SMOKE TEST COMPLETE.")


if __name__ == "__main__":
    main()
