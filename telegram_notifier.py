from __future__ import annotations

"""
telegram_notifier.py — Non-blocking Telegram trade notifications.

Reads credentials from the existing `telegram_bot` block in `config.CONFIG_FILE`
(`.env`), with fallback to TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID env vars:

    "telegram_bot": {
        "chat_id": 1234567890,
        "bot_token": "123456:ABC..."
    }

Run directly to test your credentials:
    .venv/bin/python telegram_notifier.py
"""

import html
import json
import logging
import os
from datetime import date
from pathlib import Path
from typing import Optional

import requests

import config

logger = logging.getLogger(__name__)

_REQUEST_TIMEOUT_SEC = 5


def _load_credentials() -> tuple[Optional[str], Optional[str], bool]:
    """Return (bot_token, chat_id, enabled) without raising."""
    if not getattr(config, "TELEGRAM_ENABLED", True):
        return None, None, False

    env_token = os.environ.get("TELEGRAM_BOT_TOKEN")
    env_chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if env_token and env_chat_id:
        return str(env_token).strip(), str(env_chat_id).strip(), True

    cfg_path = Path(getattr(config, "CONFIG_FILE", ".env"))
    if not cfg_path.exists():
        logger.debug("Telegram config file not found: %s", cfg_path)
        return None, None, False

    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        logger.warning("Failed to read Telegram credentials from %s: %s", cfg_path, e)
        return None, None, False

    tg = data.get("telegram_bot") or data.get("telegram_config") or {}
    if not tg:
        return None, None, False

    if tg.get("enabled") is False:
        return None, None, False

    token = str(tg.get("bot_token", "")).strip()
    chat_id = str(tg.get("chat_id", "")).strip()
    if not token or not chat_id:
        return None, None, False

    return token, chat_id, True


def send_message(text: str) -> bool:
    """Send an HTML-formatted message to Telegram. Never raises."""
    token, chat_id, enabled = _load_credentials()
    if not enabled or not token or not chat_id:
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }

    try:
        resp = requests.post(url, json=payload, timeout=_REQUEST_TIMEOUT_SEC)
        if resp.status_code == 200 and resp.json().get("ok"):
            return True
        logger.warning("Telegram send failed (HTTP %s): %s", resp.status_code, resp.text[:200])
        return False
    except Exception as e:
        logger.warning("Telegram notification error: %s", e)
        return False


def _esc(value) -> str:
    return html.escape(str(value))


def _mode_badge(mode: str) -> str:
    m = (mode or "PAPER").upper()
    return f"🟡 <b>{m}</b>" if m == "PAPER" else f"🚨 <b>{m}</b>"


def notify_bot_started(strategy_names: list[str], mode: str) -> bool:
    strategies_str = ", ".join(_esc(s) for s in strategy_names)
    text = (
        f"🤖 <b>Options Bot Started</b> | {_mode_badge(mode)}\n"
        f"<b>Strategies:</b> {strategies_str}"
    )
    return send_message(text)


def notify_trade_opened(trade, mode: str) -> bool:
    lines = [
        f"📥 <b>TRADE OPENED</b> | {_mode_badge(mode)}",
        f"<b>Strategy:</b> <code>{_esc(trade.strategy)}</code>",
        f"<b>Trade ID:</b> <code>{_esc(trade.trade_id)}</code>",
        f"<b>Instrument:</b> {_esc(trade.instrument)} ({_esc(trade.exchange)})",
    ]
    if trade.legs and trade.legs[0].expiry:
        lines.append(f"<b>Expiry:</b> {_esc(trade.legs[0].expiry)}")

    lines.append("")
    for leg in trade.legs:
        icon = "🔻" if leg.transaction == "SELL" else "🔺"
        role_str = f" [{_esc(leg.role)}]" if getattr(leg, "role", "") else ""
        lines.append(
            f"{icon} <b>{_esc(leg.transaction)}</b> {_esc(leg.symbol)}{role_str}\n"
            f"    Qty: {leg.quantity} ({leg.lots}L) @ Rs.{leg.entry_price:.2f}"
        )

    credit = trade.total_premium_collected
    label = "Net Credit" if credit >= 0 else "Net Debit"
    lines.append("")
    lines.append(f"<b>{label}:</b> Rs.{abs(credit):,.2f}")
    return send_message("\n".join(lines))


