"""skip_videos.py - 3.4.1: videos of the skips, from the players' Google Sheet.

The players keep a sheet with a tab per logic tier (Base / Easy / Hard / Insane), each
row a location and up to three "Video/Picture Logic" links. Each tab is
published to the web as CSV (File > Share > Publish to web), which gives a fixed
link that always serves the sheet as it is now: no login, no API key. The client
downloads them in the background and keeps a copy on disk, so new videos show up
without an apworld update, and the last copy still works offline.

Used by /explain (a clickable link after each skip line) and /skipvideos.
Nothing here ever blocks the client: the download runs on its own thread with
a short timeout, and a failure just leaves the previous copy in place.
"""
import csv
import io
import json
import logging
import os
import threading
import time
from typing import Dict, List, Optional

from .sheet_names import sheet_name

logger = logging.getLogger("Client")

# The published-to-web CSV link of each tab. Empty: no videos (the feature
# stays quiet). Set these to the links from File > Share > Publish to web.
SHEET_CSV: Dict[str, str] = {
    "Base": "https://docs.google.com/spreadsheets/d/e/2PACX-1vSThQjANpbr6k_sB6BLEwxJbr4Nzut_znu-vXGHS4YPOLZnNMZIyp6pY0fB7p4qIFhRVtfGizZBOkRg/pub?gid=1800687108&single=true&output=csv",
    "Easy": "https://docs.google.com/spreadsheets/d/e/2PACX-1vSThQjANpbr6k_sB6BLEwxJbr4Nzut_znu-vXGHS4YPOLZnNMZIyp6pY0fB7p4qIFhRVtfGizZBOkRg/pub?gid=1394765863&single=true&output=csv",
    "Hard": "https://docs.google.com/spreadsheets/d/e/2PACX-1vSThQjANpbr6k_sB6BLEwxJbr4Nzut_znu-vXGHS4YPOLZnNMZIyp6pY0fB7p4qIFhRVtfGizZBOkRg/pub?gid=71677363&single=true&output=csv",
    "Insane": "https://docs.google.com/spreadsheets/d/e/2PACX-1vSThQjANpbr6k_sB6BLEwxJbr4Nzut_znu-vXGHS4YPOLZnNMZIyp6pY0fB7p4qIFhRVtfGizZBOkRg/pub?gid=694451198&single=true&output=csv",
}
TIERS = ("Base", "Easy", "Hard", "Insane")      # Base: videos of the normal route
SKIP_TIERS = ("Easy", "Hard", "Insane")
TIMEOUT = 15            # seconds per tab
LINK_PREFIXES = ("https://",)

_lock = threading.Lock()
_videos: Dict[str, Dict[str, List[str]]] = {}     # tier -> sheet name -> links
_state = {"loaded_from": "", "fetched_at": 0.0, "running": False, "error": "", "started": False}


def configured() -> bool:
    return any(SHEET_CSV.get(t) for t in TIERS)


def _cache_file() -> Optional[str]:
    try:
        import Utils
        if hasattr(Utils, "cache_path"):
            return Utils.cache_path("toystory2", "skip_videos.json")
        return Utils.user_path("toystory2_skip_videos.json")
    except Exception:
        return None


def _clean_link(s: str) -> Optional[str]:
    s = (s or "").strip()
    if not s.lower().startswith(LINK_PREFIXES) or any(c in s for c in "[] \t\r\n"):
        return None
    return s


NOTE_MAX = 60


def _clean_note(s: str) -> Optional[str]:
    """A short note next to a video ("HOVER BOOTS ONLY"). A cell starting with
    "#" is a note for the logic maintainer and never shown."""
    s = " ".join((s or "").split())
    if not s or s.startswith("#") or "://" in s or s.lower().startswith(("javascript:", "data:")):
        return None
    return s[:NOTE_MAX]


def parse_csv(text: str) -> Dict[str, List[str]]:
    """One tab's CSV -> sheet name -> its links and notes, in column order
    (links are the https:// entries). Finds the columns by their headers
    ("Name", and every column starting "Video")."""
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return {}
    head = [h.strip().lower() for h in rows[0]]
    if "name" not in head:
        return {}
    ni = head.index("name")
    vcols = [i for i, h in enumerate(head) if h.startswith("video")]
    out: Dict[str, List[str]] = {}
    for r in rows[1:]:
        if ni >= len(r):
            continue
        cells = [r[i] for i in vcols if i < len(r)]
        links = [x for x in (_clean_link(c) for c in cells) if x]
        if links:                                  # notes only count next to a video
            out[r[ni].strip()] = links + [x for x in (_clean_note(c) for c in cells) if x]
    return out


