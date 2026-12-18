"""Apply only an explicitly approved, verified portable release on a clean restart."""

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from updater import CURRENT, DEVICE, ROOT, atomic, filename, valid_file, verify, version


def unpack(archive, dest):
    with zipfile.ZipFile(archive) as z:
        files = z.infolist()
        if len(files) > 30000 or sum(i.file_size for i in files) > 1024**3:
            raise ValueError("package limits")
        for entry in files:
            rel = PurePosixPath(entry.filename)
            mode = entry.external_attr >> 16
            if (
                not rel.parts
                or rel.is_absolute()
                or ".." in rel.parts
                or entry.orig_filename != entry.filename
                or any(part.endswith((" ", ".")) for part in rel.parts)
                or ":" in entry.filename
                or "\\" in entry.filename
                or stat.S_ISLNK(mode)
                or rel.parts[0].lower() in {"local", ".git", ".env", "data"}
            ):
                raise ValueError("unsafe path")
            path = dest.joinpath(*rel.parts)
            if entry.is_dir():
                path.mkdir(parents=True, exist_ok=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            with z.open(entry) as src, path.open("xb") as out:
                shutil.copyfileobj(src, out)
            if mode & 0o111:
                path.chmod(0o755)


def interpreter(folder):
    return folder / (
        "runtime/python.exe" if DEVICE == "windows-x64" else "runtime/bin/python3.12"
    )


def activate(root=ROOT):
    base = root / "local" / "updates"
    active = base / "active.json"
    pending = base / "pending.json"
    current = CURRENT
    selected = root
    if active.exists():
        try:
            v = verify(active.read_bytes(), installed=True)["version"]
            target = base / ("v" + v)
            if (
                version(v) > version(current)
                and interpreter(target).is_file()
                and (target / "desktop.py").is_file()
            ):
                selected, current = target, v
        except Exception:
            print("当前升级目录不可用，将启动原版。", file=sys.stderr)
    if not pending.exists():
        return selected
    try:
        raw = pending.read_bytes()
        d = verify(raw, current)
        v = d["version"]
        if version(v) <= version(current):
            pending.unlink()
            return selected
        if (base / "verified.json").is_file():
            latest = verify((base / "verified.json").read_bytes(), installed=True)[
                "version"
            ]
            if version(v) < version(latest):
                raise ValueError("superseded")
        archive = base / filename(v, DEVICE)
        if not valid_file(archive, d["files"][DEVICE]):
            raise ValueError("invalid package")
        target = base / ("v" + v)
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            folder = Path(tmp) / "app"
            unpack(archive, folder)
            if not (folder / "desktop.py").is_file():
                raise ValueError("missing launch script")
            subprocess.run(
                [
                    str(interpreter(folder)),
                    "-E",
                    "-s",
                    "-X",
                    "utf8",
                    "-c",
                    "import sys,app,updater;sys.exit(updater.CURRENT!=sys.argv[1])",
                    v,
                ],
                cwd=folder,
                env=dict(os.environ, DESK_DB=":memory:", GUANCHAO_HOME=str(folder)),
                check=True,
                timeout=90,
            )
            if target.exists():
                raise ValueError("version directory exists")
            folder.rename(target)
        if active.exists():
            atomic(base / "previous.json", active.read_bytes())
        atomic(active, raw)
        selected = target
        pending.unlink()
    except Exception as exc:
        print("升级未完成，保留可用版本。", type(exc).__name__, file=sys.stderr)
        if pending.exists():
            os.replace(pending, base / "rejected.json")
    return selected


def main():
    folder = activate()
    os.environ["GUANCHAO_HOME"] = str(ROOT)
    os.chdir(folder)
    exe = sys.executable if folder == ROOT else str(interpreter(folder))
    args = [exe, "-E", "-s", "-X", "utf8"]
    if "--service" in sys.argv:
        args += [
            "-m",
            "uvicorn",
            "app:app",
            "--host",
            "127.0.0.1",
            "--port",
            "8765",
            "--no-access-log",
            "--no-proxy-headers",
        ]
    else:
        args += ["desktop.py"]
    if os.name == "nt":
        sys.exit(subprocess.call(args))
    os.execv(exe, args)


if __name__ == "__main__":
    main()
