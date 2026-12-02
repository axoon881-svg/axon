"""Save your Anthropic API key into .env without opening any editor.

    .\\.venv\\Scripts\\python.exe set_key.py

Paste the key when asked (right-click or Ctrl+V) and press Enter; the screen is cleared afterwards.
"""
from factory.envfile import set_values
from factory.secret_input import ask_secret

key = ask_secret("Paste your Anthropic API key (right-click or Ctrl+V), then press Enter: ")
if not key.startswith("sk-ant-"):
    print("That doesn't look like an Anthropic key (it should start with sk-ant-). Nothing was changed.")
    raise SystemExit(1)
path = set_values({"ANTHROPIC_API_KEY": key})
print(f"Saved. Key ending in ...{key[-4:]} is now in {path}")
