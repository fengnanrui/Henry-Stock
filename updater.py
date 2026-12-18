"""Signed update channel for desktop and Android. No brokerage or model credentials."""

import asyncio
import base64
import hashlib
import json
import os
import platform
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import httpx
from ecdsa import Ed25519, VerifyingKey

from config import CONFIG

REPO = "fengnanrui/Henry-Stock"
CURRENT = CONFIG["version"]
PUBLIC = "npyVxkM91zXGtqmvULey9RBwyYiWXMXM9atREk2yxIU="
ANDROID = hasattr(sys, "getandroidapilevel")
ROOT = Path(os.getenv("GUANCHAO_HOME", ".")).resolve()
DEVICE = (
    "android"
    if ANDROID
    else {
        ("darwin", "arm64"): "macos-arm64",
        ("win32", "amd64"): "windows-x64",
    }.get((sys.platform, platform.machine().lower()))
)
SUFFIX = {
    "android": "Android.apk",
    "macos-arm64": "macOS-arm64.zip",
    "windows-x64": "Windows-x64.zip",
}
MIRRORS = {
    "gh-proxy.com": "https://gh-proxy.com/",
    "ghproxy.net": "https://ghproxy.net/",
}
ORIGIN = f"https://github.com/{REPO}/releases/"
API = f"https://api.github.com/repos/{REPO}/"
ALLOWED = set(MIRRORS) | {
    "github.com",
    "api.github.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
    "raw.githubusercontent.com",
    "cdn.jsdelivr.net",
}
MAX_SIZE = 250 * 1024**2
INTERVAL = 6 * 3600


def version(v):
    if not isinstance(v, str) or not re.fullmatch(
        r"(?:0|[1-9][0-9]{0,3})(?:\.(?:0|[1-9][0-9]{0,3})){1,2}", v
    ):
        raise ValueError("version")
    parts = tuple(map(int, v.split(".")))
    return parts + (0,) * (3 - len(parts))


def filename(v, device):
    version(v)
    return f"Guanchao-{v}-{SUFFIX[device]}"


def verify(raw, floor=CURRENT, *, installed=False):
    if len(raw) > 32768:
        raise ValueError("size")
    envelope = json.loads(raw)
    body = base64.b64decode(envelope["payload"], validate=True)
    sig = base64.b64decode(envelope["signature"], validate=True)
    key = VerifyingKey.from_string(base64.b64decode(PUBLIC), curve=Ed25519)
    if len(sig) != 64 or not key.verify(sig, body):
        raise ValueError("signature")
    data = json.loads(body)
    now = int(time.time())
    if (
        data["repo"] != REPO
        or data["format"] != 1
        or version(data["version"]) < version(floor)
        or not (0 < data["expires"] - data["issued"] <= 366 * 86400)
        or (not installed and (data["issued"] > now + 600 or data["expires"] <= now))
        or not isinstance(data["notes"], str)
        or len(data["notes"]) > 1200
    ):
        raise ValueError("policy")
    for device in SUFFIX:
        a = data["files"][device]
        if not (
            type(a["size"]) is int
            and 0 < a["size"] <= MAX_SIZE
            and re.fullmatch("[0-9a-f]{64}", a["sha256"])
            and type(a.get("id", 0)) is int
            and a.get("id", 0) >= 0
        ):
            raise ValueError("asset")
    return data


def urls(mode, data=None):
    if data is None:
        original = {
            "GitHub API": API + "contents/updates/latest.json?ref=main",
            "GitHub": ORIGIN + "latest/download/latest.json",
        }
        mirrors = {
            "jsDelivr": f"https://cdn.jsdelivr.net/gh/{REPO}@main/updates/latest.json",
            "gh-proxy.com": MIRRORS["gh-proxy.com"] + original["GitHub"],
        }
    else:
        v = data["version"]
        direct = ORIGIN + f"download/v{v}/" + filename(v, DEVICE)
        original = {"GitHub": direct}
        if asset_id := data["files"][DEVICE].get("id"):
            original["GitHub API"] = API + f"releases/assets/{asset_id}"
        mirrors = {name: prefix + direct for name, prefix in MIRRORS.items()}
    if mode == "direct":
        return original
    return (mirrors | original) if mode == "mirror" else (original | mirrors)


def local_proxy():
    """Honor an existing desktop loopback HTTPS proxy, never forward credentials."""
    if ANDROID:
        return None
    try:
        address = urllib.parse.urlsplit(urllib.request.getproxies().get("https", ""))
        if (
            address.scheme == "http"
            and address.hostname in {"localhost", "127.0.0.1", "::1"}
            and address.port
            and not address.username
            and not address.password
        ):
            host = "[::1]" if address.hostname == "::1" else address.hostname
            return f"http://{host}:{address.port}"
    except (OSError, ValueError):
        pass
    return None


