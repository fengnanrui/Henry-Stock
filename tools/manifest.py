"""Sign the exact three uploaded packages on a local release machine."""

from pathlib import Path
import argparse
import hashlib
import json
import subprocess
import sys
import time
import tempfile
import base64

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from updater import CURRENT, REPO, SUFFIX, filename, verify


def sign(key, notes, assets):
    now = int(time.time())
    files = {}
    for device in SUFFIX:
        name = filename(CURRENT, device)
        package = ROOT / "dist" / name
        with package.open("rb") as f:
            item = dict(
                size=package.stat().st_size,
                sha256=hashlib.file_digest(f, "sha256").hexdigest(),
            )
        if assets is not None:
            asset = next(x for x in assets if x["name"] == name)
            if (
                asset["size"] != item["size"]
                or asset["digest"] != "sha256:" + item["sha256"]
            ):
                raise ValueError("Remote digest mismatch: " + name)
            item["id"] = asset["id"]
        files[device] = item
    payload = dict(
        repo=REPO,
        version=CURRENT,
        format=1,
        issued=now,
        expires=now + 180 * 86400,
        notes=notes,
        files=files,
    )
    body = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "payload"
        path.write_bytes(body)
        signature = subprocess.check_output(
            [
                "openssl",
                "pkeyutl",
                "-sign",
                "-inkey",
                str(key),
                "-rawin",
                "-in",
                str(path),
            ]
        )
    raw = json.dumps(
        dict(
            payload=base64.b64encode(body).decode(),
            signature=base64.b64encode(signature).decode(),
        )
    ).encode()
    if verify(raw) != payload:
        raise ValueError("signature mismatch")
    return raw


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--notes", required=True)
    parser.add_argument("--assets", type=Path, help="GitHub Release assets JSON")
    args = parser.parse_args()
    raw = sign(
        args.key,
        args.notes,
        json.loads(args.assets.read_bytes()) if args.assets else None,
    )
    path = ROOT / "updates" / "latest.json"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(raw)
    print("Verified", CURRENT, path)
