"""Build both portable ZIPs using approved Python runtimes (no previous app code)."""

import argparse
import subprocess
import sys
import zipfile
from pathlib import Path
from importlib.metadata import distribution

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from updater import CURRENT, filename


def build(device, base, out):
    mac = device == "macos-arm64"
    packages = (
        "runtime/lib/python3.12/site-packages/" if mac else "runtime/Lib/site-packages/"
    )
    startup = (
        {"mac.applescript", "start.command", "install-mac.command"}
        if mac
        else {"start-windows.cmd"}
    )
    allowed = startup | {
        "requirements.txt",
        "licensed.txt",
        "README.md",
        "offline.html",
    }
    tracked = (
        subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
        .decode()
        .split("\0")
    )
    target = out / filename(CURRENT, device)
    with (
        zipfile.ZipFile(base) as z,
        zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as w,
    ):
        for f in z.infolist():
            name = f.filename
            if not name.startswith("runtime/") or name.startswith(
                tuple(packages + x for x in ("ecdsa/", "ecdsa-", "six.py", "six-"))
            ):
                continue
            if ".." in name or "\\" in name or ":" in name or f.is_dir():
                raise ValueError(name)
            w.writestr(f, z.read(f))
        for dep in ("ecdsa", "six"):
            d = distribution(dep)
            for file in d.files:
                if (
                    ".." in file.parts
                    or "__pycache__" in file.parts
                    or file.name.startswith("test_")
                    or file.suffix == ".pyc"
                ):
                    continue
                w.write(file.locate(), packages + str(file))
        for f in tracked:
            if (
                f in allowed
                or f.startswith(("static/", "vendor/"))
                or (
                    f.endswith(".py")
                    and "/" not in f
                    and f not in {
                        "broker.py", "tickets.py", "nas_server.py", "nas_audit.py"
                    }
                )
            ):
                w.write(ROOT / f, f)
        for required in (
            "bootstrap.py",
            "updater.py",
            "app.py",
            "nas_link.py",
            packages + "ecdsa/__init__.py",
            "runtime/bin/python3.12" if mac else "runtime/python.exe",
        ):
            w.getinfo(required)
    print(target, target.stat().st_size)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mac", type=Path, required=True)
    parser.add_argument("--win", type=Path, required=True)
    out = ROOT / "dist"
    out.mkdir(exist_ok=True)
    args = parser.parse_args()
    build("macos-arm64", args.mac, out)
    build("windows-x64", args.win, out)