def fetch(url, output=None, asset=None, progress=None):
    """Try the OS loopback proxy first. Network failures can retry direct."""
    proxy = local_proxy()
    if proxy:
        try:
            return transfer(url, output, asset, progress, proxy)
        except (httpx.HTTPError, OSError):
            if output is not None:
                output.seek(0)
                output.truncate()
    return transfer(url, output, asset, progress, None)


def transfer(url, output, asset, progress, proxy):
    limit = asset["size"] if asset else 32768
    digest = hashlib.sha256()
    total = 0
    # Slow but active links must not fail at a fixed four-minute boundary.
    deadline = time.monotonic() + (5400 if asset else 14)
    headers = {
        "Accept-Encoding": "identity",
        "User-Agent": "Guanchao-Updater/" + CURRENT,
        "Accept": "application/vnd.github.raw+json"
        if not asset
        else "application/octet-stream",
    }
    timeout = httpx.Timeout(75 if asset else 8, connect=8)
    with httpx.Client(
        timeout=timeout, trust_env=False, proxy=proxy, headers=headers
    ) as client:
        for attempt in range(3):
            target = url
            try:
                for _ in range(6):
                    u = httpx.URL(target)
                    if (
                        u.scheme != "https"
                        or u.host not in ALLOWED
                        or u.port not in (None, 443)
                        or u.userinfo
                    ):
                        raise ValueError("redirect")
                    extra = {"Range": f"bytes={total}-"} if total else {}
                    with client.stream("GET", u, headers=extra) as resp:
                        if resp.is_redirect:
                            target = str(u.join(resp.headers["location"]))
                            continue
                        if (
                            resp.headers.get("content-encoding", "identity")
                            != "identity"
                        ):
                            raise ValueError("encoding")
                        if resp.status_code == 206 and total:
                            if (
                                resp.headers.get("content-range")
                                != f"bytes {total}-{limit - 1}/{limit}"
                            ):
                                raise ValueError("range")
                        elif resp.status_code == 200:
                            if total:
                                # Origin ignored Range. Never append a second full file.
                                output.seek(0)
                                output.truncate()
                                digest = hashlib.sha256()
                                total = 0
                        else:
                            resp.raise_for_status()
                            raise ValueError("http")
                        buf = bytearray()
                        for chunk in resp.iter_raw(chunk_size=65536):
                            total += len(chunk)
                            if total > limit or time.monotonic() > deadline:
                                raise ValueError("limit")
                            if output is not None:
                                digest.update(chunk)
                                output.write(chunk)
                                if progress:
                                    progress(total)
                            else:
                                buf.extend(chunk)
                        if asset and (
                            total != limit or digest.hexdigest() != asset["sha256"]
                        ):
                            raise ValueError("integrity")
                        return bytes(buf)
                raise ValueError("redirect")
            except (httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError):
                if (
                    not asset
                    or not total
                    or total >= limit
                    or attempt == 2
                    or time.monotonic() > deadline
                ):
                    raise


def atomic(path, raw):
    tmp = path.with_suffix(".new")
    tmp.write_bytes(raw)
    os.replace(tmp, path)


def valid_file(path, item):
    if not path.is_file() or path.stat().st_size != item["size"]:
        return False
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == item["sha256"]


