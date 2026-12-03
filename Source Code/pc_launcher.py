"""pc_launcher.py - 4.0.0: the PC version's helpers for the Toy Story 2 Client.

The PC version plays through the ToyStory2AP plugin (scripts/ToyStory2AP.asi
beside the game), which reads the room from scripts/ToyStory2AP.ini when the
game starts. The client (ts2_client.py, PC mode) uses this module to:

  * find the game (host.yaml: toystory2_options.pc_game) and check its folder
    for the parts the PC version needs (missing_parts);
  * download what the folder is missing from each part's own latest release
    (install_part: the plugin -- the release matching this apworld's version --,
    ToyStory2Fix and dgVoodoo2), and offer their updates (update_available);
  * fill the room into the plugin's own INI -- Enabled, Server, Slot and
    Password on their existing lines, nothing else touched or added
    (write_ini, ROOM_KEYS) -- and start the game;
  * check a slot name and password against the room before anything opens
    (test_connection_async, also used on PS1). It connects as a tracker
    ("Tracker" tag, no items), so it never counts as playing.

(Until 4.0.0's last builds this was also a separate "Toy Story 2 PC" launcher
window; the Toy Story 2 Client does all of it now.)
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import re
import ssl
import subprocess
import zipfile
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

GAME = "Toy Story 2"
INI_NAME = "ToyStory2AP.ini"
ASI_NAME = "ToyStory2AP.asi"
DEFAULT_PORT = 38281
TIMEOUT = 10  # seconds for each connection attempt

# ── remembered settings ─────────────────────────────────────


def _config_file() -> str:
    try:
        import Utils
        return Utils.user_path("toystory2_pc_launcher.json")
    except Exception:
        return os.path.join(os.path.expanduser("~"), "toystory2_pc_launcher.json")


def load_config() -> Dict[str, str]:
    try:
        with open(_config_file(), encoding="utf-8") as f:
            data = json.load(f)
        return {k: str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_config(cfg: Dict[str, str]) -> None:
    """Server and slot (the launcher's last room). Never the password: that
    lives only in the plugin's INI, where the game needs it anyway. The game's
    location is in host.yaml (get_game_exe)."""
    keep = {k: cfg.get(k, "") for k in ("server", "slot")}
    try:
        path = _config_file()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(keep, f, indent=1)
        os.replace(tmp, path)
    except Exception:
        pass


# ── the game's location (host.yaml) ─────────────────────────


def _settings_group():
    import settings as S
    st = S.get_settings()
    return st, st.toystory2_options


def get_game_exe() -> str:
    """The PC game (toy2.exe) from host.yaml, toystory2_options.pc_game, read
    without opening the file picker that reading it normally opens when it's
    missing; "" if it isn't set or the file isn't there. A location saved by
    an earlier 4.0.0 build (in toystory2_pc_launcher.json) moves over once."""
    try:
        _st, t2 = _settings_group()
        path = object.__getattribute__(t2, "pc_game")
        if path:
            full = path.resolve()
            if os.path.isfile(full):
                return full
    except Exception:
        pass
    old = load_config().get("game_exe", "")
    if old and os.path.isfile(old):
        try:
            set_game_exe(old)
        except Exception:
            pass
        return old
    return ""


def set_game_exe(game_exe: str) -> None:
    """Save the PC game's location to host.yaml."""
    st, t2 = _settings_group()
    cls = type(object.__getattribute__(t2, "pc_game"))
    setattr(t2, "pc_game", cls(game_exe))
    st.save()
    cfg = load_config()                  # drop an earlier build's copy
    if "game_exe" in cfg:
        save_config(cfg)


# ── server address ──────────────────────────────────────────


def split_server(text: str) -> Tuple[str, Optional[str], str, int]:
    """'archipelago.gg:38281', 'wss://host:port', '/connect host:port' ->
    (cleaned text, scheme or None, host, port). Raises ValueError if unusable."""
    t = (text or "").strip()
    t = re.sub(r"^/connect\s+", "", t, flags=re.I)
    scheme = None
    m = re.match(r"^(wss?|archipelago)://", t, re.I)
    if m:
        scheme = m.group(1).lower()
        if scheme == "archipelago":
            scheme = None
        t = t[m.end():]
    if "@" in t:                    # slot:password@host from a pasted link
        t = t.rsplit("@", 1)[1]
    t = t.split("/", 1)[0].split("?", 1)[0].strip()
    if not t:
        raise ValueError("Type the room's address, for example archipelago.gg:38281.")
    if t.startswith("["):           # [ipv6]:port
        host, _, rest = t[1:].partition("]")
        port_s = rest[1:] if rest.startswith(":") else ""
    elif t.count(":") == 1:
        host, port_s = t.split(":")
    else:
        host, port_s = t, ""
    if not host or any(c.isspace() for c in host):
        raise ValueError("That address doesn't look right. It should look like archipelago.gg:38281.")
    if port_s:
        if not port_s.isdigit() or not 0 < int(port_s) < 65536:
            raise ValueError(f"'{port_s}' isn't a port number. Use the number after the colon on the room page.")
        port = int(port_s)
    else:
        port = DEFAULT_PORT
    return t, scheme, host, port


def _is_local(host: str) -> bool:
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local") \
        or host.startswith("192.168.") or host.startswith("10.")


def candidate_urls(text: str) -> List[str]:
    """The URLs to try, most likely first: secure first for a public server,
    plain first on your own network; both, unless the address names one."""
    _, scheme, host, port = split_server(text)
    hp = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    if scheme:
        return [f"{scheme}://{hp}"]
    order = ("ws", "wss") if _is_local(host) else ("wss", "ws")
    return [f"{s}://{hp}" for s in order]


# ── test connection ─────────────────────────────────────────


@dataclass
class TestResult:
    ok: bool
    message: str
    url: str = ""
    seed_name: str = ""
    retry_other_scheme: bool = False


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=certifi.where())
    except Exception:
        return ssl.create_default_context(ssl.Purpose.SERVER_AUTH)


