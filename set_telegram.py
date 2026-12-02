"""Connect Telegram alerts to YOUR chat.

    .\\.venv\\Scripts\\python.exe set_telegram.py
"""
import sys

import httpx

from factory.envfile import set_values
from factory.secret_input import ask_secret
from factory.telegram_setup import SetupError, check_token, send_message, wait_for_private_chat

STEPS = """
Telegram alerts: setup
----------------------
1. In Telegram, search for  @BotFather  (blue tick) and open it.
2. Send  /newbot  and follow the questions (any name; username must end in 'bot').
3. BotFather replies with a token like  123456789:AAH...  Copy it.
"""


def main() -> int:
    for s in (sys.stdout,):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    print(STEPS)
    token = ask_secret("Paste the bot token (right-click or Ctrl+V), then press Enter: ")
    with httpx.Client(timeout=30) as client:
        try:
            username = check_token(client, token)
            print(f"\nToken OK, your bot is @{username}.")
            print(f"Now open  https://t.me/{username}  in Telegram and press START (or send any message).")
            print("Waiting up to 2 minutes...")
            chat_id, name = wait_for_private_chat(client, token)
            answer = input(f"\nFound a chat with '{name}'. Is that you? [Y/n] ").strip().lower()
            if answer not in ("", "y", "yes", "ha", "да"):
                print("Nothing saved. Run setup again and write to the bot from your own account.")
                return 1
            set_values({"TELEGRAM_BOT_TOKEN": token, "TELEGRAM_CHAT_ID": str(chat_id)})
            send_message(client, token, chat_id, "Agent Factory is connected. You'll get alerts here when agents finish.")
        except SetupError as e:
            print(f"\n{e}")
            return 1
    print("\nSaved to .env and sent you a test message. Check Telegram!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
