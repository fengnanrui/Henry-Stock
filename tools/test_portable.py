"""Exercise a public Release in isolation, with an in-memory database."""

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bootstrap
import updater as u


def run():
    data = u.verify(u.fetch(u.ORIGIN + "latest/download/latest.json"))
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        package = home / u.filename(data["version"], u.DEVICE)
        with package.open("wb") as out:
            u.fetch(u.urls("direct", data)["GitHub"], out, data["files"][u.DEVICE])
        folder = home / "app"
        bootstrap.unpack(package, folder)
        if not (folder / "nas_link.py").is_file() or any(
            (folder / name).exists() for name in ("nas_server.py", "nas_audit.py")
        ):
            raise RuntimeError("incorrect NAS components in desktop package")
        exe = bootstrap.interpreter(folder)
        env = dict(os.environ, DESK_DB=":memory:", GUANCHAO_HOME=str(folder))
        with subprocess.Popen(
            [
                str(exe),
                "-E",
                "-s",
                "-X",
                "utf8",
                "-m",
                "uvicorn",
                "app:app",
                "--host",
                "127.0.0.1",
                "--port",
                "18769",
                "--no-proxy-headers",
            ],
            cwd=folder,
            env=env,
        ) as process:
            try:
                for _ in range(50):
                    if process.poll() is not None:
                        raise RuntimeError("engine exited")
                    try:
                        with urllib.request.urlopen(
                            "http://127.0.0.1:18769/api/update", timeout=3
                        ) as res:
                            state = json.load(res)
                        break
                    except OSError:
                        time.sleep(1)
                else:
                    raise RuntimeError("engine timeout")
                assert (
                    state["current"] == data["version"] and state["device"] == u.DEVICE
                )
                print(package.name, state["current"], state["device"], "verified")
            finally:
                process.terminate()
                process.wait(timeout=10)


if __name__ == "__main__":
    run()