class Channel:
    def __init__(self, root=ROOT):
        self.base = root / "local" / "updates"
        self.busy = asyncio.Lock()
        self.data = None
        self.raw = None
        self.floor = CURRENT
        self.info = dict(
            current=CURRENT,
            device=DEVICE,
            mode="auto",
            auto=True,
            phase="idle",
            routes={},
            checked=0,
            latest=None,
            notes="",
            progress=0,
            source="",
            message="尚未检查",
            available=False,
        )
        try:
            prefs = json.loads((self.base / "prefs.json").read_bytes())
            if prefs["mode"] in ("auto", "direct", "mirror") and isinstance(
                prefs["auto"], bool
            ):
                self.info.update(mode=prefs["mode"], auto=prefs["auto"])
            if version(prefs["floor"]) >= version(CURRENT):
                self.floor = prefs["floor"]
            self.info["checked"] = min(int(time.time()), int(prefs["checked"]))
            raw = (self.base / "verified.json").read_bytes()
            data = verify(raw, self.floor)
            self.set_release(data, raw, "本机已验签缓存")
            if self.info["available"] and (self.base / "pending.json").is_file():
                self.info.update(
                    phase="pending", message="有待应用的更新，重启启动程序时将再次校验"
                )
            if (self.base / "rejected.json").exists():
                self.info.update(
                    phase="error", message="上次更新未应用，原版可用，请重新检查"
                )
        except Exception:
            self.info["checked"] = 0

    def save(self):
        self.base.mkdir(mode=0o700, parents=True, exist_ok=True)
        prefs = {k: self.info[k] for k in ("mode", "auto", "checked")}
        atomic(
            self.base / "prefs.json", json.dumps(dict(prefs, floor=self.floor)).encode()
        )

    def set_release(self, data, raw, source):
        self.data, self.raw = data, raw
        self.floor = v = data["version"]
        available = version(v) > version(CURRENT)
        item = data["files"].get(DEVICE, {})
        self.info.update(
            source=source,
            latest=v,
            notes=data["notes"],
            available=available,
            size=item.get("size"),
            sha256=item.get("sha256"),
            progress=0,
            phase="ready",
            message="发现新版本" if available else "当前为最新版本",
        )

    async def probe(self, name, url):
        start = time.monotonic()
        try:
            raw = await asyncio.to_thread(fetch, url)
            data = verify(raw, self.floor)
            self.info["routes"][name] = (
                f"{data['version']} · {round((time.monotonic() - start) * 1000)} ms"
            )
            return data, raw, name
        except Exception as exc:
            self.info["routes"][name] = (
                "连接失败"
                if isinstance(exc, (httpx.HTTPError, OSError))
                else "无有效签名清单"
            )
            return None

    async def check(self):
        async with self.busy:
            self.info.update(phase="checking", message="正在检查更新", routes={})
            try:
                routes = urls(self.info["mode"])
                results = await asyncio.gather(
                    *(self.probe(k, u) for k, u in routes.items())
                )
                valid = [r for r in results if r]
                if not valid:
                    raise ValueError("offline")
                best = max(valid, key=lambda r: version(r[0]["version"]))
                self.base.mkdir(mode=0o700, parents=True, exist_ok=True)
                atomic(self.base / "verified.json", best[1])
                self.set_release(*best)
                self.info["checked"] = int(time.time())
                self.save()
            except Exception:
                self.info.update(
                    phase="error", message="未能确认最新版本，请检查网络或切换线路"
                )

    async def periodic(self):
        if os.getenv("DESK_DB") == ":memory:":
            return
        await asyncio.sleep(4)
        while True:
            if (
                self.info["auto"]
                and time.time() - self.info["checked"] >= INTERVAL
                and not self.busy.locked()
            ):
                await self.check()
            await asyncio.sleep(900)

    async def download(self):
        async with self.busy:
            try:
                d = verify(self.raw, self.floor)
                if not DEVICE or version(d["version"]) <= version(CURRENT):
                    raise ValueError("version")
                self.info.update(
                    phase="downloading", message="正在下载并校验", progress=0
                )
                item = d["files"][DEVICE]
                name = filename(d["version"], DEVICE)
                dest = self.base / name

                def receive(url):
                    tmp = dest.with_suffix(".part")
                    try:
                        with tmp.open("wb") as f:
                            fetch(
                                url,
                                f,
                                item,
                                lambda n: self.info.update(
                                    progress=int(n * 100 / item["size"])
                                ),
                            )
                        os.replace(tmp, dest)
                    finally:
                        tmp.unlink(missing_ok=True)

                for label, url in urls(self.info["mode"], d).items():
                    self.info.update(downloadSource=label, progress=0)
                    try:
                        await asyncio.to_thread(receive, url)
                        break
                    except Exception:
                        self.info["routes"][label] = "下载或校验失败"
                else:
                    raise ValueError("exhausted")
                verify(self.raw, self.floor)
                atomic(self.base / "download.json", self.raw)
                self.info.update(
                    phase="downloaded",
                    progress=100,
                    message="安装包校验通过",
                    file=name,
                )
            except Exception:
                self.info.update(
                    phase="error", message="下载或验签失败，未改动当前版本"
                )

    def approve(self):
        if self.info["phase"] != "downloaded":
            raise ValueError("pending")
        raw = (self.base / "download.json").read_bytes()
        d = verify(raw, self.floor)
        v = d["version"]
        file = filename(v, DEVICE)
        if version(v) <= version(CURRENT) or not valid_file(
            self.base / file, d["files"][DEVICE]
        ):
            raise ValueError("integrity")
        if not ANDROID:
            (self.base / "rejected.json").unlink(missing_ok=True)
            atomic(self.base / "pending.json", raw)
            self.info.update(
                phase="pending", message="已准备好，关闭当前服务后从原启动脚本重新打开"
            )
        return dict(file=file, version=v, sha256=d["files"][DEVICE]["sha256"])


channel = Channel()