def _version() -> dict:
    try:
        import Utils
        v = Utils.version_tuple
        return {"major": v.major, "minor": v.minor, "build": v.build, "class": "Version"}
    except Exception:
        return {"major": 0, "minor": 6, "build": 4, "class": "Version"}


def _uuid() -> str:
    try:
        import Utils
        return str(Utils.get_unique_identifier())
    except Exception:
        return "toystory2-pc-launcher"


REFUSED = {
    "InvalidSlot": "There's no player named '{slot}' in this room. Slot names are case-sensitive: "
                   "check it against the room page.",
    "InvalidPassword": "The room password is wrong.",
    "IncompatibleVersion": "The room runs a different Archipelago version than this launcher can talk to. "
                           "Update Archipelago.",
    "InvalidGame": "'{slot}' is playing a different game, not Toy Story 2. Check the slot name.",
    "InvalidItemsHandling": "The room refused the connection (InvalidItemsHandling).",
}


async def _try_url(url: str, slot: str, password: str, timeout: float) -> TestResult:
    import websockets
    try:
        ws = await asyncio.wait_for(
            websockets.connect(url, ssl=_ssl_context() if url.startswith("wss://") else None,
                               ping_interval=None, max_size=None, open_timeout=timeout),
            timeout + 2)
    except (websockets.InvalidMessage, websockets.InvalidStatus, websockets.InvalidHandshake,
            ssl.SSLError, EOFError) as e:
        return TestResult(False, f"{type(e).__name__}", url, retry_other_scheme=True)
    except ConnectionRefusedError:
        return TestResult(False, "Nothing is answering on that port. Check the port on the room page: a room "
                                 "on archipelago.gg goes to sleep when nobody's connected and can come back "
                                 "on a new port. Opening the room page wakes it up.", url)
    except (asyncio.TimeoutError, TimeoutError):
        return TestResult(False, "The server didn't answer in time. Check the address and your internet "
                                 "connection.", url, retry_other_scheme=True)
    except OSError as e:
        if getattr(e, "errno", None) in (11001, -2, -3, -5, 8) or "getaddrinfo" in str(e) \
                or "Name or service" in str(e) or "nodename" in str(e):
            return TestResult(False, "Couldn't find a server with that name. Check the address for typos.", url)
        return TestResult(False, f"Couldn't reach the server ({e}).", url, retry_other_scheme=True)
    try:
        seed_name = ""
        needs_password = False
        connected = False

        async def recv():
            raw = await asyncio.wait_for(ws.recv(), timeout)
            return json.loads(raw)

        sent = False
        while True:
            msgs = await recv()
            for msg in msgs:
                cmd = msg.get("cmd")
                if cmd == "RoomInfo":
                    seed_name = msg.get("seed_name", "") or ""
                    needs_password = bool(msg.get("password"))
                    if needs_password and not password:
                        return TestResult(False, "This room has a password. Type it in the Password box.",
                                          url, seed_name)
                    await ws.send(json.dumps([{
                        "cmd": "Connect", "game": GAME, "name": slot, "password": password or "",
                        "uuid": _uuid(), "version": _version(), "items_handling": 0,
                        "tags": ["Tracker"], "slot_data": False,
                    }]))
                    sent = True
                elif cmd == "ConnectionRefused":
                    errs = msg.get("errors") or ["the server refused the connection"]
                    text = " ".join(REFUSED.get(e, f"The room refused the connection ({e}).").format(slot=slot)
                                    for e in errs)
                    return TestResult(False, text, url, seed_name)
                elif cmd == "Connected" and sent:
                    info = (msg.get("slot_info") or {}).get(str(msg.get("slot")), {}) or {}
                    game = info.get("game", GAME)
                    if game != GAME:
                        return TestResult(False, f"'{slot}' is playing {game}, not Toy Story 2.", url, seed_name)
                    connected = True
            if connected:
                return TestResult(True, "Connected! The room and slot are right.", url, seed_name)
    except (asyncio.TimeoutError, TimeoutError):
        return TestResult(False, "The server stopped answering partway through. Try again in a moment.", url)
    except Exception as e:
        return TestResult(False, f"The connection dropped ({type(e).__name__}). Try again in a moment.", url,
                          retry_other_scheme=True)
    finally:
        try:
            await ws.close()
        except Exception:
            pass


