"""The version checker: comparing versions, reading GitHub's answer, the title-bar button, the banner and Settings."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["NIRVASH_NO_PLAYBACK"] = "1"

import pytest  # noqa: E402

from tests.test_ui_flows import app, wait_for  # noqa: E402,F401
from tests.test_pipeline import env, sh  # noqa: E402,F401


def test_compare_versions():
    from nirvash.core import updates as u
    assert u.parse("v0.10.2") == (0, 10, 2)
    assert u.parse("1.2") == (1, 2, 0)
    assert u.newer("0.10.0", "0.9.9")
    assert u.newer("v1.0.0", "0.6.1")
    assert not u.newer("0.6.0", "0.6.0")
    assert not u.newer("0.5.9", "0.6.0")
    assert not u.newer("", "0.6.0")


class _Resp:
    def __init__(self, code, data=None):
        self.status_code = code
        self._d = data or {}

    def json(self):
        return self._d


def test_check_reads_githubs_answer():
    from nirvash import VERSION
    from nirvash.core import updates as u
    seen = {}

    def get(url, timeout, headers):
        seen["url"] = url
        return _Resp(200, {"tag_name": "v99.0.0", "html_url": "https://github.com/Sezekai/nirvash/releases/tag/v99.0.0",
                           "body": "notes", "published_at": "2027-01-02T10:00:00Z"})
    info = u.check(get=get)
    assert seen["url"] == u.API
    assert info["newer"] and info["latest"] == "99.0.0" and info["current"] == VERSION
    assert info["url"].endswith("/tag/v99.0.0") and info["published"] == "2027-01-02"
    same = u.check(get=lambda *a, **k: _Resp(200, {"tag_name": f"v{VERSION}"}))
    assert not same["newer"] and same["url"].endswith(f"/tag/v{VERSION}")
    with pytest.raises(RuntimeError):
        u.check(get=lambda *a, **k: _Resp(404))
    with pytest.raises(RuntimeError):
        u.check(get=lambda *a, **k: _Resp(503))


def test_update_button_banner_and_settings(app, env, monkeypatch):
    import time
    from PySide6.QtGui import QDesktopServices
    from nirvash import VERSION
    from nirvash.ui.hub import hub
    from nirvash.ui.main_window import MainWindow
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", staticmethod(lambda url: opened.append(url.toString()) or True))
    w = MainWindow()
    w.identify.stop()
    w.show()
    app.processEvents()
    tb = w.title_bar
    assert tb.version.text() == f"v{VERSION}"
    assert not tb.update_btn.isVisible()
    # up to date: nothing shows, Settings says so
    hub.updateInfo.emit({"current": VERSION, "latest": VERSION, "newer": False, "url": "x", "checked": time.time()})
    app.processEvents()
    assert not tb.update_btn.isVisible() and not w.banner.isVisible()
    assert "Up to date" in w.settings_page.upd_state.text()
    # a newer one: the title-bar button, a banner and Settings' button all open its download page
    url = "https://github.com/Sezekai/nirvash/releases/tag/v99.0.0"
    hub.updateInfo.emit({"current": VERSION, "latest": "99.0.0", "newer": True, "url": url, "published": "2027-01-02",
                         "checked": time.time()})
    app.processEvents()
    assert tb.update_btn.isVisible() and "99.0.0" in tb.update_btn.text()
    assert w.banner.isVisible() and "99.0.0" in w.banner_txt.text()
    w.go("settings")
    app.processEvents()
    assert w.settings_page.upd_get.isVisible() and "99.0.0" in w.settings_page.upd_state.text()
    tb.update_btn.click()
    assert opened == [url] and not w.banner.isVisible()
    w.settings_page.upd_get.click()
    assert opened == [url, url]
    # Check now goes to GitHub in the background and fills the card in
    from nirvash.core import updates
    monkeypatch.setattr(updates, "check", lambda: {"current": VERSION, "latest": VERSION, "newer": False,
                                                    "url": "x", "checked": time.time()})
    w.settings_page.check_updates()
    assert wait_for(app, lambda: "Up to date" in w.settings_page.upd_state.text(), 5)
    assert not tb.update_btn.isVisible()
    w.close()
