import math
import random
import logging
from typing import ClassVar, Dict, List, Optional, Tuple

from BaseClasses import Item, ItemClassification, MultiWorld, Region, Location, Tutorial
from worlds.AutoWorld import WebWorld, World
from Options import OptionError
from .options import ToyStory2Options, ts2_option_groups
from .items import (
    ITEM_TABLE, ToyStory2Item, BASE_ID,
    MOVE_ITEMS, WEAPON_MOVE_ITEMS, TRAVERSAL_MOVE_ITEMS,
    GADGET_ITEMS, MISSING_PART_ITEMS, LEVEL_UNLOCK_ITEMS,
    COIN_LEVEL_UNLOCK_ITEMS, BOSS_UNLOCK_ITEMS,
    COIN_BUNDLE_ITEMS, TRAP_ITEMS, FILLER_ITEMS, MISSING_TOY_ITEMS,
    MISSING_TOY_BUNDLE_ITEMS, TOY_BUNDLE_NAME,
)
from .locations import (
    LOCATION_TABLE, ToyStory2Location, LOC_BASE, HAMM_LOCATIONS,
    SHOP_SLOTS_PER_LEVEL, SHOP_MAX_STOCK, shop_location_name, shop_location_id,
)
from .logic_data import COIN_DATA
from .rules import set_rules, can_access_level, gadgets_not_needed
from .rex_spots import REX_SPOTS, spot_location_key
from .souls import (
    SOUL_BY_ITEM, enabled_groups, final_showdown_souls, souls_in_pool,
)
from .rules import soul_requirements
from .missions import (
    CATEGORIES, CATEGORY_BY_KEY, ALL_MISSION_LOCATIONS, MISSION_STAR, Mission,
    category_levels, underlying_name, mission_location_name, mission_location_id,
)

