"""In-app updates (app-standards updates kit 1): the chip, banner and Settings > About, the download as a queued job,
Restart now / When I quit, "Updated to X", --quit and the CI hooks. The swap itself is tested end to end on Windows
by tools/updates/test-update.ps1."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["NIRVASH_NO_PLAYBACK"] = "1"

from tests.test_ui_flows import app, wait_for  # noqa: E402,F401
from tests.test_pipeline import env, sh  # noqa: E402,F401


def test_kit_files_are_unchanged_copies():
    """The kit's files are copied in unchanged (UPDATES.md); a later kit is copied over them whole."""
    kit = ROOT.parent / "app-standards" / "updates"
    if not kit.exists():
        import pytest
        pytest.skip("app-standards isn't checked out beside this repo")
    for ours, theirs in (("nirvash/core/app_updater.py", "python/app_updater.py"),
                         ("tools/updates/apply-update.ps1", "apply-update.ps1"),
                         ("tools/updates/test-update.ps1", "ci/test-update.ps1")):
        assert (ROOT / ours).read_bytes() == (kit / theirs).read_bytes(), ours


def test_versions():
    from nirvash.core.app_updater import newer
    assert newer("0.10.0", "0.9.9") and newer("v1.0.0", "0.7.0")
    assert not newer("0.7.0", "0.7.0") and not newer("0.6.9", "0.7.0") and not newer("", "0.7.0")


def _release(v="99.0.0"):
    from nirvash.core.app_updater import Release
    return Release(version=v, page=f"https://github.com/Sezekai/nirvash/releases/tag/v{v}", notes="Line one\nLine two",
                   asset=f"Nirvash-v{v}-windows.zip", url="http://x/z.zip", size=356_000_000, newer=True)


