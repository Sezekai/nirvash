"""Updating Nirvash from inside it (app-standards updates kit 1.2, see core/app_updater.py and UPDATES.md).

Checks GitHub a few seconds after start-up and twice a day, asks before downloading (version, size, what's new),
downloads as a queued job with the full progress display and Stop, then "Restart now" or "When I quit".
After an update: "Updated to X"; a minute after start-up the old program folders are tidied away and a failed
swap is reported."""
from __future__ import annotations

import os
import time

from PySide6.QtCore import QObject, QTimer, Signal

from .. import APP_NAME, VERSION
from ..core import log as _log
from ..core.app_updater import Cancelled, Config, Release, Updater, newer
from ..core.settings import get_settings
from . import dialogs, workers
from .hub import hub

log = _log.get("updates")
REPO = "Sezekai/nirvash"
CHECK_EVERY_MS = 12 * 3600 * 1000          # twice a day while it runs


def make_updater(current: str = VERSION) -> Updater:
    return Updater(Config(app_name=APP_NAME, repo=REPO, current=current, log=log.info,
                          api=os.environ.get("NIRVASH_UPDATE_API", "")))


def _mb(n: int) -> str:
    return f"{n / 1e6:.0f} MB" if n >= 10e6 else f"{n / 1e6:.1f} MB"


def first_lines(notes: str, n: int = 8) -> str:
    lines = [ln for ln in (notes or "").splitlines() if ln.strip()]
    out = "\n".join(lines[:n])
    return out + ("\n…" if len(lines) > n else "")