def _set(data: Dict[str, Dict[str, List[str]]], source: str) -> None:
    global _videos
    with _lock:
        _videos = data
        _state["loaded_from"] = source


def load_cache() -> None:
    path = _cache_file()
    if not path or not os.path.isfile(path):
        return
    try:
        with open(path, encoding="utf-8") as f:
            blob = json.load(f)
        data = {t: {k: list(v) for k, v in blob.get("videos", {}).get(t, {}).items()} for t in TIERS}
        _set(data, "saved copy")
        _state["fetched_at"] = float(blob.get("fetched_at", 0))
    except Exception:
        logger.debug("[TS2] skip videos: saved copy unreadable", exc_info=True)


def _fetch(url: str) -> str:
    import ssl
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "ToyStory2-AP-Client"})
    try:
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=ctx) as r:
            return r.read().decode("utf-8-sig", "replace")
    except ssl.SSLError:
        import certifi                              # bundled with Archipelago
        ctx = ssl.create_default_context(cafile=certifi.where())
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=ctx) as r:
            return r.read().decode("utf-8-sig", "replace")


def _worker(done=None) -> None:
    try:
        data = {}
        for t in TIERS:
            url = SHEET_CSV.get(t)
            data[t] = parse_csv(_fetch(url)) if url else {}
        _set(data, "sheet")
        _state["fetched_at"], _state["error"] = time.time(), ""
        path = _cache_file()
        if path:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"fetched_at": _state["fetched_at"], "videos": data}, f)
            os.replace(tmp, path)
        n = sum(len(v) for v in data.values())
        logger.debug(f"[TS2] skip videos: {n} checks with videos from the sheet")
    except Exception as e:
        _state["error"] = str(e) or e.__class__.__name__
        logger.debug("[TS2] skip videos: download failed", exc_info=True)
    finally:
        _state["running"] = False
        if done:
            try:
                done()
            except Exception:
                pass


def refresh(done=None) -> bool:
    """Download the sheet again in the background. False if one is running or
    no sheet is set up. `done` is called (on the worker thread) when it ends."""
    if not configured() or _state["running"]:
        return False
    _state["running"] = True
    threading.Thread(target=_worker, args=(done,), name="TS2SkipVideos", daemon=True).start()
    return True


def start() -> None:
    """Once per client run: the saved copy now, a fresh download behind it."""
    if _state["started"]:
        return
    _state["started"] = True
    load_cache()
    refresh()


def _entries(key: str, tier: str) -> List[str]:
    with _lock:
        return list(_videos.get(tier, {}).get(sheet_name(key), []))


def videos(key: str, tier: str) -> List[str]:
    """The links for a rules key (a logic_data name or a Rex spot key) at a tier."""
    return [e for e in _entries(key, tier) if e.startswith("https://")]


def notes(key: str, tier: str) -> List[str]:
    """The players' notes next to those links ("HOVER BOOTS ONLY")."""
    return [e for e in _entries(key, tier) if not e.startswith("https://")]


def status() -> str:
    if not configured():
        return "No skip-video sheet is set up in this release."
    n = sum(len(v) for v in _videos.values())
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(_state["fetched_at"])) if _state["fetched_at"] else "never"
    s = f"{n} skip(s) with videos (last downloaded: {when})"
    if _state["running"]:
        s += ", downloading now"
    if _state["error"]:
        s += f". The last download failed ({_state['error']}), so this is the saved copy"
    return s + "."


def link_parts(urls: List[str], note_list: Optional[List[str]] = None) -> List[dict]:
    """JSON message parts: a clickable "video" per link (the client opens it in
    the browser; the link shows when you hover it), then any notes."""
    parts: List[dict] = []
    for i, u in enumerate(urls):
        label = "video" if len(urls) == 1 else f"video {chr(65 + i)}"
        parts.append({"type": "text", "text": "  "})
        parts.append({"type": "color", "color": "blue", "text": f"[{label}]", "refs": [u]})
    if urls and note_list:
        parts.append({"type": "color", "color": "plum", "text": "  (" + "; ".join(note_list) + ")"})
    return parts


def key_parts(key: str, tier: str) -> List[dict]:
    """link_parts for a rules key at a tier."""
    return link_parts(videos(key, tier), notes(key, tier))