def test_update_flow(app, env, monkeypatch):
    os.environ["NIRVASH_AUTO_DIALOGS"] = "accept"
    try:
        from nirvash import VERSION
        from nirvash.ui.main_window import MainWindow
        w = MainWindow()
        w.identify.stop()
        w.show()
        app.processEvents()
        ctl = w.updates
        assert w.title_bar.version.text() == f"v{VERSION}"
        assert not w.update_chip.isVisible()
        # up to date
        monkeypatch.setattr(ctl.upd, "check", lambda: _release(VERSION).__class__(version=VERSION, page="", notes=""))
        ctl.check(quiet=True)
        assert wait_for(app, lambda: ctl.state == "idle" and ctl.checked_at, 5)
        assert not w.update_chip.isVisible() and not w.banner.isVisible()
        assert "Up to date" in w.settings_page.upd_state.text()
        # a newer one: banner, status-bar chip and Settings > About all offer it
        monkeypatch.setattr(ctl.upd, "check", lambda: _release())
        ctl.check(quiet=True)
        assert wait_for(app, lambda: ctl.state == "available", 5)
        assert w.update_chip.isVisible() and "99.0.0" in w.update_chip.text()
        assert w.banner.isVisible() and "99.0.0" in w.banner_txt.text()
        assert not w.settings_page.upd_get.isHidden() and "356 MB" in w.settings_page.upd_state.text()
        # Update: downloads as a queued job with its progress, then asks Restart now (accepted here)
        installs, seen = [], []
        monkeypatch.setattr(ctl.upd, "cant_update", lambda: None)

        def fake_download(r, progress=None, cancelled=None):
            for i in range(1, 6):
                assert not cancelled()
                progress(i * r.size // 5, r.size)
                time.sleep(0.05)
            ctl.upd.ready_version = r.version
        monkeypatch.setattr(ctl.upd, "download", fake_download)
        monkeypatch.setattr(ctl.upd, "install", lambda restart=True, restart_args="": installs.append(restart))
        w.queue.progressed.connect(lambda: seen.append(w.queue.current.detail if w.queue.current else ""))
        w.update_chip.click()
        assert wait_for(app, lambda: installs, 10)
        assert installs == [True]
        assert any("MB of 356 MB" in d for d in seen), seen
        assert w._closing_for == "update"
        assert wait_for(app, lambda: not w.isVisible(), 5)
    finally:
        os.environ.pop("NIRVASH_AUTO_DIALOGS", None)


def test_when_i_quit_and_stop(app, env, monkeypatch):
    os.environ["NIRVASH_AUTO_DIALOGS"] = "reject"
    try:
        from nirvash.ui.main_window import MainWindow
        w = MainWindow()
        w.identify.stop()
        w.show()
        ctl = w.updates
        ctl.release, ctl.state = _release(), "available"
        installs = []
        monkeypatch.setattr(ctl.upd, "install", lambda restart=True, restart_args="": installs.append(restart))
        ctl.upd.ready_version = "99.0.0"
        ctl.state = "ready"
        ctl.ask_restart()                       # "When I quit"
        assert ctl.install_on_quit and "when you quit" in ctl.chip_text()
        w.close()
        assert installs == [False]              # the new version goes in as Nirvash closes, without reopening
    finally:
        os.environ.pop("NIRVASH_AUTO_DIALOGS", None)


def test_updated_to_and_tidy(app, env, monkeypatch):
    from nirvash import VERSION
    from nirvash.core.settings import get_settings
    from nirvash.ui.hub import hub
    from nirvash.ui.main_window import MainWindow
    get_settings().set("updates.last_version", "0.0.1")
    toasts = []
    hub.toast.connect(lambda m, k: toasts.append(m))
    w = MainWindow()
    w.identify.stop()
    w.show()
    assert wait_for(app, lambda: f"Updated to {VERSION}" in toasts, 5)
    assert get_settings().get("updates.last_version") == VERSION
    # a failed swap (the script's result.json) is reported once the minute's tidy-up runs
    monkeypatch.setattr(w.updates.upd, "finish_on_start", lambda: (False, "Version 99 did not start, so 0.7.0 was put back."))
    w.hide_banner()
    w.updates.tidy()
    assert wait_for(app, lambda: w.banner.isVisible() and "put back" in w.banner_txt.text(), 5)
    w.close()


def test_quit_message_closes_the_window(app, env):
    """What 'Nirvash.exe --quit' sends over the one-window channel closes the open copy properly."""
    import getpass

    from PySide6.QtNetwork import QLocalSocket
    from nirvash import app as appmod
    from nirvash.ui.main_window import MainWindow
    w = MainWindow()
    w.identify.stop()
    w.show()
    server = appmod._listen(w)
    sock = QLocalSocket()
    sock.connectToServer(f"{appmod.SERVER}-{getpass.getuser()}")
    assert wait_for(app, lambda: sock.state() == QLocalSocket.ConnectedState, 5)
    sock.write(b"quit")
    sock.flush()
    assert wait_for(app, lambda: not w.isVisible(), 5)
    assert w._closing_for == "quit"
    server.close()


def test_quit_with_nothing_running_and_selftest_done(tmp_path):
    e = dict(os.environ, NIRVASH_DATA=str(tmp_path / "data"), QT_QPA_PLATFORM="offscreen")
    t = time.time()
    r = subprocess.run([sys.executable, str(ROOT / "run.py"), "--quit"], cwd=ROOT, env=e, timeout=30)
    assert r.returncode == 0 and time.time() - t < 20
    r = subprocess.run([sys.executable, str(ROOT / "run.py"), "--selftest-update-done"], cwd=ROOT, env=e, timeout=30)
    from nirvash import VERSION
    assert r.returncode == 0
    assert (tmp_path / "data" / "logs" / "update-selftest.txt").read_text().strip() == f"UPDATED {VERSION}"
    # from source there's nothing to update: the check step reports it with exit 2 or 3, never a crash
    r = subprocess.run([sys.executable, str(ROOT / "run.py"), "--selftest-update"], cwd=ROOT, timeout=60,
                       env=dict(e, NIRVASH_UPDATE_API="http://127.0.0.1:9/none.json"))
    assert r.returncode == 2