class UpdateController(QObject):
    """One per window. State: idle | checking | available | downloading | ready | failed."""
    changed = Signal()

    def __init__(self, window):
        super().__init__(window)
        self.win = window
        self.s = get_settings()
        self.upd = make_updater()
        self.state = "idle"
        self.release: Release | None = None
        self.error = ""
        self.checked_at = 0.0
        self.install_on_quit = False
        self._job = None
        self._banner_shown = False
        self.timer = QTimer(self, interval=CHECK_EVERY_MS, timeout=lambda: self.check(quiet=True))
        self.changed.connect(lambda: hub.updateInfo.emit(self.info()))

    # ---- start-up ------------------------------------------------------------------------
    def start(self) -> None:
        last = str(self.s.get("updates.last_version", "") or "")
        if last and newer(VERSION, last):
            QTimer.singleShot(1500, lambda: hub.toast.emit(f"Updated to {VERSION}", "ok"))
            log.info("Updated from %s to %s", last, VERSION)
        if last != VERSION:
            self.s.set("updates.last_version", VERSION)
        QTimer.singleShot(60_000, self.tidy)
        if self.s.get("updates.check", True) and not os.environ.get("NIRVASH_NO_UPDATE_CHECK"):
            QTimer.singleShot(4000, lambda: self.check(quiet=True))
            self.timer.start()

    def tidy(self) -> None:
        """A minute after start-up (apply-update.ps1 may still need App.old before then)."""
        def done(res):
            if res and not res[0]:
                log.warning("The last update didn't go in: %s", res[1])
                self.win.show_banner("warn", f"The update didn't go in: {res[1]}",
                                     [("Close", self.win.hide_banner), ("Try again", lambda: (self.win.hide_banner(),
                                                                                              self.check(quiet=False)))])
        workers.run_bg(self.upd.finish_on_start, done=done,
                       failed=lambda e: log.info("Tidying after an update: %s", str(e).splitlines()[-1] if e else ""))

    # ---- checking ------------------------------------------------------------------------
    def check(self, quiet: bool = False) -> None:
        if self.state in ("checking", "downloading", "ready"):
            return
        self.state = "checking"
        self.changed.emit()

        def done(r: Release):
            self.release = r
            self.checked_at = time.time()
            self.state = "available" if r.newer else "idle"
            self.error = ""
            self.changed.emit()
            if r.newer and quiet and not self._banner_shown and not self.win.banner.isVisible():
                self._banner_shown = True
                self.win.show_banner("download", f"{APP_NAME} {r.version} is out (you have {VERSION}). Update "
                                     "downloads it, checks it and restarts Nirvash. Your library, settings and "
                                     "models are kept.",
                                     [("Not now", self.win.hide_banner),
                                      (f"Update to {r.version}", lambda: (self.win.hide_banner(), self.ask_download()))])

        def failed(err: str):
            self.state = "idle"
            self.error = str(err).splitlines()[-1] if err else "no answer"
            self.checked_at = time.time()
            log.info("Update check failed: %s", self.error)
            self.changed.emit()

        workers.run_bg(self.upd.check, done=done, failed=failed)

    def info(self) -> dict:
        r = self.release
        return {"current": VERSION, "latest": r.version if r else "", "newer": bool(r and r.newer),
                "size": r.size if r else 0, "page": r.page if r else "", "state": self.state,
                "error": self.error, "checked": self.checked_at}

    # ---- downloading ---------------------------------------------------------------------
    def ask_download(self) -> None:
        r = self.release
        if self.state == "ready":
            self.ask_restart()
            return
        if not r or not r.newer or self.state == "downloading":
            return
        why = self.upd.cant_update()
        if why:
            if dialogs.ask(self.win, f"Update to {r.version}", f"{why}\n\nThe download page has the new version.",
                           "Open the download page", "Close"):
                from PySide6.QtCore import QUrl
                from PySide6.QtGui import QDesktopServices
                QDesktopServices.openUrl(QUrl(r.page or f"https://github.com/{REPO}/releases/latest"))
            return
        notes = first_lines(r.notes)
        if not dialogs.ask(self.win, f"Update to {APP_NAME} {r.version}?",
                           f"You have {VERSION}. The download is {_mb(r.size)}; it's checked before anything "
                           "changes, and you choose when Nirvash restarts into it."
                           + (f"\n\nWhat's new:\n{notes}" if notes else ""),
                           f"Download ({_mb(r.size)})", "Not now"):
            return
        self.state = "downloading"
        self.changed.emit()
        self._job = self.win.queue.add(f"Downloading {APP_NAME} {r.version}", self._download, r,
                                       on_done=self._downloaded, on_failed=self._failed,
                                       on_stopped=self._stopped)

    def _download(self, ctx, r: Release):
        def prog(got: int, total: int):
            pr = self.upd.progress
            sp = pr.speed
            ctx.progress(got / total if total else 0.0,
                         f"{_mb(got)} of {_mb(total)}" + (f" · {sp / 1e6:.1f} MB/s" if sp > 0 else ""))
        ctx.progress(0.0, f"0 MB of {_mb(r.size)} · connecting…")
        try:
            self.upd.download(r, progress=prog, cancelled=ctx.cancel.is_set)
        except Cancelled:
            raise InterruptedError("cancelled") from None
        ctx.progress(1.0, "Checked")
        return r.version

    def _downloaded(self, version: str) -> None:
        self.state = "ready"
        self.changed.emit()
        QTimer.singleShot(0, self.ask_restart)        # once the job has left the queue

    def _failed(self, msg: str) -> None:
        self.state = "available"
        self.error = str(msg)
        self.changed.emit()
        dialogs.info(self.win, "The update didn't download", str(msg))

    def _stopped(self) -> None:
        self.state = "available"
        self.changed.emit()

    # ---- installing ----------------------------------------------------------------------
    def ask_restart(self) -> None:
        v = self.upd.ready_version or (self.release.version if self.release else "")
        if dialogs.ask(self.win, f"{APP_NAME} {v} is ready",
                       "It's downloaded and checked. Restart now to switch to it, or it goes in when you next quit "
                       "Nirvash. Your library, settings and models are kept.", "Restart now", "When I quit"):
            self.restart_now()
        else:
            self.install_on_quit = True
            self.changed.emit()

    def restart_now(self) -> None:
        self.win.install_and_quit()

    def install(self, restart: bool, show_error: bool = True) -> bool:
        """Start the swap. On a failure the error goes to the log (and is shown unless Nirvash is closing anyway),
        and the downloaded update stays ready to try again."""
        try:
            self.upd.install(restart=restart)
            return True
        except Exception as e:
            log.error("Couldn't start the update: %s", e)
            if show_error:
                dialogs.info(self.win, "The update couldn't start",
                             f"{e}\n\nNothing was changed. Nirvash and its jobs carry on, and the update is still "
                             "ready: press the chip in the status bar to try again.")
            return False

    # ---- what the chip and Settings show -------------------------------------------------------
    def chip_text(self) -> str:
        r = self.release
        if self.state == "ready":
            return f"Restart to update to {self.upd.ready_version}" if not self.install_on_quit else \
                f"{self.upd.ready_version} goes in when you quit"
        if self.state == "available" and r:
            return f"Update to {r.version}"
        return ""