async def test_connection_async(server: str, slot: str, password: str, timeout: float = TIMEOUT) -> TestResult:
    if not slot.strip():
        return TestResult(False, "Type your slot name: your player name from the room page.")
    try:
        urls = candidate_urls(server)
    except ValueError as e:
        return TestResult(False, str(e))
    last = None
    for url in urls:
        res = await _try_url(url, slot.strip(), password, timeout)
        if res.ok or not res.retry_other_scheme:
            return res
        last = res
    if last and last.message in ("InvalidMessage", "InvalidStatus", "InvalidHandshake", "SSLError", "EOFError"):
        return TestResult(False, "Something answered on that address, but it isn't an Archipelago room. "
                                 "Check the port.", last.url)
    return last or TestResult(False, "Couldn't reach the server.")


def test_connection(server: str, slot: str, password: str, timeout: float = TIMEOUT) -> TestResult:
    return asyncio.run(test_connection_async(server, slot, password, timeout))


# ── the plugin's INI ────────────────────────────────────────


def game_dir(game_exe: str) -> str:
    return os.path.dirname(os.path.abspath(game_exe))


def ini_path(game_exe: str) -> str:
    return os.path.join(game_dir(game_exe), "scripts", INI_NAME)


def plugin_installed(game_exe: str) -> bool:
    return os.path.isfile(os.path.join(game_dir(game_exe), "scripts", ASI_NAME))


# ── the PC version's parts (4.0.0) ──────────────────────────
# None of these ship with the apworld: the client downloads each from its own
# official GitHub releases when the game folder doesn't have it, and (asking
# first) updates the ones that need it. Only the files listed are taken from a
# release, unmodified, and a file a player may have changed (an .ini, a .conf)
# is only ever written when it's missing.

PLUGIN_RELEASES_LIVE = True
MAX_DOWNLOAD = 64 * 1024 * 1024


@dataclass(frozen=True)
class Part:
    name: str
    what: str
    page: str                                   # where a player can get it by hand
    repo: str = ""                              # GitHub owner/name, for its releases
    files: Tuple[Tuple[str, str], ...] = ()     # (path in the release ZIP, path in the game folder)
    keep: Tuple[str, ...] = ()                  # game-folder files never replaced, only added
    direct: str = ""                            # the latest release's ZIP by its usual name
    asset_hint: str = ""                        # the release ZIP's name contains this
    downloadable: bool = True
    updates: bool = True
    # The release that belongs to this apworld (tag "v" + its version), not the
    # newest: the plugin is built against one apworld's item and location list
    # and refuses a room from another.
    matches_apworld: bool = False


