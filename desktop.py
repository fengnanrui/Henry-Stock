"""Single-user desktop runner. No inbound network access required."""

import json
import os
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from config import CONFIG

URL = "http://127.0.0.1:8765/"
ROOT = Path(__file__).resolve().parent


def healthy():
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            URL + "api/tick", timeout=1
        ) as r:
            return json.load(r).get("build") == "MoneyEarn-" + CONFIG["version"]
    except (OSError, ValueError, AttributeError):
        return False


def show():
    for _ in range(90):
        if healthy():
            webbrowser.open(URL)
            return
        time.sleep(0.5)


if __name__ == "__main__":
    os.chdir(ROOT)
    if healthy():
        webbrowser.open(URL)
    else:
        import uvicorn

        print("Guanchao " + CONFIG["version"] + "   " + URL + "    Ctrl+C to stop")
        threading.Thread(target=show, daemon=True).start()
        uvicorn.run(
            "app:app",
            host="127.0.0.1",
            port=8765,
            access_log=False,
            proxy_headers=False,
        )