def notify_adjustment(trade, closed_leg, new_leg, adj_count: int, is_straddle: bool, mode: str) -> bool:
    exit_price = closed_leg.exit_premium or 0.0
    exit_cost = exit_price * closed_leg.quantity
    booked_pnl = (
        closed_leg.entry_premium - exit_cost
        if closed_leg.transaction == "SELL"
        else exit_cost - closed_leg.entry_premium
    )
    pnl_icon = "🟢" if booked_pnl >= 0 else "🔴"
    straddle_note = " (STRADDLE)" if is_straddle else ""

    lines = [
        f"🔁 <b>ADJUSTMENT #{adj_count}{straddle_note}</b> | {_mode_badge(mode)}",
        f"<b>Strategy:</b> <code>{_esc(trade.strategy)}</code>",
        f"<b>Trade ID:</b> <code>{_esc(trade.trade_id)}</code>",
        f"<b>Closed:</b> {_esc(closed_leg.symbol)} @ Rs.{exit_price:.2f} (entry Rs.{closed_leg.entry_price:.2f})",
        f"<b>Opened:</b> {_esc(new_leg.symbol)} @ Rs.{new_leg.entry_price:.2f}",
        f"{pnl_icon} <b>Booked Leg P&amp;L:</b> Rs.{booked_pnl:+,.2f}",
    ]
    return send_message("\n".join(lines))


def notify_phase_update(trade, mode: str) -> bool:
    """Notify intraday phase transitions or SL state updates (no single-leg roll)."""
    phase = getattr(trade, "iss_phase", None)
    if phase is None:
        return False

    open_legs = [l for l in trade.legs if l.status == "OPEN"]
    title = f"Phase {phase} Update"
    if getattr(trade, "iss_squared_off", False):
        title = f"Phase {phase} Complete (All Legs Closed)"

    lines = [
        f"🔄 <b>{_esc(title)}</b> | {_mode_badge(mode)}",
        f"<b>Strategy:</b> <code>{_esc(trade.strategy)}</code>",
        f"<b>Trade ID:</b> <code>{_esc(trade.trade_id)}</code>",
    ]

    if open_legs:
        lines.append("")
        for leg in open_legs:
            icon = "🔻" if leg.transaction == "SELL" else "🔺"
            lines.append(
                f"{icon} <b>{_esc(leg.transaction)}</b> {_esc(leg.symbol)} | "
                f"Qty: {leg.quantity} @ Rs.{leg.entry_price:.2f}"
            )
    else:
        lines.append(f"<b>Current P&amp;L:</b> Rs.{trade.pnl:+,.2f}")

    return send_message("\n".join(lines))


def notify_trade_closed(trade, exit_reason: str, mode: str) -> bool:
    pnl = trade.pnl
    credit = trade.total_premium_collected
    exit_cost = trade.current_premium
    pnl_pct = (pnl / abs(credit) * 100.0) if credit else 0.0
    exit_dt = getattr(trade, "exit_date", None) or date.today()
    days_held = (exit_dt - trade.entry_date).days
    icon = "🟢" if pnl >= 0 else "🔴"

    lines = [
        f"📤 <b>TRADE CLOSED</b> | {_mode_badge(mode)}",
        f"<b>Strategy:</b> <code>{_esc(trade.strategy)}</code>",
        f"<b>Trade ID:</b> <code>{_esc(trade.trade_id)}</code>",
        f"<b>Instrument:</b> {_esc(trade.instrument)} ({_esc(trade.exchange)})",
        f"<b>Reason:</b> {_esc(exit_reason)}",
        f"<b>Days Held:</b> {days_held}",
        f"<b>Net Credit:</b> Rs.{credit:,.2f} | <b>Exit Cost:</b> Rs.{exit_cost:,.2f}",
        f"{icon} <b>Realized P&amp;L:</b> Rs.{pnl:+,.2f} ({pnl_pct:+.1f}%)",
    ]
    return send_message("\n".join(lines))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-8s | %(message)s")
    ok = send_message("✅ <b>dhan-algo</b> Telegram notifications are configured and working!")
    print("SUCCESS: Test message sent." if ok else "FAILED: Check telegram_bot credentials in .env and network access.")
