import asyncio
import base64
import hashlib
import io
import json
import re
import time
import zipfile
from pathlib import Path

import httpx
import pytest
from ecdsa import Ed25519, SigningKey

import updater as u
import bootstrap

# Exercise the actual release as the target, with an older installed client.
TARGET = u.CURRENT
PREVIOUS = "8.4.1"


def test_release_versions_agree():
    root = Path(__file__).resolve().parents[1]
    android = (root / "android/build.gradle").read_text(encoding="utf-8")
    mac = (root / "install-mac.command").read_text(encoding="utf-8")
    assert u.version(TARGET) > u.version(PREVIOUS)
    assert f"versionName '{TARGET}'" in android
    assert f'CFBundleShortVersionString string {TARGET}"' in mac
    code = int(re.search(r"versionCode\s+(\d+)", android)[1])
    assert code > 86
    assert f'CFBundleVersion string {code}"' in mac
    for page in ("index.html", "health.js", "radar.js"):
        assert TARGET in (root / "static" / page).read_text(encoding="utf-8")


@pytest.fixture
def sign(monkeypatch):
    monkeypatch.setattr(u, "CURRENT", PREVIOUS)
    monkeypatch.setattr(bootstrap, "CURRENT", PREVIOUS)
    key = SigningKey.generate(curve=Ed25519)
    monkeypatch.setattr(
        u, "PUBLIC", base64.b64encode(key.verifying_key.to_string()).decode()
    )
    monkeypatch.setattr(u, "DEVICE", "macos-arm64")
    monkeypatch.setattr(bootstrap, "DEVICE", "macos-arm64")

    def make(v=TARGET, content=b"pkg", **kwargs):
        now = int(time.time())
        asset = dict(size=len(content), sha256=hashlib.sha256(content).hexdigest())
        d = dict(
            repo=u.REPO,
            format=1,
            issued=now,
            expires=now + 86400,
            version=v,
            notes="notes",
            files={k: asset for k in u.SUFFIX},
        )
        d.update(kwargs)
        buf = json.dumps(d).encode()
        return json.dumps(
            dict(
                payload=base64.b64encode(buf).decode(),
                signature=base64.b64encode(key.sign(buf)).decode(),
            )
        ).encode()

    return make


def test_metadata_signature_floor_and_validity(sign):
    assert u.verify(sign())["version"] == TARGET
    assert u.version("8.10") > u.version("8.2.8")
    body = json.loads(sign())
    body["payload"] = json.loads(sign("9.0"))["payload"]
    for raw in [
        json.dumps(body),
        sign("7.9"),
        sign(PREVIOUS),
        sign("8.1-beta"),
        sign(expires=0),
        sign(issued=int(time.time()) + 1000),
        sign(repo="someone/other"),
        sign(files={}),
    ]:
        with pytest.raises(Exception):
            u.verify(raw)


def test_race_ignores_old_mirror_and_offline(tmp_path, monkeypatch, sign):
    ch = u.Channel(tmp_path)
    ch.info["mode"] = "mirror"
    old, new = sign(PREVIOUS), sign(TARGET)
    monkeypatch.setattr(u, "fetch", lambda url: new if url.startswith(u.API) else old)
    asyncio.run(ch.check())
    assert ch.info["latest"] == TARGET and ch.info["available"]
    again = u.Channel(tmp_path)
    assert again.floor == TARGET
    monkeypatch.setattr(u, "fetch", lambda url: old)
    asyncio.run(again.check())
    assert again.info["phase"] == "error" and again.floor == TARGET
    assert all(url.startswith((u.API, u.ORIGIN)) for url in u.urls("direct").values())


@pytest.mark.parametrize("case", ["mirror", "direct", "broken", "allbad"])
def test_download_fallback_and_recheck(tmp_path, monkeypatch, sign, case):
    ch = u.Channel(tmp_path)
    ch.info["mode"] = "mirror" if case == "mirror" else "auto"
    raw = sign()
    with monkeypatch.context() as transport:
        transport.setattr(u, "fetch", lambda url: raw)
        asyncio.run(ch.check())
    calls = []

    def respond(req):
        calls.append(req.url.host)
        if case == "allbad" or (case == "broken" and len(calls) == 1):
            content = b"bad"
        elif len(calls) == 1:
            raise httpx.ReadTimeout("test")
        else:
            content = b"pkg"
        return httpx.Response(200, stream=httpx.ByteStream(content))

    monkeypatch.setattr(u, "local_proxy", lambda: None)
    orig = httpx.Client
    monkeypatch.setattr(
        u.httpx,
        "Client",
        lambda **kw: orig(transport=httpx.MockTransport(respond), **kw),
    )
    asyncio.run(ch.download())
    assert not list(ch.base.glob("*.part"))
    if case == "allbad":
        assert ch.info["phase"] == "error" and not (ch.base / "download.json").exists()
        return
    assert ch.info["phase"] == "downloaded"
    assert calls[0] == ("gh-proxy.com" if case == "mirror" else "github.com")
    assert ch.approve()["version"] == TARGET
    (ch.base / ch.info["file"]).write_bytes(b"bad")
    with pytest.raises(ValueError):
        ch.approve()


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/a",
        "https://example.org/a",
        "https://github.com:8080",
        "https://api.github.com@localhost/",
    ],
)
def test_invalid_redirect(url):
    with pytest.raises(ValueError):
        u.fetch(url)


