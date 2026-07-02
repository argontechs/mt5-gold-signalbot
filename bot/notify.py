"""Shared Telegram sender — order-free, env read at CALL time (testable, restart-free).

Used by BOTH the read-only signal bot and the live trading bot, so this module must never
import MT5/pandas/executor and never interpolate the token into logs or exceptions.
"""
import urllib.parse
import urllib.request
import logging
import os

log = logging.getLogger("notify")


def send_telegram(text):
    """Push to the user's Telegram bot; console fallback if unconfigured. Never raises."""
    token = os.environ.get("TELEGRAM_TOKEN", "")
    chat = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not (token and chat):
        print("[notify] (Telegram not set) ->\n" + text)
        return
    data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=15)
    except Exception as ex:
        log.warning("telegram send failed: %s", type(ex).__name__)  # no token, no text