def _p(*parts: str) -> str:
    return os.path.join(*parts)


PARTS: Dict[str, Part] = {
    "ToyStory2AP": Part(
        "ToyStory2AP", "the Archipelago plugin (scripts\\ToyStory2AP.asi)",
        "https://github.com/woodys-workshop/ArchipelagoToyStory2PC/releases",
        repo="woodys-workshop/ArchipelagoToyStory2PC",
        files=(("scripts/ToyStory2AP.asi", _p("scripts", "ToyStory2AP.asi")),
               ("scripts/ToyStory2AP.ini", _p("scripts", "ToyStory2AP.ini"))),
        asset_hint="toystory2ap", downloadable=PLUGIN_RELEASES_LIVE, matches_apworld=True),
    "ToyStory2Fix": Part(
        "ToyStory2Fix", "fixes the game for modern PCs and loads the plugin",
        "https://github.com/cheeseandcereal/ToyStory2Fix/releases/latest",
        repo="cheeseandcereal/ToyStory2Fix",
        files=(("dsound.dll", "dsound.dll"), ("dsound.ini", "dsound.ini"),
               ("scripts/ToyStory2Fix.asi", _p("scripts", "ToyStory2Fix.asi")),
               ("scripts/ToyStory2Fix.ini", _p("scripts", "ToyStory2Fix.ini"))),
        keep=("dsound.ini", _p("scripts", "ToyStory2Fix.ini")),
        direct="https://github.com/cheeseandcereal/ToyStory2Fix/releases/latest/download/ToyStory2Fix.zip",
        asset_hint="toystory2fix"),
    # dgVoodoo2 (by Dege): its own rules allow a game mod to use unmodified
    # dgVoodoo files; they're fetched from Dege's releases, never re-hosted.
    # Only what this DirectDraw / Direct3D game uses: the two 32-bit DLLs,
    # plus the settings file and the control panel to change it.
    "dgVoodoo2": Part(
        "dgVoodoo2", "graphics wrapper the game needs on modern Windows (DDraw.dll beside toy2.exe)",
        "https://github.com/dege-diosg/dgVoodoo2/releases",
        repo="dege-diosg/dgVoodoo2",
        files=(("MS/x86/DDraw.dll", "DDraw.dll"), ("MS/x86/D3DImm.dll", "D3DImm.dll"),
               ("dgVoodoo.conf", "dgVoodoo.conf"), ("dgVoodooCpl.exe", "dgVoodooCpl.exe")),
        keep=("dgVoodoo.conf",), asset_hint="dgvoodoo", updates=False),
}

# Old name, still used for the order the parts are listed in.
PC_PARTS = tuple((p.name, p.what, p.page) for p in PARTS.values())
FIX_FILES = tuple(dest for _src, dest in PARTS["ToyStory2Fix"].files)


class PartError(Exception):
    pass


FixInstallError = PartError        # earlier name


def _has(d: str, rel: str) -> bool:
    return os.path.isfile(os.path.join(d, rel))


def part_present(game_exe: str, name: str) -> bool:
    d = game_dir(game_exe)
    if name == "ToyStory2AP":
        return _has(d, _p("scripts", ASI_NAME))
    if name == "ToyStory2Fix":
        return all(_has(d, f) for f in FIX_FILES)
    if name == "dgVoodoo2":
        # The PC dev's rule: any ddraw.dll means dgVoodoo or something that
        # does the same job (DDrawCompat, cnc-ddraw...) is there.
        return _has(d, "DDraw.dll")
    return True


def missing_parts(game_exe: str) -> List[Tuple[str, str, str]]:
    """(name, what it is, where to get it) for each part not in the game folder."""
    d = game_dir(game_exe)
    out = []
    for p in PARTS.values():
        if part_present(game_exe, p.name):
            continue
        what = p.what
        if p.name == "ToyStory2Fix":
            what = f"{what} (missing {', '.join(f for f in FIX_FILES if not _has(d, f))})"
        out.append((p.name, what, p.page))
    return out


