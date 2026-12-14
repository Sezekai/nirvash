"""Checks GitHub for a newer release. Nothing is downloaded: the owner opens the release page and installs it."""
from __future__ import annotations

import re
import time

from .. import VERSION

REPO = "Sezekai/nirvash"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES = f"https://github.com/{REPO}/releases"


def parse(v: str) -> tuple[int, ...]:
    """'v0.10.2' -> (0, 10, 2). Anything that isn't a number is ignored."""
    nums = re.findall(r"\d+", (v or "").split("-")[0])
    return tuple(int(n) for n in nums[:3]) + (0,) * (3 - len(nums[:3]))


def newer(latest: str, current: str = VERSION) -> bool:
    return parse(latest) > parse(current)


def check(timeout: float = 8.0, get=None) -> dict:
    """Ask GitHub for the newest release.
    Returns {current, latest, newer, url, notes, published, checked}; raises on network errors."""
    if get is None:
        import requests
        get = requests.get
    r = get(API, timeout=timeout, headers={"User-Agent": f"Nirvash/{VERSION}",
                                           "Accept": "application/vnd.github+json"})
    if r.status_code == 404:
        raise RuntimeError("No releases have been published yet")
    if r.status_code != 200:
        raise RuntimeError(f"GitHub answered {r.status_code}")
    d = r.json()
    tag = d.get("tag_name") or ""
    latest = tag.lstrip("vV")
    return {"current": VERSION, "latest": latest, "newer": newer(latest),
            "url": d.get("html_url") or f"{RELEASES}/tag/{tag}",
            "notes": (d.get("body") or "").strip(), "published": (d.get("published_at") or "")[:10],
            "checked": time.time()}
