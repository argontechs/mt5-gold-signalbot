"""Capture a Telegram signal group's messages to CSV (bypasses the app's copy/screenshot
restriction by reading via the API as YOUR account). Run ON THE VPS.

Read-only: it lists your chats, dumps the chosen one's recent messages to signals_raw.csv,
and does nothing else — sends no messages, touches no other chat. Session is revocable in
Telegram -> Settings -> Devices.

    py -m pip install telethon
    py dump_signals.py
"""
import csv
from telethon.sync import TelegramClient

api_id = int(input("api_id (number from my.telegram.org): ").strip())
api_hash = input("api_hash (long string): ").strip()

with TelegramClient("tg_session", api_id, api_hash) as client:
    # First run prompts for your phone number + the login code Telegram texts you.
    print("\nYour recent chats/groups/channels:")
    dialogs = list(client.iter_dialogs(limit=60))
    for i, d in enumerate(dialogs):
        kind = "channel" if d.is_channel else ("group" if d.is_group else "chat")
        print(f"  [{i:2d}] ({kind}) {d.name}")

    pick = int(input("\nPick the SIGNAL group's number: ").strip())
    target = dialogs[pick].entity
    n = int((input("How many recent messages to pull [default 800]: ").strip() or "800"))

    rows = []
    for msg in client.iter_messages(target, limit=n):
        if msg.message:  # text messages only
            rows.append([msg.date.isoformat(), msg.message.replace("\r", " ").replace("\n", " \\n ")])
    rows.reverse()  # chronological

    with open("signals_raw.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["date", "text"])
        w.writerows(rows)
    print(f"\nSaved {len(rows)} text messages -> signals_raw.csv")
    print("Send that CSV back and we'll parse + backtest the signals.")