def installable(names) -> List[str]:
    return [n for n in names if n in PARTS and PARTS[n].downloadable]


# ── downloads ──

def _http_get(url: str, accept: str = "*/*", timeout: float = 30) -> bytes:
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "ToyStory2-Archipelago", "Accept": accept})
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as r:
        data = r.read(MAX_DOWNLOAD + 1)
    if len(data) > MAX_DOWNLOAD:
        raise PartError("the download is far bigger than it should be")
    return data


def apworld_version() -> str:
    """This apworld's version, from its archipelago.json."""
    try:
        import pkgutil
        data = pkgutil.get_data(__name__.rsplit(".", 1)[0], "archipelago.json")
        return str(json.loads(data.decode("utf-8")).get("world_version") or "")
    except Exception:
        return ""


def latest_release(name: str) -> Tuple[str, str]:
    """(download URL of the release's ZIP, its version): the latest release, or
    for a part that matches the apworld, the one tagged "v<apworld version>".
    From GitHub's API; without it (it allows 60 asks an hour without an
    account), the release's ZIP by its usual name when the part has one."""
    p = PARTS[name]
    if p.matches_apworld:
        version = apworld_version()
        if not version:
            raise PartError("couldn't tell which apworld version this is")
        tag = f"v{version}"
        try:
            info = json.loads(_http_get(f"https://api.github.com/repos/{p.repo}/releases/tags/{tag}",
                                        "application/vnd.github+json", 15).decode("utf-8"))
            zips = [a for a in info.get("assets") or [] if str(a.get("name", "")).lower().endswith(".zip")]
            zips.sort(key=lambda a: p.asset_hint not in str(a.get("name", "")).lower())
            if zips and zips[0].get("browser_download_url"):
                return zips[0]["browser_download_url"], tag
        except Exception:
            pass
        return f"https://github.com/{p.repo}/releases/download/{tag}/ToyStory2AP.zip", tag
    try:
        info = json.loads(_http_get(f"https://api.github.com/repos/{p.repo}/releases/latest",
                                    "application/vnd.github+json", 15).decode("utf-8"))
        zips = [a for a in info.get("assets") or [] if str(a.get("name", "")).lower().endswith(".zip")]
        zips.sort(key=lambda a: p.asset_hint not in str(a.get("name", "")).lower())
        if zips and zips[0].get("browser_download_url"):
            return zips[0]["browser_download_url"], str(info.get("tag_name") or "latest")
    except Exception:
        pass
    if p.direct:
        return p.direct, "latest"
    raise PartError("couldn't reach GitHub to find its latest release")


def fix_release() -> Tuple[str, str]:
    return latest_release("ToyStory2Fix")


def _members(p: Part, zf: zipfile.ZipFile) -> Dict[str, zipfile.ZipInfo]:
    """Game-folder path -> its entry in the release ZIP, whether the files sit
    at the top of the ZIP or inside one folder."""
    entries = {i.filename.replace("\\", "/"): i for i in zf.infolist() if not i.is_dir()}
    lower = {n.lower(): i for n, i in entries.items()}
    first = p.files[0][0].lower()
    roots = sorted((n[:len(n) - len(first)] for n in lower
                    if n.endswith(first) and (n == first or n[len(n) - len(first) - 1] == "/")
                    and n[:len(n) - len(first)].count("/") <= 1), key=len)
    if not roots:
        raise PartError(f"the release doesn't have {p.files[0][0]} where it should be")
    root = roots[0]
    out = {}
    for src, dest in p.files:
        hit = lower.get((root + src).lower())
        if hit is None:
            raise PartError(f"the release doesn't have {src}")
        out[dest] = hit
    return out