@pytest.mark.parametrize(
    "name",
    ["../x", "local/desk.db", "/tmp/file", "C:/file", "a\\b", ".git/hooks/commit"],
)
def test_package_boundary(tmp_path, name):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as out:
        # ZipInfo normalizes a backslash when writing on Windows. Preserve
        # the original member name on the wire to exercise the reader.
        out.writestr(name.replace(chr(92), "/"), "not executable")
    if chr(92) in name:
        buf = io.BytesIO(buf.getvalue().replace(b"a/b", name.encode()))
    with pytest.raises(ValueError):
        bootstrap.unpack(buf, tmp_path)


def test_activate_preflight_failure_and_success(sign, tmp_path, monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as out:
        out.writestr("desktop.py", "# test")
        out.writestr("runtime/bin/python3.12", "test")
    content = buf.getvalue()
    base = tmp_path / "local" / "updates"
    base.mkdir(parents=True)
    db = base.parent / "desk.db"
    db.write_bytes(b"keep")
    (base / u.filename(TARGET, "macos-arm64")).write_bytes(content)
    signed = sign(content=content)
    (base / "pending.json").write_bytes(signed)
    monkeypatch.setattr(
        bootstrap.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError())
    )
    assert bootstrap.activate(tmp_path) == tmp_path
    assert (base / "rejected.json").is_file()
    (base / "pending.json").write_bytes(signed)
    monkeypatch.setattr(bootstrap.subprocess, "run", lambda *a, **k: None)
    assert bootstrap.activate(tmp_path) == base / ("v" + TARGET)
    assert bootstrap.activate(tmp_path) == base / ("v" + TARGET)
    assert db.read_bytes() == b"keep"


@pytest.mark.parametrize("result", ["resume", "full", "bad-start"])
def test_interrupted_transfer(monkeypatch, result):
    block = b"x" * 65536
    content = block + b"done"

    class Interrupted(httpx.SyncByteStream):
        def __iter__(self):
            yield block
            raise httpx.ReadTimeout("interrupted")

    calls = []

    def respond(req):
        calls.append(req.headers.get("Range"))
        if len(calls) == 1:
            return httpx.Response(200, stream=Interrupted())
        if result == "full":
            return httpx.Response(200, stream=httpx.ByteStream(content))
        start = 65536 if result == "resume" else 0
        return httpx.Response(
            206,
            headers={"Content-Range": f"bytes {start}-65539/65540"},
            stream=httpx.ByteStream(b"done"),
        )

    orig = httpx.Client
    monkeypatch.setattr(u, "local_proxy", lambda: None)
    monkeypatch.setattr(
        u.httpx,
        "Client",
        lambda **kw: orig(transport=httpx.MockTransport(respond), **kw),
    )
    out = io.BytesIO()
    item = dict(size=len(content), sha256=hashlib.sha256(content).hexdigest())
    if result == "bad-start":
        with pytest.raises(ValueError, match="range"):
            u.fetch(u.ORIGIN, out, item)
    else:
        u.fetch(u.ORIGIN, out, item)
        assert out.getvalue() == content
    assert calls == [None, "bytes=65536-"]


def test_loopback_proxy_fails_over(monkeypatch):
    monkeypatch.setattr(u, "ANDROID", False)
    monkeypatch.setattr(
        u.urllib.request, "getproxies", lambda: {"https": "http://127.0.0.1:7897"}
    )
    calls = []

    def send(url, stream, asset, progress, proxy):
        calls.append(proxy)
        if proxy:
            raise httpx.ConnectError("offline")
        return b"ok"

    monkeypatch.setattr(u, "transfer", send)
    assert u.fetch(u.ORIGIN) == b"ok" and calls == ["http://127.0.0.1:7897", None]