# ── LAUNCHER COMPONENT (custom client) ────────────────────────
# Register a "Toy Story 2 Client" button in the Archipelago Launcher with the TS2
# icon. It launches the same BizHawk integration as the generic client, plus a
# filter that hides your own self->self "Sent" messages. Guarded so that any
# Launcher-API difference across Archipelago versions can't break world loading.
try:
    from worlds.LauncherComponents import (
        Component, components, Type, icon_paths,
    )
    try:
        from worlds.LauncherComponents import launch as _lc_launch  # newer API
    except Exception:
        _lc_launch = None

    # NOTE: the client launch + message filter are defined HERE, in __init__.py,
    # rather than in a separate client.py submodule. AP's frozen/zipped apworld
    # loader loads this __init__ but does NOT make sibling submodules importable
    # via importlib ("No module named 'worlds.toystory2.client'"), so any attempt
    # to import a submodule — eager or lazy — fails. Inlining avoids that entirely.
    # The heavy worlds._bizhawk imports stay inside the functions so they run at
    # click time (in the launcher process, where they ARE importable) and don't
    # cause a circular import at world-load time.

    def _ts2_add_missions_tab(manager):
        """Add the Star Command Missions tab (3.0.0). The tab code lives with
        the client; looked up through sys.modules because this runs at click
        time, where importing a sibling submodule by name is unreliable (see the
        NOTE below) -- but ts2_client is always already loaded by then."""
        # Both window classes call this (the Universal Tracker one is built on
        # top of the plain one), so only the first call adds the tab.
        if getattr(manager, "_ts2_missions_tab", False):
            return
        manager._ts2_missions_tab = True
        try:
            import sys as _sys
            mod = _sys.modules.get(__name__ + ".ts2_client")
            if mod is not None and hasattr(mod, "ts2_add_missions_tab"):
                mod.ts2_add_missions_tab(manager)
        except Exception:
            import logging as _l
            _l.getLogger("Client").exception("[TS2] Missions tab failed")

    def _ts2_make_gui_factory(orig_make_gui):
        """Wrap a context's make_gui() so the returned GameManager sets our window
        title and has the Missions tab."""
        def make_gui(self):
            ui = orig_make_gui(self)  # the stock GameManager class for this context

            class TS2Manager(ui):
                base_title = "Archipelago Toy Story 2 Client"

                def build(self):
                    container = super().build()
                    _ts2_add_missions_tab(self)
                    return container

            return TS2Manager
        return make_gui

    def _install_self_send_filter():
        """Wrap BizHawkClientContext.on_print_json so that items you send to
        YOURSELF (sender == receiver == you) STILL appear in the client log (the
        player needs to see what they received), but skip only the redundant
        in-game (emulator) passthrough line for them. Idempotent: safe to call
        more than once (won't stack wrappers)."""
        from worlds._bizhawk.context import BizHawkClientContext
        from CommonClient import CommonContext
        if getattr(BizHawkClientContext, "_ts2_selfsend_filter", False):
            return
        _orig_on_print_json = BizHawkClientContext.on_print_json

        def on_print_json(self, args):
            try:
                if args.get("type", "") == "ItemSend":
                    receiving = args.get("receiving")
                    item = args.get("item")
                    sender = getattr(item, "player", None)
                    if (receiving is not None and sender is not None
                            and self.slot_concerns_self(receiving)
                            and self.slot_concerns_self(sender)):
                        # Log it to the client (so the player sees the receipt),
                        # but skip BizHawk's in-game passthrough for self-sends.
                        CommonContext.on_print_json(self, args)
                        return
            except Exception:
                pass
            return _orig_on_print_json(self, args)

        BizHawkClientContext.on_print_json = on_print_json
        BizHawkClientContext._ts2_selfsend_filter = True

    def _install_title_wrap():
        """Patch BizHawkClientContext.make_gui to set our window title. Idempotent.
        Needed for the no-Universal-Tracker fallback path (the combined client sets
        its own title directly)."""
        from worlds._bizhawk.context import BizHawkClientContext
        if (hasattr(BizHawkClientContext, "make_gui")
                and not getattr(BizHawkClientContext, "_ts2_gui_wrapped", False)):
            BizHawkClientContext.make_gui = _ts2_make_gui_factory(
                BizHawkClientContext.make_gui)
            BizHawkClientContext._ts2_gui_wrapped = True

    # ── OLD-LUA FAIL-SAFE (3.1.2) ─────────────────────────────
    # A player once spent an evening on a ts2.lua from 1.0.1: it never opens a
    # connection, so the client sat on "Awaiting connection to BizHawk" and
    # nothing anywhere said why. Two guards, both client-side because an old
    # Lua cannot be taught anything:
    #   1. At startup, read Archipelago/data/lua/ts2.lua off disk. If it is
    #      missing or older than the copy inside this apworld, put the bundled
    #      one there (the old file is kept as ts2.lua.old) and say so in red.
    #   2. If BizHawk still hasn't connected after a while, say what an old or
    #      misplaced ts2.lua looks like in the Lua Console and how to fix it.
    # The connected case (a loaded Lua from another release) is already caught
    # by ts2_client._check_environment through the version beacon.

    _TS2_NO_BIZHAWK_HINT_SECONDS = 30

    def _ts2_lua_version(text):
        """(major, minor, patch) from a ts2.lua's TS2_VERSION line, or None for
        a script too old to carry one (anything before 2.x)."""
        import re as _re
        m = _re.search(r'^TS2_VERSION\s*=\s*"(\d+)\.(\d+)\.(\d+)"', text, _re.M)
        return tuple(int(x) for x in m.groups()) if m else None

    def _ts2_say(ctx, text, red=True):
        import sys as _sys
        mod = _sys.modules.get(__name__ + ".ts2_client")
        if red and mod is not None and hasattr(mod, "say_red"):
            mod.say_red(ctx, text)
        else:
            logging.getLogger("Client").warning(text)

    def _ts2_check_installed_lua(ctx, quiet=False):
        """Guard 1: make Archipelago/data/lua/ts2.lua the bundled version."""
        import os
        import pkgutil
        import Utils
        bundled = pkgutil.get_data(__name__, "docs/ts2.lua")
        if not bundled:
            return None
        want = _ts2_lua_version(bundled.decode("utf-8", "replace"))
        if want is None:
            return None
        lua_dir = Utils.local_path("data", "lua")
        path = os.path.join(lua_dir, "ts2.lua")
        have = None
        exists = os.path.isfile(path)
        if exists:
            with open(path, "rb") as f:
                current = f.read()
            have = _ts2_lua_version(current.decode("utf-8", "replace"))
            # Kept when it's this exact file or a newer version (a dev build);
            # the same version with different contents (an earlier build of
            # this release) is replaced too.
            if have is not None and (have > want or (have == want and current == bundled)):
                return want
        old_name = "an old ts2.lua" if have is None else "ts2.lua v%d.%d.%d" % have
        try:
            os.makedirs(lua_dir, exist_ok=True)
            if exists:
                backup = path + ".old"
                if os.path.exists(backup):
                    os.remove(backup)
                os.replace(path, backup)
            with open(path, "wb") as f:
                f.write(bundled)
        except Exception as exc:
            _ts2_say(ctx,
                "[TS2] %s is %s, but this client needs v%d.%d.%d, and I couldn't "
                "replace it (%s). Copy the ts2.lua from this release into that folder "
                "yourself, then load it in BizHawk's Lua Console."
                % (path, old_name if exists else "missing", *want, exc))
            return want
        if quiet:
            pass                    # the client is about to open BizHawk with it
        elif exists:
            _ts2_say(ctx,
                "[TS2] Your %s was replaced with ts2.lua v%d.%d.%d from this release "
                "(the old one is saved as ts2.lua.old in %s). If BizHawk already has "
                "ts2.lua open, reload it: in the Lua Console, remove it and open "
                "ts2.lua again from that folder." % (old_name, *want, lua_dir))
        else:
            logging.getLogger("Client").info(
                "[TS2] Put ts2.lua v%d.%d.%d in %s." % (*want, lua_dir))
        return want

    _TS2_DEBUG_DIR = "ts2_debug"
    _TS2_DEBUG_FILES = ("ts2_debug.txt", "ts2_debug.old.txt", "ts2_freeze_dump.bin")

    def _ts2_prepare_debug_dir():
        """3.1.3: ts2.lua's debug files live in their own folder next to it, so a
        player can delete them all at once. Lua can't create a folder without
        popping a command window, so the client makes it -- and moves in the
        files 3.1.2 left loose in data/lua. A file BizHawk still has open
        can't be moved on Windows; it is simply left for next time."""
        import os
        import Utils
        lua_dir = Utils.local_path("data", "lua")
        if not os.path.isdir(lua_dir):
            return
        dbg = os.path.join(lua_dir, _TS2_DEBUG_DIR)
        os.makedirs(dbg, exist_ok=True)
        for name in _TS2_DEBUG_FILES:
            src, dst = os.path.join(lua_dir, name), os.path.join(dbg, name)
            if os.path.isfile(src) and not os.path.exists(dst):
                try:
                    os.replace(src, dst)
                except OSError:
                    pass

    async def _ts2_lua_watchdog(ctx):
        """Guard 2: explain a BizHawk connection that never comes."""
        import asyncio
        # 4.0.0: only for the PS1 version (BizHawk), once that's been chosen.
        while getattr(ctx, "ts2_platform", "ps1") is None and not ctx.exit_event.is_set():
            await asyncio.sleep(0.5)
        if getattr(ctx, "ts2_platform", "ps1") == "pc":
            return
        want = None
        try:
            want = _ts2_check_installed_lua(ctx)
        except Exception:
            logging.getLogger("Client").exception("[TS2] ts2.lua version check failed")
        try:
            _ts2_prepare_debug_dir()
        except Exception:
            logging.getLogger("Client").exception("[TS2] could not set up the debug folder")
        try:
            from worlds._bizhawk import ConnectionStatus
            import Utils
            lua_dir = Utils.local_path("data", "lua")
        except Exception:
            return
        import time as _time
        waited, hinted = 0, False
        while not ctx.exit_event.is_set():
            try:
                await asyncio.wait_for(ctx.exit_event.wait(), 5)
                return
            except asyncio.TimeoutError:
                pass
            plat = getattr(ctx, "ts2_platform", "ps1")
            if plat == "pc":
                return                  # 4.0.0: no BizHawk on the PC version
            if plat is None:
                waited = 0              # still choosing PS1 or PC
                continue
            status = getattr(getattr(ctx, "bizhawk_ctx", None), "connection_status", None)
            if status == ConnectionStatus.CONNECTED:
                waited, hinted = 0, False
                continue
            # 4.0.0: the client opens BizHawk itself once the player connects to
            # the room, so only speak up when that's done and it's still quiet.
            bh = getattr(ctx, "_ts2_bh_state", None)
            if not _ts2_room_connected(ctx) or bh in (None, "waiting") or \
                    (bh == "launched" and _time.time() - getattr(ctx, "_ts2_bh_time", 0) < 90):
                waited = 0
                continue
            waited += 5
            if waited >= _TS2_NO_BIZHAWK_HINT_SECONDS and not hinted:
                hinted = True
                _ts2_say(ctx,
                    "[TS2] BizHawk still isn't connected. In BizHawk, open Tools > Lua Console: "
                    "ts2.lua (v%s) should be there and running. /launch opens BizHawk again."
                    % ("%d.%d.%d" % want if want else "?"))

    async def _ts2_show_commands(ctx):
        """3.4.1: our commands are in /help from the start, and listed once in
        the log when the client opens (after a moment, so the window is up)."""
        import asyncio
        import sys as _sys
        mod = _sys.modules.get(__name__ + ".ts2_client")
        if mod is None:
            return
        try:
            mod.ts2_register_commands(ctx.command_processor)
            await asyncio.sleep(1.0)
            logging.getLogger("Client").info(mod.ts2_command_summary(ctx.command_processor))
        except Exception:
            logging.getLogger("Client").debug("[TS2] command list failed", exc_info=True)

    def _install_auth_guard():
        """3.4.1: "I had to type my slot name twice." Two things start the login:
        the BizHawk watcher, as soon as the server socket is open, and the
        server's RoomInfo a moment later. If the first is still waiting at "Enter
        slot name" when the second arrives, both wait for input, so the name had
        to be typed twice. Only one login runs at a time now; a second one that
        arrives meanwhile is dropped (a password it asked for still gets asked:
        the server refuses the login without it and asks again). Idempotent."""
        from worlds._bizhawk.context import BizHawkClientContext
        if getattr(BizHawkClientContext, "_ts2_auth_guard", False):
            return
        _orig_server_auth = BizHawkClientContext.server_auth

        async def server_auth(self, password_requested: bool = False):
            if password_requested:
                self._ts2_pw_wanted = True
            if getattr(self, "_ts2_authing", False):
                return
            self._ts2_authing = True
            try:
                await _orig_server_auth(self, bool(password_requested or getattr(self, "_ts2_pw_wanted", False)))
            finally:
                self._ts2_authing = False
                self._ts2_pw_wanted = False

        BizHawkClientContext.server_auth = server_auth
        BizHawkClientContext._ts2_auth_guard = True

    def _install_fast_bizhawk_connect():
        """4.0.0: find BizHawk in a second, not ten. The stock connect tries
        BizHawk's 5 ports one after another, and on Windows a port nobody
        listens on takes about 2 seconds to refuse, so one round can take ~10 s
        and a ts2.lua that starts listening just after a round began waited
        that long. This tries the 5 at once and keeps the first that answers,
        straight away: ts2.lua drops a connection that says nothing right after
        it's accepted, so waiting for the other ports first (as the first try
        at this did) lost every connection. Only this client's process."""
        import asyncio
        import worlds._bizhawk as B
        import worlds._bizhawk.context as BC
        if getattr(BC, "_ts2_fast_connect", False):
            return

        async def connect(bh) -> bool:
            start = 0 if bh._port is None else bh._port - B.BIZHAWK_SOCKET_PORT_RANGE_START
            n = B.BIZHAWK_SOCKET_PORT_RANGE_SIZE
            ports = [B.BIZHAWK_SOCKET_PORT_RANGE_START + (start + i) % n for i in range(n)]

            async def one(port):
                try:
                    return port, await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 1.5)
                except (asyncio.TimeoutError, OSError):
                    return port, None

            def close_late(task):
                # One that connects after we've picked: hang up on it.
                if task.cancelled() or task.exception() is not None:
                    return
                streams = task.result()[1]
                if streams is not None:
                    streams[1].close()
            pending = {asyncio.ensure_future(one(p)) for p in ports}
            chosen = None
            try:
                while pending and chosen is None:
                    done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        port, streams = task.result()
                        if streams is None:
                            continue
                        if chosen is None:
                            chosen = (port, streams)
                        else:
                            streams[1].close()  # another BizHawk: leave it be
            finally:
                for task in pending:
                    task.add_done_callback(close_late)
                    task.cancel()
            if chosen is None:
                bh.streams = None
                bh.connection_status = B.ConnectionStatus.NOT_CONNECTED
                return False
            bh._port, bh.streams = chosen
            bh.connection_status = B.ConnectionStatus.TENTATIVE
            return True

        BC.connect = connect
        BC._ts2_fast_connect = True

    def _install_boot_quiet():
        """4.0.0: BizHawk now connects during the boot, while ts2.lua is held
        until the main menu, so for that while the client can't recognise the
        game and the stock client would say "No handler was found for this
        game...". Said in our words instead while the client's own BizHawk is
        booting; any other time the stock message goes through."""
        import logging
        import time as _time
        lg = logging.getLogger("Client")
        if any(getattr(f, "_ts2_boot_quiet", False) for f in lg.filters):
            return

        class _BootQuiet(logging.Filter):
            _ts2_boot_quiet = True
            ctx = None

            def filter(self, record):
                try:
                    msg = record.getMessage()
                except Exception:
                    return True
                ctx = _BootQuiet.ctx
                if msg.endswith("Waiting to connect to BizHawk..."):
                    # 4.0.0: before the room is connected, say what happens
                    # next instead: connecting opens the game.
                    if ctx is None or getattr(ctx, "_ts2_bh_state", None) != "waiting" or \
                            getattr(ctx, "_ts2_room_time", None) is not None:
                        return True
                    text = ("[TS2] Connect to your room (the box at the top) and the client opens "
                            "BizHawk with Toy Story 2 for you.")
                    if not getattr(ctx, "_ts2_paths_ready", True):
                        text += (" The first time, it asks where BizHawk (EmuHawk.exe) and your "
                                 "Toy Story 2 disc image are.")
                    record.msg, record.args = text, ()
                    return True
                if "No handler was found for this game" not in msg:
                    return True
                if ctx is None or getattr(ctx, "_ts2_bh_state", None) != "launched" or \
                        _time.time() - getattr(ctx, "_ts2_bh_time", 0) > 300:
                    return True
                record.msg, record.args = ("[TS2] BizHawk connected. The game is starting up; "
                                           "ts2.lua takes over on the main menu."), ()
                return True

        lg.addFilter(_BootQuiet())
        _TS2_BOOT_QUIET["cls"] = _BootQuiet

    _TS2_BOOT_QUIET = {}

    def _install_lua_watchdog():
        """Start _ts2_lua_watchdog with every client context. run_cli is called
        once, inside the running loop, by both launch paths. Idempotent."""
        from worlds._bizhawk.context import BizHawkClientContext
        if getattr(BizHawkClientContext, "_ts2_lua_watchdog", False):
            return
        _orig_run_cli = BizHawkClientContext.run_cli

        def run_cli(self):
            result = _orig_run_cli(self)
            if not getattr(self, "_ts2_lua_watchdog_task", None):
                import asyncio
                self._ts2_lua_watchdog_task = asyncio.create_task(
                    _ts2_lua_watchdog(self), name="TS2LuaWatchdog")
                self._ts2_commands_task = asyncio.create_task(
                    _ts2_show_commands(self), name="TS2Commands")
            return result

        BizHawkClientContext.run_cli = run_cli
        BizHawkClientContext._ts2_lua_watchdog = True

    def _ts2_ut_available():
        """True if Universal Tracker (the `tracker` apworld) is importable."""
        try:
            import worlds.tracker.TrackerClient  # noqa: F401
            return True
        except Exception:
            return False

    # ── PS1: OPEN BIZHAWK FOR THE PLAYER (4.0.0) ──────────────
    # Choosing PS1 with no BizHawk connected opens EmuHawk (Archipelago's own
    # BizHawk setting, emuhawk_path) on the disc image (toystory2_options in
    # host.yaml; asked for once), with ts2_autostart.lua: a small script that
    # waits until the game has booted to its title screen and then runs ts2.lua
    # -- the setup guide's "load the script on the title screen" done for them.
    _TS2_AUTOSTART = """-- ts2_autostart.lua: written by the Toy Story 2 Client each time it opens
-- BizHawk for you. It hurries the game to its main menu, then runs ts2.lua
-- there (the setup guide's "load the script on the title screen after
-- pressing Start", done for you; loading it during the boot can stop your
-- starting items applying):
--   * the boot runs at full speed, muted and without drawing;
--   * the copyright and ESRB pictures skip with Start straight away (what
--     ToyStory2Fix's SkipSplash does on PC), and the game is told it has
--     already shown its intro, so that Start jumps past the logo movies and
--     the intro movie too, the way the game does after its first time
--     through;
--   * Start also gets past the Press Start screen;
--   * ts2.lua is loaded on the first frame, held (TS2_HOLD): its connector
--     listens straight away, so the client connects during the boot, but the
--     game side doesn't run and the client can't see or change anything yet;
--   * on the main menu the game's code is put back, it goes back to normal
--     speed and lets ts2.lua go, so everything starts there at once.
-- Measured on the real game (4.0.0): 0x0A1044 counts the loads and 0x0A1460
-- is the front end's screen (4 = Press Start, 3 = the main menu, 0 before).
-- Each run writes what it saw to ts2_debug/ts2_boot_log.txt.
local TS2 = [==[%(ts2)s]==]
local LOG = [==[%(log)s]==]
local LOADS, SCREEN, FLAG = 0x0A1044, 0x0A1460, 0x0A1670
local FIRST_PICTURE_LOAD = 5         -- 0x0A1044 when the pictures are up
local PRESS_START, MAIN_MENU = 4, 3  -- 0x0A1460
local PRESS_EVERY = 20               -- frames between Start presses (a held button is one press)
local SETTLE = 30                    -- frames the main menu has to stay up first
local GIVE_UP = 240 * 60             -- run ts2.lua anyway after this many frames

-- The picture routine (front-end code, in RAM only while the front end is
-- loaded). Every word must match before anything is written.
local FORM = {
    {0x0D9730, 0x24100258},   -- addiu s0,zero,600   (10 seconds)
    {0x0D9734, 0x3C02800A},   -- lui   v0,0x800a
    {0x0D9738, 0x84421670},   -- lh    v0,0x1670(v0) (the "seen the intro" flag)
    {0x0D9744, 0x2411012C},   -- addiu s1,zero,300   (skippable after 5 s, first time)
    {0x0D9748, 0x24110258},   -- addiu s1,zero,600
}
local CMP = {0x0D97EC, 0x0D9830}     -- "time left under the limit?" for Start, X/O/Tri/Sq
local CMP_VANILLA = 0x0211102A       -- slt   v0,s0,s1
local CMP_PATCHED = 0x24020001       -- addiu v0,zero,1  (always yes: skip at once)

local mm = mainmemory
local log = io.open(LOG, "w")
local function note(s) if log then log:write(s, "\\n"); log:flush() end end
local function try(f, ...) local ok = pcall(f, ...); return ok end
local function form_ok()
    for _, f in ipairs(FORM) do
        if mm.read_u32_le(f[1]) ~= f[2] then return false end
    end
    for _, a in ipairs(CMP) do
        local w = mm.read_u32_le(a)
        if w ~= CMP_VANILLA and w ~= CMP_PATCHED then return false end
    end
    return true
end
local function set_cmp(on)
    for _, a in ipairs(CMP) do mm.write_u32_le(a, on and CMP_PATCHED or CMP_VANILLA) end
end
local sound_was = true
do local ok, v = pcall(client.GetSoundOn); if ok and v ~= nil then sound_was = v end end
local function fast(on)
    if on then
        try(client.SetSoundOn, false)
        try(emu.limitframerate, false); try(client.speedmode, 6400); try(client.invisibleemulation, true)
    else
        try(client.invisibleemulation, false); try(client.speedmode, 100); try(emu.limitframerate, true)
        try(client.SetSoundOn, sound_was)
    end
end
local function restore()
    if form_ok() then set_cmp(false) end
end
event.onexit(function() restore(); fast(false) end)

note("ts2_autostart: started at frame " .. emu.framecount())
-- A ts2.lua from before 4.0.0's hold would never hand back: load that one
-- on the menu, the old way.
local held = false
do
    local f = io.open(TS2, "r")
    local text = f and f:read("a")
    if f then f:close() end
    held = text ~= nil and text:find("TS2_EMBEDDED", 1, true) ~= nil
end
if held then
    TS2_HOLD, TS2_EMBEDDED = true, true
    local ok, err = pcall(dofile, TS2)
    if not ok then
        note("ts2.lua failed to load: " .. tostring(err))
        print("[TS2] ts2.lua failed to load: " .. tostring(err))
    end
end
note("ts2.lua loaded and held: " .. tostring(held))
fast(true)
local frame, menu, last, patched = 0, 0, nil, false
while true do
    frame = frame + 1
    local loads, screen = mm.read_u8(LOADS), mm.read_u8(SCREEN)
    local key = loads .. "/" .. screen
    if key ~= last then
        note(string.format("frame %%6d  loads %%3d  screen %%3d", frame, loads, screen))
        last = key
    end
    if screen == MAIN_MENU then
        menu = menu + 1
        if menu >= SETTLE then note("main menu at frame " .. frame); break end
    else
        menu = 0
        if form_ok() then
            if not patched then note("pictures made skippable at frame " .. frame); patched = true end
            set_cmp(true)
            mm.write_u16_le(FLAG, 1)
        end
        -- Start through the pictures, the movies and Press Start; never on the menu.
        if (loads >= FIRST_PICTURE_LOAD or screen == PRESS_START) and frame %% PRESS_EVERY == 0 then
            try(joypad.set, {["P1 Start"] = true})
        end
    end
    if frame >= GIVE_UP then note("gave up waiting for the main menu at frame " .. frame); break end
    emu.frameadvance()
end
restore()
fast(false)
if log then log:close() end
if held then
    TS2_HOLD = false
    print("[TS2] Main menu reached: ts2.lua is running.")
    while true do emu.frameadvance() end
end
print("[TS2] Main menu reached: starting ts2.lua")
dofile(TS2)
"""

    def _ts2_process_running(exe_name):
        """Windows: is a program with this file name running? (False elsewhere.)"""
        import os
        import subprocess
        if os.name != "nt":
            return False
        try:
            out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {exe_name}", "/NH", "/FO", "CSV"],
                                 capture_output=True, text=True, timeout=5,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            return f'"{exe_name.lower()}"' in out.lower()
        except Exception:
            return False

    def _ts2_room_connected(ctx):
        """Has the player connected to the room (RoomInfo arrived)? On PS1 the
        slot only logs in once BizHawk is there, so this is the "connected" that
        can come first."""
        return ctx.server is not None and bool(getattr(ctx, "server_seed_name", None)
                                               or getattr(ctx, "seed_name", None))

    def _ts2_is_admin():
        try:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False

    def _ts2_start_bizhawk(emu, lua, disc):
        """Start EmuHawk. If Archipelago itself is running as administrator,
        BizHawk would inherit that and warn about it, so it is started through
        Explorer instead, which runs it as the normal user."""
        import os
        import subprocess
        import Utils
        if os.name == "nt" and _ts2_is_admin():
            cmd = os.path.join(Utils.local_path("data", "lua"), "ts2_open_bizhawk.cmd")
            with open(cmd, "w", encoding="utf-8") as f:
                f.write('@echo off\r\nstart "" /D "%s" "%s" "--lua=%s" "%s"\r\n'
                        % (os.path.dirname(emu), emu, lua, os.path.realpath(disc)))
            subprocess.Popen(["explorer.exe", cmd])
            return
        subprocess.Popen([emu, f"--lua={lua}", os.path.realpath(disc)],
                         cwd=os.path.dirname(emu) or None, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _ts2_launch_setup():
        """(launch_bizhawk is on, BizHawk and the disc image are both set in
        host.yaml and exist), read without opening the file pickers that
        reading those settings normally opens when one is missing."""
        try:
            import settings as S
            st = S.get_settings()
            bh, t2 = st.bizhawkclient_options, st.toystory2_options
            launch = bool(object.__getattribute__(t2, "launch_bizhawk"))
            ready = True
            for group, name in ((bh, "emuhawk_path"), (t2, "disc_image")):
                path = object.__getattribute__(group, name)
                ready = ready and bool(path) and path.exists()
            return launch, ready
        except Exception:
            return True, False

    async def _ts2_ps1_autolaunch(ctx, force=False):
        """Open BizHawk with Toy Story 2 and ts2.lua, once the player has
        connected to the room, unless BizHawk is already there."""
        import asyncio
        import os
        import time
        import Utils
        from worlds._bizhawk import ConnectionStatus
        log = logging.getLogger("Client")

        def connected():
            st = getattr(getattr(ctx, "bizhawk_ctx", None), "connection_status", None)
            return st == ConnectionStatus.CONNECTED
        if not force:
            # Only when it will open BizHawk: the watcher's "Waiting to connect
            # to BizHawk..." is then said as "connect to your room" (see
            # _install_boot_quiet).
            launch, ctx._ts2_paths_ready = _ts2_launch_setup()
            if not launch:
                ctx._ts2_bh_state = "manual"
                return
            if _TS2_BOOT_QUIET.get("cls") is not None:
                _TS2_BOOT_QUIET["cls"].ctx = ctx
            ctx._ts2_bh_state = "waiting"
            # 1. The player connects to the room first.
            while not _ts2_room_connected(ctx):
                if ctx.exit_event.is_set():
                    return
                await asyncio.sleep(0.5)
            # 2. A BizHawk they already opened gets 5 seconds from when the
            #    room answered to connect (usually over while they type their
            #    slot name).
            while time.time() - (getattr(ctx, "_ts2_room_time", None) or time.time()) < 5:
                if connected() or ctx.exit_event.is_set():
                    ctx._ts2_bh_state = "manual"
                    return
                await asyncio.sleep(0.5)
            if connected():
                ctx._ts2_bh_state = "manual"
                return
        if connected():
            log.info("[TS2] BizHawk is already connected.")
            ctx._ts2_bh_state = "manual"
            return
        loop = asyncio.get_running_loop()
        try:
            import settings as S
            if not force and not await loop.run_in_executor(
                    None, lambda: bool(S.get_settings().toystory2_options.launch_bizhawk)):
                ctx._ts2_bh_state = "manual"
                return
        except Exception:
            pass
        if _ts2_process_running("EmuHawk.exe"):
            ctx._ts2_bh_state = "manual"
            _ts2_say(ctx, "[TS2] BizHawk is open but ts2.lua isn't connected. In BizHawk: Tools > Lua "
                          "Console, then open ts2.lua from %s (on the title screen)."
                     % Utils.local_path("data", "lua"))
            return
        try:
            _ts2_check_installed_lua(ctx, quiet=True)   # the current ts2.lua is in data/lua
        except Exception:
            log.debug("[TS2] lua check failed", exc_info=True)

        # The slot name (and password) first, checked against the room, so the
        # game logs in the moment ts2.lua connects.
        if not await _ts2_ask_slot(ctx):
            ctx._ts2_bh_state = "manual"
            return
        if connected():
            ctx._ts2_bh_state = "manual"
            return

        def paths():
            import settings as S
            st = S.get_settings()
            emu = st.bizhawkclient_options.emuhawk_path    # asks for it the first time
            disc = st.toystory2_options.disc_image         # asks for it the first time
            try:
                st.save()
            except Exception:
                pass
            return str(emu), str(disc)
        try:
            emu, disc = await loop.run_in_executor(None, paths)
        except Exception as exc:
            ctx._ts2_bh_state = "manual"
            _ts2_say(ctx, "[TS2] Couldn't open BizHawk for you (%s). Open it yourself, load the game "
                          "and ts2.lua, or type /launch to try again." % exc)
            return
        lua_dir = Utils.local_path("data", "lua")
        dbg = os.path.join(lua_dir, _TS2_DEBUG_DIR)
        try:
            os.makedirs(dbg, exist_ok=True)
            lua = os.path.join(lua_dir, "ts2_autostart.lua")
            text = _TS2_AUTOSTART % {"ts2": os.path.join(lua_dir, "ts2.lua"),
                                     "log": os.path.join(dbg, "ts2_boot_log.txt")}
            with open(lua, "w", encoding="utf-8") as f:
                f.write(text)
            _ts2_start_bizhawk(emu, lua, disc)
        except Exception as exc:
            ctx._ts2_bh_state = "manual"
            _ts2_say(ctx, "[TS2] Couldn't start BizHawk (%s). Check emuhawk_path under "
                          "bizhawkclient_options in host.yaml, or open it yourself." % exc)
            return
        ctx._ts2_bh_state, ctx._ts2_bh_time = "launched", time.time()
        if _TS2_BOOT_QUIET.get("cls") is not None:
            _TS2_BOOT_QUIET["cls"].ctx = ctx
        log.info("[TS2] Opening BizHawk with Toy Story 2. It hurries to the main menu, and ts2.lua "
                 "starts by itself there.")

    async def _ts2_ask_slot(ctx):
        """4.0.0: before BizHawk opens, ask for the slot name (and the room's
        password, if it has one) and check them with a quick tracker login, so
        the game logs in as soon as ts2.lua connects. A name from an
        archipelago:// link is checked the same way. Only one prompt at a
        time: a second caller waits for the one that's up and shares its
        answer. False if the client is closing."""
        import asyncio
        import sys as _sys
        log = logging.getLogger("Client")
        P = _sys.modules.get(__name__ + ".pc_launcher")
        while getattr(ctx, "_ts2_asking_slot", False):
            if ctx.exit_event.is_set():
                return False
            await asyncio.sleep(0.2)
        if getattr(ctx, "_ts2_slot_ok", False) and (ctx.auth or getattr(ctx, "username", None)):
            if not ctx.auth:
                ctx.auth = ctx.username
            return True
        ctx._ts2_asking_slot = True
        try:
            while not ctx.exit_event.is_set():
                # The room connection dropped (it reconnects by itself): wait
                # for it rather than give up and ask all over again.
                if ctx.server is None or ctx.server.socket is None or ctx.server.socket.closed:
                    await asyncio.sleep(0.5)
                    continue
                if not ctx.auth:
                    ctx.auth = getattr(ctx, "username", None) or None
                if not ctx.auth:
                    log.info("Enter slot name:")     # the words every client uses
                    name = (await ctx.console_input() or "").strip()
                    if not name:
                        continue
                    ctx.auth = name
                if P is None:
                    return True
                res = await P.test_connection_async(ctx.server_address or "", ctx.auth,
                                                    ctx.password or "")
                if res.ok:
                    ctx._ts2_slot_ok = True
                    ctx.username = ctx.auth     # kept if the room connection drops
                    return True
                msg = res.message
                if "password" in msg.lower():
                    if ctx.password:
                        log.error("[TS2] " + msg)
                    log.info("Enter the password required to join this game:")
                    ctx.password = (await ctx.console_input() or "") or None
                elif msg in (P.REFUSED["InvalidSlot"].format(slot=ctx.auth),
                             P.REFUSED["InvalidGame"].format(slot=ctx.auth)) \
                        or "not Toy Story 2" in msg:
                    log.error("[TS2] " + msg)
                    ctx.auth = None
                else:
                    # Couldn't check (network, a sleeping room...): carry on;
                    # the real login says what's wrong, if anything.
                    log.debug(f"[TS2] slot check skipped: {msg}")
                    ctx._ts2_slot_ok = True
                    ctx.username = ctx.auth
                    return True
            return False
        finally:
            ctx._ts2_asking_slot = False

    _TS2_UT_URL = "https://github.com/FarisTheAncient/Archipelago/releases"

    async def _ts2_warn_no_ut(ctx):
        """4.0.0: say what's missing without Universal Tracker, and where it is."""
        import asyncio
        import sys as _sys
        await asyncio.sleep(1.5)
        mod = _sys.modules.get(__name__ + ".ts2_client")
        text = ("[TS2] Universal Tracker isn't installed, so you're missing the Tracker and Map tabs "
                "and /explain. Get the Universal Tracker apworld (the newest \"Tracker\" release), "
                "put it in Archipelago's custom_worlds folder and reopen the client: ")
        if mod is not None:
            mod._send_parts(ctx, [{"type": "color", "color": "red", "text": text},
                                  {"type": "color", "color": "blue", "text": _TS2_UT_URL, "refs": [_TS2_UT_URL]}])
        else:
            logging.getLogger("Client").warning(text + _TS2_UT_URL)

    def _ts2_platform_prompt(manager):
        """4.0.0: ask PS1 or PC when the window opens (unless --ps1 / --pc
        already said)."""
        ctx = getattr(manager, "ctx", None)
        if ctx is None or not hasattr(ctx, "ts2_choose_platform") or getattr(ctx, "ts2_platform", None):
            return
        try:
            from kivy.clock import Clock
            from kvui import ButtonsPrompt

            def show(_dt):
                box = {}

                def answer(text):
                    if box.get("p") is not None:
                        box["p"].dismiss()
                    ctx.ts2_choose_platform("pc" if text.startswith("PC") else "ps1")

                box["p"] = ButtonsPrompt(
                    "Toy Story 2",
                    "Which version are you playing?\n\n"
                    "PS1: the game in BizHawk with ts2.lua.\n"
                    "PC: the PC game with the Archipelago plugin.",
                    answer, "PS1 (BizHawk)", "PC")
                box["p"].auto_dismiss = False
                box["p"].open()
            Clock.schedule_once(show, 0.5)
        except Exception:
            logging.getLogger("Client").exception("[TS2] platform prompt failed; using PS1")
            ctx.ts2_choose_platform("ps1")

    def _run_ts2_with_tracker(*args, use_ut: bool = True):
        """Run the Toy Story 2 client. With Universal Tracker installed it's a
        combined BizHawk + Universal Tracker client, so the tracker shows as an
        embedded "Tracker Page" tab in this window; without it, the BizHawk
        client alone.

        Mirrors worlds._bizhawk.context.launch's inner main(), but builds a
        context that is BOTH a BizHawkClientContext (real game integration) and a
        TrackerGameContext (UT logic + tab). A single server connection serves
        both. The stock game-watcher and patch helpers are reused as-is, so the
        version-sensitive game-integration internals are not reimplemented here.

        4.0.0: PS1 or PC. On the PS1 version it's exactly the client it always
        was. On PC the game connects by itself (the ToyStory2AP plugin), so this
        connects to the same slot as a TRACKER -- no BizHawk, no checks, no
        deaths -- for the window: the log, the tracker, Missions and commands.
        It also saves the room into the plugin's INI and starts the game (see
        ts2_client.pc_after_connect). The choice is asked when the window opens
        (or --ps1 / --pc), and nothing logs in until it's made.
        """
        import asyncio
        import sys as _sys
        import time
        import Utils
        from CommonClient import CommonContext, get_base_parser, server_loop, gui_enabled, logger
        from worlds._bizhawk import ConnectionStatus
        from worlds._bizhawk.context import (
            BizHawkClientContext, _game_watcher, _patch_and_run_game,
        )
        if use_ut:
            from worlds.tracker.TrackerClient import (
                TrackerGameContext, TrackerCommandProcessor,
            )
            # Keep BOTH BizHawk's (/bh, /toggle_text) and UT's (/load_map, ...)
            # slash-commands by combining their command processors.
            _CmdProc = type(
                "ToyStory2TrackerCommandProcessor",
                (TrackerCommandProcessor, BizHawkClientContext.command_processor),
                {},
            )
            _bases = (TrackerGameContext, BizHawkClientContext)
            _tags = TrackerGameContext.tags - {"Tracker"}
        else:
            _CmdProc = BizHawkClientContext.command_processor
            _bases = (BizHawkClientContext,)
            _tags = BizHawkClientContext.tags

        class ToyStory2TrackerContext(*_bases):
            """One connection, two jobs: drives the BizHawk game integration and
            renders UT's in-logic tracker tab at the same time."""
            command_processor = _CmdProc
            # Connect as the real game slot, NOT as a read-only tracker: drop the
            # "Tracker" tag that TrackerGameContext would otherwise add.
            tags = _tags

            def __init__(self, server_address, password):
                # TrackerGameContext.__init__ chains into BizHawkClientContext's
                # via super(), so both halves initialise from this one call.
                super().__init__(server_address, password)
                self.ts2_platform = None        # "ps1" / "pc" once chosen
                self.ts2_pc = False
                self._ts2_chosen = asyncio.Event()
                self._ts2_watcher = None
                self._ts2_room_time = None      # when the room first answered
                self._ts2_ask_task = None       # the slot name prompt, while it's up

            def ts2_choose_platform(self, platform: str) -> None:
                if self._ts2_chosen.is_set():
                    return
                self.ts2_platform = platform
                self.ts2_pc = platform == "pc"
                log = logging.getLogger("Client")
                if self.ts2_pc:
                    # A tracker on the slot: receives items (for the tracker and
                    # Missions), sends nothing.
                    self.tags = set(self.tags) | {"Tracker"}
                    self.items_handling = 0b111
                    mod = _sys.modules.get(__name__ + ".ts2_client")
                    if mod is not None:
                        self.client_handler = mod.ToyStory2Client()
                    log.info("[TS2] Playing the PC version.")
                    if mod is not None:
                        try:
                            mod.pc_check_now(self)
                        except Exception:
                            log.debug("[TS2] PC check failed", exc_info=True)
                else:
                    self._ts2_watcher = asyncio.create_task(_game_watcher(self), name="GameWatcher")
                    log.info("[TS2] Playing the PS1 version (BizHawk).")
                    self.ts2_ps1_launch = lambda force=True: _ts2_ps1_autolaunch(self, force)
                    asyncio.create_task(_ts2_ps1_autolaunch(self), name="TS2OpenBizHawk")
                self._ts2_chosen.set()

            async def _ts2_ask_then_login(self, password_requested):
                if not await _ts2_ask_slot(self):
                    return
                # Then log in as usual ("Awaiting connection to BizHawk..."). A
                # BizHawk that's connected meanwhile is logged in by its watcher.
                if self.bizhawk_ctx.connection_status != ConnectionStatus.CONNECTED and \
                        self.server is not None and self.server.socket is not None and \
                        not self.server.socket.closed:
                    await self.server_auth(password_requested)

            def on_package(self, cmd, args):
                # UT's on_package does NOT call super(), so invoke both explicitly:
                # the game handler first, then the tracker.
                BizHawkClientContext.on_package(self, cmd, args)
                if use_ut:
                    TrackerGameContext.on_package(self, cmd, args)

            async def server_auth(self, password_requested: bool = False):
                await self._ts2_chosen.wait()
                if self.ts2_pc:
                    if use_ut:
                        await TrackerGameContext.server_auth(self, password_requested)
                    else:
                        if password_requested and not self.password:
                            await CommonContext.server_auth(self, password_requested)
                        await self.get_username()
                        await self.send_connect(game="")
                    return
                # 4.0.0: while the slot name is being asked for before BizHawk
                # opens, a BizHawk that connects anyway waits for it (one
                # prompt, not two). Only then: the room's own login call comes
                # from the message loop, and BizHawk's flow returns at once
                # without BizHawk, so that one must not wait.
                while getattr(self, "_ts2_asking_slot", False) and \
                        self.bizhawk_ctx.connection_status == ConnectionStatus.CONNECTED:
                    await asyncio.sleep(0.2)
                # 4.0.0: the slot name (and password) come first, the moment the
                # room answers, like any other client, and are checked with the
                # room; then BizHawk opens and logs in with them by itself.
                if self._ts2_room_time is None:
                    self._ts2_room_time = time.time()
                if not getattr(self, "_ts2_slot_ok", False) and \
                        self.bizhawk_ctx.connection_status != ConnectionStatus.CONNECTED:
                    # Asked on the side, not in here: this call comes from the
                    # room's message loop, which shouldn't sit waiting on the
                    # player's typing (if the room connection dropped meanwhile,
                    # its reconnect asked a second time). One prompt at a time:
                    # a reconnect while it's up just leaves it be.
                    task = self._ts2_ask_task
                    if task is None or task.done():
                        self._ts2_ask_task = asyncio.create_task(
                            self._ts2_ask_then_login(password_requested), name="TS2SlotName")
                    return
                # Authenticate using BizHawk's flow (waits for the emulator, takes
                # auth from the ROM handler, normal game connect).
                await BizHawkClientContext.server_auth(self, password_requested)

            def make_gui(self):
                # UT's make_gui wraps the (title-patched) BizHawk manager and adds
                # the "Tracker Page" tab via build(); re-assert our title on top.
                manager_cls = (TrackerGameContext.make_gui(self) if use_ut
                               else BizHawkClientContext.make_gui(self))

                class ToyStory2TrackerManager(manager_cls):
                    base_title = "Archipelago Toy Story 2 Client"

                    def build(self):
                        container = super().build()
                        _ts2_add_missions_tab(self)
                        _ts2_platform_prompt(self)
                        return container

                return ToyStory2TrackerManager

        async def main():
            parser = get_base_parser()
            parser.add_argument("patch_file", default="", type=str, nargs="?",
                                help="Path to an Archipelago patch file, or a room's archipelago:// link")
            parser.add_argument("--ps1", action="store_true", help="Play the PS1 version (BizHawk)")
            parser.add_argument("--pc", action="store_true", help="Play the PC version")
            pargs = parser.parse_args(args)

            link_name = None
            if pargs.patch_file.startswith("archipelago://"):
                # A room's connect link: archipelago://slot:password@host:port
                import urllib.parse as _up
                url = _up.urlparse(pargs.patch_file)
                if url.hostname:
                    pargs.connect = f"{url.hostname}:{url.port}" if url.port else url.hostname
                if url.username:
                    link_name = _up.unquote(url.username)
                if url.password and url.password != "None":
                    pargs.password = _up.unquote(url.password)
            elif pargs.patch_file:
                metadata = _patch_and_run_game(pargs.patch_file)
                if "server" in metadata:
                    pargs.connect = metadata["server"]
                pargs.ps1 = True                      # patch files are PS1

            ctx = ToyStory2TrackerContext(pargs.connect, pargs.password)
            if link_name:
                ctx.auth = link_name
            ctx.server_task = asyncio.create_task(server_loop(ctx), name="ServerLoop")

            # Build the tracker's simulated world from the player's yaml. A failure
            # here (e.g. no matching yaml in Players/) must NOT take down the game
            # client, so the tab just stays empty.
            if use_ut:
                try:
                    ctx.run_generator()
                except Exception as exc:
                    logger.exception(exc)
                    logger.error("[TS2] Universal Tracker generation failed; the game "
                                 "client still works but the Tracker tab may be empty.")

            if pargs.pc:
                ctx.ts2_choose_platform("pc")
            elif pargs.ps1 or not gui_enabled:
                ctx.ts2_choose_platform("ps1")

            if gui_enabled:
                ctx.run_gui()
            ctx.run_cli()
            if not use_ut:
                asyncio.create_task(_ts2_warn_no_ut(ctx), name="TS2NoUT")

            await ctx._ts2_chosen.wait()
            if ctx._ts2_watcher is not None:
                try:
                    await ctx._ts2_watcher
                except Exception as exc:
                    logger.exception(exc)

            await ctx.exit_event.wait()
            await ctx.shutdown()

        Utils.init_logging("ToyStory2Client", exception_logger="Client")
        import colorama
        colorama.just_fix_windows_console()
        asyncio.run(main())
        colorama.deinit()

    def _ts2_launch(*args):
        """Launch the Toy Story 2 client. If Universal Tracker is installed, run a
        combined client with an embedded "Tracker Page" tab; otherwise defer to the
        stock BizHawk client. Either way, apply our window title and the self->self
        "Sent" filter."""
        import logging
        _install_self_send_filter()
        _install_title_wrap()
        _install_lua_watchdog()
        _install_auth_guard()
        _install_fast_bizhawk_connect()
        _install_boot_quiet()
        if _ts2_ut_available():
            try:
                _run_ts2_with_tracker(*args)
                return
            except Exception:
                logging.getLogger("Client").exception(
                    "[TS2] Universal Tracker integration failed to start; falling "
                    "back to the client without it.")
        # 4.0.0: our own runner without Universal Tracker too, so PS1 / PC can be
        # chosen either way. The stock BizHawk client is the last resort.
        try:
            _run_ts2_with_tracker(*args, use_ut=False)
            return
        except Exception:
            logging.getLogger("Client").exception(
                "[TS2] Toy Story 2 client failed to start; falling back to the "
                "standard BizHawk client (PS1 only).")
        from worlds._bizhawk.context import launch as bizhawk_launch
        bizhawk_launch(*args)

    def _launch_ts2_client(*args):
        import logging
        try:
            if _lc_launch is not None:
                _lc_launch(_ts2_launch, name="Toy Story 2 Client", args=args)
            else:
                _ts2_launch(*args)
        except Exception:
            logging.getLogger("Client").exception("[TS2] Failed to launch client")
            raise

    # Register the icon shipped inside this apworld. Derive the path from THIS
    # package's module name so it resolves regardless of where the apworld is
    # installed. The "ap:" prefix tells the launcher to resolve inside the package.
    icon_paths["ts2_logo"] = f"ap:{__name__}/TS2_Client_Logo.png"

    components.append(Component(
        "Toy Story 2 Client",
        func=_launch_ts2_client,
        component_type=Type.CLIENT,
        icon="ts2_logo",
        game_name="Toy Story 2",
        supports_uri=True,
        description="Play Toy Story 2 on PS1 (BizHawk) or PC",
    ))

    import logging as _logging
    _logging.getLogger("Client").info(
        "[TS2] Registered Toy Story 2 Client launcher component (pkg=%s)", __name__)
except Exception:
    # Launcher integration is optional; never let it block the world from loading,
    # but DO log why it failed so we can diagnose (otherwise the button silently
    # never appears).
    import logging as _logging
    _logging.getLogger("Client").exception(
        "[TS2] Failed to register Toy Story 2 Client launcher component")

# ── COIN LEVEL INFO ───────────────────────────────────────────

COIN_LEVELS = [
    "Andy's House",
    "Andy's Neighborhood",
    "Construction Yard",
    "Alleys and Gullies",
    "Al's Toy Barn",
    "Al's Space Land",
    "Elevator Hop",
    "Al's Penthouse",
    "Airport Infiltration",
    "Tarmac Trouble",
]

# ── HAMM'S SHOP PRICING ───────────────────────────────────────
# Hamm Checks == shopsanity turns each coin level's Hamm into a shop of N slots
# with a coin price each. Two properties have to hold, and everything below
# exists to make them hold:
#
#   1. Every price is at least 1.
#   2. sum(prices for a level) <= the coins that level GRANTS.
#
# (2) is a soundness requirement, not a preference. AP's reachability sweep
# treats locations as independently collectible, so if the slots together cost
# more than the level can ever grant, AP still believes every slot is
# obtainable and will happily place progression behind one that nobody can
# afford. Once the sum fits, permanent lockout is impossible in ANY purchase
# order — the order only changes WHEN a slot becomes affordable, never whether.

# The in-game coin counter is two digits. Alleys and Gullies physically holds
# 103 coins -- the developers put them there, but the HUD cannot show a number
# that big, so 99 is the most a player can ever be holding. Everything about the
# coin ECONOMY is therefore capped here: what a level is worth, how many bundles
# it sends, what a shop may cost, and what the wallet can hold.
#
# It does NOT cap the coin CHECKS. Those count coins actually collected in the
# level, the client counts them from each coin's own address rather than from the
# counter, and all 103 are really there -- so all 103 stay checkable.
COIN_ECONOMY_CAP = 99

# Gadgets that are progression by default but which this seed's skip level may
# make unnecessary. Which ones actually are is worked out from the sheet per
# seed -- see rules.gadgets_not_needed. Fixed order: demotion is greedy, so the
# order decides which of two interchangeable gadgets stays progression.
SKIP_DEMOTION_CANDIDATES = tuple(
    n for n, d in ITEM_TABLE.items()
    if n in GADGET_ITEMS and d.classification == ItemClassification.progression)


def price_thresholds(ceiling: int, n: int, spread: int, rng) -> List[int]:
    """The n prices for one shop, as THRESHOLDS between 1 and `ceiling`.

    A price is what you must be HOLDING, not what you hand over -- Hamm never
    takes the coins. That changes the arithmetic completely from the spending
    model this replaces, which had to share a fixed budget out across the slots
    so the whole shop stayed inside what the level could yield. Nothing is
    consumed now, so the slots are independent: the only rule is that no price
    may exceed what a player can physically be holding in that level, and
    `ceiling` already is that number.

    It is also why prices may repeat and need not be distinct -- two slots at
    the same threshold simply open together.

    The spread decides how the n thresholds sit under the ceiling:
      escalating  an even staircase up to it, slot 1 cheapest
      shuffled    random thresholds, dealt to slots in a random order
    The ceiling itself is always used, so Price Pressure always bites.

    There used to be an `equal` spread, which put every slot at the ceiling. It
    made sense while prices were costs -- six equal bills adding up to the shop's
    budget. As thresholds it collapses into a single number with six items behind
    it, which is not a spread at all."""
    if n <= 0 or ceiling <= 0:
        return []
    if spread == 0:                      # escalating
        return [max(1, round(ceiling * i / n)) for i in range(1, n + 1)]
    # shuffled: the ceiling, plus n-1 rolls under it, dealt out at random.
    out = [ceiling] + [rng.randint(1, ceiling) for _ in range(n - 1)]
    rng.shuffle(out)
    return out


ALL_LEVELS = [
    "Andy's House", "Andy's Neighborhood", "Bombs Away!",
    "Construction Yard", "Alleys and Gullies", "Slime Time",
    "Al's Toy Barn", "Al's Space Land", "Toy Barn Encounter",
    "Elevator Hop", "Al's Penthouse", "The Evil Emperor Zurg",
    "Airport Infiltration", "Tarmac Trouble", "Prospector Showdown",
]

BOSS_LEVELS = [
    "Bombs Away!", "Slime Time", "Toy Barn Encounter",
    "The Evil Emperor Zurg", "Prospector Showdown",
]

# Gadgets always in the pool regardless of movesanity
ALL_GADGET_ITEMS = list(GADGET_ITEMS)

# ── TRAP WEIGHTS ──────────────────────────────────────────────

TRAP_WEIGHT_VALUES = {0: 0, 1: 1, 2: 3, 3: 6}  # Off/Low/Medium/High


class ToyStory2Web(WebWorld):
    theme = "ocean"
    option_groups = ts2_option_groups
    tutorials = [Tutorial(
        "Multiworld Setup Guide",
        "A guide to setting up Toy Story 2 for Archipelago.",
        "English",
        "setup_en.md",
        "setup/en",
        ["You!"]
    )]


# ── UNIVERSAL TRACKER MAP PAGE ────────────────────────────────
# Tab names the client publishes to ts2_current_level_<slot> (see LEVEL_TO_TAB
# in ts2_client.py) mapped to their index in tracker/maps.json. Anything
# unrecognised -- including the empty default before the first level loads --
# falls back to Level Select, which is what the client itself does for level
# ids outside 1-15.
_UT_MAP_ORDER = (
    "airport_infiltration", "als_penthouse", "als_space_land", "als_toy_barn",
    "alleys_and_gullies", "andys_house", "andys_neighborhood", "bosses",
    "construction_yard", "elevator_hop", "level_select", "tarmac_trouble",
)
_UT_TAB_TO_MAP = {
    "Andy's House": "andys_house",
    "Andy's Neighborhood": "andys_neighborhood",
    "Construction Yard": "construction_yard",
    "Alleys and Gullies": "alleys_and_gullies",
    "Al's Toy Barn": "als_toy_barn",
    "Al's Space Land": "als_space_land",
    "Elevator Hop": "elevator_hop",
    "Al's Penthouse": "als_penthouse",
    "Airport Infiltration": "airport_infiltration",
    "Tarmac Trouble": "tarmac_trouble",
    "Bosses": "bosses",
    "Level Select": "level_select",
}


_UT_LOCATION_FILES = [f"locations/{m}.json" for m in (
    "andys_house", "andys_neighborhood", "construction_yard", "alleys_and_gullies",
    "als_toy_barn", "als_space_land", "elevator_hop", "als_penthouse",
    "airport_infiltration", "tarmac_trouble", "bosses", "level_select")]


def _ut_use_rex_hide_maps(on: bool) -> None:
    """Point UT's map page at the Rex Hide 'n Seek data set (maps with Rex
    peeking from a corner, his pin moved next to him) or back at the normal
    one. Same map names and order either way, so auto-tab is unaffected."""
    tw = ToyStory2World.tracker_world
    tw["map_page_maps"] = "maps_rexhide.json" if on else "maps.json"
    tw["map_page_locations"] = [
        (f.replace("locations/", "locations_rexhide/") if on and "bosses" not in f else f)
        for f in _UT_LOCATION_FILES]


def map_page_index(tab: str) -> int:
    """Auto-tab: current level name -> index of that map in tracker/maps.json."""
    slug = _UT_TAB_TO_MAP.get(tab, "level_select")
    try:
        return _UT_MAP_ORDER.index(slug)
    except ValueError:
        return _UT_MAP_ORDER.index("level_select")


import settings as _settings


class ToyStory2Settings(_settings.Group):
    class DiscImage(_settings.UserFilePath):
        """Your Toy Story 2 (USA) PS1 disc image, for opening the game in BizHawk
        automatically (.cue, .chd, .m3u, .ccd, .iso or .bin)."""
        description = "Toy Story 2 (USA) PS1 disc image"

        def browse(self, filetypes=None, **kwargs):
            return super().browse(filetypes=[("PS1 disc image", [".cue", ".chd", ".m3u", ".ccd", ".iso", ".bin"])],
                                  **kwargs)

    class PCGame(_settings.UserFilePath):
        """The Toy Story 2 PC game (toy2.exe), for playing the PC version: the
        client saves your room for it and starts it. Asked for the first time."""
        description = "Toy Story 2 PC game (toy2.exe)"

        def browse(self, filetypes=None, **kwargs):
            return super().browse(filetypes=[("Toy Story 2 PC (toy2.exe)", [".exe"])], **kwargs)

    class LaunchBizHawk(_settings.Bool):
        """When you choose PS1 in the Toy Story 2 Client and BizHawk isn't connected,
        open BizHawk with the game, and start ts2.lua at the title screen, for you."""

    disc_image: DiscImage = DiscImage("Toy Story 2 (USA).cue")
    launch_bizhawk: LaunchBizHawk | bool = True
    pc_game: PCGame = PCGame("toy2.exe")


class ToyStory2World(World):
    """
    Buzz Lightyear is on a mission to rescue Woody from the evil Al McWhiggin!
    Explore 15 levels, collect Pizza Planet Tokens, and defeat the Prospector
    to save Woody and infinity and beyond!
    """
    game: ClassVar[str] = "Toy Story 2"
    web: ClassVar[WebWorld] = ToyStory2Web()
    settings: ToyStory2Settings
    settings_key = "toystory2_options"
    options_dataclass = ToyStory2Options
    options: ToyStory2Options

    # Universal Tracker: opt in to yaml-less tracking. With this set, UT writes a
    # template (empty-options) yaml for the connected slot so its generator has a
    # player, then interpret_slot_data + the re_gen_passthrough restore in
    # generate_early override every option from slot_data to match the real seed.
    # Without this flag UT requires the player's yaml in the Players folder.
    ut_can_gen_without_yaml: ClassVar[bool] = True

    # Universal Tracker watches this DataStorage key and passes its value to
    # reconnect_found_entrances (UT's documented hook for "the player did
    # something the tracker should know about"; we have no deferred entrances).
    # 3.2.2: the levels the player used /hint_rex on, so /explain can name
    # Rex's hiding spot there. Formatted by UT with the slot's team and player.
    found_entrances_datastorage_key: ClassVar[str] = "ts2_rex_hints_{team}_{player}"

    # Universal Tracker map page: renders the PopTracker-style visual maps as a
    # second tab alongside UT's in-logic location list. The data under tracker/
    # is generated from the PopTracker pack (same maps, same pin coordinates),
    # with each section carrying the FULL Archipelago location name so UT can
    # match it. map_page_setting_key reuses the auto-tab key the client already
    # publishes every tick (ts2_current_level_<slot>), so the map follows the
    # player between levels with no extra client work. Coins are covered in both
    # modes: at coinsanity_checks_bundle_size == 1 each coin is its own check
    # under its DESCRIPTIVE name, so those pins sit on the exact coin positions;
    # at larger sizes the seed instead creates "Coin Bundle N" aggregates, which
    # span several coins and so have no single position -- those are collected
    # onto one "Coin Bundles" pin per level, placed where the PopTracker pack
    # puts its coin counter. Both name sets are emitted for every level; UT drops
    # any section that isn't among this seed's locations, so exactly one of the
    # two shows up and the other silently disappears.
    tracker_world: ClassVar = {
        "map_page_folder": "tracker",
        "map_page_maps": "maps.json",
        # Swapped for the Hide 'n Seek set per connection: _ut_use_rex_hide_maps.
        "map_page_locations": list(_UT_LOCATION_FILES),
        "map_page_setting_key": "ts2_current_level_{player}",
        "map_page_index": map_page_index,
    }

    # Built at class level — includes ALL possible locations and items
    # Dynamic ones (coin bundles) are added in create_regions
    item_name_to_id: ClassVar[Dict[str, int]] = {
        name: data.code for name, data in ITEM_TABLE.items() if data.code is not None
    }

    # Base location table — coin bundle locations are added dynamically
    location_name_to_id: ClassVar[Dict[str, int]] = {
        name: data.code for name, data in LOCATION_TABLE.items() if data.code is not None
    }

    # ── COIN BUNDLE LOCATION IDS ──────────────────────────────
    # Pre-register all possible coin bundle locations
    # Max bundles per level: ceil(103/1) = 103 (Alleys, largest level)
    # We register up to 110 per level to be safe, offset per level
    _COIN_BUNDLE_OFFSET = LOC_BASE + 2000
    _COIN_BUNDLE_PER_LEVEL = 110

    @classmethod
    def _coin_bundle_id(cls, level_idx: int, bundle_num: int) -> int:
        return cls._COIN_BUNDLE_OFFSET + (level_idx * cls._COIN_BUNDLE_PER_LEVEL) + bundle_num

    # Add coin bundle IDs to location_name_to_id at class level
    for _li, _level in enumerate(COIN_LEVELS):
        _coins = COIN_DATA.get(_level, [])
        # Register max possible bundles (bundle size 1 = 1 location per coin)
        for _bn in range(1, len(_coins) + 1):
            _loc_name = f"{_level} - Coin Bundle {_bn}"
            location_name_to_id[_loc_name] = _COIN_BUNDLE_OFFSET + (_li * _COIN_BUNDLE_PER_LEVEL) + _bn

    # ── DESCRIPTIVE COIN LOCATION IDS ─────────────────────────
    # When coinsanity_checks_bundle_size == 1, each coin is its own AP check
    # using its descriptive name (e.g. "Andy's House - Andy's Room - On Chair -
    # Coin") instead of a "Coin Bundle N" milestone. Register a stable ID for
    # every coin so the datapackage covers both modes. The ID is keyed by the
    # coin's 1-based in-game index per level and sits well clear of bundle IDs.
    _COIN_DESC_OFFSET = LOC_BASE + 5000
    _COIN_DESC_PER_LEVEL = 150

    @classmethod
    def _coin_desc_id(cls, level_idx: int, coin_idx: int) -> int:
        return cls._COIN_DESC_OFFSET + (level_idx * cls._COIN_DESC_PER_LEVEL) + coin_idx

    for _li, _level in enumerate(COIN_LEVELS):
        for _c in COIN_DATA.get(_level, []):
            location_name_to_id[_c.name] = _COIN_DESC_OFFSET + (_li * _COIN_DESC_PER_LEVEL) + _c.idx

    # ── HAMM'S SHOP SLOT IDS ──────────────────────────────────
    # All 10 slots for all 10 coin levels are registered in the datapackage
    # regardless of the Hamm's Shop Items setting; a seed only CREATES the ones
    # it uses. Registering the full block means the client and the tracker can
    # recompute a slot's ID from (level index, slot number) with no slot_data,
    # and lowering Hamm's Shop Items in a later seed does not shift any ID.
    for _li, _level in enumerate(COIN_LEVELS):
        for _sn in range(1, SHOP_MAX_STOCK + 1):
            location_name_to_id[shop_location_name(_level, _sn)] = shop_location_id(_li, _sn)

    # ── STAR COMMAND MISSION IDS (3.0.0) ──────────────────────
    # Every possible mission location, whatever the options -- same reasoning
    # as the shop slots above.
    location_name_to_id.update(ALL_MISSION_LOCATIONS)

    required_client_version: Tuple[int, int, int] = (0, 5, 0)

    item_name_groups = {
        "Moves":            frozenset(MOVE_ITEMS),
        "Weapon Moves":     frozenset(WEAPON_MOVE_ITEMS),
        "Traversal Moves":  frozenset(TRAVERSAL_MOVE_ITEMS),
        "Gadgets":          frozenset(GADGET_ITEMS),
        "Missing Parts":    frozenset(MISSING_PART_ITEMS),
        "Missing Toys":     frozenset(MISSING_TOY_ITEMS) | frozenset(MISSING_TOY_BUNDLE_ITEMS),
        "Level Unlocks":    frozenset(LEVEL_UNLOCK_ITEMS),
        "Coin Bundles":     frozenset(COIN_BUNDLE_ITEMS),
        "Traps":            frozenset(TRAP_ITEMS),
        "Filler":           frozenset(FILLER_ITEMS),
    }

    def __init__(self, multiworld: MultiWorld, player: int):
        super().__init__(multiworld, player)
        self.coin_bundle_locations: List[str] = []  # populated in create_regions
        self.shop_locations: List[str] = []         # populated in create_regions
        self._shop_price_map: Dict[str, List[int]] = {}  # rolled in generate_early
        self._missions: List[Mission] = []               # rolled in generate_early
        self._mission_required: Dict[str, int] = {}      # category (or "combined") -> stars

    # ── STANDARD ITEM CREATION (required by AP core + Universal Tracker) ──
    def create_item(self, name: str) -> ToyStory2Item:
        """Create an item by name. AP core and Universal Tracker call this, so it
        must resolve every item name in item_name_to_id (previously only the
        internal _make_item existed, which UT can't see — hence the 'not able to
        be created' errors)."""
        data = ITEM_TABLE[name]
        cls = data.classification
        if name in SKIP_DEMOTION_CANDIDATES and name in gadgets_not_needed(
                self.options.skips.value, SKIP_DEMOTION_CANDIDATES, self._rex_spot_keys()):
            cls = ItemClassification.useful
        # 3.4.0: a filler soul the Final Showdown needs (Woody) is progression.
        if name in (getattr(self, "_fs_need", None) or ()):
            cls = ItemClassification.progression
        return ToyStory2Item(name, cls, data.code, self.player)

    def _rex_spot_keys(self) -> tuple:
        """Rex Hide 'n Seek: the rules keys of the spots this seed uses (their
        routes must keep any gadget they need as progression). () otherwise."""
        spots = getattr(self, "_rex_spots", None) or {}
        return tuple(sorted(spot_location_key(lvl, n) for lvl, n in spots.items()))

    def create_event(self, name: str) -> ToyStory2Item:
        """Create a non-networked event item (no code)."""
        return ToyStory2Item(name, ItemClassification.progression, None, self.player)

    # ── HELPERS ───────────────────────────────────────────────

    def _make_item(self, name: str, override_class: Optional[ItemClassification] = None) -> ToyStory2Item:
        if override_class is None:
            return self.create_item(name)
        data = ITEM_TABLE[name]
        return ToyStory2Item(name, override_class, data.code, self.player)

    def _is_coinsanity(self) -> bool:
        return bool(self.options.coinsanity.value)

    def _is_movesanity(self) -> bool:
        return self.options.movesanity.value != 0

    def _checks_bundle_size(self) -> int:
        return self.options.coinsanity_checks_bundle_size.value  # 0 = ALL

    def _received_bundle_size(self) -> int:
        return self.options.coinsanity_received_bundle_size.value

    def _num_check_bundles(self, level: str) -> int:
        """How many coin-bundle CHECK locations a level has = level coin total
        divided by the checks bundle size.

        Deliberately counted against the PHYSICAL coins, not _coin_total: a
        "collect N coins in this level" check can only ever be completed with
        coins that are really in the level, so Uniform 99 must not invent
        milestones nobody could reach."""
        coins = COIN_DATA.get(level, [])
        total = len(coins)
        if total == 0:
            return 0
        size = self._checks_bundle_size()
        if size == 0:  # ALL -> one check for the whole level
            return 1
        return math.ceil(total / size)

    def _physical_coins(self, level: str) -> int:
        """How many coins the level actually contains. Fixed by the game."""
        return len(COIN_DATA.get(level, []))

    def _coin_total(self, level: str) -> int:
        """How many coins the level is worth to Archipelago.

        Vanilla is what the level holds, capped at what the coin counter can
        display. Uniform 99 hands every level the same purse regardless, which
        evens out how much a level is worth and puts every shop on the same
        footing -- levels below 99 simply get extra Coin Bundle items to make up
        the difference.

        The cap is why the two modes agree on Alleys and Gullies: it holds 103
        coins but a player can never be holding more than 99 of them.

        Uniform only applies with Coinsanity ON. With it off, coins are picked up
        rather than sent, and there is no way to hand a player a coin the level
        does not contain -- so the physical count is the only honest answer, and
        pricing a shop against 99 in a 63-coin level would create slots that
        literally cannot be bought."""
        physical = self._physical_coins(level)
        if physical == 0:
            return 0
        if self._is_coinsanity() and self.options.coin_total_per_level.value == 1:
            return COIN_ECONOMY_CAP
        rolled = getattr(self, "_coin_total_map", {}).get(level)
        if rolled:
            return rolled
        return min(physical, COIN_ECONOMY_CAP)

    def _num_received_bundles(self, level: str) -> int:
        """How many coin-bundle ITEMS a level contributes = the level's coin
        TOTAL divided by the received bundle size (which is never 'all'). Uses
        _coin_total, so Uniform 99 is what adds the extra items to the pool.
        Splitting these from the check count frees pool slots for Pizza Planet
        Tokens."""
        total = self._coin_total(level)
        if total == 0:
            return 0
        size = self._received_bundle_size()
        if size <= 0:
            return 1
        return math.ceil(total / size)

    # ── HAMM ──────────────────────────────────────────────────

    def _hamm_mode(self) -> int:
        """0 = off, 1 = vanilla 50-coin token, 2 = shopsanity."""
        return self.options.hamm_checks.value

    def _is_hamm_vanilla(self) -> bool:
        return self._hamm_mode() == 1

    def _is_hamm_shop(self) -> bool:
        # Works with Coinsanity either way. With it ON, coins arrive as Coin
        # Bundle ITEMS and a slot's gate is an AP item count. With it OFF, coins
        # are physical pickups and a slot's gate is "are this many of the level's
        # coins logically reachable" — the same question the vanilla 50-coin
        # token already asks. Either way the gate is expressed in COINS (see
        # _shop_gates) and rules.hamm_coins_rule decides how to satisfy it.
        return self._hamm_mode() == 2

    def _shop_slot_count(self) -> int:
        return min(SHOP_MAX_STOCK, self.options.hamm_shop_items.value)

    def _needs_coin_wallet(self) -> bool:
        """Should physical coins be kept between visits and stop respawning?

        Whenever Coinsanity is off -- every seed, every Hamm setting. With
        Coinsanity ON the client already despawns collected coins and the coin
        counter is driven by the items AP sent, so there is nothing to keep.
        With it off the coins in the level are the only coins there are, and
        until now they came back every time the player walked out and back in.

        Shopsanity is where that becomes a correctness problem rather than a
        quality-of-life one -- a level that can be re-farmed makes every price in
        it free and collapses the shop's thresholds -- but the fix is worth
        having everywhere, so it is not conditioned on the shop."""
        return not self._is_coinsanity()

    def _roll_shop_prices(self) -> Dict[str, List[int]]:
        """Price every shop slot in every coin level.

        ceiling = round(level coin total * pressure) — the most a single slot may
        ask for. Since a price is a threshold and nothing is ever spent, the
        ceiling is the ONLY constraint: it is what the player can be holding at
        best, so a price at or under it is always reachable and a price above it
        never is. The slots do not have to share it out between them."""
        n = self._shop_slot_count()
        pressure = self.options.hamm_shop_price_pressure.value
        spread = self.options.hamm_shop_price_spread.value
        prices: Dict[str, List[int]] = {}
        for level in COIN_LEVELS:
            total = self._coin_total(level)
            if total == 0:
                prices[level] = []
                continue
            ceiling = int(total * pressure / 100 + 0.5)
            ceiling = max(1, min(ceiling, total))
            prices[level] = price_thresholds(ceiling, n, spread, self.random)
        return prices

    def _shop_prices(self, level: str) -> List[int]:
        return getattr(self, "_shop_price_map", {}).get(level, [])

    def _shop_gates(self, level: str) -> List[int]:
        """COINS needed per slot, indexed the same way as the prices.

        A slot's gate is simply its own price, because Hamm takes nothing: you
        show him the coins and keep them. Raise the number once and every slot
        at or below it is yours, in any order, forever.

        This used to be the CUMULATIVE cheapest-first cost — the k-th cheapest
        slot gated on the sum of the k cheapest — because coins really were
        spent and a shop had to stay inside what its level could yield. That was
        sound only for a player who bought strictly cheapest-first, which is not
        a rule the game enforced or the player could see. Buying a slot out of
        that order spent coins the gate had already promised to something else,
        and with coins finite and no way to earn more, the shop could strand its
        own progression items. Not spending them is what removes the ordering
        from the problem entirely.

        The figure is left in COINS rather than converted to bundles here,
        because what satisfies it depends on Coinsanity: bundles owned when it
        is on, coins physically reachable when it is off. rules.hamm_coins_rule
        makes that call."""
        return list(self._shop_prices(level))

    def _shop_prog_bundles(self, level: str) -> int:
        """How many of a level's Coin Bundle items have to be progression.

        The DEAREST slot, not the sum of them: the coins are never handed over,
        so the bundles that unlock the most expensive slot are the same bundles
        that unlocked every cheaper one. Under the old spending model this had
        to cover the whole shop at once, which is what made a full-stock shop
        demand so many progression bundles that a tight token pool could fail to
        fill."""
        prices = self._shop_prices(level)
        if not prices:
            return 0
        recv = self._received_bundle_size() or 5
        return math.ceil(max(prices) / recv)

    # ── STAR COMMAND MISSIONS ─────────────────────────────────

    def _mission_candidates(self) -> Dict[str, List[Mission]]:
        """Every mission each switched-on category could draw from."""
        o = self.options
        out: Dict[str, List[Mission]] = {}
        for cat in CATEGORIES:
            if not getattr(o, f"{cat.key}_missions").value:
                continue
            if cat.key == "hamm" and self._hamm_mode() == 0:
                logging.warning(f"[Toy Story 2] Player {self.player}: Hamm missions are on but "
                                f"Hamm Checks is off, so there is nothing to draw; ignored.")
                continue
            lst: List[Mission] = []
            for lv in category_levels(cat):
                if cat.key == "hamm" and self._is_hamm_shop():
                    prices = self._shop_prices(lv)
                    if not prices:
                        continue
                    # The dearest slot; on a tie, the later one.
                    slot = max(range(len(prices)), key=lambda i: (prices[i], i)) + 1
                    name = shop_location_name(lv, slot)
                    lst.append(Mission(cat.key, lv, name, name, True))
                else:
                    lst.append(Mission(cat.key, lv, underlying_name(cat, lv),
                                       mission_location_name(cat, lv), False))
            if lst:
                out[cat.key] = lst
        return out

    def _roll_missions(self):
        """Draw this seed's missions and how many stars the goal needs.

        Returns (missions, required). `required` is {category: stars} normally,
        or {"combined": stars} with Combine Mission Pools on. Empty when no
        category is switched on -- and then no randomness is used at all, so a
        seed without missions rolls exactly as it did before 3.0.0."""
        o = self.options
        cands = self._mission_candidates()
        if not cands:
            return [], {}
        chosen: List[Mission] = []
        required: Dict[str, int] = {}
        if o.combine_mission_pools.value:
            pool = [m for lst in cands.values() for m in lst]
            n = min(o.combined_mission_pool.value, len(pool))
            chosen = self.random.sample(pool, n)
            required["combined"] = min(o.combined_missions_required.value, n)
        else:
            for key, lst in cands.items():
                n = min(getattr(o, f"{key}_mission_pool").value, len(lst))
                chosen += self.random.sample(lst, n)
                required[key] = min(getattr(o, f"{key}_missions_required").value, n)
        level_order = {lv: i for i, lv in enumerate(COIN_LEVELS)}
        chosen.sort(key=lambda m: (level_order.get(m.level, 99), CATEGORY_BY_KEY[m.category].index))
        return chosen, required

    def _is_open_mode(self) -> bool:
        return self.options.game_mode.value == 0

    def _trap_pool(self) -> List[str]:
        """Build weighted trap list based on settings."""
        traps = []
        weights = {
            "Cutscene Trap":            self.options.cutscene_trap_weight.value,
            "Narrow Vision Trap":       self.options.narrow_vision_trap_weight.value,
            "Damage Buzz Trap":         self.options.damage_buzz_trap_weight.value,
            "Freeze Buzz Trap":         self.options.freeze_buzz_trap_weight.value,
            "Invincible Enemies Trap":  self.options.invincible_enemies_trap_weight.value,
            "Dizzy Buzz":               self.options.dizzy_buzz_trap_weight.value,
            "Eject Buzz Trap":          self.options.eject_buzz_trap_weight.value,
            "No Time to Lose Trap":     self.options.no_time_to_lose_trap_weight.value,
            "WHOA! Trap":               self.options.whoa_trap_weight.value,
            "Buzz Is Hearing Voices Trap": self.options.buzz_is_hearing_voices_trap_weight.value,
            "Jump Scare Trap":          self.options.jump_scare_trap_weight.value,
        }
        for trap_name, weight in weights.items():
            traps.extend([trap_name] * TRAP_WEIGHT_VALUES[weight])
        return traps

    def _filler_pool(self) -> List[str]:
        """Build a weighted filler list based on settings, mirroring traps."""
        filler = []
        weights = {
            "1 Life":        self.options.one_life_filler_weight.value,
            "Extra Battery": self.options.extra_battery_filler_weight.value,
            "Invincible Buzz": self.options.invincible_buzz_filler_weight.value,
            "Determination to Save Woody": self.options.determination_filler_weight.value,
            "Buzz Quip":     self.options.buzz_quip_filler_weight.value,
        }
        for name, weight in weights.items():
            filler.extend([name] * TRAP_WEIGHT_VALUES[weight])
        # If EVERY filler is set to Off, Archipelago would have nothing to fill
        # empty locations with. "Determination to Save Woody" does nothing when
        # received (pure flavor), so force it to High as the safe fallback.
        if not filler:
            filler = ["Determination to Save Woody"] * TRAP_WEIGHT_VALUES[3]
        return filler

    def _get_filler_or_trap(self) -> str:
        trap_pct = self.options.filler_replaced_with_traps.value
        trap_pool = self._trap_pool()
        if trap_pool and self.multiworld.random.randint(1, 100) <= trap_pct:
            return self.multiworld.random.choice(trap_pool)
        return self.multiworld.random.choice(self._filler_pool())

    # ── GENERATE EARLY ────────────────────────────────────────

    def generate_early(self) -> None:
        options = self.options

        # Universal Tracker: during its logic re-generation, re_gen_passthrough
        # carries the real seed's slot_data. Restore the options that drive logic
        # so the tracker matches the actual game even if the player's yaml has
        # since changed (skips re-tiers every Easy/Hard check, game_mode and the
        # gates change level access).
        _passthrough = getattr(self.multiworld, "re_gen_passthrough", None)
        _ut_sd = _passthrough.get("Toy Story 2") if isinstance(_passthrough, dict) else None
        if isinstance(_ut_sd, dict):
            # Restore EVERY option carried in slot_data so UT's regeneration
            # matches the real seed even with no player yaml in the Players
            # folder. Looping over the slot_data keys (rather than a hand-kept
            # list) means any option added to fill_slot_data later — including the
            # upcoming coinsanity ones — is picked up automatically.
            # starting_levels is a derived list, not an option, applied below.
            for _opt, _val in _ut_sd.items():
                if _opt in ("starting_levels", "hamm_shop_prices", "missions", "mission_required"):
                    continue
                _attr = getattr(options, _opt, None)
                if _attr is not None and hasattr(_attr, "value"):
                    try:
                        _attr.value = _val
                    except Exception:
                        pass

        # ── COINSANITY: ALL COINS ─────────────────────────────
        # Everything downstream (locations, rules, slot_data, the client, the
        # Lua and the tracker) still reads "checks bundle size 0" as ALL, the
        # way the old Choice spelled it. Fold the 3.1.2 toggle -- and a pre-3.1.2
        # yaml's "all" -- into that one value here, once.
        _cb = options.coinsanity_checks_bundle_size
        if options.coinsanity_checks_all_coins.value or getattr(_cb, "legacy_all", False):
            options.coinsanity_checks_all_coins.value = 1
            _cb.value = 0
        elif _cb.value == 0:          # a UT pass restoring an "all" seed
            options.coinsanity_checks_all_coins.value = 1

        # ── COIN TOTAL: RANDOM RANGE (3.1.3) ──────────────────
        # Each level's worth is rolled once, here, before the shop prices that
        # are based on it. Universal Tracker takes the real seed's totals from
        # slot_data (coin_totals) instead of re-rolling with its own RNG.
        # With Coinsanity off it does nothing, exactly like Uniform 99: the
        # only coins that exist then are the ones in the level.
        self._coin_total_map: Dict[str, int] = {}
        if self._is_coinsanity() and options.coin_total_per_level.value == 2:
            restored = _ut_sd.get("coin_totals") if isinstance(_ut_sd, dict) else None
            if isinstance(restored, dict) and restored:
                self._coin_total_map = {
                    lvl: int(v) for lvl, v in restored.items() if lvl in COIN_LEVELS and int(v) > 0
                }
            else:
                lo, hi = sorted((options.coin_total_random_min.value,
                                 options.coin_total_random_max.value))
                if self._is_hamm_vanilla() and lo < 50:
                    # Hamm's token is "hold 50 coins": a level worth less could
                    # never give it, and the seed couldn't generate.
                    logging.warning(
                        f"[Toy Story 2] {self.multiworld.get_player_name(self.player)}: Coin Total Random Range "
                        f"minimum raised from {lo} to 50, because Hamm Checks is "
                        f"Vanilla and his token needs 50 coins.")
                    lo, hi = 50, max(hi, 50)
                for lvl in COIN_LEVELS:
                    if self._physical_coins(lvl) > 0:
                        self._coin_total_map[lvl] = self.random.randint(lo, hi)

        # ── HAMM'S SHOP ───────────────────────────────────────
        # Prices are rolled ONCE here so create_regions, create_items, set_rules
        # and fill_slot_data all see the same numbers. Universal Tracker
        # regenerates the world with its own RNG, so on a UT pass take the real
        # seed's prices straight out of slot_data instead of re-rolling — a
        # re-roll would give the tracker different gates from the actual game.
        self._shop_price_map: Dict[str, List[int]] = {}
        if self._is_hamm_shop():
            restored = _ut_sd.get("hamm_shop_prices") if isinstance(_ut_sd, dict) else None
            if isinstance(restored, dict) and restored:
                self._shop_price_map = {
                    lvl: list(vals) for lvl, vals in restored.items() if lvl in COIN_LEVELS
                }
            if not self._shop_price_map:
                self._shop_price_map = self._roll_shop_prices()

        # ── STAR COMMAND MISSIONS ─────────────────────────────
        # After the shop, because Hamm's mission under Shopsanity is his dearest
        # slot. Universal Tracker takes the real seed's draw from slot_data.
        restored = _ut_sd.get("missions") if isinstance(_ut_sd, dict) else None
        if isinstance(restored, list) and isinstance(_ut_sd.get("mission_required"), dict):
            self._missions = [m for m in (Mission.from_slot(v) for v in restored) if m]
            self._mission_required = {str(k): int(v) for k, v in _ut_sd["mission_required"].items()}
        else:
            self._missions, self._mission_required = self._roll_missions()

        # In open mode, validate starting levels vs pool size
        if self._is_open_mode():
            pool = list(COIN_LEVELS)
            if options.omit_airport_infiltration.value:
                pool = [l for l in pool if l != "Airport Infiltration"]
            if options.omit_elevator_hop.value:
                pool = [l for l in pool if l != "Elevator Hop"]
            # 3.1.1: with Stomp shuffled (Movesanity on or LITE Weapons) there is
            # nothing at all to do in Airport Infiltration without items, so as
            # the ONLY starting level it made a seed that could never generate.
            # Omit Airport Infiltration exists for exactly this; apply it
            # automatically when it is the difference between a seed and none.
            if (options.starting_levels.value == 1 and options.movesanity.value in (1, 2)
                    and len(pool) > 1):
                pool = [l for l in pool if l != "Airport Infiltration"]
            # 3.2.0, the same for Rex Hide 'n Seek: Alleys and Gullies has no
            # hiding spot that needs nothing, and with traversal moves shuffled
            # its Rex was its only check reachable with nothing.
            if (options.starting_levels.value == 1 and options.rexsanity.value == 2
                    and options.movesanity.value in (1, 3) and len(pool) > 1):
                pool = [l for l in pool if l != "Alleys and Gullies"]
            starting = min(options.starting_levels.value, len(pool))

            # Universal Tracker re-generates the world to derive logic, but it
            # can't reproduce our random starting-level pick. When UT hands the
            # real seed's slot_data back through re_gen_passthrough, use the
            # ACTUAL starting levels from it so the tracker's reachability matches
            # the real game (otherwise it re-rolls different starting levels and
            # thinks unrelated levels are free).
            passthrough = getattr(self.multiworld, "re_gen_passthrough", None)
            chosen = None
            if isinstance(passthrough, dict):
                sd = passthrough.get("Toy Story 2")
                if isinstance(sd, dict) and sd.get("starting_levels"):
                    chosen = [lv for lv in sd["starting_levels"] if lv in pool]
            if chosen:
                self._starting_levels = chosen
            else:
                self._starting_levels = self.multiworld.random.sample(pool, starting)
        else:
            self._starting_levels = ["Andy's House", "Andy's Neighborhood"]

        # ── REXSANITY: HIDE 'N SEEK (3.2.0) ───────────────────
        # One of five hiding spots per level, never the default one. Universal
        # Tracker restores the real seed's spots from slot_data instead of
        # rolling its own. Rolled last so it doesn't shift any earlier roll.
        #
        # With moves shuffled, the starting level's Rex was often the only
        # check reachable with nothing (his default spot needs nothing in most
        # levels). So in each starting level he only hides in a spot that
        # needs nothing either, where the level has one -- otherwise a solo
        # seed could have no first check at all.
        self._rex_spots: Dict[str, int] = {}
        if options.rexsanity.value == 2:
            restored = _ut_sd.get("rex_spots") if isinstance(_ut_sd, dict) else None
            first = set(self._starting_levels[:1] if not self._is_open_mode()
                        else self._starting_levels) if options.movesanity.value else set()
            for lvl in COIN_LEVELS:
                n = restored.get(lvl) if isinstance(restored, dict) else None
                if not (isinstance(n, int) and 1 <= n <= len(REX_SPOTS[lvl])):
                    spots = REX_SPOTS[lvl]
                    free = [sp.n for sp in spots if sp.logic in ("", "(always)")]
                    pick = free if (lvl in first and free) else [sp.n for sp in spots]
                    n = self.random.choice(pick)
                self._rex_spots[lvl] = n

        # ── SOULS (3.4.0) ─────────────────────────────────────
        # Which soul groups this seed has, the souls each rules key needs with
        # them (rules.souls_ok), and what the Final Showdown fight waits for.
        self._soul_groups = enabled_groups(options)
        self._soul_req = soul_requirements(self._soul_groups)
        self._fs_need, self._fs_mode = final_showdown_souls(options)

    # ── CREATE REGIONS ────────────────────────────────────────

    def create_regions(self) -> None:
        menu = Region("Menu", self.player, self.multiworld)
        self.multiworld.regions.append(menu)

        options = self.options
        skips = options.skips.value

        for level_name in ALL_LEVELS:
            region = Region(level_name, self.player, self.multiworld)
            self.multiworld.regions.append(region)

            # Connect menu to level (access rules applied in set_rules)
            menu.connect(region, f"To {level_name}")

            # Add non-coin locations
            for loc_name, loc_data in LOCATION_TABLE.items():
                if loc_data.region != level_name:
                    continue
                # Filter by option
                if loc_data.option == "coinsanity" and not self._is_coinsanity():
                    continue
                if loc_data.option == "lifesanity" and not options.lifesanity.value:
                    continue
                if loc_data.option == "batterysanity" and not options.batterysanity.value:
                    continue
                if loc_data.option == "green_laser_sanity" and not options.green_laser_sanity.value:
                    continue
                if loc_data.option == "rexsanity" and not options.rexsanity.value:
                    continue
                if loc_data.option == "hint_block_sanity" and not options.hint_block_sanity.value:
                    continue
                # Hamm's 50-coin turn-ins are Base AP locations, so they are
                # filtered by name rather than by loc_data.option. They exist
                # only in VANILLA mode: off removes them, and shopsanity
                # replaces them -- the shop is the same coins asked for six
                # times over, at prices the seed chose.
                if loc_name in HAMM_LOCATIONS and not self._is_hamm_vanilla():
                    continue
                # The goal event (no ID) is placed by hand below, with its
                # Victory item. 3.2.2: creating it here too put two locations of
                # that name in the region -- Archipelago asserts against that,
                # so generating from source crashed (release builds strip the
                # assert, which is why it went unnoticed).
                if loc_data.code is None:
                    continue

                loc = ToyStory2Location(self.player, loc_name, loc_data.code, region)
                region.locations.append(loc)

            # Add coin CHECK locations. In 1-coin mode (checks bundle size == 1)
            # each coin is its own descriptive location; otherwise coins are
            # grouped into "Coin Bundle N" milestone locations.
            if self._is_coinsanity() and level_name in COIN_LEVELS:
                level_idx = COIN_LEVELS.index(level_name)
                if self._checks_bundle_size() == 1:
                    for _c in COIN_DATA.get(level_name, []):
                        loc_id = self._coin_desc_id(level_idx, _c.idx)
                        loc = ToyStory2Location(self.player, _c.name, loc_id, region)
                        region.locations.append(loc)
                        self.coin_bundle_locations.append(_c.name)
                else:
                    num_bundles = self._num_check_bundles(level_name)
                    for bn in range(1, num_bundles + 1):
                        loc_name = f"{level_name} - Coin Bundle {bn}"
                        loc_id = self._coin_bundle_id(level_idx, bn)
                        loc = ToyStory2Location(self.player, loc_name, loc_id, region)
                        region.locations.append(loc)
                        self.coin_bundle_locations.append(loc_name)

            # Hamm's Shop slots. One location per stocked slot per coin level;
            # their access rules (bundles owned + being able to reach Hamm) are
            # attached in rules.set_rules.
            if self._is_hamm_shop() and level_name in COIN_LEVELS:
                level_idx = COIN_LEVELS.index(level_name)
                for sn in range(1, self._shop_slot_count() + 1):
                    loc_name = shop_location_name(level_name, sn)
                    loc = ToyStory2Location(
                        self.player, loc_name, shop_location_id(level_idx, sn), region
                    )
                    region.locations.append(loc)
                    self.shop_locations.append(loc_name)

        # ── STAR COMMAND MISSIONS ─────────────────────────────
        # One location per mission in the mission's level, holding a locked
        # Mission Star; its rule is the underlying check's (rules.set_rules).
        # Hamm under Shopsanity has no such location: his dearest slot holds the
        # star itself.
        for m in self._missions:
            if m.shop:
                self.multiworld.get_location(m.location, self.player).place_locked_item(
                    self._make_item(MISSION_STAR))
                continue
            region = self.multiworld.get_region(m.level, self.player)
            loc = ToyStory2Location(self.player, m.location,
                                    self.location_name_to_id[m.location], region)
            loc.place_locked_item(self._make_item(MISSION_STAR))
            region.locations.append(loc)

        # Place goal event
        prospector = self.multiworld.get_region("Prospector Showdown", self.player)
        goal_loc = ToyStory2Location(
            self.player, "Prospector Showdown - Defeat GOAL", None, prospector
        )
        goal_loc.place_locked_item(
            ToyStory2Item("Victory", ItemClassification.progression, None, self.player)
        )
        prospector.locations.append(goal_loc)
        self.multiworld.completion_condition[self.player] = \
            lambda state: state.has("Victory", self.player)

        # ── FINAL SHOWDOWN TICKETS (hard-coded boss rewards) ──
        # Reward 1 of every non-final boss is ALWAYS a Final Showdown Ticket —
        # these are NOT randomized. Defeating a boss hands the player a ticket,
        # and the client counts received Final Showdown Ticket items to know how
        # many bosses have been beaten. Both modes need this: open mode gates the
        # final showdown on ticket count, and linear mode uses tickets to know
        # which areas are unlocked.
        for boss_reward1 in (
            "Bombs Away! - Defeat Reward 1",
            "Slime Time - Defeat Reward 1",
            "Toy Barn Encounter - Defeat Reward 1",
            "The Evil Emperor Zurg - Defeat Reward 1",
        ):
            loc = self.multiworld.get_location(boss_reward1, self.player)
            loc.place_locked_item(self._make_item("Final Showdown Ticket"))

    # ── CREATE ITEMS ──────────────────────────────────────────

    def create_items(self) -> None:
        options = self.options
        items_to_add: List[ToyStory2Item] = []

        # ── MOVES ─────────────────────────────────────────────
        movesanity = options.movesanity.value
        if movesanity == 0:
            # No movesanity — all moves pre-collected (handled via start_inventory)
            pass
        elif movesanity == 1:
            # Full movesanity — all moves in pool
            for move in MOVE_ITEMS:
                if move in ("Progressive Laser", "Progressive Spin"):
                    # Only level 1 is required for logic; levels 2-4 are pure
                    # upgrades (4.0.0: level 1 can't charge, 2 is the game's
                    # normal charge), so the first copy is progression and the
                    # other three are marked useful to free up the fill.
                    for i in range(4):
                        items_to_add.append(self._make_item(
                            move,
                            override_class=(ItemClassification.useful if i else None)))
                else:
                    items_to_add.append(self._make_item(move))
        elif movesanity == 2:
            # LITE Weapons
            for move in WEAPON_MOVE_ITEMS:
                if move in ("Progressive Laser", "Progressive Spin"):
                    # Only level 1 is required for logic; levels 2-4 are pure
                    # upgrades (4.0.0: level 1 can't charge, 2 is the game's
                    # normal charge), so the first copy is progression and the
                    # other three are marked useful to free up the fill.
                    for i in range(4):
                        items_to_add.append(self._make_item(
                            move,
                            override_class=(ItemClassification.useful if i else None)))
                else:
                    items_to_add.append(self._make_item(move))
        elif movesanity == 3:
            # LITE Traversal
            for move in TRAVERSAL_MOVE_ITEMS:
                items_to_add.append(self._make_item(move))

        # ── GADGETS ───────────────────────────────────────────
        for gadget in ALL_GADGET_ITEMS:
            items_to_add.append(self._make_item(gadget))

        # ── MISSING PARTS ─────────────────────────────────────
        for part in MISSING_PART_ITEMS:
            items_to_add.append(self._make_item(part))

        # ── MISSING TOYS (5 progressive of each, both modes) ──
        # The 50 toy locations are always in the pool. Individual mode adds the
        # matching 50 toy items (5 per type); bundle mode adds 10 (one "5 X" per
        # level) and the freed slots become filler. The client counts received and
        # writes the count to SHARED_TOY_RECEIVED for that level.
        bundle5 = (options.missing_toy_bundle_size.value == 5)
        for toy_item in MISSING_TOY_ITEMS:
            if bundle5:
                # One item grants all 5 of the level's toys. The 40 toy-item
                # slots this frees up are taken up by filler in the balance step.
                items_to_add.append(self._make_item(TOY_BUNDLE_NAME[toy_item]))
            else:
                for _ in range(5):
                    items_to_add.append(self._make_item(toy_item))

        # ── PIZZA PLANET TOKENS ───────────────────────────────
        # Deferred to the balance step: the requested pool size is capped to the
        # number of locations that actually remain after every other required
        # item is placed, so a high token request with low (few-location) settings
        # can't overflow the pool (which previously silently truncated the count).
        token_count_requested = options.pizza_planet_token_pool.value

        # ── FINAL SHOWDOWN TICKETS ────────────────────────────
        # Not added to the randomized pool: in open mode they are hard-coded as
        # locked items on each non-final boss's Reward 1 (placed in
        # create_regions). In linear mode tickets aren't items — gates are
        # token-based.

        # ── LEVEL UNLOCKS (Open Mode only) ───────────────────
        if self._is_open_mode():
            starting = set(self._starting_levels)
            # The Final Showdown Unlock item only matters when the goal includes
            # the "level unlock" condition; otherwise the Prospector is gated by
            # tokens/bosses (in both logic and game), so the item would be dead.
            goal_needs_unlock = options.goal_conditions.value in (2, 4, 5, 6)
            for level_unlock in LEVEL_UNLOCK_ITEMS:
                if level_unlock == "Final Showdown Unlock":
                    if not goal_needs_unlock:
                        continue  # gated by tokens/bosses, not an item
                    level_name = "Prospector Showdown"
                else:
                    level_name = level_unlock.replace(" Unlock", "")
                if level_name in starting:
                    # Starting levels are pre-collected
                    self.multiworld.push_precollected(self._make_item(level_unlock))
                else:
                    items_to_add.append(self._make_item(level_unlock))

        # ── COIN BUNDLES (items: count uses the received bundle size) ──
        # Only the bundles that actually GATE something are progression; the rest
        # are useful (or filler when nothing gates on coins at all). Marking the
        # surplus down keeps the restrictive progression fill small, which is
        # what makes a 10-coin-level seed generate quickly.
        #
        # How many gate depends on what Hamm is doing:
        #   vanilla     ceil(50 / recv)                 — his one 50-coin toll
        #   shopsanity  ceil(sum(shop prices) / recv)   — the whole shop
        #   off         none; no amount of coins unlocks anything
        #
        # The shopsanity line is the one that bites if it is got wrong. A shop
        # slot can hold progression, and its access rule needs the bundles
        # covering every cheaper slot too, so if only the first few bundles were
        # progression the fill would place them late and the sweep would call the
        # expensive slots unreachable.
        if self._is_coinsanity():
            recv_size = options.coinsanity_received_bundle_size.value or 5
            hamm_shop = self._is_hamm_shop()
            hamm_vanilla = self._is_hamm_vanilla()
            coins_gate_something = hamm_shop or hamm_vanilla
            for level_name in COIN_LEVELS:
                num_bundles = self._num_received_bundles(level_name)
                total_coins = len(COIN_DATA.get(level_name, []))
                bundle_item_name = f"Coin Bundle - {level_name}"
                if hamm_shop:
                    prog_count = min(self._shop_prog_bundles(level_name), num_bundles)
                elif hamm_vanilla and total_coins >= 50:
                    prog_count = min(math.ceil(50 / recv_size), num_bundles)
                else:
                    prog_count = 0
                for i in range(num_bundles):
                    if i < prog_count:
                        cls = ItemClassification.progression
                    elif coins_gate_something:
                        cls = ItemClassification.useful
                    else:
                        cls = ItemClassification.filler
                    items_to_add.append(self._make_item(bundle_item_name, cls))

        # ── CHALLENGE: PROGRESSIVE BATTERY CAPACITY (3.1.0) ──
        # 4 raise the cap 3 -> 6 -> 9 -> 12 -> 14; Extra adds 17 and 20;
        # Rechargeable adds one past the last cap (invincibility). They take
        # filler slots in the balance step below.
        for _ in range(self._battery_capacity_items()):
            items_to_add.append(self._make_item("Progressive Battery Capacity"))

        # ── SOULS (3.4.0) ─────────────────────────────────────
        # One of each soul in the groups that are on, plus whatever the Final
        # Showdown needs on top (Woody / Jessie / the combined Stinky Pete).
        # Progression, except the ones nothing can need: the filler souls
        # (Woody unless the goal wants him, the Lawnmower, the Hula Hoop) and
        # Rex's when Rex isn't a check.
        self._soul_count = 0
        for soul_item in souls_in_pool(options):
            if soul_item in self._fs_need:
                cls = ItemClassification.progression
            elif SOUL_BY_ITEM[soul_item].filler:
                cls = ItemClassification.filler
            elif soul_item == "Soul of Rex" and not options.rexsanity.value:
                cls = ItemClassification.useful
            else:
                cls = None
            items_to_add.append(self._make_item(soul_item, cls))
            self._soul_count += 1

        # ── PRE-COLLECT MOVES IF NO MOVESANITY ───────────────
        if movesanity == 0:
            for move in MOVE_ITEMS:
                if move in ("Progressive Laser", "Progressive Spin"):
                    # Laser and spin are NOT randomized in this mode, so grant
                    # two levels: the game's own laser and spin, charging
                    # included (4.0.0: level 1 can't charge). Levels 3 and 4 are
                    # upgrades meant to be found through Movesanity / LITE
                    # Weapons; granting them here would rob those modes.
                    for _ in range(2):
                        self.multiworld.push_precollected(self._make_item(move))
                else:
                    self.multiworld.push_precollected(self._make_item(move))
        elif movesanity == 2:
            # LITE Weapons — pre-collect traversal moves
            for move in TRAVERSAL_MOVE_ITEMS:
                self.multiworld.push_precollected(self._make_item(move))
        elif movesanity == 3:
            # LITE Traversal — pre-collect weapon moves. Laser and spin aren't
            # randomized in this mode either, so grant two levels of each (the
            # game's own, charging included), as with Movesanity off.
            for move in WEAPON_MOVE_ITEMS:
                if move in ("Progressive Laser", "Progressive Spin"):
                    for _ in range(2):
                        self.multiworld.push_precollected(self._make_item(move))
                else:
                    self.multiworld.push_precollected(self._make_item(move))

        # ── BALANCE: TOKENS (capped) then FILLER/TRAPS ────────
        # Count available (unfilled, non-event) locations. Locations that already
        # hold a locked item (e.g. the hard-coded Final Showdown Tickets on boss
        # Reward 1 slots, and the Victory goal) must be excluded.
        loc_count = len([l for l in self.multiworld.get_locations(self.player)
                         if not l.is_event and l.item is None])
        item_count = len(items_to_add)
        free_slots = loc_count - item_count

        # GUARD: the required items (coin-bundle items, level unlocks, moves,
        # missing parts, etc.) must fit in the available check locations. The
        # classic way to violate this is a lopsided Coinsanity config — e.g.
        # CHECKS bundle size = ALL (one check per level) but RECEIVED bundle size
        # = 1 (one coin ITEM per coin): that produces hundreds of coin-bundle
        # items but only ~10 coin-bundle check locations to hold them, so the
        # required items can't fit and Fill would die with an opaque error. Fail
        # early here with an actionable message instead.
        if free_slots < 0:
            over = -free_slots
            hint = ""
            if self._is_coinsanity():
                cb = self._checks_bundle_size()
                rb = self._received_bundle_size()
                total_check_bundles = sum(self._num_check_bundles(l) for l in COIN_LEVELS)
                total_recv_bundles = sum(self._num_received_bundles(l) for l in COIN_LEVELS)
                if total_recv_bundles > total_check_bundles:
                    hint = (
                        f" This looks like a lopsided Coinsanity setup: your "
                        f"'received' bundle size ({'1 coin' if rb<=0 else rb}) produces "
                        f"{total_recv_bundles} coin-bundle ITEMS, but your 'checks' "
                        f"bundle size ({'ALL' if cb==0 else cb}) only creates "
                        f"{total_check_bundles} coin-bundle CHECK location(s) to hold "
                        f"them. Make the checks bundle size smaller (more check "
                        f"locations) and/or the received bundle size larger (fewer "
                        f"items), or enable more sanities to add locations."
                    )
            if getattr(self, "_soul_count", 0):
                hint += (f" Souls take {self._soul_count} of those items: turning "
                         f"some soul groups off, or more sanities on, makes room.")
            raise OptionError(
                f"[Toy Story 2] Player {self.player} "
                f"('{self.multiworld.get_player_name(self.player)}'): the selected "
                f"settings require {item_count} item(s) but only {loc_count} check "
                f"location(s) exist — {over} too many to place.{hint}"
            )

        # Ensure the token pool can actually satisfy whatever token gates are
        # active: if the player set a pool lower than a gate they need, force the
        # pool UP to the highest required gate (otherwise the goal/area would be
        # unreachable). Gates depend on mode and goal.
        required_tokens = 0
        if self._is_open_mode():
            goal = options.goal_conditions.value
            # Goals 0,3,4,6 involve Pizza Planet Tokens for the final showdown.
            if goal in (0, 3, 4, 6):
                required_tokens = max(required_tokens,
                                      options.final_showdown_token_gate.value)
        else:
            # Linear mode gates each area behind a token count.
            required_tokens = max(
                options.bombs_away_token_gate.value,
                options.slime_time_token_gate.value,
                options.toy_barn_encounter_token_gate.value,
                options.evil_emperor_zurg_token_gate.value,
                options.linear_final_showdown_token_gate.value,
            )
        # 4.0.0 (#43): gates that ask for more tokens than there are locations
        # to hold them (leaving room for one filler) are LOWERED to fit, as the
        # option text says, with a warning -- so one player's settings no longer
        # stop the whole multiworld from generating. The options themselves are
        # changed, so the rules, the client (slot_data) and the tracker all see
        # the lowered gate. Only when not even one token fits does it still fail.
        room = free_slots - 1
        if required_tokens > room >= 1:
            gate_opts = ([options.final_showdown_token_gate] if self._is_open_mode() else
                         [options.bombs_away_token_gate, options.slime_time_token_gate,
                          options.toy_barn_encounter_token_gate,
                          options.evil_emperor_zurg_token_gate,
                          options.linear_final_showdown_token_gate])
            lowered = []
            for opt in gate_opts:
                if opt.value > room:
                    lowered.append(f"{opt.display_name} {opt.value} -> {room}")
                    opt.value = room
            logging.warning(
                f"[Toy Story 2] Player {self.player} "
                f"('{self.multiworld.get_player_name(self.player)}'): only {room} "
                f"check location(s) can hold Pizza Planet Tokens, so token gates "
                f"were lowered to fit: {', '.join(lowered)}.")
            required_tokens = room
        token_count_requested = max(token_count_requested, required_tokens)

        # If not even one token fits, the seed can't be made winnable: fail
        # with a clear, helpful message.
        if required_tokens > free_slots - 1:
            # Say WHICH setting ate the space, not just that it is gone. The
            # usual culprit is coins: Coin Bundle items and coin check locations
            # are produced by two different settings, and when the item side wins
            # the surplus comes straight out of the pool everything else shares.
            # "Enable more sanities" is useless advice to someone who already has
            # them all on, which is exactly the player most likely to hit this.
            hint = ""
            if self._is_coinsanity():
                recv = self._received_bundle_size() or 5
                coin_items = sum(self._num_received_bundles(l) for l in COIN_LEVELS)
                if self._checks_bundle_size() == 1:
                    coin_locs = sum(len(COIN_DATA.get(l, [])) for l in COIN_LEVELS)
                else:
                    coin_locs = sum(self._num_check_bundles(l) for l in COIN_LEVELS)
                surplus = coin_items - coin_locs
                if surplus > 0:
                    hint = (
                        f" Coins are what used the space: your received bundle "
                        f"size ({recv}) produces {coin_items} Coin Bundle items, "
                        f"but the coins themselves only provide {coin_locs} check "
                        f"location(s) — a surplus of {surplus} that has to go "
                        f"somewhere else."
                    )
                    if options.coin_total_per_level.value == 1:
                        vanilla = sum(
                            math.ceil(min(len(COIN_DATA.get(l, [])), COIN_ECONOMY_CAP) / recv)
                            for l in COIN_LEVELS)
                        hint += (
                            f" Coin Total Per Level is set to Uniform 99, which is "
                            f"most of that: at Vanilla the same settings would make "
                            f"{vanilla} Coin Bundle items instead of {coin_items}."
                        )
                    hint += (
                        f" Raising the received bundle size is the biggest single "
                        f"fix — at {recv * 5 if recv < 25 else 25} it would be "
                        f"roughly a fifth of the items for the same coins."
                    )
            if getattr(self, "_soul_count", 0):
                hint += (f" Souls take {self._soul_count} of the item slots: "
                         f"turning some soul groups off makes room.")
            raise OptionError(
                f"[Toy Story 2] Player {self.player} "
                f"('{self.multiworld.get_player_name(self.player)}'): the "
                f"selected token gates require {required_tokens} Pizza Planet "
                f"Tokens, but only {max(0, free_slots - 1)} check location(s) are "
                f"available to hold them (need 1 spare for filler).{hint} "
                f"Otherwise: enable more sanities to add check locations, lower "
                f"your token gates, or both."
            )

        # Place as many Pizza Planet Tokens as requested, but never more than the
        # free slots remaining (so high token requests with few-location settings
        # don't overflow). Tokens take priority over filler.
        token_count = max(0, min(token_count_requested, free_slots - 1))
        if token_count < token_count_requested:
            logging.warning(
                f"[Toy Story 2] Player {self.player}: requested "
                f"{token_count_requested} Pizza Planet Tokens but only "
                f"{token_count} fit the available locations; capped to fit."
            )
        # Only the tokens the goal/gates actually REQUIRE need to be
        # progression (reachable-placed). Marking the surplus as `useful`
        # keeps them out of the restrictive progression fill, so movement
        # unlocks (Double Jump, Ledge Grab, lasers, etc.) aren't crowded out
        # of the few early locations and stranded — which otherwise causes a
        # FillError under aggressive token pools + movesanity. This mirrors
        # the coin-bundle progression-vs-useful split above.
        # What actually went in the pool (after the gate raise and the cap), so
        # slot_data reports the real number rather than the yaml request -- with
        # the 3.0.0 minimum of 1 a request below the gates is now a normal thing.
        self._token_count = token_count
        prog_tokens = min(required_tokens, token_count)
        for i in range(token_count):
            cls = (ItemClassification.progression if i < prog_tokens
                   else ItemClassification.useful)
            items_to_add.append(self._make_item("Pizza Planet Token", cls))

        # Fill any remaining slots with filler/traps.
        item_count = len(items_to_add)
        filler_needed = max(0, loc_count - item_count)

        # Local Filler: rather than constraining the shared pool via local_items
        # (which overflows when this slot has far more checks than its co-op
        # partners — its own progression crowds its world and leaves fewer open
        # spots than it has filler, which is then forbidden from leaving), we
        # RESERVE the spots up front. Dynamic filler items (not traps) are locked
        # into this slot's own open locations before the main fill, so progression
        # fill works around them and item/location counts stay exactly balanced.
        # Traps always travel to the multiworld normally.
        local_filler_on = False
        try:
            local_filler_on = bool(self.options.local_filler)
        except Exception:
            local_filler_on = False

        pending_local: List[ToyStory2Item] = []
        for _ in range(filler_needed):
            name = self._get_filler_or_trap()
            if local_filler_on and name in FILLER_ITEMS:
                pending_local.append(self._make_item(name))
            else:
                items_to_add.append(self._make_item(name))

        # Placed in pre_fill, once the rules exist, so they can be kept out of
        # the locations the first moves need (see pre_fill). Until then they are
        # held here, outside the pool.
        self._pending_local_filler = pending_local

        # Submit all items
        self.multiworld.itempool += items_to_add

    # ── SET RULES ─────────────────────────────────────────────

    def set_rules(self) -> None:
        set_rules(self)

        # Apply level access rules to region entrances
        for level_name in ALL_LEVELS:
            entrance = self.multiworld.get_entrance(f"To {level_name}", self.player)
            entrance.access_rule = lambda state, lv=level_name: \
                can_access_level(state, self.player, lv, self)

        # The Final Showdown entrance asks whether OTHER regions' locations are
        # reachable (open mode: boss rewards for a bosses goal; both modes:
        # missions, for per-category Star Command Missions). Tell AP, so it
        # re-checks the entrance when those regions open rather than on the next
        # item.
        fs = self.multiworld.get_entrance("To Prospector Showdown", self.player)
        watch = set()
        if self._is_open_mode():
            watch |= {"Bombs Away!", "Slime Time", "Toy Barn Encounter", "The Evil Emperor Zurg"}
        if self._mission_required and "combined" not in self._mission_required:
            watch |= {m.level for m in self._missions}
        if watch:
            for lv in sorted(watch):
                self.multiworld.register_indirect_condition(
                    self.multiworld.get_region(lv, self.player), fs)

    # ── PRE FILL: OPEN UP THE START ───────────────────────────

    # Below this many open locations reachable from the start, the main fill
    # risks running out of room at the very end (3.1.1).
    START_AREA_TARGET = 16

    def _seed_starting_area(self) -> None:
        """Make sure the fill has room to start (3.1.1 fix).

        With Movesanity on and one starting level, as few as 2 locations can be
        reached before Buzz has any moves, against 100+ progression items. AP's
        fill places items in random order, so those few spots often went to
        items that open nothing (a token, a missing toy) and the last items had
        nowhere left to go: "No more spots to place 1 items."

        So, before the main fill: while fewer than START_AREA_TARGET open
        locations are reachable, take one of this slot's progression items that
        opens up more of the game from here -- picked at random, weighted by how
        much it opens -- and put it in one of the reachable spots. Usually one
        or two items. Seeds whose start is already roomy are untouched."""
        try:
            from BaseClasses import CollectionState
            mw, player = self.multiworld, self.player
            own_open = [l for l in mw.get_locations(player)
                        if l.address is not None and l.item is None and not l.locked]
            state = CollectionState(mw)
            for _ in range(6):
                reach = [l for l in own_open if l.item is None and l.can_reach(state)]
                if len(reach) >= self.START_AREA_TARGET or not reach:
                    return
                pool = [i for i in mw.itempool if i.player == player and i.advancement
                        and i.name != MISSION_STAR]
                gains = {}
                for name in sorted({i.name for i in pool}):
                    st = state.copy() if hasattr(state, "copy") else None
                    if st is None:
                        st = CollectionState(mw)
                        for it in getattr(self, "_start_seeded", []):
                            st.collect(it)
                    st.collect(self._make_item(name))
                    n = sum(1 for l in own_open if l.item is None and l.can_reach(st))
                    if n > len(reach):
                        gains[name] = n - len(reach)
                if not gains:
                    return
                names = sorted(gains)
                pick = self.random.choices(names, weights=[gains[n] for n in names])[0]
                item = next(i for i in pool if i.name == pick)
                mw.itempool.remove(item)
                spot = self.random.choice(reach)
                spot.place_locked_item(item)
                state.collect(item)
                self._start_seeded = getattr(self, "_start_seeded", []) + [item]
        except Exception:
            return

    # ── PRE FILL: LOCAL FILLER ────────────────────────────────

    def pre_fill(self) -> None:
        """Lock Local Filler into this slot's own LATE locations.

        3.1.0 fix. Local Filler used to be locked at create_items into random
        open locations. With Movesanity on and one starting level only a handful
        of locations can be reached with no items at all, and the first moves
        MUST go there -- when filler landed on them (it often did), the fill had
        nowhere to start and failed: sometimes 1 item short, sometimes all of
        them. The rules exist by now, so the filler skips every location that is
        reachable with nothing, or with any one of this slot's progression items.
        If that leaves too few, the rest go into the shared pool as normal
        filler, which is what Local Filler always fell back to."""
        self._seed_starting_area()
        pending = list(getattr(self, "_pending_local_filler", None) or [])
        self._pending_local_filler = []
        if not pending:
            return
        try:
            from BaseClasses import CollectionState
            own_open = [l for l in self.multiworld.get_locations(self.player)
                        if l.address is not None and l.item is None and not l.locked]
            base = CollectionState(self.multiworld)
            early = {l for l in own_open if l.can_reach(base)}
            prog_names = {i.name for i in self.multiworld.itempool
                          if i.player == self.player and i.advancement}
            for name in sorted(prog_names):
                st = CollectionState(self.multiworld)
                st.collect(self._make_item(name))
                early |= {l for l in own_open if l not in early and l.can_reach(st)}
            late = [l for l in own_open if l not in early]
            self.random.shuffle(late)
            for it in pending:
                if late:
                    late.pop().place_locked_item(it)
                else:
                    self.multiworld.itempool.append(it)
        except Exception:
            placed = {id(it) for it in pending if getattr(it, "location", None) is not None}
            self.multiworld.itempool.extend(it for it in pending if id(it) not in placed)

    # ── FILLER ────────────────────────────────────────────────

    def get_filler_item_name(self) -> str:
        return self._get_filler_or_trap()

    # ── SPOILER ───────────────────────────────────────────────

    def write_spoiler(self, spoiler_handle) -> None:
        """Put the shop's prices in the log.

        They are rolled from the seed's own RNG and appear nowhere else, so
        without this the only way to find out what a slot costs is to stand in
        front of Hamm. That made the first real shop bug -- a slot bought out of
        order stranding the rest -- impossible to reconstruct from the log
        afterwards, which is reason enough to print them."""
        if not self._is_hamm_shop():
            return
        name = self.multiworld.get_player_name(self.player)
        spoiler_handle.write(f"\n\nHamm's Shop prices ('{name}'):\n")
        spoiler_handle.write("Prices are THRESHOLDS -- the coins you must be "
                             "holding. Hamm never takes them.\n")
        for level in COIN_LEVELS:
            prices = self._shop_prices(level)
            if not prices:
                continue
            joined = ", ".join(f"Slot {i}: {p}" for i, p in enumerate(prices, 1))
            spoiler_handle.write(
                f"  {level} (of {self._coin_total(level)} coins): {joined}\n")

    # ── SLOT DATA ─────────────────────────────────────────────

    def _battery_capacity_items(self) -> int:
        """How many Progressive Battery Capacity items this seed has (0 = off)."""
        o = self.options
        if not o.progressive_battery_capacity.value:
            return 0
        n = 4 + (2 if o.extra_battery_capacity.value else 0)
        return n + (1 if o.rechargeable_battery_capacity.value else 0)

    def fill_slot_data(self) -> dict:
        options = self.options
        return {
            # Game
            "game_mode":                        options.game_mode.value,
            "skips":                            options.skips.value,
            # Pizza Planet Tokens
            "pizza_planet_token_pool":          getattr(self, "_token_count",
                                                        options.pizza_planet_token_pool.value),
            # Open Mode
            "starting_levels":                  getattr(self, "_starting_levels", []),
            "omit_airport_infiltration":        options.omit_airport_infiltration.value,
            "omit_elevator_hop":                options.omit_elevator_hop.value,
            "goal_conditions":                  options.goal_conditions.value,
            "final_showdown_token_gate":        options.final_showdown_token_gate.value,
            "defeated_bosses_required":         options.defeated_bosses_required.value,
            # Linear Mode
            "bombs_away_token_gate":            options.bombs_away_token_gate.value,
            "slime_time_token_gate":            options.slime_time_token_gate.value,
            "toy_barn_encounter_token_gate":    options.toy_barn_encounter_token_gate.value,
            "evil_emperor_zurg_token_gate":     options.evil_emperor_zurg_token_gate.value,
            "linear_final_showdown_token_gate": options.linear_final_showdown_token_gate.value,
            # Sanity
            "movesanity":                       options.movesanity.value,
            "coinsanity":                       options.coinsanity.value,
            "coinsanity_checks_bundle_size":    options.coinsanity_checks_bundle_size.value,
            "coinsanity_checks_all_coins":      options.coinsanity_checks_all_coins.value,
            "coinsanity_received_bundle_size":  options.coinsanity_received_bundle_size.value,
            "coin_total_per_level":             options.coin_total_per_level.value,
            # What each level is worth in coins, after the option above. The
            # client publishes this to the Lua, which clamps the spendable
            # counter to it -- without that, Uniform 99 would hand Elevator Hop
            # 99 coins and the connector would clamp them straight back to 63.
            "coin_totals":                      {
                lvl: self._coin_total(lvl) for lvl in COIN_LEVELS
            },
            "hamm_checks":                      options.hamm_checks.value,
            "hamm_shop_items":                  options.hamm_shop_items.value,
            "hamm_shop_price_pressure":         options.hamm_shop_price_pressure.value,
            "hamm_shop_price_spread":           options.hamm_shop_price_spread.value,
            "hamm_shop_hints":                  options.hamm_shop_hints.value,
            # The rolled prices themselves, so the client can publish them to the
            # Lua for the in-game page and Universal Tracker can restore them
            # instead of re-rolling a different shop. {} when the shop is off.
            "hamm_shop_prices":                 {
                lvl: list(vals) for lvl, vals in self._shop_price_map.items()
            },
            # Shopsanity with Coinsanity OFF makes physical coins a currency,
            # which they have never been before: a level that refills every time
            # you walk back into it puts every price within reach of a lap, and
            # the shop's thresholds stop meaning anything. The client owns that
            # wallet (collected-coin bitmask in DataStorage, pickups and enemy
            # drops suppressed once taken); this flag is what switches it on.
            "coin_wallet":                      1 if self._needs_coin_wallet() else 0,
            "missing_toy_bundle_size":          options.missing_toy_bundle_size.value,
            "missing_toy_reward_hint":          options.missing_toy_reward_hint.value,
            "potato_head_reward_hint":          options.potato_head_reward_hint.value,
            "lifesanity":                       options.lifesanity.value,
            "batterysanity":                    options.batterysanity.value,
            "green_laser_sanity":               options.green_laser_sanity.value,
            "rexsanity":                        options.rexsanity.value,
            # Hide 'n Seek (rexsanity 2): which of the level's five hiding spots
            # Rex is in, {level: 1-5}. {} otherwise.
            "rex_spots":                        dict(getattr(self, "_rex_spots", {}) or {}),
            "hint_block_sanity":                options.hint_block_sanity.value,
            # Souls (3.4.0)
            "npc_souls":                        options.npc_souls.value,
            "missing_toy_souls":                options.missing_toy_souls.value,
            "enemy_souls":                      options.enemy_souls.value,
            "lock_souls":                       options.lock_souls.value,
            "miniboss_souls":                   options.miniboss_souls.value,
            "boss_souls":                       options.boss_souls.value,
            "require_final_showdown_souls":     options.require_final_showdown_souls.value,
            "require_woody_jessie_souls":       options.require_woody_jessie_souls.value,
            # QOL
            "skip_cutscenes":                   options.skip_cutscenes.value,
            "quick_loads":                      options.quick_loads.value,
            "disc_launcher_fill_pockets":       options.disc_launcher_fill_pockets.value,
            "remembered_shortcuts":             options.remembered_shortcuts.value,
            "quieter_jump_scare":               options.quieter_jump_scare.value,
            "on_screen_item_feed":              options.on_screen_item_feed.value,
            "disable_falling_animation":        options.disable_falling_animation.value,
            "start_every_level_with_full_health": options.start_every_level_with_full_health.value,
            "never_game_over":                  options.never_game_over.value,
            "easier_battery_placement":         options.easier_battery_placement.value,
            # Music
            "music_randomizer_mode":            options.music_randomizer_mode.value,
            "oops_all_bangers_song":            options.oops_all_bangers_song.value,
            "skip_song":                        options.skip_song.value,
            "music_normal_map":                 self._build_music_normal_map(options),
            # Star Command Missions: the draw itself, and the stars the goal
            # needs ({category: n}, or {"combined": n}). [] / {} when off.
            # Each entry: [category, level, underlying check, star location,
            # 1 if it is a shop slot, star location's ID] -- the ID is for
            # PopTracker, which cannot look location names up.
            "missions":                         [m.to_slot() + [self.location_name_to_id[m.location]]
                                                 for m in self._missions],
            "mission_required":                 dict(self._mission_required),
            **{f"{c.key}_{suffix}": getattr(options, f"{c.key}_{suffix}").value
               for c in CATEGORIES
               for suffix in ("missions", "mission_pool", "missions_required")},
            "combine_mission_pools":            options.combine_mission_pools.value,
            "combined_mission_pool":            options.combined_mission_pool.value,
            "combined_missions_required":       options.combined_missions_required.value,
            # Death Link
            "death_link":                       options.death_link.value,
            # Challenge (3.1.0). Extra/Rechargeable are sent as 0 without
            # Progressive Battery Capacity, since they only work with it.
            "progressive_battery_capacity":     options.progressive_battery_capacity.value,
            "extra_battery_capacity":           int(bool(options.progressive_battery_capacity.value
                                                         and options.extra_battery_capacity.value)),
            "rechargeable_battery_capacity":    int(bool(options.progressive_battery_capacity.value
                                                         and options.rechargeable_battery_capacity.value)),
            "lives_carry_more_weight":          options.lives_carry_more_weight.value,
            "lives_carry_more_weight_spares_death_links": int(bool(
                options.lives_carry_more_weight.value
                and options.lives_carry_more_weight_spares_death_links.value)),
            # Debug (3.1.2)
            "turn_debug_off":                   options.turn_debug_off.value,
            # The tracker builds the client's seed-scoped coin record key from
            # this (3.1.2: per-coin pins in bundled Coinsanity).
            "seed_name":                        getattr(self.multiworld, "seed_name", ""),
            # Traps
            "filler_replaced_with_traps":       options.filler_replaced_with_traps.value,
            "cutscene_trap_weight":             options.cutscene_trap_weight.value,
            "narrow_vision_trap_weight":        options.narrow_vision_trap_weight.value,
            "damage_buzz_trap_weight":          options.damage_buzz_trap_weight.value,
            "freeze_buzz_trap_weight":          options.freeze_buzz_trap_weight.value,
            "invincible_enemies_trap_weight":   options.invincible_enemies_trap_weight.value,
        }

    # ── MUSIC RANDOMIZER (NORMAL MODE) ────────────────────────
    # Track ids 0-21 (see TRACK_NAMES in the Lua). Normal mode shuffles this
    # subset one-to-one; 17 (Game Over), 20 (Title Screen) and 21 (Level
    # Complete) are deliberately excluded and always map to themselves.
    MUSIC_NORMAL_POOL = (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10,
                         11, 12, 13, 14, 15, 16, 18, 19)
    MUSIC_TRACK_COUNT = 22

    def _build_music_normal_map(self, options) -> list:
        """Build the one-to-one 'normal' music mapping HERE at generation time,
        using this world's seeded RNG, and ship it in slot_data.

        Previously the Lua rolled this itself with math.random, which is never
        seeded -- so every script reload reshuffled and a player's music changed
        on any disconnect/reconnect. Generating it here makes it a property of
        the seed: identical on every reconnect, identical for anyone else
        looking at the same slot, and visible in the spoiler log.

        Returns a flat 22-entry list where index = the game's natural track id
        and the value = the track to play instead. Entries outside the shuffled
        pool are identity. Returns [] when normal mode isn't selected (chaos and
        oops-all-bangers don't use a map), so the client knows to skip it.
        """
        if options.music_randomizer_mode.value != 1:  # 1 == normal
            return []
        pool = list(self.MUSIC_NORMAL_POOL)
        # Derangement: no track may map to itself, matching the Lua's old
        # rejection loop. Re-roll until there are no fixed points.
        while True:
            shuffled = pool[:]
            self.random.shuffle(shuffled)
            if all(a != b for a, b in zip(pool, shuffled)):
                break
        mapping = list(range(self.MUSIC_TRACK_COUNT))  # identity baseline
        for orig, new in zip(pool, shuffled):
            mapping[orig] = new
        return mapping

    # ── UNIVERSAL TRACKER SUPPORT ─────────────────────────────
    def explain_rule(self, target_name: str, state):
        """Universal Tracker's /explain (3.2.2): the location's logic, base and
        the skip tiers this seed allows, each requirement green or red. Returns
        None for anything that isn't one of this seed's locations, so UT's own
        answer is used for regions and entrances. See explain.py."""
        from .explain import explain_rule
        try:
            return explain_rule(self, target_name, state)
        except Exception:
            import logging
            logging.getLogger("Client").exception("[TS2] /explain failed")
            return None

    def reconnect_found_entrances(self, found_key: str, data_storage_value) -> None:
        """Universal Tracker, from found_entrances_datastorage_key: the levels
        /hint_rex has been used on (3.2.2)."""
        from .explain import set_rex_hints
        set_rex_hints(self, data_storage_value)

    @staticmethod
    def interpret_slot_data(slot_data: dict) -> dict:
        """Universal Tracker hook. Returning the slot_data (truthy) tells UT to
        re-generate this world and hands the data back via re_gen_passthrough, so
        generate_early can restore the ACTUAL starting levels / options from the
        real seed instead of re-rolling them. Without this, UT re-rolls random
        starting levels and mis-reports which levels are accessible.

        3.2.0: also picks the map set for UT's map page. UT builds the page
        from the class's tracker_world AFTER calling this, once per connection,
        so pointing it at the Hide 'n Seek maps here (and back again for any
        other seed) is enough."""
        _ut_use_rex_hide_maps(isinstance(slot_data, dict) and slot_data.get("rexsanity") == 2)
        return slot_data


# Register the BizHawk client handler. This import must happen so the
# ToyStory2Client subclass of BizHawkClient is loaded and discoverable.
from . import ts2_client  # noqa: E402, F401
from . import pc_launcher  # noqa: E402, F401  (4.0.0: the PC version's helpers, looked up by ts2_client)