def _sha(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


# ── what's installed (Archipelago's folder, never the game's) ──

def _state_file() -> str:
    try:
        import Utils
        return Utils.user_path("toystory2_pc_parts.json")
    except Exception:
        return os.path.join(os.path.expanduser("~"), "toystory2_pc_parts.json")


def _state_all() -> Dict[str, Dict[str, str]]:
    try:
        with open(_state_file(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _state_key(game_exe: str) -> str:
    return os.path.normcase(os.path.abspath(game_dir(game_exe)))


def installed_version(game_exe: str, name: str) -> str:
    return str((_state_all().get(_state_key(game_exe)) or {}).get(name, ""))


def _remember(game_exe: str, name: str, version: str) -> None:
    data = _state_all()
    data.setdefault(_state_key(game_exe), {})[name] = version
    try:
        path = _state_file()
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        os.replace(path + ".tmp", path)
    except Exception:
        pass


# ── install / update ──

def install_part(game_exe: str, name: str, update: bool = False,
                 data: Optional[bytes] = None, version: str = "") -> str:
    """Install a part's missing files from its latest release, or with
    update=True replace its files with the latest release's (except the ones
    in keep, which are only added when missing). Returns what was done; raises
    PartError with a reason a player can act on."""
    p = PARTS[name]
    d = game_dir(game_exe)
    if not update and part_present(game_exe, name) and \
            all(_has(d, dest) for _src, dest in p.files if dest not in p.keep):
        return f"{name} is already in the game folder."
    if data is None:
        try:
            url, version = latest_release(name)
            data = _http_get(url)
        except PartError:
            raise
        except Exception as e:
            raise PartError(f"couldn't download {name} from GitHub ({e})") from e
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise PartError(f"the {name} download isn't a ZIP file") from e
    members = _members(p, zf)
    room = read_ini(game_exe) if name == "ToyStory2AP" and update else {}
    written = []
    try:
        for _src, dest in p.files:
            full = os.path.join(d, dest)
            exists = os.path.isfile(full)
            # (The plugin's INI isn't in keep: its layout changes between
            # builds, so an update brings the new one and the room goes back in.)
            if exists and (dest in p.keep or not update):
                continue
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full + ".download", "wb") as f:
                f.write(zf.read(members[dest]))
            os.replace(full + ".download", full)
            written.append(dest)
    except PermissionError as e:
        raise PartError(f"Windows won't let me write into {d} ({e.strerror or e}). If the game is "
                        f"under Program Files, move it to another folder.") from e
    except OSError as e:
        raise PartError(f"couldn't write into {d} ({e})") from e
    if room:
        # A new plugin build comes with its own INI: put the room back in it.
        try:
            write_ini(game_exe, ini_values(room.get("server", ""), room.get("slot", ""),
                                           room.get("password", "")))
        except Exception:
            pass
    _remember(game_exe, name, version or "latest")
    what = "updated" if update else "installed"
    v = f" {version}" if version and version != "latest" else ""
    return f"{name}{v} {what} ({', '.join(w.replace(os.sep, '/') for w in written) or 'nothing to change'})."


def install_fix(game_exe: str, data: Optional[bytes] = None) -> str:
    """Earlier name: install ToyStory2Fix's missing files."""
    msg = install_part(game_exe, "ToyStory2Fix", data=data, version="local" if data is not None else "")
    return msg.replace("ToyStory2Fix local", "ToyStory2Fix")


def update_available(game_exe: str, name: str) -> Optional[Tuple[str, str]]:
    """(installed version, latest version) when a newer release of an installed
    part is out, else None. An install the client didn't make (no version on
    record) is compared by its main file against the latest release: the same
    file just gets its version noted; a different one counts as older."""
    p = PARTS[name]
    if not (p.downloadable and p.updates and part_present(game_exe, name)):
        return None
    url, latest = latest_release(name)
    have = installed_version(game_exe, name)
    if have:
        if latest == "latest" or have.lstrip("vV") == latest.lstrip("vV"):
            return None          # up to date, or can't tell without GitHub's API
        return (have, latest)
    zf = zipfile.ZipFile(io.BytesIO(_http_get(url)))
    members = _members(p, zf)
    # Its own code: the .asi when it has one.
    mains = [d_ for _s, d_ in p.files if d_ not in p.keep and d_.endswith((".asi", ".dll"))]
    main_dest = sorted(mains, key=lambda f: not f.endswith(".asi"))[0]
    try:
        with open(os.path.join(game_dir(game_exe), main_dest), "rb") as f:
            mine = f.read()
    except OSError:
        return None
    if _sha(mine) == _sha(zf.read(members[main_dest])):
        _remember(game_exe, name, latest)
        return None
    return (have or "an older version", latest)


def check_value(key: str, value: str) -> str:
    """The plugin reads one line per key: no line breaks or control characters,
    and no spaces around the value."""
    if value != value.strip() or re.search(r"[\x00-\x1f\x7f]", value):
        raise ValueError(f"{key} can't contain line breaks, tabs, or spaces at the start or end.")
    return value


class IniError(Exception):
    pass


# 4.0.0: the client only ever fills in the room: these keys, on the lines the
# plugin's own release put in its INI. Everything else in the file is the
# plugin's, and it changes between its builds (writing back an older build's
# layout, or a key it no longer knows, stopped the plugin from starting).
# Enabled is turned on too: the plugin ships with "Enabled = false", and
# without it the game never joins the room.
ROOM_KEYS = ("Enabled", "Server", "Slot", "Password")


def update_ini_text(text: str, values: Dict[str, str]) -> Tuple[str, List[str]]:
    """Put the values on their existing lines in [Archipelago]; every other
    character of the file stays exactly as it was. Nothing is ever added: the
    keys that have no line are returned instead."""
    lines = text.splitlines(keepends=True)
    in_section = False
    todo = {k.lower(): (k, v) for k, v in values.items()}
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("["):
            in_section = s.lower() == "[archipelago]"
            continue
        if not in_section:
            continue
        m = re.match(r"^(\s*)([A-Za-z_]+)(\s*=)", line)
        if not m or m.group(2).lower() not in todo:
            continue
        _k, v = todo.pop(m.group(2).lower())
        body = line.rstrip("\r\n")
        ending = line[len(body):]
        lines[i] = m.group(1) + m.group(2) + m.group(3) + (f" {v}" if v != "" else "") + ending
    return "".join(lines), [k for k, _v in todo.values()]


def read_ini(game_exe: str) -> Dict[str, str]:
    """[Archipelago] keys from the INI, for filling the window in."""
    out: Dict[str, str] = {}
    try:
        with open(ini_path(game_exe), encoding="utf-8-sig") as f:
            section = ""
            for line in f:
                s = line.strip()
                if s.startswith("["):
                    section = s.lower()
                elif section == "[archipelago]" and "=" in s and not s.startswith(";"):
                    k, v = s.split("=", 1)
                    out[k.strip().lower()] = v.strip()
    except Exception:
        pass
    return out


def write_ini(game_exe: str, values: Dict[str, str]) -> str:
    """Fill the room into the plugin's own ToyStory2AP.ini. Raises IniError when
    the INI isn't there (it comes with the plugin) or has no line for a value
    that's needed. Returns the path."""
    for k, v in values.items():
        check_value(k, v)
    path = ini_path(game_exe)
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        raise IniError(f"{INI_NAME} isn't in the game's scripts folder. It comes with the "
                       f"Archipelago plugin: put the plugin's files back.") from None
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw[3:].decode("utf-8") if bom else raw.decode("utf-8")
    new, missing = update_ini_text(text, values)
    # A room with no password needs no Password line; a plugin with no
    # Enabled line has nothing to turn on.
    missing = [k for k in missing if k != "Enabled" and (k != "Password" or values.get(k, "") != "")]
    if missing:
        raise IniError(f"{INI_NAME} has no {' or '.join(missing)} line under [Archipelago]; "
                       f"put the plugin's own {INI_NAME} back.")
    if new != text:
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write((b"\xef\xbb\xbf" if bom else b"") + new.encode("utf-8"))
        os.replace(tmp, path)
    return path


def ini_values(url: str, slot: str, password: str = "") -> Dict[str, str]:
    """The room, and only the room (ROOM_KEYS)."""
    return {"Enabled": "true", "Server": url, "Slot": slot, "Password": password}


def game_running(game_exe: str) -> bool:
    """Is a program with the game's file name running? (Windows only; False
    elsewhere, so the game is simply started.)"""
    if os.name != "nt":
        return False
    name = os.path.basename(game_exe)
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {name}", "/NH", "/FO", "CSV"],
                             capture_output=True, text=True, timeout=5,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return f'"{name.lower()}"' in out.lower()
    except Exception:
        return False


def launch_game(game_exe: str) -> None:
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | \
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([game_exe], cwd=game_dir(game_exe), close_fds=True, **kwargs)
