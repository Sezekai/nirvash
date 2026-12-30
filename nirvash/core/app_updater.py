"""app_updater.py: updates the app from inside it (Windows). Kit 1.1, see updates/UPDATES.md.

Copy this file into the app unchanged; everything app-specific goes in Config. It needs only the standard
library, plus `truststore` and `certifi` in requirements.txt (certificate checks the way Windows does them,
Media Toolbox 2.4.2).

    from app_updater import Config, Updater
    UPD = Updater(Config(app_name="Media Toolbox", repo="Sezekai/media-toolbox", current=__version__, log=log.info))
    info = UPD.check()                        # in a background job
    if info and info.newer:
        UPD.download(info, progress=job.progress, cancelled=job.cancelled)   # in a background job
        UPD.install(restart=True)             # then quit the app normally, straight away
    UPD.finish_on_start()                     # a minute after start-up: tidies, returns the last result

The release zip holds <Name>/App/ with the program, app-info.json and apply-update.ps1 (UPDATES.md).
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import ssl
import subprocess
import sys
import time
import urllib.request
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional


@dataclass
class Config:
    app_name: str                    # "Media Toolbox"
    repo: str                        # "Sezekai/media-toolbox"
    current: str                     # this copy's version; "dev" never updates
    log: Callable[[str], None] = print
    windows_suffix: str = "-windows.zip"
    api: str = ""                    # tests: a local stand-in for GitHub


@dataclass
class Release:
    version: str
    page: str
    notes: str
    asset: str = ""
    url: str = ""
    size: int = 0
    sha256: str = ""
    newer: bool = False  # newer than this copy, and its Windows file is there to download


@dataclass
class Progress:
    received: int = 0
    total: int = 0
    started: float = field(default_factory=time.monotonic)
    samples: list = field(default_factory=list)

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started

    @property
    def speed(self) -> float:
        """Bytes a second over the last few seconds."""
        if len(self.samples) < 2:
            return 0.0
        (t0, b0), (t1, b1) = self.samples[0], self.samples[-1]
        return (b1 - b0) / (t1 - t0) if t1 > t0 else 0.0

    @property
    def left(self) -> Optional[float]:
        s = self.speed
        return (self.total - self.received) / s if s > 0 and self.total > 0 else None


def newer(a: str, b: str) -> bool:
    """True when version a is newer than b ("1.10.0" > "1.9.3"). A dev build never updates."""
    if b == "dev" or not a:
        return False

    def parts(v):
        out = []
        for p in v.lstrip("vV").replace("+", ".").replace("-", ".").split(".")[:3]:
            d = "".join(ch for ch in p if ch.isdigit())
            out.append(int(d) if d else 0)
        return out + [0] * (3 - len(out))

    return parts(a) > parts(b)


# ---------------------------------------------------------------- web requests

_contexts = None


def _ssl_contexts():
    """Windows checks the certificate first (fetching what it's missing, like a browser), then Mozilla's
    list shipped with the app, then Python's own. Checking is never turned off."""
    global _contexts
    if _contexts is None:
        found = []
        try:
            import truststore
            found.append(truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
        except Exception:
            pass
        try:
            import certifi
            found.append(ssl.create_default_context(cafile=certifi.where()))
        except Exception:
            pass
        found.append(ssl.create_default_context())
        _contexts = found
    return _contexts


def _open(url, headers, timeout=30):
    req = urllib.request.Request(url, headers=headers)
    last = None
    for ctx in _ssl_contexts():
        try:
            return urllib.request.urlopen(req, timeout=timeout, context=ctx)
        except Exception as exc:
            reason = getattr(exc, "reason", exc)
            if not (isinstance(reason, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(exc)):
                raise
            last = exc
    raise last


class Cancelled(Exception):
    pass


class UpdateError(Exception):
    pass


class Updater:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.ready_version: Optional[str] = None
        self.progress = Progress()
        self.busy = False  # downloading, checking or unpacking

    # ---- where things are ----
    @staticmethod
    def frozen() -> bool:
        return bool(getattr(sys, "frozen", False))

    @property
    def exe(self) -> Path:
        return Path(sys.executable)

    @property
    def app_folder(self) -> Path:
        return self.exe.parent

    @property
    def work(self) -> Path:
        return self.app_folder.parent / ".update"

    def cant_update(self) -> Optional[str]:
        """Why this copy can't update itself, or None."""
        if self.cfg.current == "dev":
            return "This is a development build, so it doesn't update itself."
        if not self.frozen():
            return "This copy runs from the source code, so update it with git pull."
        if not (self.app_folder / "app-info.json").exists():
            return "This copy wasn't installed from a release zip (there's no app-info.json beside it), so update it by hand."
        try:
            probe = self.app_folder.parent / f".write-test-{os.getpid()}"
            probe.write_text("x")
            probe.unlink()
        except OSError:
            return f"Windows won't let {self.cfg.app_name} write beside its App folder, so update it by hand."
        return None

    # ---- check ----
    def check(self) -> Release:
        url = self.cfg.api or f"https://api.github.com/repos/{self.cfg.repo}/releases/latest"
        headers = {"User-Agent": f"{self.cfg.app_name}/{self.cfg.current}", "Accept": "application/vnd.github+json"}
        with _open(url, headers) as resp:
            data = json.load(resp)
        tag = str(data.get("tag_name", ""))
        asset = next((a for a in data.get("assets", []) if str(a.get("name", "")).lower().endswith(self.cfg.windows_suffix)), None)
        digest = str((asset or {}).get("digest") or "")
        r = Release(version=tag.lstrip("vV"), page=str(data.get("html_url", "")), notes=str(data.get("body") or "").strip(),
                    asset=str((asset or {}).get("name", "")), url=str((asset or {}).get("browser_download_url", "")),
                    size=int((asset or {}).get("size") or 0),
                    sha256=digest[7:].lower() if digest.startswith("sha256:") else "")
        r.newer = bool(r.url) and newer(r.version, self.cfg.current)
        if not r.url and newer(r.version, self.cfg.current):
            self.cfg.log(f"{self.cfg.app_name} {r.version} is out, but its Windows file isn't there yet.")
        self.cfg.log(f"Newest {self.cfg.app_name}: {r.version or 'unknown'} (this is {self.cfg.current}).")
        return r

    # ---- download ----
    def download(self, r: Release, progress: Callable[[int, int], None] = None, cancelled: Callable[[], bool] = None) -> Path:
        """Downloads, checks and unpacks the release into <AppParent>/.update/App. Raises UpdateError."""
        why = self.cant_update()
        if why:
            raise UpdateError(why)
        if not r.url:
            raise UpdateError(f"Release {r.version} has no Windows download.")
        self.busy = True
        self.ready_version = None
        try:
            return self._download(r, progress, cancelled)
        finally:
            self.busy = False

    def _download(self, r: Release, progress, cancelled) -> Path:
        if self.work.exists():
            shutil.rmtree(self.work, ignore_errors=True)  # the app's own working folder from an earlier try
        self.work.mkdir(parents=True)
        target = self.work / r.asset
        part = target.with_name(target.name + ".part")
        self.progress = p = Progress(total=r.size)
        sha = hashlib.sha256()
        headers = {"User-Agent": f"{self.cfg.app_name}/{self.cfg.current}", "Accept": "application/octet-stream"}
        try:
            with _open(r.url, headers, timeout=30) as resp, open(part, "wb") as out:
                if not p.total:
                    p.total = int(resp.headers.get("Content-Length") or 0)
                last = 0.0
                while True:
                    if cancelled and cancelled():
                        raise Cancelled()
                    chunk = resp.read(1 << 20)  # the 30-second timeout covers a stalled read
                    if not chunk:
                        break
                    out.write(chunk)
                    sha.update(chunk)
                    p.received += len(chunk)
                    now = time.monotonic()
                    if now - last >= 0.2:
                        last = now
                        p.samples.append((now, p.received))
                        while len(p.samples) > 2 and now - p.samples[0][0] > 5:
                            p.samples.pop(0)
                        if progress:
                            progress(p.received, p.total)
            if progress:
                progress(p.received, p.total)
            part.replace(target)
            if r.size and target.stat().st_size != r.size:
                raise UpdateError(f"the download is {target.stat().st_size} bytes but should be {r.size}, so it's incomplete")
            if r.sha256 and sha.hexdigest() != r.sha256:
                raise UpdateError("the download doesn't match GitHub's fingerprint for it (it was damaged on the way)")
            staged = self._unpack(target, r.version)
            target.unlink()
            self.ready_version = r.version
            self.cfg.log(f"Downloaded and checked {self.cfg.app_name} {r.version} in {p.elapsed:.0f} s.")
            return staged
        except Cancelled:
            shutil.rmtree(self.work, ignore_errors=True)
            raise
        except UpdateError as e:
            raise UpdateError(f"The update couldn't be downloaded: {e}. Nothing was changed.") from None
        except Exception as e:
            raise UpdateError(f"The update couldn't be downloaded: {e}. Nothing was changed.") from None

    def _unpack(self, zip_path: Path, version: str) -> Path:
        out = (self.work / "unzipped").resolve()
        with zipfile.ZipFile(zip_path) as z:
            bad = z.testzip()  # checks every file's CRC
            if bad:
                raise UpdateError(f"{bad} is damaged in the download")
            for m in z.infolist():
                dest = (out / m.filename).resolve()
                if out not in dest.parents and dest != out:
                    raise UpdateError(f"the download has a file outside its folder ({m.filename})")
            z.extractall(out)
        infos = sorted(out.rglob("app-info.json"), key=lambda q: len(str(q)))
        if not infos:
            raise UpdateError("the download has no app-info.json")
        new_app = infos[0].parent
        got = json.loads(infos[0].read_text(encoding="utf-8-sig")).get("version")
        if got != version:
            raise UpdateError(f"the download says it's version {got}, not {version}")
        if not (new_app / self.exe.name).exists() and self.frozen():
            raise UpdateError(f"{self.exe.name} is missing from the download")
        if not (new_app / "apply-update.ps1").exists():
            raise UpdateError("apply-update.ps1 is missing from the download")
        staged = self.work / "App"
        new_app.rename(staged)
        shutil.rmtree(out, ignore_errors=True)
        return staged

    # ---- install ----
    def install(self, restart: bool = True, restart_args: str = "") -> None:
        """Starts apply-update.ps1, which waits for this copy to close. Quit the app normally right after."""
        staged = self.work / "App"
        if not self.ready_version or not staged.exists():
            raise UpdateError("Nothing has been downloaded yet.")
        script = self.work / "apply-update.ps1"
        shutil.copyfile(staged / "apply-update.ps1", script)  # run a copy: the script moves the new folder
        result = self.work / "result.json"
        if result.exists():
            result.unlink()
        args = [os.environ.get("APP_UPDATER_POWERSHELL", "powershell.exe"), "-NoProfile", "-NonInteractive",
                "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", str(script),
                "-Target", str(self.app_folder), "-Staged", str(staged), "-WaitPid", str(os.getpid()), "-Result", str(result)]
        if restart:
            args += ["-Start", self.exe.name]
            if restart_args:
                args += ["-StartArgs", restart_args]
        # A one-file PyInstaller app's own variables must not reach the new copy (Media Toolbox 2.4.3).
        env = {k: v for k, v in os.environ.items() if not (k.startswith("_PYI") or k.startswith("_MEI"))}
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        # A hidden console (CREATE_NO_WINDOW) and its own process group. Never DETACHED_PROCESS: PowerShell
        # started without a console silently doesn't run.
        flags = 0x08000000 | 0x00000200 if os.name == "nt" else 0
        subprocess.Popen(args, cwd=str(self.app_folder.parent), env=env, creationflags=flags, close_fds=True,
                         start_new_session=os.name != "nt",
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.cfg.log(f"Installing {self.cfg.app_name} {self.ready_version}: closing now"
                     f"{' and opening again' if restart else ''}.")

    # ---- after start-up ----
    def finish_on_start(self):
        """Call about a minute after start-up. Removes App.old / App.failed and the .update folder (keeping
        update.log) and returns (ok, message) for the last update started from here, or None. Leaves .update
        alone while an update is downloading or waiting to be installed: it's tidied next time instead."""
        if not self.frozen():
            return None
        app = self.app_folder.name
        for d in self.app_folder.parent.iterdir():
            if d.is_dir() and (d.name == f"{app}.old" or d.name.startswith(f"{app}.old-") or d.name == f"{app}.failed"):
                shutil.rmtree(d, ignore_errors=True)  # old program files, kept until now in case they were needed
        if self.busy or self.ready_version or not self.work.exists():
            return None
        out = None
        res = self.work / "result.json"
        if res.exists():
            try:
                j = json.loads(res.read_text(encoding="utf-8-sig"))
                out = (bool(j.get("ok")), str(j.get("message", "")))
            except Exception:
                pass
        for e in self.work.iterdir():
            if e.name != "update.log":
                shutil.rmtree(e, ignore_errors=True) if e.is_dir() else e.unlink(missing_ok=True)
        return out

