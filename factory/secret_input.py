"""Ask for a secret with a normal visible prompt, then clear the screen.

Hidden prompts (getpass) ignore right-click / Ctrl+V paste in some Windows consoles,
so the setup helpers use this instead.
"""
import os


def ask_secret(prompt: str) -> str:
    print("(The text you paste will be visible for a moment; the screen is cleared right after you press Enter.)")
    value = input(prompt).strip()
    os.system("cls" if os.name == "nt" else "clear")
    return value
