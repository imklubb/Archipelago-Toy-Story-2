"""
Toy Story 2: Buzz Lightyear to the Rescue - Archipelago BizHawk Client

ARCHITECTURE — two directions of data flow:

  GAME -> AP  (detection):  We MUST read game RAM to learn the player collected
              something in-level (coin counter, pickup ==5 flags, token byte,
              part-collected flags, boss screens, Rex dialog). The Lua writes
              these into our shared scratch addresses; the client reads them and
              sends LocationChecks. This is the only thing RAM reads are for.

  AP -> GAME  (projection): The AP server is the SOURCE OF TRUTH for what the
              player HAS (items_received) and what they have CHECKED
              (checked_locations). The client DERIVES the full state from those
              two and writes it to RAM authoritatively every frame, starting
              from zero — it never reads a value back from RAM and accumulates
              onto it. This makes boot garbage, stale values, and address
              collisions harmless: whatever is there gets overwritten with the
              correct value before the game reads it.

  Exception — DELIVERY QUEUES (traps, 1 Life, Extra Battery): these are pushed
              by the client and CONSUMED (decremented) by the Lua, so they can't
              be a pure projection. We track how many we've delivered in
              self._delivered (never read from RAM) and push only the new delta.
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import TYPE_CHECKING, Optional

from NetUtils import ClientStatus
from worlds._bizhawk.client import BizHawkClient
from worlds._bizhawk import read, write, guarded_write

if TYPE_CHECKING:
    from worlds._bizhawk.context import BizHawkClientContext

logger = logging.getLogger("Client")


def say_red(ctx, text: str) -> None:
    """Put a line in the client log in red.

    logger.error does NOT do this. The client escapes markup in ordinary logger
    calls, so a level only decides the prefix and the file log -- Kivy colour
    tags in the message are shown literally or stripped. What the client DOES
    colour is print_json, which is the same path the server's own messages use,
    so a warning goes through there as one coloured part per line.

    Falls back to the logger if that path is unavailable, because a warning that
    does not appear at all is far worse than one that is not red.

    (Borrowed from the Taz: Wanted client's _say_red, which learned this first.)
    """
    try:
        parts = []
        for i, chunk in enumerate(text.split("\n")):
            if i:
                parts.append({"text": "\n"})
            parts.append({"type": "color", "color": "red", "text": chunk})
        ctx.on_print_json({"data": parts})
        return
    except Exception:
        pass
    logger.error(text)

# ============================================================
# GAME IDENTITY
# ============================================================
# PS1 game header bytes at ROM address 0x9C50 - "SLUS-00893" etc
# We validate by checking a known memory signature instead
GAME_NAME_ADDR    = (0x0A16A4, 4, "MainRAM")   # Should be 0x54532032 ("TS2\x00") in our shared area
VALIDATE_ADDR     = (0x1FFFD0, 1, "MainRAM")    # We write 0xAB here on init to confirm shared mem
SHARED_CONN_GEN   = (0x1FE96A, 1, "MainRAM")    # bumped each connect; Lua clears session state on change

# ============================================================
# SHARED MEMORY MAP
# ============================================================
# All addresses in MainRAM domain

# Core settings (written by client on connect)
SHARED_GAME_MODE           = (0x1FFFD1, 1, "MainRAM")  # 0=Open, 1=Linear
SHARED_BUNDLE_SIZE         = (0x1FFFD3, 1, "MainRAM")  # coin CHECKS bundle size
SHARED_RECV_BUNDLE_SIZE    = (0x1FFFD4, 1, "MainRAM")  # coin RECEIVED bundle size
SHARED_TOKEN_POOL          = (0x1FFFD5, 1, "MainRAM")  # total tokens in pool
SHARED_TICKETS_REQUIRED    = (0x1FFFD7, 1, "MainRAM")  # Prospector ticket gate (Open)

# Gates (Linear mode token thresholds)
SHARED_GATE_BOMBS_AWAY     = (0x1FFFD9, 1, "MainRAM")
SHARED_GATE_SLIME_TIME     = (0x1FFFDB, 1, "MainRAM")
SHARED_GATE_TOY_BARN       = (0x1FFFDD, 1, "MainRAM")
SHARED_GATE_ZURG           = (0x1FFFDF, 1, "MainRAM")
SHARED_GATE_PROSPECTOR     = (0x1FFFE1, 1, "MainRAM")

# Player state (read by client to check progress / written by client for received items)
SHARED_TOKENS_RECEIVED     = (0x1FFFE3, 1, "MainRAM")
SHARED_LEVEL_UNLOCKS_LOW   = (0x1FFFE5, 1, "MainRAM")  # bitmask levels 7-14
SHARED_LEVEL_UNLOCKS_HIGH  = (0x1FFFE7, 1, "MainRAM")  # bitmask levels 15-21
SHARED_TICKETS_RECEIVED    = (0x1FFFE9, 1, "MainRAM")
SHARED_LASER_LEVEL         = (0x1FFFEB, 1, "MainRAM")  # 0-4 (4.0.0: 1 = no charge)
SHARED_SPIN_LEVEL          = (0x1FFFEC, 1, "MainRAM")  # 0-4 (Progressive Spin)
SHARED_MOVE_UNLOCKS_LOW    = (0x1FFFED, 1, "MainRAM")  # bitmask bits 0-7
SHARED_MOVE_UNLOCKS_HIGH   = (0x1FFFEF, 1, "MainRAM")  # bit 0 = rope
SHARED_BOSS_DEFEATS        = (0x1FFFF2, 1, "MainRAM")  # bitmask

# Coinsanity DETECTION (Lua writes how many bundles collected in-level; client reads)
# Relocated to our clean scratch area (0x1FE971-0x1FE97A); the old 0x1FFFxx
# addresses sat in the game's high stack/system RAM and read garbage, firing
# every bundle on level entry.
SHARED_COINS_ANDYS_HOUSE        = (0x1FE971, 1, "MainRAM")
SHARED_COINS_NEIGHBORHOOD       = (0x1FE972, 1, "MainRAM")
SHARED_COINS_CONSTRUCTION       = (0x1FE973, 1, "MainRAM")
SHARED_COINS_ALLEYS             = (0x1FE974, 1, "MainRAM")
SHARED_COINS_TOY_BARN           = (0x1FE975, 1, "MainRAM")
SHARED_COINS_SPACE_LAND         = (0x1FE976, 1, "MainRAM")
SHARED_COINS_ELEVATOR           = (0x1FE977, 1, "MainRAM")
SHARED_COINS_PENTHOUSE          = (0x1FE978, 1, "MainRAM")
SHARED_COINS_AIRPORT            = (0x1FE979, 1, "MainRAM")
SHARED_COINS_TARMAC             = (0x1FE97A, 1, "MainRAM")

# Coin bundle ITEMS received (client writes count; Lua reads to grant coins to
# spend). These are SEPARATE from the coinsanity detection counters above so the
# two never feed back into each other.
SHARED_COIN_ITEM_ANDYS_HOUSE    = (0x1FE9E6, 1, "MainRAM")
SHARED_COIN_ITEM_NEIGHBORHOOD   = (0x1FE9E7, 1, "MainRAM")
SHARED_COIN_ITEM_CONSTRUCTION   = (0x1FE9E8, 1, "MainRAM")
SHARED_COIN_ITEM_ALLEYS         = (0x1FE9E9, 1, "MainRAM")
SHARED_COIN_ITEM_TOY_BARN       = (0x1FE9EA, 1, "MainRAM")
SHARED_COIN_ITEM_SPACE_LAND     = (0x1FE9EB, 1, "MainRAM")
SHARED_COIN_ITEM_ELEVATOR       = (0x1FE9EC, 1, "MainRAM")
SHARED_COIN_ITEM_PENTHOUSE      = (0x1FE9ED, 1, "MainRAM")
SHARED_COIN_ITEM_AIRPORT        = (0x1FE9EE, 1, "MainRAM")
SHARED_COIN_ITEM_TARMAC         = (0x1FE9EF, 1, "MainRAM")

# Hamm "50 Coins" check DONE per coin level (client writes 1 when that level's
# "Hamm's 50 Coins Token" location is in checked_locations). The Lua reads this to
# suppress the in-game "give Hamm 50 coins" prompt on revisits. Authoritative from
# checked_locations, so it persists across reconnects. Keyed by IN-GAME level id
# (the value the Lua reads from A.LEVEL), one byte each in the free 0x1FF96x region.
SHARED_HAMM_DONE = {
    1:  (0x1FE960, 1, "MainRAM"),   # Andy's House
    2:  (0x1FE961, 1, "MainRAM"),   # Andy's Neighborhood
    4:  (0x1FE962, 1, "MainRAM"),   # Construction Yard
    5:  (0x1FE963, 1, "MainRAM"),   # Alleys and Gullies
    7:  (0x1FE964, 1, "MainRAM"),   # Al's Toy Barn
    8:  (0x1FE965, 1, "MainRAM"),   # Al's Space Land
    10: (0x1FE966, 1, "MainRAM"),   # Elevator Hop
    11: (0x1FE967, 1, "MainRAM"),   # Al's Penthouse
    13: (0x1FE968, 1, "MainRAM"),   # Airport Infiltration
    14: (0x1FE969, 1, "MainRAM"),   # Tarmac Trouble
}
# Map in-game level id -> that level's Hamm location name (for checked_locations).
HAMM_LOC_BY_LEVEL = {
    1:  "Andy's House - Hamm's 50 Coins Token",
    2:  "Andy's Neighborhood - Hamm's 50 Coins Token",
    4:  "Construction Yard - Hamm's 50 Coins Token",
    5:  "Alleys and Gullies - Hamm's 50 Coins Token",
    7:  "Al's Toy Barn - Hamm's 50 Coins Token",
    8:  "Al's Space Land - Hamm's 50 Coins Token",
    10: "Elevator Hop - Hamm's 50 Coins Token",
    11: "Al's Penthouse - Hamm's 50 Coins Token",
    13: "Airport Infiltration - Hamm's 50 Coins Token",
    14: "Tarmac Trouble - Hamm's 50 Coins Token",
}

# ── HAMM'S SHOP (Hamm Checks == Shopsanity) ─────────────────────────────────
# Generation rolls every price and the client publishes them; the Lua renders
# what it is given and reports purchases back. Nothing about the shop is decided
# at runtime, because prices have to be identical on every reconnect AND
# identical to what AP's logic believed when it placed the items.
#
# Two masks, not one. SHOP_BOUGHT is the Lua's (purchases made this session, so
# the check sends immediately); SHOP_SOLD is ours (from checked_locations, so it
# survives a reconnect). If they shared a byte, our authoritative rewrite would
# erase a purchase in the window before the server confirmed it — the same
# mistake the hint mask/seed split already exists to avoid.
SHOP_MODE_ADDR                  = (0x1FE8AA, 1, "MainRAM")   # 0xB0 + mode
SHOP_ITEMS_ADDR                 = (0x1FE8AB, 1, "MainRAM")   # slots per level
# free: 0x1FE8AC - 0x1FE8AE  (was the shop refusal channel, removed in 2.3.0 --
#   with threshold prices and automatic claiming there is nothing to refuse)
# The level-lock failsafe, lua -> client. A sequence byte, so being thrown out of
# the same level twice reads as two ejects rather than one.
EJECT_SEQ_ADDR                  = (0x1FE952, 1, "MainRAM")
# The level RESULT byte. 5 is the game's own "the player wants to leave", safe in
# every level type; the Lua writes the same value for the same reason.
LEVEL_RESULT_ADDR               = (0x0A136E, 1, "MainRAM")
EJECT_LVL_ADDR                  = (0x1FE953, 1, "MainRAM")

# Said to a player the connector has just thrown out of a level they had not
# unlocked. The first line is the one that matters; the rest is an old copypasta
# Caleb wanted in, and getting here at all takes deliberate effort.
# What to call a level when throwing someone out of it. Only differs from the AP
# location naming where the in-game name is the one the player would recognise.
EJECT_LEVEL_NAMES = {15: "Final Showdown"}

# Ticks the same locked level must be seen before the client acts on it. The
# unlock bytes sit in shared memory the game corrupts during a load, so a single
# bad read must not throw anyone out of a level they own.
LEVEL_LOCK_CONFIRM_TICKS = 3

# ...and ticks before it tries AGAIN on the same visit. The write should take the
# first time; this is only so a write that landed on a frame the game ignored is
# retried instead of the byte being hammered every tick for as long as the player
# stands there. The message is said once per visit either way.
LEVEL_LOCK_RETRY_TICKS = 60

# Ticks after a (re)connection before the client will eject anybody. The unlock
# mask is derived from received items, and on the very first watcher ticks the
# item sync may not have arrived -- which in LINEAR mode reads as "area 0", a mask
# that is both wrong and perfectly stable. Holding a check back during that window
# costs nothing (it is re-offered); ejecting costs the player their level.
LEVEL_LOCK_SETTLE_TICKS = 180

# Buzz's position. Writing the exit value while the level is still loading does
# nothing at all -- the game is not yet in a state that can honour it -- so the
# client waits for Buzz to actually move, the same thing the Lua's buzz_moved
# does. Two bytes, read together with the level id.
BUZZ_X_ADDR = (0x0B2188, 1, "MainRAM")
BUZZ_Y_ADDR = (0x0B2189, 1, "MainRAM")
# Ticks on which Buzz's position CHANGED before we call it real movement. More
# than one, because these bytes hold garbage during a load and can flicker.
LEVEL_LOCK_MOVE_TICKS = 4

EJECT_SERMON = (
    "You cheated not only the game, but yourself.",
    "You didn't grow.",
    "You didn't improve.",
    "You took a shortcut and gained nothing.",
    "You experienced a hollow victory. Nothing was risked and nothing was gained.",
    "It's sad you don't know the difference.",
)
SHOP_HINT_LVL_ADDR              = (0x1FE8AF, 1, "MainRAM")   # lua -> client
SHOP_WALLET_BASE                = 0x1FE8B0   # 10 bytes, coins collected/level
SHOP_PRICES_BASE                = 0x1FE8BC   # 100 bytes, [li*10 + slot-1]
SHOP_BOUGHT_BASE                = 0x1FE920   # 20 bytes, u16 LE per level index
SHOP_SOLD_BASE                  = 0x1FE934   # 20 bytes, u16 LE per level index
SHOP_NAME_LVL_ADDR              = (0x1FEB20, 1, "MainRAM")   # level the names describe
SHOP_NAMES_BASE                 = 0x1FEB21   # 6 x 36 bytes, NUL padded
SHOP_NAME_W                     = 36

# ── MISSING TOY REWARD (2.3.1) ───────────────────────────────
# The character who wants five toys says what you will get for them, the same
# way Hamm's page does. One level's worth at a time, tagged with the level it
# describes, exactly like the shop's name buffer -- the dialog only ever asks
# about the level the player is standing in.
#
# Carved out of the documented free tail of the shared block (0x1FEBF9-0x1FEC3F),
# immediately after the shop's names. 0x1FEC1F-0x1FEC3F is still free.
TOY_NAME_LVL_ADDR               = (0x1FEBF9, 1, "MainRAM")   # level the buffer describes
TOY_NAME_BASE                   = 0x1FEBFA                   # 36 bytes, "owner|item"
TOY_HINT_LVL_ADDR               = (0x1FEC1E, 1, "MainRAM")   # lua -> client: dialog opened here

# ── POTATO HEAD REWARD (3.0.0) ───────────────────────────────
# Potato Head says what he gives for his part, exactly like the missing toy
# owners. Its own buffer, because every Potato Head level also has a toy owner.
# Above the 2.3.0 top of the shared block, in the same probed free run.
POTATO_NAME_LVL_ADDR            = (0x1FEC40, 1, "MainRAM")   # level the buffer describes
POTATO_NAME_BASE                = 0x1FEC41                   # 36 bytes, "owner|item"
POTATO_HINT_LVL_ADDR            = (0x1FEC65, 1, "MainRAM")   # lua -> client: offer shown here
POTATO_LOC_BY_LEVEL = {
    1:  "Andy's House - Give Potato Head His Ear",
    4:  "Construction Yard - Give Potato Head His Eye",
    7:  "Al's Toy Barn - Give Potato Head His Arm",
    10: "Elevator Hop - Give Potato Head His Foot",
    13: "Airport Infiltration - Give Potato Head His Mouth",
}

# Which shop slots READ AS a progressive item -- progression, or a trap, which
# claims to be one. One bit per slot, bit 0 = slot 1. Tagged by the same
# SHOP_NAME_LVL_ADDR the names are, and published in the same write, so the Lua
# can never pair one level's mask with another level's page.
#
# The page greens these names. Nothing else on it is ever green: a slot the
# player can afford was claimed before the page was drawn, so "affordable" had
# no way to show. Marking what is WORTH chasing is the useful thing that colour
# can say here -- and traps ride along with it, on purpose.
SHOP_PROG_MASK_ADDR             = (0x1FEC1F, 1, "MainRAM")
# Quick loads (2.3.2): the /speedup switch. Magic-tagged so boot garbage reads as
# "on" (the default) rather than as a stray "off": 0xC1 on, 0xC0 off.
QUICK_LOAD_ADDR                 = (0x1FEC20, 1, "MainRAM")
QUICK_LOAD_STORE                = "toystory2_quick_loads"   # persistent_store category
# Feature flags (3.0.0), client -> lua. High nibble 0xB tags a value the client
# wrote, so boot garbage reads as "no flags". bit0/bit1 = Easier Battery
# Placement (Alleys and Gullies / Andy's Neighborhood) -- the option's value is
# already that bit pattern.
FEATURE_ADDR                    = (0x1FEC21, 1, "MainRAM")
FEATURE_TAG                     = 0xB0
# Star Command Missions state (3.0.0), client -> lua, written every tick in both
# modes. 0xD0 tag | bit0 seed has missions | bit1 enough stars. The Lua keeps the
# LINEAR Final Showdown locked while bit0 is set and bit1 is not (in OPEN mode the
# missions are already part of the goal flag that opens it). The next byte is how
# many stars are still short, for the map label and popup.
MISSIONS_ADDR                   = (0x1FEC22, 1, "MainRAM")
MISSIONS_NEED_ADDR              = (0x1FEC23, 1, "MainRAM")
MISSIONS_TAG                    = 0xD0
# Level-live (3.0.0), lua -> client: the level id once the level has loaded and
# Buzz is in play (the Lua's buzz_moved), 0 otherwise. Enemy "seen alive"
# sightings during the client's settle guard are only trusted while this
# matches the level, so load-window garbage can never count as a live enemy.
LEVEL_LIVE_ADDR                 = (0x1FEC24, 1, "MainRAM")
# Challenge options (3.1.0), client -> lua, written every tick. Tag 0xA0 in the
# top three bits (so boot garbage reads as "all off") | bit0 Progressive Battery
# Capacity | bit1 Extra Battery Capacity | bit2 Rechargeable | bit3 Lives Carry
# More Weight | bit4 ...spares death links. The next byte is how many
# Progressive Battery Capacity items have been received.
CHALLENGE_ADDR                  = (0x1FEC25, 1, "MainRAM")
CHALLENGE_TAG                   = 0xA0
BATTERY_CAP_COUNT_ADDR          = (0x1FEC26, 1, "MainRAM")
# Debug log on/off (3.1.2), client -> lua, written every tick: 0xD0 on, 0xD1
# when the yaml has Turn Debug Off. The Lua holds its log lines until it sees
# this, so a debug-off seed never gets a file.
DEBUG_ADDR                      = (0x1FEC27, 1, "MainRAM")
DEBUG_TAG                       = 0xD0
# The seed's Quick Loads option is the starting state. A /speedup during a seed
# is remembered FOR THAT SEED (keyed by seed name + slot), so reconnecting doesn't
# undo the player's choice -- and it can never leak into a different seed.


def _quick_load_key(ctx) -> Optional[str]:
    seed = getattr(ctx, "seed_name", None)
    if not seed:
        return None
    return f"{seed}_{getattr(ctx, 'team', 0)}_{getattr(ctx, 'slot', 0)}"


def _quick_load_saved(ctx) -> Optional[bool]:
    key = _quick_load_key(ctx)
    if key is None:
        return None
    try:
        import Utils
        v = Utils.persistent_load().get(QUICK_LOAD_STORE, {}).get(key)
        return None if v is None else bool(v)
    except Exception:
        return None


def _quick_load_save(ctx, on: bool) -> None:
    key = _quick_load_key(ctx)
    if key is None:
        return
    try:
        import Utils
        Utils.persistent_store(QUICK_LOAD_STORE, key, bool(on))
    except Exception:
        pass


JUMP_SCARE_STORE = "toystory2_jump_scare"     # persistent_store category (3.3.0)
JUMP_SCARE_MODES = ("full", "quiet", "off")


def _jump_scare_saved(ctx) -> Optional[str]:
    key = _quick_load_key(ctx)
    if key is None:
        return None
    try:
        import Utils
        v = Utils.persistent_load().get(JUMP_SCARE_STORE, {}).get(key)
        return v if v in JUMP_SCARE_MODES else None
    except Exception:
        return None


def _jump_scare_save(ctx, mode: str) -> None:
    key = _quick_load_key(ctx)
    if key is None:
        return
    try:
        import Utils
        Utils.persistent_store(JUMP_SCARE_STORE, key, mode)
    except Exception:
        pass


def _cmd_jumpscare(self, mode: str = "") -> bool:
    """Change the Jump Scare Trap for this seed: full (loud), quiet, or off.
    "/jumpscare" on its own goes full -> quiet -> off -> full."""
    handler = getattr(self.ctx, "client_handler", None)
    if handler is None or not hasattr(handler, "jump_scare_mode"):
        self.output("Jump Scare: connect to BizHawk with Toy Story 2 loaded first.")
        return False
    arg = (mode or "").strip().lower()
    alias = {"on": "full", "loud": "full", "full": "full", "quiet": "quiet",
             "quieter": "quiet", "off": "off"}
    if arg == "":
        cur = handler.jump_scare_mode if handler.jump_scare_mode in JUMP_SCARE_MODES else "full"
        new = JUMP_SCARE_MODES[(JUMP_SCARE_MODES.index(cur) + 1) % len(JUMP_SCARE_MODES)]
    elif arg in alias:
        new = alias[arg]
    else:
        self.output("Usage: /jumpscare, or /jumpscare full / quiet / off")
        return False
    handler.jump_scare_mode = new
    _jump_scare_save(self.ctx, new)
    self.output({
        "full":  "Jump Scare is now FULL -- the face and three loud yells.",
        "quiet": "Jump Scare is now QUIET -- the face and one softer yell.",
        "off":   "Jump Scare is now OFF -- Jump Scare Traps do nothing.",
    }[new] + "  (/jumpscare to change)")
    return True


def _cmd_missions(self) -> bool:
    """List your Star Command Missions, level by level."""
    handler = getattr(self.ctx, "client_handler", None)
    if handler is None or not hasattr(handler, "missions_text") or not getattr(handler, "slot_data", None):
        self.output("Connect to the room first." if is_pc(self.ctx)
                    else "Connect to BizHawk with Toy Story 2 loaded first.")
        return False
    self.output(handler.missions_text(self.ctx, markup=False))
    return True


def _cmd_hint_rex(self, level: str = "") -> bool:
    """Rexsanity Hide 'n Seek: where Rex is hiding in a level, e.g.
    "/hint_rex Construction Yard" (or "/hint_rex CY"). Universal Tracker's
    /explain names the spot too once you've asked."""
    from .rex_spots import REX_SPOTS
    ctx = self.ctx
    handler = getattr(ctx, "client_handler", None)
    sd = getattr(handler, "slot_data", None) if handler is not None else None
    if not isinstance(sd, dict) or not sd or ctx.slot is None:
        self.output("Connect to the server with Toy Story 2 loaded first.")
        return False
    if sd.get("rexsanity", 0) != 2:
        self.output("Rex isn't hiding in this seed (Rexsanity isn't set to Hide 'n Seek).")
        return False
    arg = (level or "").strip()
    if not arg:
        self.output("Which level? e.g. /hint_rex Construction Yard. Levels: " + ", ".join(REX_SPOTS))
        return False
    from .explain import LEVEL_SHORT
    lvl = LEVEL_SHORT.get(arg.lower())
    if lvl is None:
        from Utils import get_intended_text
        lvl, usable, response = get_intended_text(arg, list(REX_SPOTS))
        if not usable:
            self.output(response)
            return False
    spot = rex_hint_spot(ctx, sd, lvl)
    if spot is None:
        self.output(f"No hiding spot is recorded for {lvl} in this seed.")
        return False
    n, area = spot
    self.output(f"Rex in {lvl} is hiding in Hiding Spot {n}: {area}.")
    return True


def rex_hint_spot(ctx, sd: dict, lvl: str):
    """(spot number, area) for Rex in a level, or None; and remember it for the
    seed, so Universal Tracker's /explain names the spot (UT watches this key:
    found_entrances_datastorage_key in __init__.py). /hint_rex and the pause
    menu's RANDOMIZER HINTS (4.0.0) both come here."""
    from .rex_spots import REX_SPOTS
    try:
        n = int((sd.get("rex_spots") or {}).get(lvl, 0))
    except (TypeError, ValueError):
        n = 0
    spots = REX_SPOTS.get(lvl, [])
    if not 0 < n <= len(spots):
        return None
    try:
        from Utils import async_start
        key = f"ts2_rex_hints_{ctx.team or 0}_{ctx.slot}"
        async_start(ctx.send_msgs([{"cmd": "Set", "key": key, "default": {}, "want_reply": False,
                                    "operations": [{"operation": "update", "value": {lvl: n}}]}]))
    except Exception:
        pass
    return n, spots[n - 1].area


def _cmd_explain(self, location: str = "") -> bool:
    """What a location needs. Comes with Universal Tracker: install it to use this."""
    self.output("/explain needs Universal Tracker. Install the Universal Tracker apworld "
                "and restart the Toy Story 2 client, and /explain will work here "
                "(it's also in Universal Tracker's own window).")
    return False


# In-game level id -> the level's name in the logic sheet (for /skipvideos).
SKIPVIDEO_LEVEL = {
    1: "Andy's House", 2: "Andy's Neighborhood", 3: "Slime Time", 4: "Construction Yard",
    5: "Alleys and Gullies", 6: "Bombs Away!", 7: "Al's Toy Barn", 8: "Al's Space Land",
    9: "Toy Barn Encounter", 10: "Elevator Hop", 11: "Al's Penthouse",
    12: "The Evil Emperor Zurg", 13: "Airport Infiltration", 14: "Tarmac Trouble",
    15: "Prospector Showdown",
}


def _send_parts(ctx, parts) -> None:
    """A line of JSON message parts to the client log only (clickable links
    work in the window; never passed through to the emulator's screen)."""
    try:
        from CommonClient import CommonContext
        CommonContext.on_print_json(ctx, {"data": parts})
    except Exception:
        logger.info("".join(p.get("text", "") for p in parts))


def _cmd_skipvideos(self, level: str = "") -> bool:
    """Videos of the skips: "/skipvideos" for the level you're in, "/skipvideos
    <level>" for another (e.g. "/skipvideos CY"), "/skipvideos refresh" to
    download the players' sheet again. Click a [video] to open it."""
    from . import skip_videos as SV
    from .logic_data import ALL_LOCATIONS
    from .rex_spots import REX_SPOTS, spot_location_key
    ctx = self.ctx
    SV.start()
    arg = (level or "").strip()
    if arg.lower() == "refresh":
        if not SV.configured():
            self.output(SV.status())
            return False
        if SV.refresh(lambda: logger.info("[TS2] Skip videos updated: " + SV.status())):
            self.output("Downloading the skip-video sheet again...")
        else:
            self.output("Already downloading. " + SV.status())
        return True
    if not SV.configured():
        self.output(SV.status())
        return False
    levels = sorted({l.level for l in ALL_LOCATIONS}, key=lambda n: list(SKIPVIDEO_LEVEL.values()).index(n)
                    if n in SKIPVIDEO_LEVEL.values() else 99)
    if arg:
        from .explain import LEVEL_SHORT
        want = LEVEL_SHORT.get(arg.lower(), arg)
        hits = [n for n in levels if n.lower() == want.lower()] or \
               [n for n in levels if n.lower().startswith(want.lower())]
        if len(hits) != 1:
            self.output("Which level? " + ", ".join(levels))
            return False
        target = hits[0]
    else:
        handler = getattr(ctx, "client_handler", None)
        target = SKIPVIDEO_LEVEL.get(getattr(handler, "_cur_level_id", None))
        if target is None:
            target = _pc_current_level(ctx)
    # base logic, then the skip tiers this seed's Skips setting allows (all
    # three before connecting)
    sd = getattr(getattr(ctx, "client_handler", None), "slot_data", None) or {}
    skips = int(sd.get("skips", 3)) if isinstance(sd, dict) and sd else 3
    tiers = ["Base"] + [t for i, t in enumerate(SV.SKIP_TIERS, 1) if skips >= i]

    def keys(lvl):
        # (rules key, what to call it, the row with the skip logic per tier)
        for l in ALL_LOCATIONS:
            if l.level == lvl:
                yield l.name, l.name, l
        for sp in REX_SPOTS.get(lvl, []):
            yield spot_location_key(lvl, sp.n), f"{lvl} - Talk to Rex - Hiding Spot {sp.n} ({sp.area})", sp

    if target is None:
        counts = []
        for lvl in levels:
            n = sum(1 for k, _, _ in keys(lvl) for t in tiers if SV.videos(k, t))
            if n:
                counts.append(f"{lvl} ({n})")
        self.output("Skip videos by level: " + (", ".join(counts) if counts else "none yet") +
                    '. "/skipvideos <level>" to list them.')
        return True
    shown = 0
    for key, label, row in keys(target):
        for t in tiers:
            if SV.videos(key, t):
                # a video for a tier with no skip logic (yet): say so
                extra = "" if t == "Base" or (getattr(row, t.lower(), "") or "").strip() else " (not in logic)"
                _send_parts(ctx, [{"type": "text", "text": f"{label} -- {t}{extra}:"}] + SV.key_parts(key, t))
                shown += 1
    if not shown:
        self.output(f"No skip videos for {target} yet ({', '.join(tiers)}).")
    return True


try:
    from MultiServer import mark_raw as _mark_raw
    _cmd_hint_rex = _mark_raw(_cmd_hint_rex)      # level names have spaces
    _cmd_explain = _mark_raw(_cmd_explain)
    _cmd_skipvideos = _mark_raw(_cmd_skipvideos)
except Exception:
    pass


# ── PC VERSION (4.0.0) ──────────────────────────────────────
# The client can sign in for the PC version too. There the game connects by
# itself (the ToyStory2AP plugin), so the client joins the same slot as a
# TRACKER: it never sends checks or deaths, it's there for the window -- the
# coloured log, Universal Tracker, Missions, /explain, /skipvideos, /hint_rex.
# On connect it writes the room into the plugin's INI and starts the game.


def is_pc(ctx) -> bool:
    return bool(getattr(ctx, "ts2_pc", False))


def _pcl():
    """pc_launcher (looked up, not imported by name: see __init__.py)."""
    import sys
    return sys.modules.get(__name__.rsplit(".", 1)[0] + ".pc_launcher")


def _pc_current_level(ctx) -> Optional[str]:
    """The level the PC game is in, from the key the plugin publishes (the
    same one ts2.lua's client writes): its tab name -> the level's name."""
    if not is_pc(ctx) or ctx.slot is None:
        return None
    tab = (getattr(ctx, "stored_data", {}) or {}).get(f"ts2_current_level_{ctx.slot}")
    if not tab:
        return None
    for lid, t in LEVEL_TO_TAB.items():
        if t == tab:
            return SKIPVIDEO_LEVEL.get(lid)
    return None


def _game_side(name: str, fn):
    """A command that changes the running game. On PC that's the plugin's own
    window (F8), so say so instead of reaching for BizHawk."""
    import functools

    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        if is_pc(self.ctx):
            self.output(f"On the PC version, type /{name} in the game's own Archipelago window "
                        f"(press F8 in the game).")
            return False
        return fn(self, *args, **kwargs)
    return wrapper


async def pc_after_connect(ctx) -> None:
    """On (re)connect in PC mode: write the room into the plugin's INI, and
    start the game the first time if it isn't running yet."""
    P = _pcl()
    if P is None:
        return
    exe = P.get_game_exe()
    if not exe:
        # 4.0.0: open the picker rather than ask for /pcgame; choosing the
        # game comes back here and starts it.
        if not getattr(ctx, "_ts2_pc_picking", False):
            from Utils import async_start
            async_start(pc_choose_game(ctx))
        return
    missing = P.missing_parts(exe)
    if missing:
        pc_warn_missing(ctx, missing, exe)
    if missing:
        # Without them the game can't run or the plugin never loads;
        # installing them comes back here.
        logger.info(f"[TS2] PC: the game starts once {_pc_and(m[0] for m in missing)} "
                    f"{'are' if len(missing) > 1 else 'is'} in its folder.")
        return
    url = getattr(ctx, "server_address", "") or ""
    if url and "://" not in url:
        url = "ws://" + url
    slot = getattr(ctx, "auth", None) or getattr(ctx, "username", None) or ""
    try:
        P.write_ini(exe, P.ini_values(url, slot, getattr(ctx, "password", None) or ""))
    except Exception as e:
        logger.error(f"[TS2] PC: couldn't save the room for the game: {e}")
        return
    if getattr(ctx, "_ts2_pc_started", False):
        logger.info("[TS2] PC: room saved for the game.")
        return
    ctx._ts2_pc_started = True
    if P.game_running(exe):
        logger.info("[TS2] PC: room saved. The game is already running; if it isn't connected, "
                    "restart it so it reads the room.")
        return
    try:
        P.launch_game(exe)
        logger.info("[TS2] PC: room saved, starting the game. It connects by itself.")
    except Exception as e:
        logger.error(f"[TS2] PC: couldn't start the game: {e}")


def pc_warn_missing(ctx, missing, exe) -> None:
    """Name each missing PC part with a clickable link to get it, and offer to
    install the ones the client can download."""
    _send_parts(ctx, [{"type": "color", "color": "red",
                       "text": f"[TS2] PC: the game folder ({os.path.dirname(exe)}) is missing:"}])
    for name, what, url in missing:
        _send_parts(ctx, [{"type": "color", "color": "red", "text": f"  {name}: {what} "},
                          {"type": "color", "color": "blue", "text": url, "refs": [url]}])
    P = _pcl()
    names = P.installable([m[0] for m in missing]) if P is not None else []
    if names:
        pc_offer_parts(ctx, exe, names)


def _pc_and(names) -> str:
    names = list(names)
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _pc_prompt(ctx, text: str, yes: str, on_yes, on_no, fallback: str) -> None:
    """A two-button popup in the client window (or, without one, a line in
    the log saying which command does it)."""
    if getattr(ctx, "ui", None) is None:
        logger.info(fallback)
        return
    try:
        from kivy.clock import Clock
        from kvui import ButtonsPrompt

        def show(_dt):
            box = {}

            def answer(pressed):
                if box.get("p") is not None:
                    box["p"].dismiss()
                (on_yes if str(pressed) == yes else on_no)()

            box["p"] = ButtonsPrompt("Toy Story 2 PC", text, answer, yes, "Not now")
            box["p"].auto_dismiss = False
            box["p"].open()
        Clock.schedule_once(show, 0.3)
    except Exception:
        logger.debug("[TS2] PC prompt failed", exc_info=True)
        logger.info(fallback)


def pc_offer_parts(ctx, exe: str, names) -> None:
    """4.0.0: the PC version's parts aren't shipped with the apworld; offer to
    download the missing ones from their official releases. Asked once per
    game per session (/pcparts any time)."""
    offered = getattr(ctx, "_ts2_parts_offered", None)
    if offered is None:
        offered = ctx._ts2_parts_offered = set()
    if exe in offered or getattr(ctx, "_ts2_parts_busy", False):
        return
    offered.add(exe)
    from Utils import async_start
    _pc_prompt(
        ctx,
        f"Your game folder doesn't have {_pc_and(names)} yet. The PC version needs "
        f"{'them' if len(names) > 1 else 'it'} to run and to load the Archipelago plugin.\n\n"
        f"Download {'them' if len(names) > 1 else 'it'} from the official GitHub "
        f"release{'s' if len(names) > 1 else ''} and install now?",
        "Install", lambda: async_start(pc_install_parts(ctx, exe, names)),
        lambda: logger.info("[TS2] PC: /pcparts downloads them whenever you're ready."),
        f"[TS2] PC: type /pcparts to download {_pc_and(names)} from GitHub into the game folder.")


async def pc_install_parts(ctx, exe: str = "", names=None, update: bool = False) -> bool:
    """Download and install (or update) PC parts; then, if the room is
    connected and nothing is missing, start the game."""
    import asyncio
    P = _pcl()
    if P is None or getattr(ctx, "_ts2_parts_busy", False):
        return False
    exe = exe or P.get_game_exe()
    if not exe:
        logger.info("[TS2] PC: choose the game first (/pcgame).")
        return False
    names = list(names) if names else P.installable([m[0] for m in P.missing_parts(exe)])
    if not names:
        logger.info("[TS2] PC: nothing to download: the game folder has everything the client can install.")
        return True
    ctx._ts2_parts_busy = True
    ok = True
    try:
        for name in names:
            logger.info(f"[TS2] PC: {'updating' if update else 'downloading'} {name} from GitHub...")
            try:
                msg = await asyncio.get_running_loop().run_in_executor(
                    None, lambda n=name: P.install_part(exe, n, update))
                logger.info(f"[TS2] PC: {msg}")
            except Exception as e:
                ok = False
                page = P.PARTS[name].page
                _send_parts(ctx, [{"type": "color", "color": "red",
                                   "text": f"[TS2] PC: couldn't {'update' if update else 'install'} "
                                           f"{name}: {e} You can get it here: "},
                                  {"type": "color", "color": "blue", "text": page, "refs": [page]}])
    finally:
        ctx._ts2_parts_busy = False
    left = P.missing_parts(exe)
    if left:
        pc_warn_missing(ctx, left, exe)
    elif is_pc(ctx) and ctx.slot is not None and not update:
        await pc_after_connect(ctx)
    else:
        pc_say_connect(ctx, exe)
    return ok


async def pc_check_updates(ctx, exe: str = "", quiet: bool = True) -> None:
    """4.0.0: once a session (or with /pcparts), see whether a newer release of
    an installed part is out, and ask before updating it."""
    import asyncio
    P = _pcl()
    if P is None:
        return
    exe = exe or P.get_game_exe()
    if not exe or getattr(ctx, "_ts2_parts_busy", False):
        return
    found = []
    for name in P.PARTS:
        try:
            got = await asyncio.get_running_loop().run_in_executor(
                None, lambda n=name: P.update_available(exe, n))
        except Exception as e:
            logger.debug(f"[TS2] PC: update check for {name} failed: {e}")
            continue
        if got:
            found.append((name, got[0], got[1]))
    if not found:
        if not quiet:
            logger.info("[TS2] PC: everything the client installs is up to date.")
        return
    from Utils import async_start
    lines = "\n".join(f"{n} {new} is out (you have {have})." for n, have, new in found)
    names = [n for n, _h, _n in found]
    _pc_prompt(
        ctx,
        f"{lines}\n\nUpdate now? Your own settings files stay as they are.",
        "Update", lambda: async_start(pc_install_parts(ctx, exe, names, update=True)),
        lambda: logger.info("[TS2] PC: /pcparts updates them whenever you're ready."),
        f"[TS2] PC: {lines.replace(chr(10), ' ')} Type /pcparts to update.")


def _cmd_pcparts(self) -> bool:
    """PC version: download what the game folder is missing from the official
    releases (the ToyStory2AP plugin, ToyStory2Fix, dgVoodoo2), and check for updates."""
    from Utils import async_start
    ctx = self.ctx

    async def run():
        await pc_install_parts(ctx)
        await pc_check_updates(ctx, quiet=False)
    async_start(run())
    return True


_cmd_installfix = _cmd_pcparts      # 4.0.0 test builds' name


def pc_check_now(ctx) -> None:
    """When PC is chosen: say what the game folder is missing, or that the game
    hasn't been chosen yet."""
    P = _pcl()
    if P is None:
        return
    exe = P.get_game_exe()
    if not exe:
        from Utils import async_start
        async_start(pc_choose_game(ctx))
        return
    missing = P.missing_parts(exe)
    if missing:
        pc_warn_missing(ctx, missing, exe)
    pc_say_connect(ctx, exe)
    if not getattr(ctx, "_ts2_updates_checked", False):
        ctx._ts2_updates_checked = True
        from Utils import async_start
        async_start(pc_check_updates(ctx, exe))


def pc_say_connect(ctx, exe: str) -> None:
    """4.0.0: the PC twin of the PS1 line: what to do next, once the game is
    known and can connect (its plugin is there), until the room is connected."""
    P = _pcl()
    if P is None or P.missing_parts(exe):
        return
    server = getattr(ctx, "server", None)
    if ctx.slot is not None or (server is not None and getattr(server, "socket", None) is not None
                                and not server.socket.closed):
        return
    logger.info("[TS2] Connect to your room (the box at the top) and the client opens "
                "Toy Story 2 for you.")


async def pc_choose_game(ctx) -> None:
    """4.0.0: open a file picker for the PC game (toy2.exe) by itself, the
    first time (or when the one chosen before has gone): when PC is chosen,
    and when the room is connected without one. One picker at a time; /pcgame
    opens it again any time."""
    import asyncio
    import Utils
    P = _pcl()
    if P is None or getattr(ctx, "_ts2_pc_picking", False):
        return
    ctx._ts2_pc_picking = True
    try:
        old = P.get_game_exe()
        logger.info("[TS2] PC: choose the game (toy2.exe, in your Toy Story 2 PC folder) in the "
                    "window that just opened.")
        chosen = await asyncio.get_running_loop().run_in_executor(
            None, lambda: Utils.open_filename("Choose the Toy Story 2 PC game (toy2.exe)",
                                              (("Toy Story 2 (toy2.exe)", (".exe",)),), old))
    except Exception as e:
        logger.info(f"[TS2] PC: couldn't open a file picker ({e}). Type /pcgame followed by "
                    f"the full path to toy2.exe instead.")
        return
    finally:
        ctx._ts2_pc_picking = False
    if not chosen:
        logger.info("[TS2] PC: no game chosen. /pcgame opens the picker again.")
        return
    pc_game_chosen(ctx, chosen)


def pc_game_chosen(ctx, chosen: str) -> None:
    """Remember the game, say what its folder is missing, and if the room is
    already connected, save the room for it and start it."""
    P = _pcl()
    if P is None:
        return
    try:
        P.set_game_exe(chosen)       # host.yaml: toystory2_options.pc_game
    except Exception as e:
        logger.error(f"[TS2] PC: couldn't save the game's location to host.yaml: {e}")
    logger.info(f"[TS2] Game set: {chosen}")
    missing = P.missing_parts(chosen)
    if missing:
        pc_warn_missing(ctx, missing, chosen)
    if is_pc(ctx) and ctx.slot is not None:
        from Utils import async_start
        async_start(pc_after_connect(ctx))
    else:
        pc_say_connect(ctx, chosen)


def _cmd_pcgame(self, path: str = "") -> bool:
    """PC version: choose the game (toy2.exe). Opens a file picker, or give the path."""
    P = _pcl()
    if P is None:
        self.output("The PC part of the apworld didn't load.")
        return False
    ctx = self.ctx
    if path.strip():
        p = path.strip().strip('"')
        if not os.path.isfile(p):
            self.output(f"No file at {p}")
            return False
        pc_game_chosen(ctx, p)
        return True
    if getattr(ctx, "_ts2_pc_picking", False):
        self.output("The game picker is already open.")
        return False
    from Utils import async_start
    async_start(pc_choose_game(ctx))
    return True


def _cmd_launch(self) -> bool:
    """Start the game: on PS1, BizHawk with the game and ts2.lua; on PC, save the
    room for the game and start it."""
    ctx = self.ctx
    if not is_pc(ctx):
        fn = getattr(ctx, "ts2_ps1_launch", None)
        if fn is None:
            self.output("Choose PS1 or PC first.")
            return False
        from Utils import async_start
        async_start(fn(True))
        return True
    if ctx.slot is None:
        self.output("Connect to the room first.")
        return False
    ctx._ts2_pc_started = False
    from Utils import async_start
    async_start(pc_after_connect(ctx))
    return True


try:
    from MultiServer import mark_raw as _mark_raw2
    _cmd_pcgame = _mark_raw2(_cmd_pcgame)          # paths have spaces
except Exception:
    pass


# 3.4.1: every Toy Story 2 command, registered as soon as the client starts (it
# used to be once BizHawk connected, so /help didn't list them until then).
def ts2_commands() -> dict:
    return {
        "speedup": _game_side("speedup", _cmd_speedup),
        "jumpscare": _game_side("jumpscare", _cmd_jumpscare),
        "missions": _cmd_missions,
        "hint_rex": _cmd_hint_rex,
        "skipvideos": _cmd_skipvideos,
        "coinlog": _game_side("coinlog", _cmd_coinlog),
        "pcgame": _cmd_pcgame,
        "pcparts": _cmd_pcparts,
        "installfix": _cmd_installfix,
        "launch": _cmd_launch,
    }


def ts2_register_commands(processor_cls) -> None:
    """Add our commands to a command processor class (idempotent). Without
    Universal Tracker there is no /explain: a stub says how to get it."""
    try:
        cmds = processor_cls.commands
        for name, fn in ts2_commands().items():
            cmds.setdefault(name, fn)
        cmds.setdefault("explain", _cmd_explain)
    except Exception:
        logger.debug("[TS2] could not register commands", exc_info=True)


def ts2_command_summary(processor_cls=None) -> str:
    """The startup list of the Toy Story 2 commands, one line each."""
    ut = False
    try:
        ut = processor_cls is not None and processor_cls.commands.get("explain") is not _cmd_explain
    except Exception:
        pass
    rows = [
        ("/explain <location>", "what a check needs, with videos of its skips" if ut
         else "what a check needs (install Universal Tracker for this)"),
        ("/skipvideos [level]", "videos of the skips in a level (or \"refresh\")"),
        ("/hint_rex <level>", "where Rex is hiding (Rexsanity Hide 'n Seek)"),
        ("/missions", "your Star Command Missions"),
        ("/jumpscare [full|quiet|off]", "how the Jump Scare Trap plays"),
        ("/speedup [on|off]", "Quick Loads: fast-forward the loading screens"),
        ("/launch", "start the game (PS1: BizHawk with ts2.lua; PC: the game)"),
        ("/pcgame", "PC version: choose where the game is"),
        ("/pcparts", "PC version: install or update the plugin, ToyStory2Fix and dgVoodoo2"),
    ]
    w = max(len(r[0]) for r in rows)
    return "Toy Story 2 commands (/help lists every command):\n" + \
        "\n".join(f"  {a.ljust(w)}  {b}" for a, b in rows)


def ts2_install_link_clicks() -> None:
    """3.4.1: clicking a link in the client log ([video] after a skip) opens it
    in the browser. A link is a markup ref whose text is an https:// address;
    every other ref (item and player tooltips) behaves as before."""
    try:
        import kvui
        cls = kvui.SelectableLabel
    except Exception:
        return
    if getattr(cls, "_ts2_link_clicks", False):
        return
    orig = getattr(cls, "on_ref_press", None)

    def on_ref_press(self, ref):
        try:
            url = str(ref).split("|", 1)[-1]
            if url.startswith("https://") and not any(c.isspace() for c in url):
                import webbrowser
                webbrowser.open(url)
                return True
        except Exception:
            pass
        return orig(self, ref) if orig else None

    cls.on_ref_press = on_ref_press
    cls._ts2_link_clicks = True


def ts2_add_missions_tab(manager) -> None:
    """Give the client window a "Missions" tab (3.0.0) -- but only while the
    connected slot actually has Star Command Missions. Called from the
    GameManager's build(), before any slot is known, so it just starts a
    once-a-second check: the tab appears when a slot with missions connects,
    and goes again if the client is reconnected to a slot without them.
    Does nothing if Kivy is not what it expects, so a GUI difference can never
    stop the client from starting -- /missions works either way."""
    try:
        from kivy.clock import Clock
        from kivy.metrics import dp
        from kivy.uix.scrollview import ScrollView
        try:
            from kivymd.uix.label import MDLabel
            label = MDLabel(text="", markup=True, adaptive_height=True,
                            padding=(dp(14), dp(10)))
        except Exception:
            from kivy.uix.label import Label
            label = Label(text="", markup=True, size_hint_y=None, halign="left",
                          valign="top", padding=(dp(14), dp(10)))
            label.bind(width=lambda *a: setattr(label, "text_size", (label.width, None)),
                       texture_size=lambda *a: setattr(label, "height", label.texture_size[1]))
        scroll = ScrollView(do_scroll_x=False)
        scroll.add_widget(label)
        ctx = manager.ctx
        state = {"tab": None}

        def refresh(_dt):
            try:
                h = getattr(ctx, "client_handler", None)
                sd = getattr(h, "slot_data", None) if h is not None else None
                if not isinstance(sd, dict) or not sd:
                    return                      # no slot yet: leave things as they are
                want = bool(sd.get("missions")) and hasattr(h, "missions_text")
                if want and state["tab"] is None:
                    if scroll.parent is not None:
                        scroll.parent.remove_widget(scroll)
                    state["tab"] = manager.add_client_tab("Missions", scroll)
                elif not want and state["tab"] is not None:
                    if hasattr(manager, "remove_client_tab"):
                        manager.remove_client_tab(state["tab"])
                        state["tab"] = None
                if state["tab"] is not None:
                    text = h.missions_text(ctx, markup=True)
                    if label.text != text:
                        label.text = text
            except Exception:
                pass

        Clock.schedule_interval(refresh, 1.0)
    except Exception:
        logger.exception("[TS2] could not set up the Missions tab (use /missions instead)")
    ts2_install_link_clicks()


def _cmd_coinlog(self, state: str = "") -> bool:
    """Log coin and enemy detection timing for the level you are in (for the
    early-check probe). "/coinlog on" or "/coinlog off"; no argument toggles."""
    handler = getattr(self.ctx, "client_handler", None)
    if handler is None:
        self.output("Connect to BizHawk with Toy Story 2 loaded first.")
        return False
    arg = (state or "").strip().lower()
    on = (arg in ("on", "1", "true", "yes")) if arg else not getattr(handler, "coin_log", False)
    handler.coin_log = on
    self.output("Coin log is now " + ("ON -- detection timing is printed for each level visit."
                                       if on else "OFF."))
    return True


def _cmd_speedup(self, state: str = "") -> bool:
    """Toggle Quick Loads: fast-forward the loading screens into and out of coin
    levels and press X for you. "/speedup on" or "/speedup off" to set it."""
    handler = getattr(self.ctx, "client_handler", None)
    if handler is None or not hasattr(handler, "quick_loads"):
        self.output("Quick Loads: connect to BizHawk with Toy Story 2 loaded first.")
        return False
    arg = (state or "").strip().lower()
    if arg in ("on", "1", "true", "yes"):
        handler.quick_loads = True
    elif arg in ("off", "0", "false", "no"):
        handler.quick_loads = False
    elif arg == "":
        handler.quick_loads = not handler.quick_loads
    else:
        self.output('Usage: /speedup, /speedup on, or /speedup off')
        return False
    _quick_load_save(self.ctx, handler.quick_loads)
    self.output("Quick Loads are now " + ("ON -- loading screens into and out of coin "
                "levels are fast-forwarded and X is pressed for you." if handler.quick_loads
                else "OFF -- loading screens play at normal speed."))
    return True
# 0x1FEC20 quick loads, 0x1FEC21 feature flags, 0x1FEC22-23 missions, 0x1FEC24 level live,
# 0x1FEC25-26 challenge, 0x1FEC27 debug log, 0x1FEC28-2B spin meter mirror (lua only).
# 3.2.0: 0x1FEC2C remembered shortcuts, 0x1FEC2D-31 sound traps / Eject Buzz /
# Buzz Quip queues. 3.3.0: 0x1FEC32 Jump Scare queue. 4.0.0: 0x1FEC33 remembered
# shortcuts bits 8-13. free: 0x1FEC34 - 0x1FEC3F. The Lua's own scratch: music
# redirect 0x1FEC80 - 0x1FECCB, Rex stubs 0x1FECD0 - 0x1FED1F, sound scripts
# 0x1FED40 - 0x1FED7F (0x1FEC40 - 0x1FEC65 is the Potato Head reward buffer).
SHORTCUT_ADDR                   = (0x1FEC2C, 1, "MainRAM")   # both ways: bit per shortcut (0-7)
SHORTCUT_HI_ADDR                = (0x1FEC33, 1, "MainRAM")   # 4.0.0: bits 8-13
SHORTCUT_MASK                   = 0x3FFF
# 4.0.0: the pause menu's RANDOMIZER HINTS (ts2.lua TS2Q). Unused kernel memory
# (zero in every dump), next to the Souls / jump scare stubs at 0x00F000-0x00F4FF.
#   0x00F600 tag 0xC7, 0x00F601 bit0 Rex page / bit1 missions page,
#   0x00F602 stars have, 0x00F603 stars needed, 0x00F604 15 bytes: 10 levels x
#   6 missions x 2 bits (0 not in the pool, 1 open, 2 out of logic, 3 done),
#   0x00F613 stars sent. Lua -> client 0x00F620: Rex hint wanted for level 1-10
#   (client clears); client -> lua 0x00F621 the level answered, 0x00F622 64 bytes.
HINTS_ADDR                      = 0x00F600
HINTS_LEN                       = 0x14
HINTS_TAG                       = 0xC7
REX_ASK_ADDR                    = 0x00F620
REX_ANSWER_LVL_ADDR             = 0x00F621
REX_ANSWER_ADDR                 = 0x00F622
REX_ANSWER_LEN                  = 64
# 4.0.0: Pizza Planet tokens you've got, per Level Select card (hover 7-21), the
# game's own bits (1 Hamm, 2 Missing Toys, 4 Race, 8 Hidden, 16 Boss): the map
# shows them as icons, like the vanilla game. Read only with HINTS_TAG present.
TOKEN_ICONS_ADDR                = 0x00F670
TOKEN_ICONS_LEN                 = 15
SHARED_TRAP_EJECT_BUZZ          = (0x1FEC2D, 1, "MainRAM")
SHARED_TRAP_NO_TIME_TO_LOSE     = (0x1FEC2E, 1, "MainRAM")
SHARED_TRAP_WHOA                = (0x1FEC2F, 1, "MainRAM")
SHARED_TRAP_HEARING_VOICES      = (0x1FEC30, 1, "MainRAM")
SHARED_FILLER_BUZZ_QUIP         = (0x1FEC31, 1, "MainRAM")
SHARED_TRAP_JUMP_SCARE          = (0x1FEC32, 1, "MainRAM")   # 3.3.0
# 3.4.0 Souls (client -> lua), in the free run after the Potato Head buffer:
#   0x1FEC66  tag 0x5A (anything else = souls off, nothing hidden)
#   0x1FEC67-6E  64-bit hide mask, bit i = souls.SOULS[i] is missing (its group
#             is on and it hasn't been received): ts2.lua hides that kind
#   0x1FEC6F  Final Showdown: bit0 fight blocked, bit1/2/3 hide Stinky Pete /
#             Gunslinger / Blacksmith there, bits 4-7 souls still missing (0-15)
SOULS_TAG_ADDR                  = (0x1FEC66, 1, "MainRAM")
SOULS_TAG                       = 0x5A
SOULS_MASK_ADDR                 = (0x1FEC67, 8, "MainRAM")
SOULS_TFS_ADDR                  = (0x1FEC6F, 1, "MainRAM")
# 0x1FE954-5D: Rex Hide 'n Seek, the hiding spot per level (COIN_DESC_LEVEL_ORDER),
# 0xE0 | spot (1-5), 0 = Rex at his own spot. 0x1FE95E: more feature flags,
# 0x50 | bit0 Remembered Shortcuts, bit1 Jump Scare quiet, bit2 Jump Scare off (3.3.0).
REX_SPOT_BASE                   = 0x1FE954
FEATURE2_ADDR                   = (0x1FE95E, 1, "MainRAM")
FEATURE2_TAG                    = 0x50
# The item name gets a whole 36-column line to itself, so a recipient's name has
# to be capped or a long one would eat the item it is attached to. Eight
# characters is enough to tell WHO it is for, which is all that line needs to do
# -- the item is the part the player is deciding on.
SHOP_PLAYER_W                   = 8
# What a slot says when the seed has Hamm's hints turned off. The item's AP
# classification flags, and nothing else -- enough to judge whether a slot is
# worth saving for, not enough to know what it is.
#
# A TRAP deliberately reads as progression. That is the whole point of turning
# hints off: without it, "filler item" and "trap" would be distinguishable by
# omission and every trap in the shop would be ignored.
SHOP_CLASS_PROGRESSION          = "progressive item"
SHOP_CLASS_USEFUL               = "useful item"
SHOP_CLASS_FILLER               = "filler item"


def shop_class_name(flags: int) -> str:
    """The generic label for an item, from AP's NetworkItem.flags bitfield."""
    if flags & 0b100:        # trap -- lies, on purpose
        return SHOP_CLASS_PROGRESSION
    if flags & 0b001:        # progression
        return SHOP_CLASS_PROGRESSION
    if flags & 0b010:        # useful
        return SHOP_CLASS_USEFUL
    return SHOP_CLASS_FILLER
COIN_TOTAL_BASE                 = 0x1FE948   # 10 bytes, AP coin total/level
# Six, because six is what a dialog box holds: two header lines plus six slots
# at two lines each is exactly the fourteen lines that render. It also keeps the
# shop on shoulder and face buttons only, so no direction is ever a purchase.
# SHOP_PRICES_BASE keeps its old 100-byte reservation even though only 60 are
# used now, so nothing after it had to move.
SHOP_MAX_SLOTS                  = 6

# Token checks collected, one byte per hover_id (7-21). Bits: 1=Hamm's 50 Coins,
# 2=Missing Toys, 4=Race, 8=Hidden, 16=Boss. Lua writes, client reads.
SHARED_TOKENS_COLLECTED = {
    7:  (0x1FE9F0, 1, "MainRAM"),
    8:  (0x1FE9F1, 1, "MainRAM"),
    9:  (0x1FE9F2, 1, "MainRAM"),
    10: (0x1FE9F3, 1, "MainRAM"),
    11: (0x1FE9F4, 1, "MainRAM"),
    12: (0x1FE9F5, 1, "MainRAM"),
    13: (0x1FE9F6, 1, "MainRAM"),
    14: (0x1FE9F7, 1, "MainRAM"),
    15: (0x1FE9F8, 1, "MainRAM"),
    16: (0x1FE9F9, 1, "MainRAM"),
    17: (0x1FE9FA, 1, "MainRAM"),
    18: (0x1FE9FB, 1, "MainRAM"),
    19: (0x1FE9FC, 1, "MainRAM"),
    20: (0x1FE9FD, 1, "MainRAM"),
    21: (0x1FE9FE, 1, "MainRAM"),
}

# Rex checks
SHARED_REX_LOW                  = (0x1FE9C4, 1, "MainRAM")
SHARED_REX_HIGH                 = (0x1FE9C5, 1, "MainRAM")
SHARED_REX_SEED_LOW             = (0x1FE97B, 1, "MainRAM")
SHARED_REX_SEED_HIGH            = (0x1FE97C, 1, "MainRAM")
# On-screen item feed buffer (safe scratch region, not the game-used 0x1FFFxx top)
FEED_SEQ_ADDR                   = (0x1FEA00, 1, "MainRAM")
FEED_TEXT_BASE                  = 0x1FEA01
# Normal-mode music map (22 bytes, index = natural track id, value = track to
# play instead). Lives in 0x1FFBxx, which is clear of the item-feed text buffer
# at 0x1FEA01-0x1FEA80. The valid flag is written LAST-ish and gates the Lua.
MUSIC_MAP_VALID_ADDR            = (0x1FEB00, 1, "MainRAM")
MUSIC_MAP_BASE                  = 0x1FEB01
MUSIC_MAP_LEN                   = 22
# Lua bumps this counter on each debounced Select press; the client advances the
# feed mode (Off->Sent->Received->Both->Off) whenever the value changes.
FEED_CYCLE_ADDR                 = (0x1FE970, 1, "MainRAM")

# ── Lua beacon: health + version (moved in 2.2.1) ───────────────────────────
# One 10-byte block ts2.lua rewrites every frame:
#   +0..3  magic b"TS2\xA5"   +4  beat   +5  err
#   +6..8  major, minor, patch      +9  reserved
#
# It lived at 0x1FFC00-0x1FFC04 up to the 2.2.0 beacon fix, which was wrong: that
# LIVE GAME MEMORY (non-zero in 14/14 RAM dumps; 0x1FFC00 holds a pointer, and
# 0x1FFC01 -- the one byte the old beacon left alone -- tracks the live pointer
# at 0x1FFC0C in every Level Select dump). The 2.2.0 version publish at 0x1FFC02
# overwrote the top half of that pointer 60 times a second, which is what froze
# the game on the Level Select. See the HEALTH BEACON block in ts2.lua.
# ── WHERE THE SHARED MAP LIVES ──────────────────────────────────────────────
# The connector's scratch RAM is at 0x1FE8A0-0x1FEC7F (3.0.0 put the Potato Head
# reward buffer at 0x1FEC40-0x1FEC65). It was at 0x1FF8A0-0x1FFB16
# until 2.2.0, and ran only to 0x1FEB16 until 2.3.0 grew it upward by 361 bytes
# for Hamm's Shop item-name buffer (see the ts2.lua note -- that extension is
# inside the margin the probe measured but has NOT had a probe run of its own); the whole block moved DOWN BY 0x1000 -- one hex digit, so every
# relative offset, table stride and adjacent-byte assumption still holds exactly.
#
# It moved because the old block was not ours. shared_probe.lua, run with ts2.lua
# UNLOADED so the game runs vanilla, caught the game writing bytes we claimed in
# every level: the lifesanity table and Potato Head exchanged flags at
# 0x1FF9D8-E4, coin-item bytes at 0x1FF9E8-EB, most of the item-feed buffer at
# 0x1FFA00-8B, and all 23 bytes of the music map at 0x1FFB00-B16. SHARED_LIFE[14]
# sat at 0x1FF9E0, which is byte 0 of a pointer (0x800BB800) the game keeps while
# in Tarmac Trouble, and ts2.lua re-asserted it EVERY FRAME with lifesanity on.
# That was the in-level freeze.
#
# A HOME MUST PASS TWO TESTS, and the first attempt at this move failed by
# checking only one. It went to 0x1FF0A0, inside a range the probe called free
# because nothing ever wrote it -- that range is the PlayStation disc header the
# BIOS loads once at boot: 0x20 padding and the string "PLAYSTATION". Every
# connector byte there read 0x20 instead of 0, so the cutscene trap fired, the
# settings were garbage and phantom checks were sent. So, both of:
#   1. shared_probe.lua reports it never written across the levels that matter;
#   2. it reads ZERO in every RAM dump.
# Static is not free. 0x1FE8A0-0x1FEB16 passes both for all 324 bytes, across 12
# levels and 16 dumps, and sits inside a 3,456-byte free run with 2,208 bytes of
# margin below it and 617 above.
#
# The MAGIC is the other half of the fix. Reading three bare bytes could not
# distinguish "an old ts2.lua published nothing" from "I am reading the game's
# own data", so an old ts2.lua produced either silence or a nonsense version
# instead of the mismatch warning it was supposed to produce. No magic now means
# exactly one thing: whatever ts2.lua is loaded, it is not this release.
#
# BizHawk CATCHES errors raised inside a Lua event callback -- it prints them to
# the Lua Console and keeps the script running -- so when the TS2 half of the
# connector dies, nothing on this side breaks. The socket stays up, reads keep
# succeeding, and the player just silently stops getting checks with no clue why.
# This lets us say so in the AP client log, which is the artefact players
# actually send when they report a problem.
LUA_BEACON_ADDR                 = (0x1FE8A0, 10, "MainRAM")
LUA_BEACON_MAGIC                = b"TS2\xA5"
LUA_BEACON_BEAT, LUA_BEACON_ERR = 4, 5
LUA_BEACON_VER                  = 6             # major, minor, patch

# ── environment checks (2.3.0) ──────────────────────────────────────────────
EXPECTED_LUA_VERSION            = (4, 0, 0)     # must match TS2_VERSION in ts2.lua
MIN_AP_VERSION                  = (0, 6, 4)     # must match archipelago.json

# Disc check. Every address ts2.lua patches is revision-specific, so on the wrong
# disc our writes land in the middle of unrelated code. Rather than try to
# fingerprint each release, verify that the instructions we depend on are still
# where we expect: these are all at addresses ts2.lua NEVER writes, taken from a
# verified NTSC-U SLUS-00893 (non-REV) image.
DISC_SIGNATURE = (
    (0x049790, 0x3C02800A),   # lui  $v0, 0x800A      - jump handler, button word
    (0x04979C, 0x30424000),   # andi $v0, $v0, 0x4000 - the Cross/X test
    (0x049814, 0x8602008C),   # lh   $v0, 140($s0)    - normal jump path
    (0x04B3F4, 0x8F82056C),   # lw   $v0, 1388($gp)   - pole attach state
    (0x04CCD0, 0x30420400),   # andi $v0, $v0, 0x0400 - the visor L1 test
)
DISC_SERIAL_ADDR                = (0x00943C, 13, "MainRAM")
DISC_SERIAL_EXPECTED            = b"SLUS_008.93"
# How long the code has to read wrong, with the serial already readable, before
# the disc is called the wrong revision (3.4.0: the false alarm fix).
DISC_CHECK_GRACE                = 15.0

# Prospector open mode unlock
SHARED_PROSPECTOR_UNLOCK        = (0x1FE9C6, 1, "MainRAM")

# Goal breakdown for the in-game #12 "Missing Goal Conditions" flashing message +
# the goal-gate shorthand label (open mode). FLAGS bitmask: b0 tokens unmet,
# b1 bosses unmet, b2 level-unlock unmet. The Lua reads these at 0x1FE96C-0x1FE96F.
# NOTE: these live in the SAFE low-shared region (alongside the game-mode mirror at
# 0x1FE97D). They were previously at 0x1FFFF3-F6, which is past the end of the
# validated shared map (last byte 0x1FFFF2) in the top-of-RAM region the game
# corrupts -- the client's writes there were being stomped, so the in-game goal
# label/popup read 0 ("locked" / "missing goal conditions").
SHARED_GOAL_FLAGS               = (0x1FE96C, 1, "MainRAM")
SHARED_GOAL_BOSS_DEF            = (0x1FE96D, 1, "MainRAM")
SHARED_GOAL_BOSS_REQ           = (0x1FE96E, 1, "MainRAM")
SHARED_GOAL_TOK_REQ            = (0x1FE96F, 1, "MainRAM")

# ── DESPAWN SEEDS (server -> Lua, one direction only) ─────────────────────────
# The AP server is the source of truth for what's collected. Each tick the client
# derives the CURRENT level's collected mask from checked_locations and writes it
# to these dedicated "despawn seed" bytes. The Lua only READS them (to hide
# already-collected objects); it never writes them, and the client never reads
# them back — so unlike the SHARED_BATTERY/LIFE/etc. masks (which carry Lua->client
# fresh-collection reports) a stray bit here can never become a phantom check.
# This is the same one-direction seed pattern Rex/Potato Head already use, which
# is why those survive resets. Only the current level needs publishing (the Lua
# only acts on the level it's in), so 1 byte per category suffices.
SHARED_DESPAWN_BATTERY          = (0x1FE97F, 1, "MainRAM")
SHARED_DESPAWN_LIFE             = (0x1FE980, 1, "MainRAM")
SHARED_DESPAWN_LASER            = (0x1FE9C7, 1, "MainRAM")
SHARED_DESPAWN_TOY              = (0x1FE9FF, 1, "MainRAM")
# Part-collected seed: one bit per Potato-Head level indicating the "Missing X"
# pickup check is done. The Lua uses it to decide whether to keep re-spawning the
# world pickup (by clearing the gadget-unlock bit) — once collected, it stops.
# Bit order: 0=Andy's House(Ear/Shield), 1=Construction(Eye/Disc),
# 2=Al's Toy Barn(Arm/Rocket), 3=Elevator Hop(Foot/Grapple),
# 4=Airport(Mouth/Hover).
SHARED_DESPAWN_PART             = (0x1FE9C0, 1, "MainRAM")
# Part-exchanged seed: one bit per Potato-Head level indicating "Give Potato Head
# His X" is done. Same bit order as SHARED_DESPAWN_PART. Lets the Lua keep Potato
# Head in his post-gift state across resets without trusting the garbage-prone
# exchanged_flag RAM byte.
SHARED_DESPAWN_PART_EXCH        = (0x1FE9C1, 1, "MainRAM")

# Traps queue
SHARED_TRAP_NARROW_VISION       = (0x1FE981, 1, "MainRAM")
SHARED_TRAP_INVINCIBLE_ENEMIES  = (0x1FE982, 1, "MainRAM")
SHARED_TRAP_FREEZE_BUZZ         = (0x1FE983, 1, "MainRAM")
SHARED_TRAP_CUTSCENE            = (0x1FE984, 1, "MainRAM")
SHARED_TRAP_DAMAGE_BUZZ         = (0x1FE985, 1, "MainRAM")
SHARED_DEATH_LINK_QUEUE         = (0x1FE986, 1, "MainRAM")
SHARED_TRAP_DIZZY_BUZZ          = (0x1FFFD2, 1, "MainRAM")  # high region (low trap block full)

# Filler items
SHARED_FILLER_EXTRA_LIFE        = (0x1FE987, 1, "MainRAM")
SHARED_FILLER_HEALTH_UP         = (0x1FE988, 1, "MainRAM")
SHARED_FILLER_INVINCIBLE_BUZZ   = (0x1FE96B, 1, "MainRAM")

# Mr. Potato Head parts collected flags
SHARED_EAR_COLLECTED            = (0x1FE989, 1, "MainRAM")
SHARED_EYE_COLLECTED            = (0x1FE98A, 1, "MainRAM")
SHARED_ARM_COLLECTED            = (0x1FE98B, 1, "MainRAM")
SHARED_FOOT_COLLECTED           = (0x1FE98C, 1, "MainRAM")
SHARED_MOUTH_COLLECTED          = (0x1FE98D, 1, "MainRAM")

# Mr. Potato Head parts received flags
SHARED_EAR_RECEIVED             = (0x1FE98E, 1, "MainRAM")
SHARED_EYE_RECEIVED             = (0x1FE98F, 1, "MainRAM")
SHARED_ARM_RECEIVED             = (0x1FE990, 1, "MainRAM")
SHARED_FOOT_RECEIVED            = (0x1FE991, 1, "MainRAM")
SHARED_MOUTH_RECEIVED           = (0x1FE992, 1, "MainRAM")

# Mr. Potato Head parts exchanged (turned in) flags
SHARED_EAR_EXCHANGED            = (0x1FE9E1, 1, "MainRAM")
SHARED_EYE_EXCHANGED            = (0x1FE9E2, 1, "MainRAM")
SHARED_ARM_EXCHANGED            = (0x1FE9E3, 1, "MainRAM")
SHARED_FOOT_EXCHANGED           = (0x1FE9E4, 1, "MainRAM")
SHARED_MOUTH_EXCHANGED          = (0x1FE9E5, 1, "MainRAM")

# Gadget received flags
SHARED_GADGET_COSMIC_ANDYS      = (0x1FE993, 1, "MainRAM")
SHARED_GADGET_ROCKET_NEIGHBORHOOD=(0x1FE994, 1, "MainRAM")
SHARED_GADGET_DISC_CONSTRUCTION = (0x1FE995, 1, "MainRAM")
SHARED_GADGET_GRAPPLE_ALLEYS    = (0x1FE996, 1, "MainRAM")
SHARED_GADGET_DISC_ALLEYS       = (0x1FE997, 1, "MainRAM")
SHARED_GADGET_ROCKET_ALLEYS     = (0x1FE998, 1, "MainRAM")
SHARED_GADGET_ROCKET_TOYBARN    = (0x1FE999, 1, "MainRAM")
SHARED_GADGET_DISC_TOYBARN      = (0x1FE99A, 1, "MainRAM")
SHARED_GADGET_HOVER_TOYBARN     = (0x1FE99B, 1, "MainRAM")
SHARED_GADGET_COSMIC_SPACELAND  = (0x1FE99C, 1, "MainRAM")
SHARED_GADGET_GRAPPLE_ELEVATOR  = (0x1FE99D, 1, "MainRAM")
SHARED_GADGET_COSMIC_PENTHOUSE  = (0x1FE99E, 1, "MainRAM")
SHARED_GADGET_HOVER_AIRPORT     = (0x1FE99F, 1, "MainRAM")
SHARED_GADGET_ROCKET_TARMAC     = (0x1FE9A0, 1, "MainRAM")

# Missing toys collected/received counts per coin level
SHARED_TOY_COLLECTED = {
    1:  (0x1FE9A1, 1, "MainRAM"),
    2:  (0x1FE9A2, 1, "MainRAM"),
    4:  (0x1FE9A3, 1, "MainRAM"),
    5:  (0x1FE9A4, 1, "MainRAM"),
    7:  (0x1FE9A5, 1, "MainRAM"),
    8:  (0x1FE9A6, 1, "MainRAM"),
    10: (0x1FE9A7, 1, "MainRAM"),
    11: (0x1FE9A8, 1, "MainRAM"),
    13: (0x1FE9A9, 1, "MainRAM"),
    14: (0x1FE9AA, 1, "MainRAM"),
}
SHARED_TOY_RECEIVED = {
    1:  (0x1FE9AB, 1, "MainRAM"),
    2:  (0x1FE9AC, 1, "MainRAM"),
    4:  (0x1FE9AD, 1, "MainRAM"),
    5:  (0x1FE9AE, 1, "MainRAM"),
    7:  (0x1FE9AF, 1, "MainRAM"),
    8:  (0x1FE9B0, 1, "MainRAM"),
    10: (0x1FE9B1, 1, "MainRAM"),
    11: (0x1FE9B2, 1, "MainRAM"),
    13: (0x1FE9B3, 1, "MainRAM"),
    14: (0x1FE9B4, 1, "MainRAM"),
}

# Battery sanity bitmasks
SHARED_BATTERY = {
    1:  (0x1FE9B5, 1, "MainRAM"),
    2:  (0x1FE9B6, 1, "MainRAM"),
    6:  (0x1FE9B7, 1, "MainRAM"),
    4:  (0x1FE9B8, 1, "MainRAM"),
    5:  (0x1FE9B9, 1, "MainRAM"),
    7:  (0x1FE9BA, 1, "MainRAM"),
    8:  (0x1FE9BB, 1, "MainRAM"),
    9:  (0x1FE9BC, 1, "MainRAM"),
    11: (0x1FE9BD, 1, "MainRAM"),
    13: (0x1FE9BE, 1, "MainRAM"),
    14: (0x1FE9BF, 1, "MainRAM"),
}

# Life sanity bitmasks
SHARED_LIFE = {
    1:  (0x1FE9D9, 1, "MainRAM"),
    2:  (0x1FE9DA, 1, "MainRAM"),
    4:  (0x1FE9DB, 1, "MainRAM"),
    5:  (0x1FE9DC, 1, "MainRAM"),
    7:  (0x1FE9DD, 1, "MainRAM"),
    8:  (0x1FE9DE, 1, "MainRAM"),
    11: (0x1FE9DF, 1, "MainRAM"),
    14: (0x1FE9E0, 1, "MainRAM"),
}

# Green laser sanity bitmasks
SHARED_LASER_SANITY = {
    1:  (0x1FE9C8, 1, "MainRAM"),
    2:  (0x1FE9C9, 1, "MainRAM"),
    3:  (0x1FE9CA, 1, "MainRAM"),
    4:  (0x1FE9CB, 1, "MainRAM"),
    5:  (0x1FE9CC, 1, "MainRAM"),
    7:  (0x1FE9CD, 1, "MainRAM"),
    8:  (0x1FE9CE, 1, "MainRAM"),
    10: (0x1FE9CF, 1, "MainRAM"),
    11: (0x1FE9D0, 1, "MainRAM"),
    13: (0x1FE9D1, 1, "MainRAM"),
    14: (0x1FE9D2, 1, "MainRAM"),
}

# Death link
BUZZ_HEALTH_ADDR = (0x0B221E, 1, "MainRAM")
BUZZ_STATE_ADDR  = (0x0A155C, 1, "MainRAM")
BUZZ_DEATH_ADDR  = (0x0A136E, 1, "MainRAM")  # == 2 means Buzz has died (in-level)

# ============================================================
# ITEM NAME -> ACTION MAP
# ============================================================

# Bitmasks for move unlocks (SHARED_MOVE_UNLOCKS_LOW bits 0-7)
MOVE_BITS_LOW = {
    # "Spin" is now "Progressive Spin" (level-based, handled in _process_items);
    # it still sets bit 0 there so the spin move works from level 1.
    "Stomp":       1,
    "Double Jump": 2,
    "Visor":       3,
    "Ledge Grab":  4,
    "Pole Climb":  5,
    "Pole Vault":  6,
    "Push":        7,
}
# Bit 0 of HIGH byte
MOVE_BIT_ROPE = 0

# Level unlock bitmasks (hover IDs 7-14 = low byte, 15-21 = high byte)
LEVEL_UNLOCK_BITS = {
    "Andy's House Unlock":          (7,  False),  # hover 7
    "Andy's Neighborhood Unlock":   (8,  False),
    "Bombs Away! Unlock":           (9,  False),
    "Construction Yard Unlock":     (10, False),
    "Alleys and Gullies Unlock":    (11, False),
    "Slime Time Unlock":            (12, False),
    "Al's Toy Barn Unlock":         (13, False),
    "Al's Space Land Unlock":       (14, False),
    "Toy Barn Encounter Unlock":    (15, True),   # hover 15 = high byte bit 0
    "Elevator Hop Unlock":          (16, True),
    "Al's Penthouse Unlock":        (17, True),
    "The Evil Emperor Zurg Unlock": (18, True),
    "Airport Infiltration Unlock":  (19, True),
    "Tarmac Trouble Unlock":        (20, True),
    "Final Showdown Unlock":        (21, True),
}

# Level name -> hover id, derived from the unlock items so the two can never
# disagree. AP location names use "Prospector Showdown" where the unlock item is
# "Final Showdown Unlock", which is the one name that has to be spelled out.
LEVEL_NAME_TO_HOVER = {n[:-len(" Unlock")]: h for n, (h, _) in LEVEL_UNLOCK_BITS.items()}
LEVEL_NAME_TO_HOVER["Prospector Showdown"] = 21

# LINEAR-mode unlock derivation, mirroring the Lua's compute_linear_unlocks /
# apply_linear_area exactly (ts2.lua AREA_LEVELS / AREA_UNLOCKED / BOSS_GATE).
# Kept here because in linear mode the Lua OWNS the unlock bitmask in RAM -- and a
# player who reloads the Lua while standing inside a level leaves that mask at 0
# until they walk back to the map, which is precisely the window the failsafes
# exist to cover. Tickets and tokens are both counted from items_received, so this
# derivation cannot be reached by walking somewhere the game should not allow.
LINEAR_AREA_UNLOCKED = {
    0: (7, 8),
    1: (7, 8, 10, 11),
    2: (7, 8, 10, 11, 13, 14),
    3: (7, 8, 10, 11, 13, 14, 16, 17),
    4: (7, 8, 10, 11, 13, 14, 16, 17, 19, 20),
}
# Bosses already beaten in an earlier area stay enterable ("special" in the Lua).
LINEAR_AREA_SPECIAL = {0: (), 1: (9,), 2: (), 3: (), 4: ()}
# Bosses the area offers, each still gated on its own token requirement.
LINEAR_AREA_BOSS = {
    0: (9,), 1: (12,), 2: (9, 12, 15), 3: (9, 12, 15, 18), 4: (9, 12, 15, 18),
}
# Boss hover -> the slot_data key holding its token gate.
LINEAR_BOSS_GATE_KEY = {
    9:  "bombs_away_token_gate",
    12: "slime_time_token_gate",
    15: "toy_barn_encounter_token_gate",
    18: "evil_emperor_zurg_token_gate",
    21: "linear_final_showdown_token_gate",
}


# Gadget item -> shared address
GADGET_ITEM_TO_ADDR = {
    "Cosmic Shield - Andy's House":         SHARED_GADGET_COSMIC_ANDYS,
    "Rocket Boots - Andy's Neighborhood":   SHARED_GADGET_ROCKET_NEIGHBORHOOD,
    "Disc Launcher - Construction Yard":    SHARED_GADGET_DISC_CONSTRUCTION,
    "Grappling Hook - Alleys and Gullies":  SHARED_GADGET_GRAPPLE_ALLEYS,
    "Disc Launcher - Alleys and Gullies":   SHARED_GADGET_DISC_ALLEYS,
    "Rocket Boots - Alleys and Gullies":    SHARED_GADGET_ROCKET_ALLEYS,
    "Rocket Boots - Al's Toy Barn":         SHARED_GADGET_ROCKET_TOYBARN,
    "Disc Launcher - Al's Toy Barn":        SHARED_GADGET_DISC_TOYBARN,
    "Hover Boots - Al's Toy Barn":          SHARED_GADGET_HOVER_TOYBARN,
    "Cosmic Shield - Al's Space Land":      SHARED_GADGET_COSMIC_SPACELAND,
    "Grappling Hook - Elevator Hop":        SHARED_GADGET_GRAPPLE_ELEVATOR,
    "Cosmic Shield - Al's Penthouse":       SHARED_GADGET_COSMIC_PENTHOUSE,
    "Hover Boots - Airport Infiltration":   SHARED_GADGET_HOVER_AIRPORT,
    "Rocket Boots - Tarmac Trouble":        SHARED_GADGET_ROCKET_TARMAC,
}

# Missing part item -> shared address
PART_ITEM_TO_ADDR = {
    "Missing Ear":   SHARED_EAR_RECEIVED,
    "Missing Eye":   SHARED_EYE_RECEIVED,
    "Missing Arm":   SHARED_ARM_RECEIVED,
    "Missing Foot":  SHARED_FOOT_RECEIVED,
    "Missing Mouth": SHARED_MOUTH_RECEIVED,
}

# Trap item -> shared address
TRAP_ITEM_TO_ADDR = {
    "Narrow Vision Trap":       SHARED_TRAP_NARROW_VISION,
    "Invincible Enemies Trap":  SHARED_TRAP_INVINCIBLE_ENEMIES,
    "Freeze Buzz Trap":         SHARED_TRAP_FREEZE_BUZZ,
    "Cutscene Trap":            SHARED_TRAP_CUTSCENE,
    "Damage Buzz Trap":         SHARED_TRAP_DAMAGE_BUZZ,
    "Dizzy Buzz":               SHARED_TRAP_DIZZY_BUZZ,
    "Eject Buzz Trap":          SHARED_TRAP_EJECT_BUZZ,
    "No Time to Lose Trap":     SHARED_TRAP_NO_TIME_TO_LOSE,
    "WHOA! Trap":               SHARED_TRAP_WHOA,
    "Buzz Is Hearing Voices Trap": SHARED_TRAP_HEARING_VOICES,
    "Jump Scare Trap":          SHARED_TRAP_JUMP_SCARE,
}

# One-shot filler -> its delivery queue (the traps above are one-shots too).
ONE_SHOT_TO_ADDR = {
    "1 Life":          SHARED_FILLER_EXTRA_LIFE,
    "Extra Battery":   SHARED_FILLER_HEALTH_UP,
    "Invincible Buzz": SHARED_FILLER_INVINCIBLE_BUZZ,
    "Buzz Quip":       SHARED_FILLER_BUZZ_QUIP,
}


def _delivered_file():
    """4.0.0 (#42): where this computer keeps how many of each one-shot item it
    has handed to the game, per seed and slot."""
    try:
        import Utils
        if hasattr(Utils, "cache_path"):
            return Utils.cache_path("toystory2", "delivered.json")
        return Utils.user_path("toystory2_delivered.json")
    except Exception:
        return None


def _delivered_read_all() -> dict:
    import json
    import os
    path = _delivered_file()
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _delivered_load(key):
    """This seed and slot's record ({item name: count}), or None if there is none."""
    if not key:
        return None
    rec = _delivered_read_all().get(key)
    if not isinstance(rec, dict):
        return None
    try:
        return {str(k): int(v) for k, v in rec.get("counts", {}).items()}
    except Exception:
        return None


def _delivered_by_addr(counts: dict) -> dict:
    """A record ({item name: count}) as the client's {queue address: count}."""
    out = {}
    for name, n in (counts or {}).items():
        a = (TRAP_ITEM_TO_ADDR.get(name) or ONE_SHOT_TO_ADDR.get(name) or (None,))[0]
        if a is not None:
            out[a] = out.get(a, 0) + int(n)
    return out


def _delivered_save(key, counts: dict) -> None:
    """Store the record, keeping the 40 most recent seeds."""
    if not key:
        return
    import json
    import os
    import time
    path = _delivered_file()
    if not path:
        return
    try:
        data = _delivered_read_all()
        data[key] = {"t": time.time(), "counts": {k: int(v) for k, v in counts.items()}}
        if len(data) > 40:
            keep = sorted(data, key=lambda k: data[k].get("t", 0) if isinstance(data[k], dict) else 0)[-40:]
            data = {k: data[k] for k in keep}
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except Exception:
        logger.debug("[TS2] could not save the delivered-items record", exc_info=True)


# Coin bundle item -> shared address
COIN_BUNDLE_TO_ADDR = {
    "Coin Bundle - Andy's House":           SHARED_COIN_ITEM_ANDYS_HOUSE,
    "Coin Bundle - Andy's Neighborhood":    SHARED_COIN_ITEM_NEIGHBORHOOD,
    "Coin Bundle - Construction Yard":      SHARED_COIN_ITEM_CONSTRUCTION,
    "Coin Bundle - Alleys and Gullies":     SHARED_COIN_ITEM_ALLEYS,
    "Coin Bundle - Al's Toy Barn":          SHARED_COIN_ITEM_TOY_BARN,
    "Coin Bundle - Al's Space Land":        SHARED_COIN_ITEM_SPACE_LAND,
    "Coin Bundle - Elevator Hop":           SHARED_COIN_ITEM_ELEVATOR,
    "Coin Bundle - Al's Penthouse":         SHARED_COIN_ITEM_PENTHOUSE,
    "Coin Bundle - Airport Infiltration":   SHARED_COIN_ITEM_AIRPORT,
    "Coin Bundle - Tarmac Trouble":         SHARED_COIN_ITEM_TARMAC,
}

# Token detection: in-game level_id -> hover_id (for SHARED_TOKENS_COLLECTED),
# level_id -> level display name, and bit value -> token name.
TOKEN_HOVER_BY_LEVEL = {
    1: 7, 2: 8, 6: 9, 4: 10, 5: 11, 3: 12, 7: 13, 8: 14,
    9: 15, 10: 16, 11: 17, 12: 18, 13: 19, 14: 20, 15: 21,
}
TOKEN_LEVEL_NAME_BY_LEVEL = {
    1: "Andy's House", 2: "Andy's Neighborhood", 6: "Bombs Away!",
    4: "Construction Yard", 5: "Alleys and Gullies", 3: "Slime Time",
    7: "Al's Toy Barn", 8: "Al's Space Land", 9: "Toy Barn Encounter",
    10: "Elevator Hop", 11: "Al's Penthouse", 12: "The Evil Emperor Zurg",
    13: "Airport Infiltration", 14: "Tarmac Trouble", 15: "Prospector Showdown",
}

# In-game level id -> PopTracker tab title (autotab via AP data storage).
# Boss levels (3,6,9,12,15) all share the single "Bosses" tab; unknown ids
# (menu/hub) are intentionally absent so the tracker tab is left unchanged.
LEVEL_TO_TAB = {
    1: "Andy's House", 2: "Andy's Neighborhood", 4: "Construction Yard",
    5: "Alleys and Gullies", 7: "Al's Toy Barn", 8: "Al's Space Land",
    10: "Elevator Hop", 11: "Al's Penthouse", 13: "Airport Infiltration",
    14: "Tarmac Trouble",
    3: "Bosses", 6: "Bosses", 9: "Bosses", 12: "Bosses", 15: "Bosses",
}
TOKEN_BIT_TO_NAME = {
    1:  "Hamm's 50 Coins Token",
    2:  "Missing Toys Token",
    4:  "Race Token",
    8:  "Hidden Token",
    16: "Boss Token",
}

# ============================================================
# LOCATION NAME -> CHECK DETECTION
# ============================================================

# Boss defeat locations
BOSS_DEFEAT_LOCATIONS = {
    "Bombs Away! - Defeat Reward 1":            35,
    "Bombs Away! - Defeat Reward 2":            35,
    "Slime Time - Defeat Reward 1":             38,
    "Slime Time - Defeat Reward 2":             38,
    "Toy Barn Encounter - Defeat Reward 1":     41,
    "Toy Barn Encounter - Defeat Reward 2":     41,
    "The Evil Emperor Zurg - Defeat Reward 1":  44,
    "The Evil Emperor Zurg - Defeat Reward 2":  44,
}

# Level ID -> game level ID mapping
LEVEL_ID_ADDR = (0x0A16A8, 1, "MainRAM")
CUTSCENE_ACTIVE_ADDR = (0x1FE97E, 1, "MainRAM")  # Lua sets 1 while a cutscene trap plays; pause checks

# Boss defeat screen IDs
BOSS_DEFEAT_SCREENS = {35, 38, 41, 44}

# Token location -> (level_id, token_bit)
# Token bitmasks: 0x0C1618-0x0C1625 (1 byte per level, hover 7-20)
TOKEN_ADDR_BASE = 0x0C1618
HOVER_TO_LEVEL_OFFSET = {
    7: 0, 8: 1, 9: 2, 10: 3, 11: 4, 12: 5,
    13: 6, 14: 7, 15: 8, 16: 9, 17: 10, 18: 11, 19: 12, 20: 13,
}

# Rex addresses per level
REX_ADDR_LOW_BITS = {
    1:  0,  # Andy's House
    2:  1,  # Andy's Neighborhood
    4:  2,  # Construction Yard (bit 2 of low byte)
    5:  3,
    7:  4,
    8:  5,
}
REX_ADDR_HIGH_BITS = {
    10: 0,
    11: 1,
    13: 2,
    14: 3,
}

# ── SHARED LOCATION MAPS (used by both check + restore) ──────

TOY_LEVEL_MAP = {
    1:  ("Sheep",          "Andy's House",         ["Basement","Living Room","Kitchen","Attic","Garage"]),
    2:  ("Soldier",        "Andy's Neighborhood",  ["Molehill","Clothes Line","Swing","Pool Plant","Tree"]),
    4:  ("Worker Tike",    "Construction Yard",    ["Wheelbarrow","Filing Cabinets","Bulldozer","Construction Floor 1","Boss Arena"]),
    5:  ("Duck",           "Alleys and Gullies",   ["Pool Behind Construction","Hidden Near Race","Incline Parasol","Window Sill","Rain Gutter"]),
    7:  ("Chick",          "Al's Toy Barn",        ["Complete Race","Gumball Machines","Shipping Boxes","Near Basketballs","End of Long Aisle"]),
    8:  ("Alien",          "Al's Space Land",      ["Ballpit","Planet Mobile","End of Race","Middle of Zurg Aisle","End of Zurg Aisle"]),
    10: ("Mouse",          "Elevator Hop",         ["Electrical Room","Next to Rex","Control Room","Side of Elevator Shaft","Top of Elevator"]),
    11: ("Critter",        "Al's Penthouse",       ["Living Room","Kitchen","Bathroom","Train Bed","Woody Room"]),
    13: ("Passenger Tike", "Airport Infiltration", ["Near Start","Top of Conveyor Belts","Near Boss Arena","Top of Jet","Scaffolding"]),
    14: ("Luggage",        "Tarmac Trouble",       ["Top of Plane","Zone 2 Cart","Zone 8","Zone 6 Conveyor Belt","Zone 4"]),
}

BATTERY_LOCATIONS = {
    1:  ["Andy's House - Battery - Andy's Room", "Andy's House - Battery - Attic",
         "Andy's House - Battery - Basement", "Andy's House - Battery - Garage",
         "Andy's House - Battery - Living Room", "Andy's House - Battery - Handrail"],
    2:  ["Andy's Neighborhood - Battery - Lawnmower Yard", "Andy's Neighborhood - Battery - Washing Machine",
         "Andy's Neighborhood - Battery - Pool Yard", "Andy's Neighborhood - Battery - Swing",
         "Andy's Neighborhood - Battery - Top of Tree"],
    6:  ["Bombs Away! - Battery - Back Right", "Bombs Away! - Battery - Back Left",
         "Bombs Away! - Battery - Front Left", "Bombs Away! - Battery - Front Right"],
    4:  ["Construction Yard - Battery - Bulldozer", "Construction Yard - Battery - Boss Arena Front Left",
         "Construction Yard - Battery - Boss Arena Back Left", "Construction Yard - Battery - Boss Arena Back Right"],
    5:  ["Alleys and Gullies - Battery - Behind Construction", "Alleys and Gullies - Battery - Balcony Fence",
         "Alleys and Gullies - Battery - Boss Arena"],
    7:  ["Al's Toy Barn - Battery - Gumball Machine", "Al's Toy Barn - Battery - Ventilation Shaft",
         "Al's Toy Barn - Battery - Between Bicycles", "Al's Toy Barn - Battery - Cardboard Boxes",
         "Al's Toy Barn - Battery - Boss Arena"],
    8:  ["Al's Space Land - Battery - Boss Arena", "Al's Space Land - Battery - Arcade Cabinet",
         "Al's Space Land - Battery - Blue Shelves", "Al's Space Land - Battery - Red Shelf",
         "Al's Space Land - Battery - Race Blue Shelf"],
    9:  ["Toy Barn Encounter - Battery - South", "Toy Barn Encounter - Battery - North",
         "Toy Barn Encounter - Battery - East", "Toy Barn Encounter - Battery - West"],
    11: ["Al's Penthouse - Battery - Under Table", "Al's Penthouse - Battery - Bathroom",
         "Al's Penthouse - Battery - Kitchen", "Al's Penthouse - Battery - Train Bed",
         "Al's Penthouse - Battery - Television"],
    13: ["Airport Infiltration - Battery - Luggage Pile", "Airport Infiltration - Battery - Near Hidden Token",
         "Airport Infiltration - Battery - Boss Arena"],
    14: ["Tarmac Trouble - Battery - Road Opposite Zone 8", "Tarmac Trouble - Battery - Helicopter Pad",
         "Tarmac Trouble - Battery - Zone 3", "Tarmac Trouble - Battery - Green Slime Maze",
         "Tarmac Trouble - Battery - Boss Arena"],
}

LIFE_LOCATIONS = {
    1:  ["Andy's House - Life - Crib", "Andy's House - Life - Living Room", "Andy's House - Life - Garage"],
    2:  ["Andy's Neighborhood - Life - Top of Swing"],
    4:  ["Construction Yard - Life - Top of Bulldozer", "Construction Yard - Life - Roof of Green Building"],
    5:  ["Alleys and Gullies - Life - Pool Behind Construction", "Alleys and Gullies - Life - Lily Pad Behind Race", "Alleys and Gullies - Life - Window Sill"],
    7:  ["Al's Toy Barn - Life - Tennis Ball Isle"],
    8:  ["Al's Space Land - Life - Planet Mobile"],
    11: ["Al's Penthouse - Life - Fireplace"],
    14: ["Tarmac Trouble - Life - Zone 6"],
}

LASER_LOCATIONS = {
    1:  "Andy's House - Green Laser",
    2:  "Andy's Neighborhood - Green Laser",
    3:  "Slime Time - Green Laser",
    4:  "Construction Yard - Green Laser",
    5:  "Alleys and Gullies - Green Laser",
    7:  "Al's Toy Barn - Green Laser",
    8:  "Al's Space Land - Green Laser",
    10: "Elevator Hop - Green Laser",
    11: "Al's Penthouse - Green Laser",
    13: "Airport Infiltration - Green Laser",
    14: "Tarmac Trouble - Green Laser",
}

REX_LOCATIONS = {
    ("low", 0): "Andy's House - Talk to Rex",
    ("low", 1): "Andy's Neighborhood - Talk to Rex",
    ("low", 2): "Construction Yard - Talk to Rex",
    ("low", 3): "Alleys and Gullies - Talk to Rex",
    ("low", 4): "Al's Toy Barn - Talk to Rex",
    ("low", 5): "Al's Space Land - Talk to Rex",
    ("high", 0): "Elevator Hop - Talk to Rex",
    ("high", 1): "Al's Penthouse - Talk to Rex",
    ("high", 2): "Airport Infiltration - Talk to Rex",
    ("high", 3): "Tarmac Trouble - Talk to Rex",
}

# Hint Block Sanity. Current-level scoped 16-bit mask/seed (matches the Lua).
# Mask is in the safe Lua-managed 0x1FF9xx region (an address above the feed
# buffer held game garbage on load and fired phantom checks). 16-bit because
# Andy's House has 9 blocks. The seed is read-only -> Lua and only affects dialog,
# so its location above the feed buffer is fine (a stale read can't cause a send).
SHARED_HINT_MASK = (0x1FE9C2, 2, "MainRAM")
SHARED_HINT_SEED = (0x1FEA83, 2, "MainRAM")
# Per-level ORDERED hint location names. The order MUST match the Lua HINT_BLOCKS
# table exactly (bit i-1 = entry i).
HINT_LOCATIONS = {
    1: [
        "Andy's House - Hint Block - Andy's Room Bookshelf",
        "Andy's House - Hint Block - Andy's Room Bed",
        "Andy's House - Hint Block - Andy's Room Dresser Shelf",
        "Andy's House - Hint Block - Andy's Room Crib",
        "Andy's House - Hint Block - Top of Stairs",
        "Andy's House - Hint Block - Attic",
        "Andy's House - Hint Block - Bottom of Stairs",
        "Andy's House - Hint Block - Top of Garage",
        "Andy's House - Hint Block - Living Room Recliner",
    ],
    2: [
        "Andy's Neighborhood - Hint Block - Lawnmower Yard",
    ],
    4: [
        "Construction Yard - Hint Block - Paint Can Room",
    ],
    7: [
        "Al's Toy Barn - Hint Block - Hay Bale Ride",
    ],
    10: [
        "Elevator Hop - Hint Block - East Shortcut Fan",
        "Elevator Hop - Hint Block - West Shortcut Fan",
        "Elevator Hop - Hint Block - Control Room",
    ],
    11: [
        "Al's Penthouse - Hint Block - Bathtub",
        "Al's Penthouse - Hint Block - Train Bed",
    ],
    14: [
        "Tarmac Trouble - Hint Block - Light Puzzle",
    ],
}

COIN_LEVEL_ADDR_MAP = {
    "Andy's House":         SHARED_COINS_ANDYS_HOUSE,
    "Andy's Neighborhood":  SHARED_COINS_NEIGHBORHOOD,
    "Construction Yard":    SHARED_COINS_CONSTRUCTION,
    "Alleys and Gullies":   SHARED_COINS_ALLEYS,
    "Al's Toy Barn":        SHARED_COINS_TOY_BARN,
    "Al's Space Land":      SHARED_COINS_SPACE_LAND,
    "Elevator Hop":         SHARED_COINS_ELEVATOR,
    "Al's Penthouse":       SHARED_COINS_PENTHOUSE,
    "Airport Infiltration": SHARED_COINS_AIRPORT,
    "Tarmac Trouble":       SHARED_COINS_TARMAC,
}

# ── COINSANITY 1-COIN (DESCRIPTIVE) DETECTION + SUPPRESSION ────────────────
# When coinsanity_checks_bundle_size == 1, each coin is its own AP check. The
# CLIENT (not the Lua) does per-coin detection AND suppression: it reads each
# coin's RAM, sends the descriptive location, and writes the "collected" value
# so checked coins stay gone (coins never respawn while coinsanity is on). The
# Lua's coin-currency economy is count-based and untouched by any of this.
#   * regular coins (addr >= 0x0C7400): 4-byte. Uncollected = a varied per-coin
#       value (often a signed coordinate, so the high bit alone is meaningless);
#       collected == the word becomes EXACTLY 0x80000000. Suppress by writing
#       0x80000000 EVERY tick (they respawn to their uncollected value on level
#       re-entry, so an entry-window-only write let checked coins come back).
#   * enemy / plane (addr <  0x0C7400): 1-byte health; 0 = killed. Suppress by
#       writing 0 EVERY tick (they respawn mid-level).
#   * miniboss      : detected once, NEVER suppressed (must respawn for its Boss
#       token).
#   * plane_box     : detected normally, but only suppressed once EVERY plane in
#       the same level+area is checked (it respawns until then).
# 1-byte detection is gated by a short arming delay after entry AND a "seen-alive"
# requirement (health was > 0 at least once this visit) so an unspawned/garbage 0
# can never fire a phantom check.
COIN_DESC_REG_LO           = 0x0C7400

# The enemy/actor array. Every enemy health address in logic_data except four
# sits exactly on this grid, and the respawn countdown is the u16 four bytes
# below the health byte. The four exceptions (Alleys and Gullies Zurg Boats,
# one Andy's Neighborhood Propeller Zurg Robot) are health bytes at +50 / +98
# INSIDE a record, so their addr-4 is unrelated memory and is never written.
# 3.3.0: checked planes / boats the Lua keeps despawned every frame.
# 0x1FE840: tag 0xA5, level id, count, then count x 3-byte addresses.
KEEP_GONE_ADDR    = 0x1FE840
KEEP_GONE_TAG     = 0xA5
KEEP_GONE_MAX     = 30
ENEMY_SLOT_BASE   = 0x0C2F1A
ENEMY_SLOT_STRIDE = 152
ENEMY_CD_OFFSET   = -4


def _enemy_has_countdown_slot(addr: int) -> bool:
    """True when addr is the health byte at the START of an actor record."""
    return addr >= ENEMY_SLOT_BASE and (addr - ENEMY_SLOT_BASE) % ENEMY_SLOT_STRIDE == 0


# ── DIAGNOSTIC A/B SWITCH: enemy despawn suppression ──
# Killed enemies are kept dead by re-writing their 1-byte health to 0 EVERY
# tick, for every checked enemy in the level, whether or not the game has that
# actor spawned right now. Set this False to stop those writes entirely.
#
# What changes with it off: killed enemies come back to life when you re-enter
# their zone. That is COSMETIC ONLY -- the AP check was already sent, re-killing
# one is deduped against the server, and no location can fire twice.
#
# What it proves: if Tarmac Trouble stops freezing with this False, the
# suppression write is the cause and the fix belongs here, not in the Lua.
TS2_SUPPRESS_ENEMIES = True

# ── HOW killed enemies are kept dead ──
#   "health" -- re-assert health = 0 every tick (what shipped).
#   "timer"  -- pin the actor's respawn countdown so it never comes back, and
#               only force health to 0 when the game has actually respawned it.
#
# Why "timer" exists: a killed enemy is on a respawn cycle the whole time you
# are in the level. Zeroing health does not stop that cycle -- the countdown
# keeps running, the game respawns the enemy when it expires, and the client
# kills it again. Every checked enemy, every interval (1800 frames = 30s in
# Tarmac Trouble), for as long as you are in the level. Each forced kill runs
# the engine's death path at a moment nothing chose. Pinning the countdown
# means the respawn never happens, so neither does the forced kill.
#
# Applied to kind == "enemy" only. 16 toy-plane entries also sit on the actor
# grid and would qualify, but the countdown was only ever verified on enemies,
# so planes keep the plain health write until timer mode is proven.
TS2_SUPPRESS_MODE = "timer"

# game_watcher TICKS -- NOT frames -- in a level before "timer" mode may write a
# countdown. watcher_timeout is 0.5s, so this is ticks*0.5 seconds; the old value
# of 120 was written as if it were the Lua object scanner's 120 FRAMES (2s) but
# actually meant 60 SECONDS, which is longer than two full Tarmac respawn cycles
# (1800 frames = 30s) -- timer mode would not have been exercised until the
# damage it prevents had already happened twice.
#
# _check_locations already requires 15 stable ticks on the level id before
# _process_coins runs at all, so the real delay is (15 + this) * 0.5s ~= 12.5s.
# The load window is long past by then, and the per-enemy "seen ALIVE this visit"
# gate below is the actual proof that a record is built. Until BOTH are satisfied
# the client does precisely what it always did: health = 0.
TS2_SUPPRESS_TIMER_SETTLE = 10

# ── EARLY ENEMY SUPPRESSION (2.3.1) ──
# Killed enemy and plane drops used to stay visible for the first 7.5 seconds of
# a level -- not because of anything enemy-specific, but because the 15-tick
# stability guard gates _check_locations as a whole, and the watcher ticks about
# twice a second. Coins bypass that guard via _suppress_known_coins; this extends
# the same treatment to the 1-byte drops.
#
# It is the SAME health-0 write the client already performs for every checked
# enemy on every tick, spawned or not -- only the timing changes. Timer mode
# still takes over once it has watched a countdown and earned its record; this
# just covers the window before that, which is what the client did anyway.
#
# Set False to go back to 7.5 seconds. It is its own switch rather than reusing
# TS2_SUPPRESS_ENEMIES because that one disables enemy suppression outright,
# which is a much bigger hammer than "do it later". Worth reaching for if a level
# freezes on entry -- the load window is the one place this write has not been
# exercised, and there is an unresolved note above suspecting it in a Tarmac
# Trouble freeze.
TS2_SUPPRESS_ENEMIES_EARLY = True
COIN_DESC_ARM_TICKS        = 6    # ticks in-level before 1-byte detection arms
# ── EARLY-LEVEL COINS (3.0.0) ──
# A coin taken in the first seconds of a level could miss its check: detection
# only starts after the 15-tick settle guard (~7.5 s), so a coin grabbed before
# then was never "seen alive" and had to sit through COIN_LOAD_SETTLE_TICKS (30 s
# more) before the at-start fallback sent it -- leave sooner and it never went.
#   * COIN_OBSERVE_EARLY: watch 4-byte coins for "alive" during the guard too.
#     Observing decides nothing; the collected decision still waits for the
#     guard and the arm delay, by which point the load transient is long gone.
#   * COIN_AT_START_FAST_TICKS: once the level is clearly loaded (at least
#     COIN_LOADED_FRACTION of its unchecked 4-byte coins have shown their value),
#     a coin that has read the collected sentinel for this many ticks since the
#     guard is collected. The 60-tick rule stays as the backstop.
# Enemies keep the old gate: an unspawned enemy reads 0 exactly like a dead one,
# so "seen alive" cannot be relaxed for them.
COIN_OBSERVE_EARLY         = True
COIN_AT_START_FAST_TICKS   = 6
COIN_LOADED_FRACTION       = 0.75
COIN_LOAD_SETTLE_TICKS     = 60   # A 4-byte coin that reads the collected sentinel
                                  # (0x80000000) continuously for this many ticks
                                  # from level entry — never once showing its
                                  # uncollected coordinate value — is treated as
                                  # collected even without a prior "seen alive"
                                  # sighting. This catches a coin grabbed the instant
                                  # the level starts (e.g. the Tarmac Trouble at-start
                                  # coin right in front of Buzz), which the player can
                                  # take before the client ever polls it alive. Safe
                                  # because a genuinely uncollected coin shows its
                                  # coordinate value once the level finishes loading
                                  # (the 0x80000000 load transient lasts only a few
                                  # frames), so distant uncollected coins reset the
                                  # streak and never trip it. Tunable: raise if a slow
                                  # load ever false-fires; lower to catch it sooner.

# In-game level id for each coin level (matches the rest of the client).
COIN_DESC_LEVEL_ID = {
    "Andy's House": 1, "Andy's Neighborhood": 2, "Construction Yard": 4,
    "Alleys and Gullies": 5, "Al's Toy Barn": 7, "Al's Space Land": 8,
    "Elevator Hop": 10, "Al's Penthouse": 11, "Airport Infiltration": 13,
    "Tarmac Trouble": 14,
}
# Coin level ORDER — the index here (li) must match __init__.py's COIN_LEVELS so
# the descriptive ids (LOC_BASE + 5000 + li*150 + coin.idx) line up exactly.
COIN_DESC_LEVEL_ORDER = [
    "Andy's House", "Andy's Neighborhood", "Construction Yard",
    "Alleys and Gullies", "Al's Toy Barn", "Al's Space Land",
    "Elevator Hop", "Al's Penthouse", "Airport Infiltration", "Tarmac Trouble",
]

_COIN_DESC_CACHE = None
def _build_coin_desc_tables():
    """Build per-level coin detection/suppression tables from logic_data:
      table[level_id]      = [ {addr,size,kind,area,id}, ... ]  in coin idx order
      area_planes[(lid,a)] = set of plane location ids in that level+area
      levelmeta[level_id]  = (level_name, level_index)
    """
    table, area_planes, levelmeta = {}, {}, {}
    try:
        from .logic_data import COIN_DATA as _CD
        from .locations import LOC_BASE
    except Exception as e:
        logger.error(f"[TS2] coin-desc table build failed: {e}")
        return table, area_planes, levelmeta
    desc_off, per_level = LOC_BASE + 5000, 150
    for li, name in enumerate(COIN_DESC_LEVEL_ORDER):
        lid = COIN_DESC_LEVEL_ID[name]
        levelmeta[lid] = (name, li)
        lst = []
        for c in _CD.get(name, []):
            size = 4 if c.addr >= COIN_DESC_REG_LO else 1
            cid = desc_off + (li * per_level) + c.idx
            lst.append({"addr": c.addr, "size": size, "kind": c.kind,
                        "area": c.area, "id": cid, "idx": c.idx})
            if c.kind == "plane":
                area_planes.setdefault((lid, c.area), set()).add(cid)
        table[lid] = lst
    return table, area_planes, levelmeta

def _coin_desc_tables():
    global _COIN_DESC_CACHE
    if _COIN_DESC_CACHE is None:
        _COIN_DESC_CACHE = _build_coin_desc_tables()
    return _COIN_DESC_CACHE

PARTS_RESTORE = [
    (SHARED_EAR_COLLECTED,   SHARED_EAR_EXCHANGED,   "Andy's House - Missing Ear",          "Andy's House - Give Potato Head His Ear"),
    (SHARED_EYE_COLLECTED,   SHARED_EYE_EXCHANGED,   "Construction Yard - Missing Eye",     "Construction Yard - Give Potato Head His Eye"),
    (SHARED_ARM_COLLECTED,   SHARED_ARM_EXCHANGED,   "Al's Toy Barn - Missing Arm",         "Al's Toy Barn - Give Potato Head His Arm"),
    (SHARED_FOOT_COLLECTED,  SHARED_FOOT_EXCHANGED,  "Elevator Hop - Missing Foot",         "Elevator Hop - Give Potato Head His Foot"),
    (SHARED_MOUTH_COLLECTED, SHARED_MOUTH_EXCHANGED, "Airport Infiltration - Missing Mouth","Airport Infiltration - Give Potato Head His Mouth"),
]

# ============================================================
# CLIENT
# ============================================================

class ToyStory2Client(BizHawkClient):
    system = "PSX"
    game   = "Toy Story 2"
    patch_suffix = None  # No patch file needed — uses shared memory

    def __init__(self):
        super().__init__()
        self.slot_data: Optional[dict] = None
        self.quick_loads: bool = True     # set per seed on Connected
        self.jump_scare_mode: str = "full"  # 3.3.0, set per seed on Connected; /jumpscare
        self._quick_load_announced: bool = False
        self.last_item_index: int = 0
        self.checked_locations: set = set()
        self._rex_baseline_low = None
        self._rex_baseline_high = None
        self._bump_conn_gen = False
        self._conn_gen_value = 0
        self.death_link_sent: bool = False
        self._pending_deaths: int = 0
        self._death_from_link: bool = False
        self._deathlink_hooked: bool = False
        self.prev_boss_level: int = -1
        self.boss_reward_sent: set = set()
        self.restored_from_server: bool = False
        self._loc_name_to_id: Optional[dict] = None
        self._gameplay_started: bool = False
        self._last_seen_level: int = -1
        self._level_stable_ticks: int = 0
        self._last_pub_tab: Optional[str] = None  # autotab: last tab pushed to data storage
        # Delivered-count trackers for queue items (traps/filler). We track how
        # many of each we have pushed into the game's delivery queue so we never
        # rely on reading the RAM counter back (the Lua consumes/decrements it).
        # Keyed by RAM address (int). Reset on connect; rebuilt from items.
        self._delivered: dict = {}
        # Set on each connect; consumed on the first _process_items pass to seed
        # _delivered from already-received items when resyncing into an in-progress
        # game (so one-shot filler/traps are not replayed). See _process_items.
        self._seed_delivered: bool = False
        # ── coinsanity 1-coin (descriptive) per-visit state ──
        # Reset whenever the current level id changes so each entry re-arms.
        self._coin_level_cur: int = -1       # level id the coin state is tracking
        self._coin_ticks_in_level: int = 0   # ticks since we entered it
        self._coin_seen_alive: set = set()   # 1-byte coin addrs seen with health>0
        self._coin_seen_small: set = set()   # ... seen with an ordinary health 1-127 (3.3.0)
        self._coin_dead_streak: dict = {}
        # Timer-mode suppression state, per visit (see _suppress_enemies_by_timer).
        self._enemy_cd_max: dict = {}        # addr -> largest countdown seen alive
        self._enemy_cd_seen_alive: set = set()
        self._coin_dead_streak: dict = {}    # 4-byte addr -> consecutive collected-sentinel ticks (at-start fallback)
        # ── coin persistence (bundled modes) — see on_package "Connected" ──
        self._coins_collected: dict = {}     # li -> set(coin idx)
        self._coins_loaded: bool = True      # gate (set False on connect if bundled)
        self._coins_dirty: bool = False      # a datastorage Set is pending
        self._coins_pending: set = set()     # (li, idx) not yet stored on the server
        self._coins_key: Optional[str] = None
        # Levels whose shop stock has already been hinted this connection.
        self._shop_hinted: set = set()
        # Same, for the missing-toy reward, plus the last buffer we published.
        self._toy_hinted: set = set()
        self._toy_name_last = None
        self._potato_hinted: set = set()
        self._potato_name_last = None
        # Last values written to the Lua, so an unchanged sold mask or name page
        # is not re-sent 60 times a second. The name page in particular is 260
        # bytes and only changes when the player walks into a different level.
        self._shop_sold_last: Optional[list] = None
        self._shop_names_last: Optional[tuple] = None
        self._shop_reported: bool = False
        self._shop_error_logged: bool = False
        # ── Lua health beacon (see _check_lua_health) ──
        self._env_checked: bool = False
        self._env_fail_streak: int = 0
        self._env_bad_since = None               # 3.4.0: when the code first read wrong
        self._env_ver_reported: bool = False
        self._health_last: Optional[int] = None
        self._health_stalls: int = 0
        self._health_warned: bool = False
        # Beacon magic present => the loaded ts2.lua is this release. While it is
        # absent the heartbeat nag is meaningless (that ts2.lua never beats), so
        # it is replaced by the version message on a slow repeat.
        self._beacon_ok: bool = True
        self._beacon_nag: int = 0

    def _location_map(self, ctx: "BizHawkClientContext") -> dict:
        """Build (and cache) a location name -> id map. We derive it from our own
        world's location table plus the dynamic coin-bundle ID scheme, since the
        BizHawk context does not expose location_name_to_id directly."""
        if self._loc_name_to_id is not None:
            return self._loc_name_to_id

        name_to_id: dict = {}

        # Static (non-coin) locations from our own locations table.
        try:
            from .locations import LOCATION_TABLE, LOC_BASE
            for name, data in LOCATION_TABLE.items():
                if data.code is not None:
                    name_to_id[name] = data.code
        except Exception as e:
            logger.error(f"[TS2] failed to load location table: {e}")

        # Dynamic coin-bundle locations — must match __init__.py's scheme exactly:
        #   offset = LOC_BASE + 2000
        #   id = offset + (level_idx * 110) + bundle_num
        try:
            from .locations import LOC_BASE
            from .coin_data import COIN_DATA
            coin_levels = [
                "Andy's House", "Andy's Neighborhood", "Construction Yard",
                "Alleys and Gullies", "Al's Toy Barn", "Al's Space Land",
                "Elevator Hop", "Al's Penthouse", "Airport Infiltration",
                "Tarmac Trouble",
            ]
            offset = LOC_BASE + 2000
            per_level = 110
            for li, level in enumerate(coin_levels):
                coins = COIN_DATA.get(level, [])
                for bn in range(1, len(coins) + 1):
                    loc_name = f"{level} - Coin Bundle {bn}"
                    name_to_id[loc_name] = offset + (li * per_level) + bn
        except Exception as e:
            logger.error(f"[TS2] failed to build coin bundle map: {e}")

        # Hamm's Shop slots. These are NOT in LOCATION_TABLE -- like the coin
        # bundles, they are registered directly into the world's
        # location_name_to_id -- so without this block every shop lookup here
        # silently returned None. That is quiet and total: no item names on the
        # page, no hints, no sold state, and purchases that never send a check.
        #
        # Imported rather than recomputed, so the name format and the ID stride
        # cannot drift away from the apworld the way a hand-copied scheme would.
        try:
            from .locations import SHOP_MAX_STOCK, shop_location_name, shop_location_id
            coin_levels = [
                "Andy's House", "Andy's Neighborhood", "Construction Yard",
                "Alleys and Gullies", "Al's Toy Barn", "Al's Space Land",
                "Elevator Hop", "Al's Penthouse", "Airport Infiltration",
                "Tarmac Trouble",
            ]
            for li, level in enumerate(coin_levels):
                for slot in range(1, SHOP_MAX_STOCK + 1):
                    name_to_id[shop_location_name(level, slot)] = shop_location_id(li, slot)
        except Exception as e:
            logger.error(f"[TS2] failed to build Hamm's Shop map: {e}")

        # Star Command Missions (3.0.0): every possible mission location.
        try:
            from .missions import ALL_MISSION_LOCATIONS
            name_to_id.update(ALL_MISSION_LOCATIONS)
        except Exception as e:
            logger.error(f"[TS2] failed to build the mission map: {e}")

        self._loc_name_to_id = name_to_id
        return self._loc_name_to_id

    # ── ROM VALIDATION ────────────────────────────────────────

    async def validate_rom(self, ctx: "BizHawkClientContext") -> bool:
        """Check for Toy Story 2. We confirm via the shared-memory sentinel that
        our Lua writes (0xAB at 0x1FFFD0). The Lua sets this on its first frame,
        so the player must have ts2.lua loaded in BizHawk's Lua console. Note
        this does NOT verify the disc region/revision -- a non NTSC-U copy will
        pass here and then misbehave, since every address is region-specific."""
        try:
            sentinel = await read(ctx.bizhawk_ctx, [VALIDATE_ADDR])
            if sentinel[0][0] == 0xAB:
                ctx.game = self.game
                ctx.items_handling = 0b111  # receive all items
                ctx.want_slot_data = True
                # /speedup. BizHawkClient has no hook for game commands, so add it
                # to the processor's table the moment we know this is our game.
                # (also done when the client starts; this covers a client
                # started some other way)
                ts2_register_commands(ctx.command_processor)
                try:
                    from . import skip_videos
                    skip_videos.start()
                except Exception:
                    pass
                return True
        except Exception:
            pass
        return False

    # ── SLOT DATA ─────────────────────────────────────────────

    def on_package(self, ctx: "BizHawkClientContext", cmd: str, args: dict) -> None:
        if cmd == "Connected":
            self.slot_data = args.get("slot_data", {})
            self.restored_from_server = False
            self._env_checked = False
            self._env_fail_streak = 0
            self._env_bad_since = None
            self._env_ver_reported = False
            # ── STATE THAT MUST NOT SURVIVE A SEED CHANGE ────────
            # The AP client reuses ONE client object for the whole session, so
            # everything below lives on across a disconnect and reconnect. If the
            # player never closes the client between seeds -- which is the normal
            # way to test two seeds -- anything not cleared here is seed 1's
            # answer being applied to seed 2.
            #
            # checked_locations is the one that bit: location IDs are fixed per
            # location NAME, so they mean the same thing in every seed. A coin
            # collected in seed 1 stayed in this set, and seed 2's coin despawn
            # (which asks "is this id checked?") hid a coin the player had never
            # touched. It is only ever |= unioned, never rebuilt, and the server
            # repopulates it from the new seed within a tick of connecting -- so
            # clearing it here costs nothing and closes the hole.
            self.checked_locations = set()
            # Say "Quick Loads: ON/OFF" again on this connection. quick_loads itself
            # is the PLAYER's preference, not seed state, and deliberately carries.
            self._quick_load_announced = False
            _saved = _quick_load_saved(ctx)
            self.quick_loads = (_saved if _saved is not None
                                else bool(self.slot_data.get("quick_loads", 1)))
            # The Jump Scare setting: the yaml's Quieter Jump Scare, unless the
            # player changed it with /jumpscare for this seed (remembered, like
            # /speedup).
            self.jump_scare_mode = (_jump_scare_saved(ctx)
                                    or ("quiet" if self.slot_data.get("quieter_jump_scare", 0) else "full"))
            self.boss_reward_sent = set()
            self.prev_boss_level = -1
            self.death_link_sent = False
            self._conn_gen_value = 0
            # Derived caches. Built from the apworld's static tables, so they are
            # the same in every seed -- cleared anyway, because "it happens to be
            # seed-independent today" is not a thing to rely on.
            self._loc_name_to_id = None
            self._loc_hover = None
            # Lua health beacon: a warning already shown for the last seed must
            # not stay suppressed for this one.
            self._beacon_ok = False
            self._beacon_nag = 0
            self._health_last = None
            self._health_stalls = 0
            self._health_warned = False

            self.last_item_index = 0
            self._gameplay_started = False
            # Request a one-time connection-generation bump (consumed in
            # _write_settings) so the Lua clears session-only rex state for this
            # (possibly different) seed.
            self._bump_conn_gen = True
            # Capture a rex baseline on the first scan after connect: rex bits
            # already set in RAM at connect time are stale (a previous seed's talks
            # still in shared RAM, or save-state leftovers) and must NOT be sent to
            # this seed. Only bits that turn on AFTER connect are genuine talks.
            self._rex_baseline_low = None
            self._rex_baseline_high = None
            self._last_seen_level = -1
            self._level_stable_ticks = 0
            self._last_pub_tab = None
            # Remembered Shortcuts (3.2.0): re-read the seed's record per connect.
            self._sc_key = None
            self._sc_saved = None
            self._coin_level_cur = -1
            # A reconnect re-hints on the next talk. AP treats a hint for an
            # already-hinted location as a no-op, so this costs nothing beyond
            # one scout and keeps the hints correct if the player switched seeds.
            self._shop_hinted = set()
            self._toy_hinted = set()
            self._toy_name_last = None
            self._potato_hinted = set()
            self._potato_name_last = None
            self._shop_sold_last = None
            self._shop_names_last = None
            self._shop_reported = False
            self._goal_refused = False
            self._eject_seen = None
            self._eject_said_for = None
            self._lock_level, self._lock_ticks, self._lock_fired = None, 0, 0
            self._lock_xy, self._lock_moves = None, 0
            self._unlock_mask = None
            self._unlock_streak = 0
            self._unlock_ticks = 0
            self._lock_block_logged = False
            self._shop_error_logged = False
            self._coin_ticks_in_level = 0
            self._coin_seen_alive = set()
            self._coin_seen_small = set()
            self._coin_dead_streak = {}
            self._enemy_cd_max = {}
            self._enemy_cd_seen_alive = set()
            # ── Coin persistence (bundled modes: checks_bundle_size != 1) ──
            # Per-coin collected set, keyed by coin-level index li (0-9), held
            # SERVER-SIDE in AP datastorage so it survives level exits, BizHawk
            # resets, and disconnect/reconnect. In bundle-1 mode each coin is its
            # own checked_location, so checked_locations IS the record and no
            # datastorage is used. We only need the store when coins are bundled
            # and individual coins aren't AP checks; the popcount of this set then
            # drives both despawn (suppression) and how many Coin Bundle checks are
            # complete. update_coins / the auto-release seeding in the Lua are
            # untouched — this is the same client-side per-coin path that already
            # coexists with them in bundle-1 mode, just extended to all sizes.
            self._coins_collected: dict = {}   # li -> set(coin idx)
            self._coins_loaded = False         # True once the Get reply merged in
            self._coins_dirty = False          # a datastorage Set is pending
            self._coins_pending = set()        # (li, idx) not yet stored on the server
            self._coins_key = None
            self._coins_key_legacy = None
            _cs  = self.slot_data.get("coinsanity", 0)
            _bsz = self.slot_data.get("coinsanity_checks_bundle_size", 0)
            # Wallet mode needs the key just as much as a bundled Coinsanity
            # seed does — more, in fact. With Coinsanity on, "how many coins do
            # you have" is derived from the Coin Bundle items the server sent, so
            # it survives anything. With it off there are no coin locations and
            # no coin items, so DataStorage is the ONLY record that a coin was
            # ever picked up: without it a reconnect either wipes the player's
            # savings or reopens the level to be farmed again.
            _wallet = (self.slot_data.get("coin_wallet", 1) and not _cs)
            if args.get("slot") and (_wallet or (_cs and _bsz != 1)):
                # Loaded via a Get issued from the connect-restore path in
                # game_watcher (async + guaranteed post-connect, and re-issued on
                # every reconnect since restored_from_server resets here).
                # Scoped by SEED as well as slot. Team+slot alone is not unique
                # across seeds, and DataStorage outlives a generation on a room
                # that gets reused -- the same shape of mistake as the
                # checked_locations carry-over above, just with a slower fuse.
                # Falls back to the old key when the server gives us no seed name,
                # so nothing in flight loses its wallet.
                # 3.1.4: the seed name comes from slot_data first. ctx.seed_name
                # is NOT the server's seed: plain Archipelago never sets it (it
                # is only filled in when a client loads a seed file, which
                # Universal Tracker may or may not do), so two co-op clients on
                # different setups built different keys -- each wrote coins the
                # other never heard about, and nothing despawned across them.
                # slot_data is identical for everyone on the slot. The other two
                # are fallbacks for seeds generated before 3.1.2.
                _seed = (self.slot_data.get("seed_name")
                         or getattr(ctx, "server_seed_name", None)
                         or getattr(ctx, "seed_name", None))
                _base = f"ts2_coins_{args.get('team', 0)}_{args['slot']}"
                self._coins_key = f"{_base}_{_seed}" if _seed else _base
                logger.info(f"[TS2] Coin record: {self._coins_key}")
                # Read the old un-scoped key too, and merge whatever is under it.
                # Two reasons, and the second is the one that matters: a seed that
                # was already running before the key changed keeps its coins, AND
                # if seed_name were ever missing on one connect and present on the
                # next, the two connects would otherwise address different keys
                # and lose the wallet mid-run. Reading both makes the migration
                # free and the edge case harmless. Only the new key is WRITTEN, so
                # the old one is left behind rather than kept in step.
                self._coins_key_legacy = _base if self._coins_key != _base else None
            else:
                # bundle-1 or coinsanity off: nothing to load, never gate on it.
                self._coins_loaded = True
            self._delivered = {}
            # Defer one seeding pass: if we're resyncing into a game that already
            # has progress, already-received one-shot filler/traps must NOT be
            # replayed (lives refilled, batteries re-granted, traps re-fired).
            self._seed_delivered = True
            # 4.0.0 (#42): how many of each one-shot this computer has actually
            # handed to the game is kept in a small local file per seed and slot,
            # so a reconnect delivers what arrived while the client was closed
            # (once) instead of skipping it. Local rather than DataStorage so two
            # co-op players on one slot each still get their own.
            _dseed = (self.slot_data.get("seed_name")
                      or getattr(ctx, "server_seed_name", None)
                      or getattr(ctx, "seed_name", None) or "")
            self._dlv_key = f"{_dseed}_{args.get('team', 0)}_{args.get('slot', 0)}" if _dseed else None
            self._dlv_names = _delivered_load(self._dlv_key)
            self._dlv_dirty = False
            if self._dlv_names is None and self._dlv_key and not args.get("checked_locations"):
                # A seed with nothing checked yet starts its record now, empty, so
                # from the first item on every delivery is counted (a slot that
                # starts with no items used to count its first one as delivered).
                self._dlv_names = {}
                _delivered_save(self._dlv_key, {})
            # On-screen item feed tracking
            self._feed_item_index = 0
            self._feed_checked = set()
            self._feed_seq = 0
            self._feed_inited = False
            # Live feed mode (0=off,1=sent,2=received,3=both). Owned by the client
            # so the Select button can cycle it at runtime; starts at the YAML value.
            self.feed_mode = self.slot_data.get("on_screen_item_feed", 2)
            # Last-seen Select cycle counter (from the Lua); None = read baseline.
            self._feed_cycle_seen = None
            # Whether we've issued the one-time LocationScouts for the sent feed.
            self._scouts_sent = False
            # Our own pending-received-death counter. The standard AP DeathLink
            # mixin does NOT keep a queue — it just calls ctx.on_deathlink(data).
            # We override that to count incoming deaths so the game_watcher can
            # apply them to the Lua. (Relying on ctx.death_link_queue silently did
            # nothing — that attribute doesn't exist, so received deaths never
            # killed the player's Buzz.)
            self._pending_deaths = 0
            self._death_from_link = False
            if is_pc(ctx):
                # 4.0.0: the PC game handles DeathLink itself; this tracker
                # connection only follows the level and saves the room.
                import asyncio as _asyncio
                try:
                    ctx.set_notify(f"ts2_current_level_{args.get('slot', ctx.slot)}")
                except Exception:
                    pass
                _asyncio.create_task(pc_after_connect(ctx))
            elif self.slot_data.get("death_link", 0):
                import asyncio as _asyncio
                _asyncio.create_task(ctx.update_death_link(True))

                # Wrap ctx.on_deathlink ONCE. on_package/connect can fire multiple
                # times (reconnects, repeated slot_data), and naively re-wrapping
                # each time stacks the handlers: one received death then increments
                # _pending_deaths once PER layer, which killed Buzz 3x after a
                # couple of reconnects. The guard flag ensures a single wrapper.
                if not getattr(self, "_deathlink_hooked", False):
                    self._deathlink_hooked = True
                    _orig_on_deathlink = getattr(ctx, "on_deathlink", None)

                    def _on_deathlink(data, _client=self, _orig=_orig_on_deathlink):
                        _client._pending_deaths += 1
                        if _orig is not None:
                            try:
                                return _orig(data)
                            except Exception:
                                pass
                    ctx.on_deathlink = _on_deathlink
            logger.info("[TS2] Connected! Slot data received.")
            # Note: the LocationScouts that populates ctx.locations_info for the
            # "sent" feed is issued from game_watcher (see _scout_locations), once
            # the server has sent us the set of locations that actually exist in
            # this seed. Scouting the apworld's full location list here crashed the
            # server with a KeyError, because IDs not placed in this generation
            # aren't valid to scout.

        elif cmd == "Retrieved" and getattr(self, "_sc_key", None) \
                and isinstance(args.get("keys"), dict) and self._sc_key in args["keys"]:
            # 3.2.0 Remembered Shortcuts: the stored mask (None = nothing yet).
            try:
                self._sc_saved = int(args["keys"].get(self._sc_key) or 0) & SHORTCUT_MASK
            except Exception:
                self._sc_saved = 0
            # The same reply can carry the coin keys too: fall through to them.
            self._sc_retrieved_coins(args)

        elif cmd == "Retrieved":
            # Reply to our connect-time coin Get. The server returns every key we
            # asked for (value None if never set), so this always fires once and
            # un-gates coin processing even for a fresh game. UNION into the live
            # set rather than overwrite — detection may already have added coins
            # while the reply was in flight; persistence is gated until now so we
            # never wrote a partial set over the server's fuller one.
            # Both keys, unioned: the seed-scoped one and, for a seed that
            # predates the rename, the old un-scoped one.
            keys = [k for k in (getattr(self, "_coins_key", None),
                                getattr(self, "_coins_key_legacy", None)) if k]
            got = args.get("keys")
            answered = False
            for key in keys:
                if not (isinstance(got, dict) and key in got):
                    continue
                self._merge_coin_store(got.get(key))
                answered = True
            if answered:
                self._coins_loaded = True
                logger.info("[TS2] Coin persistence loaded from server.")

        elif cmd == "SetReply" and args.get("key") and args.get("key") == getattr(self, "_sc_key", None):
            # A shortcut opened on another client of this slot (co-op).
            try:
                self._sc_saved = (self._sc_saved or 0) | (int(args.get("value") or 0) & SHORTCUT_MASK)
            except Exception:
                pass

        elif cmd == "SetReply":
            # Co-op (3.1.0): two players on ONE slot share this key. We
            # SetNotify it on connect, so every coin the other player picks up
            # arrives here as soon as their client stores it. Union it in: the
            # despawn and the wallet counter read _coins_collected every tick,
            # so the coin vanishes from our game and our counter goes up too.
            # Our own writes echo back here as well, which is harmless.
            # The old key too: a co-op partner on an older client may still be
            # writing there, and this way their pickups still reach us live.
            if args.get("key") and args.get("key") in (getattr(self, "_coins_key", None),
                                                      getattr(self, "_coins_key_legacy", None)):
                added = self._merge_coin_store(args.get("value"))
                if added:
                    logger.debug(f"[TS2] {added} coin(s) collected on another client merged in.")

    def _sc_retrieved_coins(self, args: dict) -> None:
        """The coin half of a Retrieved reply that also answered the shortcut key
        (they are asked for separately, so normally this finds nothing)."""
        got = args.get("keys")
        answered = False
        for key in [k for k in (getattr(self, "_coins_key", None),
                                getattr(self, "_coins_key_legacy", None)) if k]:
            if isinstance(got, dict) and key in got:
                self._merge_coin_store(got.get(key))
                answered = True
        if answered:
            self._coins_loaded = True

    async def _process_shortcuts(self, ctx: "BizHawkClientContext") -> None:
        """3.2.0 Remembered Shortcuts. The Lua ORs a bit into SHORTCUT_ADDR when
        a shortcut is opened in the game; the client keeps the union for the
        whole seed in DataStorage (scoped by seed, like the coin record) and
        writes it back, so a shortcut stays open on any computer, after a
        BizHawk restart, and for a co-op partner.
          bit0 Andy's Neighborhood rope, bit1-3 Construction Yard switches 1-3,
          bit4-6 Elevator Hop halfway switch / top switch / elevator power,
          bit7 Al's Space Land arcade cup, bits8-13 Al's Penthouse cannons
          (4.0.0; the PC version's bits on the same key, so one slot shares them).
        Bits 0-7 are SHORTCUT_ADDR, 8-13 SHORTCUT_HI_ADDR."""
        if not self.slot_data.get("remembered_shortcuts", 0):
            return
        if not getattr(self, "_sc_key", None):
            seed = (self.slot_data.get("seed_name") or getattr(ctx, "server_seed_name", None)
                    or getattr(ctx, "seed_name", None) or "")
            self._sc_key = f"ts2_shortcuts_{ctx.team or 0}_{ctx.slot}" + (f"_{seed}" if seed else "")
            self._sc_saved = None
            try:
                await ctx.send_msgs([{"cmd": "Get", "keys": [self._sc_key]},
                                     {"cmd": "SetNotify", "keys": [self._sc_key]}])
            except Exception:
                self._sc_key = None
            return
        if self._sc_saved is None:
            return                          # wait for the server's answer
        try:
            lo, hi = await read(ctx.bizhawk_ctx, [SHORTCUT_ADDR, SHORTCUT_HI_ADDR])
            b = (lo[0] | (hi[0] << 8)) & SHORTCUT_MASK
        except Exception:
            return
        union = b | self._sc_saved
        if union != self._sc_saved:
            self._sc_saved = union
            try:
                await ctx.send_msgs([{"cmd": "Set", "key": self._sc_key, "default": 0,
                                      "want_reply": False,
                                      "operations": [{"operation": "or", "value": union}]}])
            except Exception:
                pass
        if b != union:
            await write(ctx.bizhawk_ctx, [(SHORTCUT_ADDR[0], [union & 0xFF], "MainRAM"),
                                          (SHORTCUT_HI_ADDR[0], [(union >> 8) & 0x3F], "MainRAM")])

    def _merge_coin_store(self, val) -> int:
        """Union a stored coin set into _coins_collected; returns how many new.

        Two formats share the key, and a value can hold both:
          * up to 3.0.0: {"<li>": [idx, ...]}, written with "replace"
          * 3.1.0 on:    {"<li>:<idx>": 1}, written with "update"
        The second exists for co-op. "replace" let two clients on one slot
        overwrite each other's coins; "update" merges keys, and with one key
        per coin a merge is a union, so nobody's pickup can be lost. A seed
        that started on 3.0.0 keeps its old lists (they are never rewritten)
        and adds new coins beside them."""
        if not isinstance(val, dict):
            return 0
        added = 0
        def _add(li, i):
            nonlocal added
            st = self._coins_collected.setdefault(li, set())
            if i not in st:
                st.add(i)
                added += 1
        for k, v in val.items():
            ks = str(k)
            try:
                if ":" in ks:
                    a, b = ks.split(":", 1)
                    if v:
                        _add(int(a), int(b))
                elif isinstance(v, list):
                    li = int(ks)
                    for i in v:
                        if isinstance(i, int) or (isinstance(i, str) and i.isdigit()):
                            _add(li, int(i))
            except (ValueError, TypeError):
                continue
        return added

    # ── GAME WATCHER ──────────────────────────────────────────

    async def game_watcher(self, ctx: "BizHawkClientContext") -> None:
        if not ctx.server or not ctx.slot:
            return
        if not self.slot_data:
            return

        try:
            # Write settings to shared memory
            await self._write_settings(ctx)

            # Report a dead/erroring Lua script. Cheap (2 bytes) and it is the
            # only way the player finds out, since BizHawk hides the error.
            await self._check_lua_health(ctx)

            # One-shot: connector version / AP version / disc revision.
            if not self._env_checked:
                await self._check_environment(ctx)

            # One-time scout of this seed's real locations so the "sent" feed can
            # show the item that was at a location. Done here (not in on_package)
            # because the valid location set arrives after the Connected packet.
            await self._scout_locations(ctx)

            # Restore progress from server on first tick after connect
            if not self.restored_from_server:
                await self._restore_from_server(ctx)
                # Load the server-backed per-coin set (bundled modes only). Issued
                # here so it's reliably sent after connect and re-requested on every
                # reconnect. The Retrieved reply un-gates coin processing.
                if self._coins_key and not self._coins_loaded:
                    try:
                        _keys = [self._coins_key]
                        if getattr(self, "_coins_key_legacy", None):
                            _keys.append(self._coins_key_legacy)
                        await ctx.send_msgs([{"cmd": "Get", "keys": _keys},
                                             {"cmd": "SetNotify", "keys": _keys}])
                    except Exception:
                        pass
                self.restored_from_server = True

            # Co-op (3.1.0): fold the server's checked set in every tick, not
            # just on connect. With two clients on one slot, a coin or enemy the
            # other player takes reaches us only through the server, and the
            # coin despawn reads self.checked_locations -- so without this it
            # stayed in our game until we reconnected.
            self.checked_locations |= set(ctx.checked_locations)

            # Process received items
            await self._process_items(ctx)

            # Publish the current tracker tab (autotab) every tick, independent of
            # checks, so the PopTracker pack switches tabs even on a fresh seed.
            await self._publish_autotab(ctx)

            # Remembered Shortcuts (3.2.0).
            await self._process_shortcuts(ctx)

            # Publish the current level's despawn masks (derived from the server's
            # checked_locations) to the one-direction despawn-seed bytes. Done every
            # tick so it survives a BizHawk reset without needing a reconnect.
            await self._publish_despawn_seeds(ctx)

            # Check for completed locations
            await self._check_locations(ctx)

            # Star Command Missions: a mission's star goes out with its check.
            await self._process_missions(ctx)

            # The pause menu's RANDOMIZER HINTS (4.0.0).
            await self._publish_hints(ctx)

            # Handle death link (only during active gameplay, so health reading 0
            # during a level load/transition can't be mistaken for a death).
            if self.slot_data.get("death_link", 0) and getattr(self, "_gameplay_started", False):
                await self._handle_death_link(ctx)

            # Check goal completion
            await self._refresh_unlocks(ctx)
            await self._check_goal(ctx)
            await self._check_level_lock(ctx)

            # On-screen item feed
            await self._update_item_feed(ctx)

        except Exception as e:
            logger.error(f"[TS2] game_watcher error: {e}")

    # ── ENVIRONMENT CHECKS ────────────────────────────────────

    async def _check_environment(self, ctx: "BizHawkClientContext") -> None:
        """Loudly refuse to let a mismatched setup look like a game bug.

        Three things go wrong repeatedly and all three present as "the randomizer
        is broken" rather than as what they are:
          * ts2.lua and the .apworld are from different releases
          * Archipelago is older than this world supports
          * the disc is the wrong revision (the REV 1 pressing is the usual one)

        Everything here goes through say_red so it actually renders red in the
        client, and each problem is stated with the fix in the same sentence.
        (It used to use logger.error and claim the same thing -- but the level
        never coloured anything; only print_json does. See say_red.)
        """
        problems = []

        # 1. connector version ------------------------------------------------
        try:
            v = (await read(ctx.bizhawk_ctx, [LUA_BEACON_ADDR]))[0]
        except Exception:
            return                                  # try again next tick
        if len(v) < LUA_BEACON_VER + 3 or bytes(v[:4]) != LUA_BEACON_MAGIC:
            # No magic. This is NOT "version 0.0.0" -- an older ts2.lua does not
            # write here at all, so what we just read is the game's own memory.
            # That is the whole reason for the magic: the previous check compared
            # three raw bytes, and game data is neither zero nor a real version,
            # so a genuinely mismatched setup produced no usable warning.
            problems.append(
                "ts2.lua is not from this release - it does not publish a version. "
                "Load the ts2.lua that shipped with this .apworld (v%d.%d.%d); the "
                "one currently in BizHawk will not send checks correctly. This "
                "client keeps the right one in Archipelago\\data\\lua - open "
                "it from there." % EXPECTED_LUA_VERSION)
        else:
            lua_ver = (v[LUA_BEACON_VER], v[LUA_BEACON_VER + 1], v[LUA_BEACON_VER + 2])
            if lua_ver != EXPECTED_LUA_VERSION:
                problems.append(
                    "Connector version mismatch: ts2.lua is v%d.%d.%d but this .apworld "
                    "is v%d.%d.%d. Use the ts2.lua from this release - this client "
                    "keeps it in Archipelago\\data\\lua, so open it from there."
                    % (lua_ver + EXPECTED_LUA_VERSION))

        # 2. Archipelago version ----------------------------------------------
        try:
            import Utils
            ap_ver = tuple(Utils.version_tuple)[:3]
            if ap_ver < MIN_AP_VERSION:
                problems.append(
                    "Archipelago %d.%d.%d is older than the %d.%d.%d this world needs. "
                    "Update Archipelago." % (ap_ver + MIN_AP_VERSION))
        except Exception:
            pass                                    # never block on a version probe

        # Report the connector/AP problems NOW. They are already certain, and the
        # disc probe below can bail out for several ticks (or forever, if a read
        # keeps failing) -- and every one of those paths used to `return` with
        # `problems` still in hand, throwing away the mismatch warning entirely.
        # Guarded so a retrying disc probe cannot reprint them each tick.
        if problems and not self._env_ver_reported:
            self._env_ver_reported = True
            for p in problems:
                say_red(ctx, "[TS2] " + p)

        # 3. disc revision -----------------------------------------------------
        disc_problems = []
        try:
            sig_bad = []
            for addr, expected in DISC_SIGNATURE:
                got = (await read(ctx.bizhawk_ctx, [(addr, 4, "MainRAM")]))[0]
                if int.from_bytes(got, "little") != expected:
                    sig_bad.append(addr)
            serial = (await read(ctx.bizhawk_ctx, [DISC_SERIAL_ADDR]))[0]
        except Exception:
            return

        # A serial that does not even look like one means we read too early;
        # treat that as inconclusive rather than raising a false alarm.
        serial_known = serial[:4] in (b"SLUS", b"SLES", b"SCES", b"SCUS", b"SLPS", b"SLPM")
        # 3.4.0: the false alarm. Connected while the console was still booting
        # (or reset while connected), the game's code is not in memory yet, so
        # every signature word reads wrong. That used to be reported as the
        # wrong disc revision after just three reads, and the check never ran
        # again. Now nothing is decided until the serial is readable AND the
        # code has read wrong for a while: a disc that really is REV 1 stays
        # wrong forever, a booting one comes right within seconds.
        if not serial_known and sig_bad:
            self._env_fail_streak = 0
            self._env_bad_since = None
            return                                  # inconclusive; check again later
        if sig_bad and serial.startswith(DISC_SERIAL_EXPECTED):
            import time as _time
            now = _time.monotonic()
            if getattr(self, "_env_bad_since", None) is None:
                self._env_bad_since = now
            if now - self._env_bad_since < DISC_CHECK_GRACE:
                return                              # still loading; re-check later
        if serial_known and not serial.startswith(DISC_SERIAL_EXPECTED):
            disc_problems.append(
                "Wrong disc: this is %s, but Toy Story 2 AP requires the NTSC-U "
                "release SLUS-00893." % serial.split(b"\x00")[0].decode("ascii", "replace"))
        elif sig_bad:
            # Right serial (or unknown) but the code is not where we expect it.
            # The REV 1 pressing carries the same serial and shifts the code, so
            # this is the check that actually catches it.
            disc_problems.append(
                "Wrong disc revision: the game code is not where this world expects "
                "it (%s). Toy Story 2 AP requires the ORIGINAL NTSC-U SLUS-00893 - "
                "the REV 1 pressing will not work. Playing on this disc will corrupt "
                "the game." % ", ".join("0x%06X" % a for a in sig_bad))

        self._env_checked = True
        self._env_fail_streak = 0
        self._env_bad_since = None
        # Version problems were already printed above; print whatever the disc
        # probe added, then one closing line if anything at all was wrong.
        for p in disc_problems:
            say_red(ctx, "[TS2] " + p)
        if problems or disc_problems:
            say_red(ctx, "[TS2] Fix the above before playing - checks may not send "
                         "correctly and the game may misbehave.")

    # ── LUA HEALTH ────────────────────────────────────────────

    async def _check_lua_health(self, ctx: "BizHawkClientContext") -> None:
        """Tell the player when Part 1 of ts2.lua has stopped tracking.

        BizHawk catches anything thrown inside a Lua event callback
        (NamedLuaFunction.Call -> LuaSandbox.Sandbox), logs it to the Lua Console,
        and keeps the script running. So a bug in ts2.lua does not present as a
        crash: the game plays on, this client stays connected, every read keeps
        working, and checks simply stop being sent. Players (reasonably) report
        that as "my game broke" with nothing to go on.

        ts2.lua bumps a counter every frame. This cannot false-positive on a
        paused or stalled emulator: the connector only services our socket from
        event.onframeend, so if a read round-trip succeeded at all then a frame
        advanced -- and if a frame advanced, the onframestart beat should have
        moved. A frozen counter alongside working reads can only mean the TS2
        handler itself is not running.
        """
        try:
            data = (await read(ctx.bizhawk_ctx, [LUA_BEACON_ADDR]))[0]
        except Exception:
            return
        if len(data) < LUA_BEACON_ERR + 1:
            return

        # No magic => the ts2.lua in BizHawk is not this release, so there is no
        # heartbeat to stall and these bytes are the game's own memory. Nagging
        # about a missing heartbeat here is worse than useless: it repeats every
        # few seconds (game data changes, the stall counter resets, it fires
        # again) and buries the one message that says what is actually wrong.
        # Restate THAT instead, slowly.
        if bytes(data[:4]) != LUA_BEACON_MAGIC:
            self._beacon_ok = False
            self._health_last = None
            self._health_stalls = 0
            if self._beacon_nag == 0:
                say_red(ctx,
                    "[TS2] The ts2.lua loaded in BizHawk is not from this release "
                    "(it publishes no version). Load the ts2.lua that came with this "
                    ".apworld (v%d.%d.%d) - checks may not send correctly until you do."
                    % EXPECTED_LUA_VERSION)
            # game_watcher ticks about twice a second; ~5 minutes between repeats.
            self._beacon_nag = (self._beacon_nag + 1) % 600
            return
        self._beacon_ok = True
        self._beacon_nag = 0
        beat, err = data[LUA_BEACON_BEAT], data[LUA_BEACON_ERR]

        if err == 1 and not self._health_warned:
            self._health_warned = True
            say_red(ctx,
                "[TS2] ts2.lua hit an error and has STOPPED tracking - checks are no "
                "longer being sent. Open Tools > Lua Console in BizHawk, copy the "
                "error text, and reload ts2.lua. Please report it with that text."
            )
            return

        # Compare for CHANGE, not increase: the counter wraps at 256, and loading
        # a savestate rewinds it (it lives in emulated RAM).
        if beat == self._health_last:
            self._health_stalls += 1
            # game_watcher ticks about twice a second, so 10 is roughly 5s.
            if self._health_stalls == 10 and not self._health_warned:
                self._health_warned = True
                say_red(ctx,
                    "[TS2] ts2.lua has stopped running - no heartbeat for ~5s while the "
                    "emulator is still responding. If the game is still playing, reload "
                    "ts2.lua in BizHawk's Lua Console; checks are not being sent."
                )
        else:
            self._health_stalls = 0
            self._health_warned = False
        self._health_last = beat

    # ── WRITE SETTINGS ────────────────────────────────────────

    async def _write_settings(self, ctx: "BizHawkClientContext") -> None:
        sd = self.slot_data

        # Bump the connection-generation byte ONCE per connection (flag set by the
        # Connected handler in on_package), so the Lua can detect a fresh connection
        # / seed swap and clear session-only state such as the rex talk mask. This
        # function runs every tick, so the bump MUST be gated — bumping every tick
        # made the Lua wipe rex every frame (Rex never sent).
        fresh_connection = bool(getattr(self, "_bump_conn_gen", False))

        # Quick loads switch, every tick (a savestate or reset reverts the byte).
        try:
            await write(ctx.bizhawk_ctx, [(QUICK_LOAD_ADDR[0], [0xC1 if self.quick_loads else 0xC0], "MainRAM")])
        except Exception:
            pass
        if not self._quick_load_announced:
            self._quick_load_announced = True
            logger.info("Quick Loads: " + ("ON" if self.quick_loads else "OFF") +
                        "  (type /speedup to turn " + ("off" if self.quick_loads else "on") + ")")
        if fresh_connection:
            self._bump_conn_gen = False
            try:
                cur_gen = (await read(ctx.bizhawk_ctx, [SHARED_CONN_GEN]))[0][0]
            except Exception:
                cur_gen = 0
            self._conn_gen_value = (cur_gen + 1) & 0xFF
        new_gen = getattr(self, "_conn_gen_value", 0)

        # Build settings byte: bit0=coinsanity, bit1=lifesanity, bit2=batterysanity,
        #                      bit3=laser_sanity, bit4=rexsanity, bit5=movesanity,
        #                      bit6=hintsanity, bit7=coin_wallet
        settings_byte = (
            (1 if sd.get("coinsanity", 0)          else 0) << 0 |
            (1 if sd.get("lifesanity", 0)           else 0) << 1 |
            (1 if sd.get("batterysanity", 0)        else 0) << 2 |
            (1 if sd.get("green_laser_sanity", 0)   else 0) << 3 |
            (1 if sd.get("rexsanity", 0)            else 0) << 4 |
            (1 if sd.get("movesanity", 0)           else 0) << 5 |
            (1 if sd.get("hint_block_sanity", 0)    else 0) << 6 |
            # bit7: keep physical coins between visits and stop them respawning.
            # Set for every Coinsanity-off seed -- with Coinsanity on the counter
            # is driven by the items AP sent and there is nothing to keep.
            (1 if (sd.get("coin_wallet", 1) and not sd.get("coinsanity", 0)) else 0) << 7
        )

        # Build QOL byte: bit0=RETIRED (was autosave), bit1=disc-fill, bit2=fallAnim, bit3=skipCutscenes, bit4=autocoins, bit5=startFullHealth, bit6=neverGameOver
        qol_byte = (
            # bit0 was Auto Save. The option is gone and the feature is off for
            # everyone; the Lua still reads this bit in is_auto_save(), so holding
            # it at 0 is exactly what stops savestate.saveslot(10) from firing --
            # including on an older seed whose slot_data still carries auto_save.
            (0 << 0) |
            (1 if sd.get("disc_launcher_fill_pockets", 1)        else 0) << 1 |
            (1 if sd.get("disable_falling_animation", 0)         else 0) << 2 |
            (1 if sd.get("skip_cutscenes", 1)                    else 0) << 3 |
            (1 << 4) |  # enemy-coin auto-collect: always on (required for coins)
            (1 if sd.get("start_every_level_with_full_health", 1) else 0) << 5 |
            (1 if sd.get("never_game_over", 1)                   else 0) << 6
        )

        writes = [
            # Core settings
            (SHARED_GAME_MODE[0],        [sd.get("game_mode", 0)],               "MainRAM"),
            # Mirror game mode to a SAFE scratch address (0x1FE97D), tagged with a
            # magic high nibble (0xA0=open, 0xA1=linear) so the Lua only latches a
            # value the client actually wrote — random RAM garbage almost never
            # equals 0xA0/0xA1, whereas a bare 0/1/2 could match game corruption
            # and wrongly latch the mode (which broke linear after the 1st level).
            (0x1FE97D,                   [0xA0 + sd.get("game_mode", 0)],        "MainRAM"),
            (SHARED_BUNDLE_SIZE[0],      [sd.get("coinsanity_checks_bundle_size", 5)],  "MainRAM"),
            (SHARED_RECV_BUNDLE_SIZE[0], [sd.get("coinsanity_received_bundle_size", 5)], "MainRAM"),
            (SHARED_TOKEN_POOL[0],       [sd.get("pizza_planet_token_pool", 50)], "MainRAM"),
            (SHARED_TICKETS_REQUIRED[0], [sd.get("final_showdown_token_gate", 50)], "MainRAM"),
            # Gates
            (SHARED_GATE_BOMBS_AWAY[0],  [sd.get("bombs_away_token_gate", 10)],  "MainRAM"),
            (SHARED_GATE_SLIME_TIME[0],  [sd.get("slime_time_token_gate", 20)],  "MainRAM"),
            (SHARED_GATE_TOY_BARN[0],    [sd.get("toy_barn_encounter_token_gate", 30)], "MainRAM"),
            (SHARED_GATE_ZURG[0],        [sd.get("evil_emperor_zurg_token_gate", 40)], "MainRAM"),
            (SHARED_GATE_PROSPECTOR[0],  [sd.get("linear_final_showdown_token_gate", 50)], "MainRAM"),
            # Sanity + movesanity flags
            (0x1FE9D3, [settings_byte],  "MainRAM"),
            # Music
            (0x1FE9D4, [sd.get("music_randomizer_mode", 0)],    "MainRAM"),
            (0x1FE9D5, [sd.get("oops_all_bangers_song", 19)],   "MainRAM"),
            (0x1FE9D6, [1 if sd.get("skip_song", 1) else 0],    "MainRAM"),
            # QOL
            (0x1FE9D7, [qol_byte],       "MainRAM"),
            (FEATURE_ADDR[0], [FEATURE_TAG | (sd.get("easier_battery_placement", 1) & 0x03)], "MainRAM"),
            # Death link
            (0x1FE9D8, [1 if sd.get("death_link", 0) else 0],   "MainRAM"),
            # Sentinel
            (VALIDATE_ADDR[0],           [0xAB],                 "MainRAM"),
            # Connection generation (stable; bumped once per connect in on_package)
            (SHARED_CONN_GEN[0],         [new_gen],              "MainRAM"),
        ]

        # Normal-mode music map, rolled at generation with the seed's RNG and
        # shipped in slot_data, so the shuffle is identical on every reconnect.
        # Written before the sentinel-bearing batch above is flushed. An empty /
        # malformed map leaves the valid flag at 0 and the Lua falls back to
        # rolling its own (old behaviour), so an older seed still works.
        music_map = sd.get("music_normal_map") or []
        if len(music_map) == MUSIC_MAP_LEN and all(
                isinstance(v, int) and 0 <= v <= 255 for v in music_map):
            writes.append((MUSIC_MAP_BASE, list(music_map), "MainRAM"))
            writes.append((MUSIC_MAP_VALID_ADDR[0], [1], "MainRAM"))
        else:
            writes.append((MUSIC_MAP_VALID_ADDR[0], [0], "MainRAM"))

        # ── HAMM'S SHOP: mode, stock size and the whole price table ──
        # Magic-tagged 0xB0+mode for the same reason the game-mode mirror is:
        # before this runs, that byte holds whatever the game left there, and a
        # bare 0/1/2 could match RAM garbage where 0xB0-0xB2 will not.
        hamm_mode = int(sd.get("hamm_checks", 1))
        if hamm_mode not in (0, 1, 2):
            hamm_mode = 1
        writes.append((SHOP_MODE_ADDR[0], [0xB0 + hamm_mode], "MainRAM"))
        writes.append((SHOP_ITEMS_ADDR[0],
                       [max(0, min(SHOP_MAX_SLOTS, int(sd.get("hamm_shop_items", 0))))],
                       "MainRAM"))
        # All 100 prices at once, indexed by (level index, slot). Written even
        # when the shop is off, so a stale table from a previous seed in the same
        # emulator session can never be read as this seed's prices.
        prices = sd.get("hamm_shop_prices") or {}
        table = [0] * (SHOP_MAX_SLOTS * len(COIN_DESC_LEVEL_ORDER))
        for li, lvl in enumerate(COIN_DESC_LEVEL_ORDER):
            for slot, price in enumerate(prices.get(lvl, [])[:SHOP_MAX_SLOTS]):
                table[li * SHOP_MAX_SLOTS + slot] = max(0, min(255, int(price)))
        writes.append((SHOP_PRICES_BASE, table, "MainRAM"))
        # What each level is WORTH in coins after Coin Total Per Level. The Lua
        # clamps the spendable counter to this; publishing the level's real coin
        # count for a Vanilla seed means the byte is always meaningful and the
        # Lua never has to know which option produced it.
        totals_sd = sd.get("coin_totals") or {}
        totals = []
        for lvl in COIN_DESC_LEVEL_ORDER:
            try:
                totals.append(max(0, min(200, int(totals_sd.get(lvl, 0)))))
            except Exception:
                totals.append(0)
        writes.append((COIN_TOTAL_BASE, totals, "MainRAM"))
        # 3.2.0: Rex Hide 'n Seek spots (all zero for any other seed, so a
        # previous seed's spots can't linger) and the second feature byte.
        spots_sd = sd.get("rex_spots") or {}
        spots = []
        for lvl in COIN_DESC_LEVEL_ORDER:
            try:
                n = int(spots_sd.get(lvl, 0)) if sd.get("rexsanity", 0) == 2 else 0
            except Exception:
                n = 0
            spots.append((0xE0 | n) if 1 <= n <= 5 else 0)
        writes.append((REX_SPOT_BASE, spots, "MainRAM"))
        writes.append((FEATURE2_ADDR[0],
                       [FEATURE2_TAG | (1 if sd.get("remembered_shortcuts", 0) else 0)
                        | {"quiet": 2, "off": 4}.get(getattr(self, "jump_scare_mode", "full"), 0)],
                       "MainRAM"))
        # Clear the name buffer's level tag ONCE per connection, so a previous
        # seed's names cannot be read as this one's.
        #
        # This must NOT run every tick. _write_settings does, and _process_shop
        # rewrites the tag from its own tick -- so zeroing it here unconditionally
        # left a window, several times a second, where the tag read 0 while the
        # names were perfectly good. A player who opened Hamm inside that window
        # got the "ap item N" stand-in, which is exactly the intermittent
        # placeholder text: not a memory fault, two writers disagreeing.
        if fresh_connection:
            writes.append((SHOP_NAME_LVL_ADDR[0], [0], "MainRAM"))

        await write(ctx.bizhawk_ctx, writes)

    # ── PROCESS RECEIVED ITEMS ────────────────────────────────

    def _bundle_cap(self, addr) -> int:
        """4.0.0: the most Coin Bundles a level's coin total takes, the same
        limit ts2.lua checks: ceil(level coin total / received bundle size).
        0 when slot_data doesn't say (no cap)."""
        level = next((n[len("Coin Bundle - "):] for n, a in COIN_BUNDLE_TO_ADDR.items() if a == addr), None)
        totals = self.slot_data.get("coin_totals") or {}
        size = int(self.slot_data.get("coinsanity_received_bundle_size", 5) or 0)
        # The same 200 ceiling the client writes to COIN_TOTAL_BASE for the Lua.
        total = max(0, min(200, int(totals.get(level, 0) or 0))) if level else 0
        if total <= 0 or size <= 0:
            return 0
        return -(-total // size)

    async def _process_items(self, ctx: "BizHawkClientContext") -> None:
        if not ctx.items_received:
            # 4.0.0 (#42): nothing received means nothing delivered. Settle the
            # connect-time seeding now, or a slot that starts with no items kept
            # it pending and counted its first real item as already delivered.
            if self._seed_delivered and getattr(self, "_dlv_names", None) is not None:
                self._seed_delivered = False
                self._delivered = _delivered_by_addr(self._dlv_names)
            # 4.0.0: and carry on. This used to return here, which skipped every
            # write below until the first item arrived: a Linear seed (nothing to
            # start with, unlike Open's starting Level Unlocks) played its first
            # level with no souls hidden, and no missions, Challenge, coin or toy
            # state either. With an empty list they all write their "nothing yet"
            # values, which is what they should say.

        # Authoritative rebuild: compute token/laser/move/unlock/ticket state from
        # the FULL received-items list every pass, starting from zero. We do NOT
        # read these back from RAM and OR onto them, because (a) boot garbage could
        # set spurious bits and (b) the Lua zeroes these on init, which would race
        # with an incremental approach and drop the starting-level unlock.
        token_count  = 0
        laser_level  = 0
        spin_level   = 0
        moves_low    = 0
        moves_high   = 0
        unlocks_low  = 0
        unlocks_high = 0
        tickets      = 0

        writes = []
        coin_counts = {}  # addr -> count to write

        for item in ctx.items_received:
            item_name = ctx.item_names.lookup_in_game(item.item)
            if item_name is None:
                continue

            if item_name == "Pizza Planet Token":
                token_count = min(token_count + 1, 99)
            elif item_name == "Progressive Laser":
                laser_level = min(laser_level + 1, 4)
            elif item_name == "Progressive Spin":
                # Level 1 = the base spin move (bit 0, same as the old "Spin" item),
                # without the charge (4.0.0); levels 2-4 are the game's charge and
                # the upgrades, which the Lua applies from SHARED_SPIN_LEVEL.
                spin_level = min(spin_level + 1, 4)
                moves_low |= (1 << 0)
            elif item_name in MOVE_BITS_LOW:
                moves_low |= (1 << MOVE_BITS_LOW[item_name])
            elif item_name == "Rope Sliding":
                moves_high |= (1 << MOVE_BIT_ROPE)
            elif item_name in LEVEL_UNLOCK_BITS:
                hover_id, is_high = LEVEL_UNLOCK_BITS[item_name]
                if is_high:
                    unlocks_high |= (1 << (hover_id - 15))
                else:
                    unlocks_low |= (1 << (hover_id - 7))
            elif item_name == "Final Showdown Ticket":
                tickets = min(tickets + 1, 4)
            elif item_name in COIN_BUNDLE_TO_ADDR:
                addr = COIN_BUNDLE_TO_ADDR[item_name]
                coin_counts[addr] = coin_counts.get(addr, 0) + 1

        # Gadgets and parts are simple "set to 1" flags — safe to (re)assert from
        # the full list each pass (idempotent).
        for item in ctx.items_received:
            item_name = ctx.item_names.lookup_in_game(item.item)
            if item_name is None:
                continue
            if item_name in GADGET_ITEM_TO_ADDR:
                addr = GADGET_ITEM_TO_ADDR[item_name]
                writes.append((addr[0], [1], "MainRAM"))
            elif item_name in PART_ITEM_TO_ADDR:
                addr = PART_ITEM_TO_ADDR[item_name]
                writes.append((addr[0], [1], "MainRAM"))

        # Re-assert Mr. Potato Head collected/exchanged flags EVERY pass (not just
        # once on connect). These live in a RAM region the game can clobber on a
        # level load; if we only restored them on connect, a later load would clear
        # the exchanged flag and the "give me my part" UI would pop back up even
        # though the part was already turned in (the recurring potato glitch).
        # Driven authoritatively by checked_locations.
        try:
            loc_map = self._location_map(ctx)
            id_to_name = {v: k for k, v in loc_map.items()}
            checked_names = {id_to_name.get(i) for i in ctx.checked_locations
                             if i in id_to_name}
            for collected_addr, exchanged_addr, found_loc, given_loc in PARTS_RESTORE:
                if found_loc in checked_names:
                    writes.append((collected_addr[0], [1], "MainRAM"))
                if given_loc in checked_names:
                    writes.append((exchanged_addr[0], [1], "MainRAM"))
            # Hamm "50 coins" UI suppression: per coin level, tell the Lua whether
            # that level's Hamm token location has been checked. Authoritative from
            # checked_locations (persists across reconnects).
            for lvl_id, addr in SHARED_HAMM_DONE.items():
                loc = HAMM_LOC_BY_LEVEL.get(lvl_id)
                done = 1 if (loc in checked_names) else 0
                writes.append((addr[0], [done], "MainRAM"))
        except Exception:
            pass

        # Traps and filler are DELIVERY QUEUES: the client pushes items in, the
        # Lua consumes (applies the trap / grants the life) and decrements. We
        # track how many of each we've delivered in self._delivered (NOT by
        # reading RAM, which the Lua mutates). Each pass we compute the target
        # total from the full item list and push only the new delta into the
        # queue, adding to whatever the Lua hasn't consumed yet.
        queue_targets: dict = {}  # addr(int) -> total count that should be delivered
        addr_name: dict = {}      # addr(int) -> item name (4.0.0: the local record)
        for item in ctx.items_received:
            item_name = ctx.item_names.lookup_in_game(item.item)
            if item_name is None:
                continue
            if item_name in TRAP_ITEM_TO_ADDR:
                a = TRAP_ITEM_TO_ADDR[item_name][0]
            elif item_name in ONE_SHOT_TO_ADDR:
                a = ONE_SHOT_TO_ADDR[item_name][0]
            else:
                continue
            queue_targets[a] = queue_targets.get(a, 0) + 1
            addr_name[a] = item_name

        # One-time seed on (re)connect. 4.0.0 (#42): start from this computer's
        # record of what it actually delivered for this seed and slot, so items
        # sent while the client was closed are delivered now, once (ts2.lua holds
        # them until Buzz is in a level). With no record -- a seed begun on an
        # older client, or another computer -- fall back to the old rule: if the
        # game already has progress, count everything received so far as
        # delivered, so nothing is replayed (lives refilled, traps re-fired). A
        # brand-new game has no checks yet, so its first filler still delivers.
        if self._seed_delivered:
            self._seed_delivered = False
            if getattr(self, "_dlv_names", None) is not None:
                self._delivered = _delivered_by_addr(self._dlv_names)
            elif ctx.checked_locations:
                self._delivered = dict(queue_targets)
            self._dlv_dirty = True

        for a, target in queue_targets.items():
            delivered = self._delivered.get(a, 0)
            delta = target - delivered
            if delta > 0:
                # Add the new deliveries to whatever is still queued (unconsumed).
                cur = (await read(ctx.bizhawk_ctx, [(a, 1, "MainRAM")]))[0][0]
                writes.append((a, [min(cur + delta, 255)], "MainRAM"))
                self._delivered[a] = target
                self._dlv_dirty = True
            elif delta < 0:
                # The record is ahead of the item list (a reply still on its way):
                # never take back, just wait for the items to catch up.
                pass

        # Write accumulated authoritative state
        writes += [
            (SHARED_TOKENS_RECEIVED[0],   [token_count],  "MainRAM"),
            (SHARED_LASER_LEVEL[0],       [laser_level],  "MainRAM"),
            (SHARED_SPIN_LEVEL[0],        [spin_level],   "MainRAM"),
            (SHARED_MOVE_UNLOCKS_LOW[0],  [moves_low],    "MainRAM"),
            (SHARED_MOVE_UNLOCKS_HIGH[0], [moves_high],   "MainRAM"),
            (SHARED_TICKETS_RECEIVED[0],  [tickets],      "MainRAM"),
        ]

        # ── OPEN-MODE FINAL SHOWDOWN (Prospector) GOAL ────────
        # Compute the goal here, BEFORE the unlock-bitmask write below, so a met
        # goal can set the Final Showdown bit in that bitmask — the same proven
        # mechanism every other level uses. Tokens/bosses goals never receive a
        # "Final Showdown Unlock" item, so previously the bit was never set and the
        # final level stayed locked even with the goal met (we only wrote the
        # standalone SHARED_PROSPECTOR_UNLOCK flag, which the in-game unlock did not
        # actually honor on its own).
        prospector_goal_met = False
        if self.slot_data.get("game_mode", 0) == 0:
            _goal     = self.slot_data.get("goal_conditions", 0)
            _tok_gate = self.slot_data.get("final_showdown_token_gate", 50)
            _boss_req = self.slot_data.get("defeated_bosses_required", 4)
            _tokens_ok = token_count >= _tok_gate
            _bosses_ok = tickets >= _boss_req
            _owned = {ctx.item_names.lookup_in_game(it.item) for it in ctx.items_received}
            _levels_ok = "Final Showdown Unlock" in _owned
            # One computation, shared with _check_goal. Two copies of "is the goal
            # met" is how the level opens for a player the completion check then
            # refuses, or the reverse.
            prospector_goal_met = self._goal_conditions_met(ctx)[0]
            if prospector_goal_met:
                unlocks_high |= (1 << (21 - 15))   # Final Showdown bit (hover 21)

            # Publish the goal breakdown for the in-game #12 messages (shorthand
            # label + "Missing Goal Conditions" flash). FLAGS = which ACTIVE goal
            # conditions are still UNMET (b0 tokens / b1 bosses / b2 level).
            _active = {
                0: (1, 0, 0), 1: (0, 1, 0), 2: (0, 0, 1),
                3: (1, 1, 0), 4: (1, 0, 1), 5: (0, 1, 1), 6: (1, 1, 1),
            }.get(_goal, (1, 0, 0))
            _flags = 0
            if _active[0] and not _tokens_ok: _flags |= 1
            if _active[1] and not _bosses_ok: _flags |= 2
            if _active[2] and not _levels_ok: _flags |= 4
            # b3 (3.0.0): Star Command Missions unmet. Not a Goal Conditions
            # choice -- it rides on top of whichever one the seed picked.
            if not self._missions_met(ctx)[0]: _flags |= 8
            writes += [
                (SHARED_GOAL_FLAGS[0],    [_flags & 0xFF],            "MainRAM"),
                (SHARED_GOAL_BOSS_DEF[0], [min(max(tickets, 0), 255)], "MainRAM"),
                (SHARED_GOAL_BOSS_REQ[0], [min(max(_boss_req, 0), 255)], "MainRAM"),
                (SHARED_GOAL_TOK_REQ[0],  [min(max(_tok_gate, 0), 255)], "MainRAM"),
            ]

        # ── SOULS (3.4.0) ─────────────────────────────────────
        writes += self._souls_writes(ctx)

        # ── STAR COMMAND MISSIONS (3.0.0) ─────────────────────
        # Both modes. Linear needs it to keep the Final Showdown shut; open mode
        # gets it for free through the goal flag, but the byte costs nothing.
        _m_met, _m_why, _m_short = self._missions_status(ctx)
        _m_on = bool(self.slot_data.get("mission_required"))
        writes += [
            (MISSIONS_ADDR[0], [MISSIONS_TAG | (1 if _m_on else 0) | (2 if _m_met else 0)], "MainRAM"),
            (MISSIONS_NEED_ADDR[0], [min(max(_m_short, 0), 255)], "MainRAM"),
        ]

        # ── CHALLENGE (3.1.0) ─────────────────────────────────
        # Flags plus the Progressive Battery Capacity count; the Lua does the
        # rest (health cap, invincibility, booting to the Level Select).
        sd = self.slot_data
        _ch = CHALLENGE_TAG
        for _bit, _key in enumerate(("progressive_battery_capacity", "extra_battery_capacity",
                                     "rechargeable_battery_capacity", "lives_carry_more_weight",
                                     "lives_carry_more_weight_spares_death_links")):
            if sd.get(_key, 0):
                _ch |= 1 << _bit
        _pbc = sum(1 for it in ctx.items_received
                   if ctx.item_names.lookup_in_game(it.item) == "Progressive Battery Capacity")
        writes += [
            (CHALLENGE_ADDR[0], [_ch], "MainRAM"),
            (BATTERY_CAP_COUNT_ADDR[0], [min(_pbc, 255)], "MainRAM"),
            (DEBUG_ADDR[0], [DEBUG_TAG | (1 if sd.get("turn_debug_off", 0) else 0)], "MainRAM"),
        ]

        # Level unlock bitmask: ONLY write it in OPEN mode, where unlocks come from
        # received Level Unlock items. In LINEAR mode the Lua owns this same
        # address (0x1FFFE5/E7) via apply_linear_area (unlocks are driven by
        # tickets), so writing our item-derived value here — which is 0 in linear,
        # since you don't receive unlock items — was zeroing the Lua's linear
        # unlocks every frame and locking every level after the first one.
        if self.slot_data.get("game_mode", 0) == 0:
            writes += [
                (SHARED_LEVEL_UNLOCKS_LOW[0], [unlocks_low],  "MainRAM"),
                (SHARED_LEVEL_UNLOCKS_HIGH[0],[unlocks_high], "MainRAM"),
            ]

        # ── OPEN-MODE FINAL SHOWDOWN (Prospector) FLAG ────────
        # Also write the standalone unlock flag (computed as prospector_goal_met
        # above, where it already set the bitmask bit). Kept for any Lua path that
        # reads it; the bitmask bit is what actually opens the level.
        if self.slot_data.get("game_mode", 0) == 0:  # open mode only
            writes.append((SHARED_PROSPECTOR_UNLOCK[0], [1 if prospector_goal_met else 0], "MainRAM"))

        # Coin bundle item counts are absolute. Write ALL coin-item addresses
        # authoritatively (0 for levels with no received bundles) so that game
        # RAM garbage at these addresses can never leak through as phantom
        # spendable coins. coin_counts holds only the non-zero ones.
        for addr in (
            SHARED_COIN_ITEM_ANDYS_HOUSE, SHARED_COIN_ITEM_NEIGHBORHOOD,
            SHARED_COIN_ITEM_CONSTRUCTION, SHARED_COIN_ITEM_ALLEYS,
            SHARED_COIN_ITEM_TOY_BARN, SHARED_COIN_ITEM_SPACE_LAND,
            SHARED_COIN_ITEM_ELEVATOR, SHARED_COIN_ITEM_PENTHOUSE,
            SHARED_COIN_ITEM_AIRPORT, SHARED_COIN_ITEM_TARMAC,
        ):
            count = coin_counts.get(addr, 0)
            # 4.0.0 (#41): cap at the level's own bundle count. Copies from
            # start_inventory, !getitem or /send can push the count past it,
            # and ts2.lua reads anything above that as RAM garbage (0 coins).
            # Generation counts them with no limit, so a full wallet is right.
            cap = self._bundle_cap(addr)
            if cap:
                count = min(count, cap)
            writes.append((addr[0], [min(count, 255)], "MainRAM"))

        # ── MISSING TOYS (received-item count) ────────────────
        # Count "Sheep"/"Soldier"/etc. ITEMS received and write the per-level
        # total to SHARED_TOY_RECEIVED every frame, so the level UI reflects toys
        # received AFTER connect. (This used to live in _restore_from_server,
        # which runs only once on connect, so later toys never updated.) The Lua
        # owns SHARED_TOY_COLLECTED; we only touch SHARED_TOY_RECEIVED here.
        toy_item_to_level = {
            "Sheep": 1, "Soldier": 2,
            "Worker Tike": 4, "Duck": 5,
            "Chick": 7, "Alien": 8,
            "Mouse": 10, "Critter": 11,
            "Passenger Tike": 13, "Luggage": 14,
        }
        # In bundle mode (missing_toy_bundle_size == 5) a single "5 X" item grants
        # all five of a level's toys at once.
        toy_bundle_to_level = {
            "5 Sheep": 1, "5 Soldiers": 2, "5 Worker Tikes": 4, "5 Ducks": 5,
            "5 Chicks": 7, "5 Aliens": 8, "5 Mice": 10, "5 Critters": 11,
            "5 Passenger Tikes": 13, "5 Luggage": 14,
        }
        toy_recv_counts = {lvl: 0 for lvl in TOY_LEVEL_MAP}
        for item in ctx.items_received:
            iname = ctx.item_names.lookup_in_game(item.item)
            lvl = toy_item_to_level.get(iname)
            if lvl is not None:
                toy_recv_counts[lvl] = min(toy_recv_counts[lvl] + 1, 5)
            else:
                blvl = toy_bundle_to_level.get(iname)
                if blvl is not None:
                    toy_recv_counts[blvl] = 5
        # Once a level's "Missing Toys Token" is checked the toys have been turned
        # in, so the in-level toy counter should read 0 from then on (instead of
        # forever showing e.g. 5 sheep). checked_locations persists on the server,
        # so this stays 0 across reconnects and re-entering the level.
        try:
            _id_to_name = {v: k for k, v in self._location_map(ctx).items()}
            _checked = {_id_to_name.get(i) for i in ctx.checked_locations
                        if i in _id_to_name}
            for level_id in toy_recv_counts:
                _lvl_name = TOY_LEVEL_MAP[level_id][1]
                if f"{_lvl_name} - Missing Toys Token" in _checked:
                    toy_recv_counts[level_id] = 0
        except Exception:
            pass
        for level_id, count in toy_recv_counts.items():
            recv_addr = SHARED_TOY_RECEIVED.get(level_id)
            if recv_addr:
                writes.append((recv_addr[0], [count], "MainRAM"))

        if writes:
            await write(ctx.bizhawk_ctx, writes)

        # 4.0.0 (#42): record what has now been handed to the game. Only after
        # the write above went through, so a failed write is retried, not lost.
        if getattr(self, "_dlv_dirty", False):
            self._dlv_dirty = False
            names = dict(getattr(self, "_dlv_names", None) or {})
            for a, n in addr_name.items():
                names[n] = self._delivered.get(a, 0)
            self._dlv_names = names
            _delivered_save(getattr(self, "_dlv_key", None), names)

        self.last_item_index = len(ctx.items_received)

    # ── RESTORE FROM SERVER ───────────────────────────────────

    async def _restore_from_server(self, ctx: "BizHawkClientContext") -> None:
        """On connect, rebuild all shared-memory progress from the server's
        checked_locations so the game reflects everything already done."""
        checked = ctx.checked_locations
        if not checked:
            return

        # Build id -> name lookup
        loc_map = self._location_map(ctx)
        id_to_name = {v: k for k, v in loc_map.items()}
        checked_names = {id_to_name.get(i) for i in checked if i in id_to_name}
        self.checked_locations |= set(checked)

        writes = []

        # ── BOSS DEFEATS ──────────────────────────────────────
        boss_bits = {
            "Bombs Away! - Defeat Reward 1":           0,
            "Slime Time - Defeat Reward 1":            1,
            "Toy Barn Encounter - Defeat Reward 1":    2,
            "The Evil Emperor Zurg - Defeat Reward 1": 3,
        }
        boss_mask = 0
        for loc_name, bit in boss_bits.items():
            if loc_name in checked_names:
                boss_mask |= (1 << bit)
        # Authoritative: write the full mask derived from checked_locations.
        writes.append((SHARED_BOSS_DEFEATS[0], [boss_mask], "MainRAM"))

        # ── MISSING PARTS ─────────────────────────────────────
        # Restore the two flags independently: "Missing X" -> collected,
        # "Give Potato Head His X" -> exchanged.
        for collected_addr, exchanged_addr, found_loc, given_loc in PARTS_RESTORE:
            if found_loc in checked_names:
                writes.append((collected_addr[0], [1], "MainRAM"))
            if given_loc in checked_names:
                writes.append((exchanged_addr[0], [1], "MainRAM"))

        # ── REX ───────────────────────────────────────────────
        # Write server-confirmed rex bits to the SEED addresses (always, even 0).
        # The Lua merges these into its own mask and writes the real rex bytes
        # authoritatively, so game RAM garbage at 0x1FE9C4/C5 can't fire phantom
        # checks while previously-confirmed talks still persist.
        rex_low = 0
        rex_high = 0
        for (byte_key, bit), loc_name in REX_LOCATIONS.items():
            if loc_name in checked_names:
                if byte_key == "low":
                    rex_low |= (1 << bit)
                else:
                    rex_high |= (1 << bit)
        writes.append((SHARED_REX_SEED_LOW[0], [rex_low], "MainRAM"))
        writes.append((SHARED_REX_SEED_HIGH[0], [rex_high], "MainRAM"))

        # ── MISSING TOYS ──────────────────────────────────────
        # Restore the per-level COLLECTED mask from checked toy locations so toys
        # we've already picked up stay despawned across a reset/reconnect. The
        # received-COUNT (SHARED_TOY_RECEIVED) is separate and handled every frame
        # in _process_items. Bit order must match the check-send mapping exactly
        # (bit i = locations[i]); we reuse the same table here.
        toy_restore_map = {
            1:  ("Sheep",           "Andy's House",         ["Basement","Living Room","Kitchen","Attic","Garage"]),
            2:  ("Soldier",         "Andy's Neighborhood",  ["Molehill","Clothes Line","Swing","Pool Plant","Tree"]),
            4:  ("Worker Tike",     "Construction Yard",    ["Wheelbarrow","Filing Cabinets","Bulldozer","Construction Floor 1","Boss Arena"]),
            5:  ("Duck",            "Alleys and Gullies",   ["Pool Behind Construction","Hidden Near Race","Incline Parasol","Window Sill","Rain Gutter"]),
            7:  ("Chick",           "Al's Toy Barn",        ["Complete Race","Gumball Machines","Shipping Boxes","Near Basketballs","End of Long Aisle"]),
            8:  ("Alien",           "Al's Space Land",      ["Ballpit","Planet Mobile","End of Race","Middle of Zurg Aisle","End of Zurg Aisle"]),
            10: ("Mouse",           "Elevator Hop",         ["Electrical Room","Next to Rex","Control Room","Side of Elevator Shaft","Top of Elevator"]),
            11: ("Critter",         "Al's Penthouse",       ["Living Room","Kitchen","Bathroom","Train Bed","Woody Room"]),
            13: ("Passenger Tike",  "Airport Infiltration", ["Near Start","Top of Conveyor Belts","Near Boss Arena","Top of Jet","Scaffolding"]),
            14: ("Luggage",         "Tarmac Trouble",       ["Top of Plane","Zone 2 Cart","Zone 8","Zone 6 Conveyor Belt","Zone 4"]),
        }
        for level_id, (toy_type, level_name, suffixes) in toy_restore_map.items():
            mask = 0
            for i, suffix in enumerate(suffixes):
                if f"{level_name} - {toy_type} - {suffix}" in checked_names:
                    mask |= (1 << i)
            if mask:
                addr = SHARED_TOY_COLLECTED.get(level_id)
                if addr:
                    writes.append((addr[0], [mask], "MainRAM"))

        # ── BATTERIES ─────────────────────────────────────────
        for level_id, locs in BATTERY_LOCATIONS.items():
            mask = 0
            for i, loc_name in enumerate(locs):
                if loc_name in checked_names:
                    mask |= (1 << i)
            if mask:
                addr = SHARED_BATTERY.get(level_id)
                if addr:
                    writes.append((addr[0], [mask], "MainRAM"))

        # ── LIVES ─────────────────────────────────────────────
        for level_id, locs in LIFE_LOCATIONS.items():
            mask = 0
            for i, loc_name in enumerate(locs):
                if loc_name in checked_names:
                    mask |= (1 << i)
            if mask:
                addr = SHARED_LIFE.get(level_id)
                if addr:
                    writes.append((addr[0], [mask], "MainRAM"))

        # ── GREEN LASERS ──────────────────────────────────────
        for level_id, loc_name in LASER_LOCATIONS.items():
            if loc_name in checked_names:
                addr = SHARED_LASER_SANITY.get(level_id)
                if addr:
                    writes.append((addr[0], [1], "MainRAM"))

        # ── COIN BUNDLES (highest bundle number collected) ────
        for level_name, addr in COIN_LEVEL_ADDR_MAP.items():
            highest = 0
            for name in checked_names:
                if name and name.startswith(f"{level_name} - Coin Bundle "):
                    try:
                        bn = int(name.split("Coin Bundle ")[1])
                        highest = max(highest, bn)
                    except (IndexError, ValueError):
                        pass
            if highest > 0:
                writes.append((addr[0], [min(highest, 255)], "MainRAM"))

        if writes:
            await write(ctx.bizhawk_ctx, writes)
            logger.info(f"[TS2] Restored {len(writes)} progress values from server.")

    # ── DESPAWN SEEDS (server -> Lua, one direction) ──────────
    # Bit-ordering maps. These MUST match the Lua's per-level object order and the
    # check-send mapping exactly (bit i = entry i). Battery/Life are ordered lists;
    # Laser is a single object per level (bit 0); Toy uses the same table as the
    # check-send / restore paths.
    _TOY_DESPAWN_MAP = {
        1:  ("Sheep",           "Andy's House",         ["Basement","Living Room","Kitchen","Attic","Garage"]),
        2:  ("Soldier",         "Andy's Neighborhood",  ["Molehill","Clothes Line","Swing","Pool Plant","Tree"]),
        4:  ("Worker Tike",     "Construction Yard",    ["Wheelbarrow","Filing Cabinets","Bulldozer","Construction Floor 1","Boss Arena"]),
        5:  ("Duck",            "Alleys and Gullies",   ["Pool Behind Construction","Hidden Near Race","Incline Parasol","Window Sill","Rain Gutter"]),
        7:  ("Chick",           "Al's Toy Barn",        ["Complete Race","Gumball Machines","Shipping Boxes","Near Basketballs","End of Long Aisle"]),
        8:  ("Alien",           "Al's Space Land",      ["Ballpit","Planet Mobile","End of Race","Middle of Zurg Aisle","End of Zurg Aisle"]),
        10: ("Mouse",           "Elevator Hop",         ["Electrical Room","Next to Rex","Control Room","Side of Elevator Shaft","Top of Elevator"]),
        11: ("Critter",         "Al's Penthouse",       ["Living Room","Kitchen","Bathroom","Train Bed","Woody Room"]),
        13: ("Passenger Tike",  "Airport Infiltration", ["Near Start","Top of Conveyor Belts","Near Boss Arena","Top of Jet","Scaffolding"]),
        14: ("Luggage",         "Tarmac Trouble",       ["Top of Plane","Zone 2 Cart","Zone 8","Zone 6 Conveyor Belt","Zone 4"]),
    }

    async def _publish_autotab(self, ctx: "BizHawkClientContext") -> None:
        """Publish the current level's tracker tab to AP data storage so the
        PopTracker pack (watching ts2_current_level_<slot>) switches tabs the
        instant the level id changes. Runs every tick, independent of whether any
        locations have been checked. Anything outside 1-15 -> Level Select."""
        if not ctx.slot:
            return
        try:
            data = await read(ctx.bizhawk_ctx, [LEVEL_ID_ADDR])
        except Exception:
            return
        level_id = data[0][0]
        self._cur_level_id = level_id          # /skipvideos with no level
        _tab = LEVEL_TO_TAB.get(level_id, "Level Select")
        if _tab != self._last_pub_tab:
            self._last_pub_tab = _tab
            try:
                await ctx.send_msgs([{
                    "cmd": "Set",
                    "key": f"ts2_current_level_{ctx.slot}",
                    "default": "",
                    "want_reply": True,
                    "operations": [{"operation": "replace", "value": _tab}],
                }])
            except Exception:
                self._last_pub_tab = None  # retry next tick

    async def _publish_despawn_seeds(self, ctx: "BizHawkClientContext") -> None:
        """Each tick, derive the CURRENT level's collected masks from the server's
        checked_locations and write them to the one-direction despawn-seed bytes.
        The Lua only reads these (to hide already-collected objects). Because the
        client never reads them back and re-derives them from checked_locations
        every tick, this survives a BizHawk reset automatically and can never feed
        a phantom check back to the server."""
        # Build the set of checked location NAMES once.
        loc_map = self._location_map(ctx)
        id_to_name = {v: k for k, v in loc_map.items()}
        checked_names = {id_to_name.get(i) for i in ctx.checked_locations
                         if i in id_to_name}
        if not checked_names:
            return

        # Read the current level id.
        try:
            data = await read(ctx.bizhawk_ctx, [LEVEL_ID_ADDR])
        except Exception:
            return
        level_id = data[0][0]

        def mask_from_list(locs):
            m = 0
            for i, name in enumerate(locs):
                if name in checked_names:
                    m |= (1 << i)
            return m

        writes = []
        # Batteries
        locs = BATTERY_LOCATIONS.get(level_id)
        writes.append((SHARED_DESPAWN_BATTERY[0],
                       [mask_from_list(locs) if locs else 0], "MainRAM"))
        # Lives
        locs = LIFE_LOCATIONS.get(level_id)
        writes.append((SHARED_DESPAWN_LIFE[0],
                       [mask_from_list(locs) if locs else 0], "MainRAM"))
        # Green laser (single object -> bit 0)
        laser_name = LASER_LOCATIONS.get(level_id)
        writes.append((SHARED_DESPAWN_LASER[0],
                       [1 if (laser_name and laser_name in checked_names) else 0],
                       "MainRAM"))
        # Toys
        toy = self._TOY_DESPAWN_MAP.get(level_id)
        toy_mask = 0
        if toy:
            toy_type, level_name, suffixes = toy
            for i, suffix in enumerate(suffixes):
                if f"{level_name} - {toy_type} - {suffix}" in checked_names:
                    toy_mask |= (1 << i)
        writes.append((SHARED_DESPAWN_TOY[0], [toy_mask], "MainRAM"))

        # ── PART-COLLECTED SEED (Missing X pickups) ───────────
        # One bit per Potato-Head level: set when the "Missing X" pickup check is
        # done. The Lua reads this to stop re-spawning that level's part pickup.
        part_collected_bits = [
            (0, "Andy's House - Missing Ear"),
            (1, "Construction Yard - Missing Eye"),
            (2, "Al's Toy Barn - Missing Arm"),
            (3, "Elevator Hop - Missing Foot"),
            (4, "Airport Infiltration - Missing Mouth"),
        ]
        part_mask = 0
        for bit, name in part_collected_bits:
            if name in checked_names:
                part_mask |= (1 << bit)
        writes.append((SHARED_DESPAWN_PART[0], [part_mask], "MainRAM"))

        # Part-exchanged seed (Give Potato Head His X)
        part_exch_bits = [
            (0, "Andy's House - Give Potato Head His Ear"),
            (1, "Construction Yard - Give Potato Head His Eye"),
            (2, "Al's Toy Barn - Give Potato Head His Arm"),
            (3, "Elevator Hop - Give Potato Head His Foot"),
            (4, "Airport Infiltration - Give Potato Head His Mouth"),
        ]
        part_exch_mask = 0
        for bit, name in part_exch_bits:
            if name in checked_names:
                part_exch_mask |= (1 << bit)
        writes.append((SHARED_DESPAWN_PART_EXCH[0], [part_exch_mask], "MainRAM"))

        # ── HINT BLOCK SEED (current level) ───────────────────
        # Bit i = block i of the current level is already checked. The Lua reads
        # this to show the "already found" dialog and to never resend after a
        # reset. Re-derived from checked_locations every tick.
        hint_locs = HINT_LOCATIONS.get(level_id)
        hint_seed = 0
        if hint_locs:
            for i, name in enumerate(hint_locs):
                if name in checked_names:
                    hint_seed |= (1 << i)
        writes.append((SHARED_HINT_SEED[0], [hint_seed & 0xFF, (hint_seed >> 8) & 0xFF], "MainRAM"))

        # ── REX SEED (re-assert every tick) ───────────────────
        # The Lua merges these one-direction seed bytes into its rex mask. They
        # were previously only written once on connect, so a mid-level reset wiped
        # Rex's "already talked" state. Re-derive from checked_locations every tick.
        rex_low = 0
        rex_high = 0
        for (byte_key, bit), loc_name in REX_LOCATIONS.items():
            if loc_name in checked_names:
                if byte_key == "low":
                    rex_low |= (1 << bit)
                else:
                    rex_high |= (1 << bit)
        writes.append((SHARED_REX_SEED_LOW[0], [rex_low], "MainRAM"))
        writes.append((SHARED_REX_SEED_HIGH[0], [rex_high], "MainRAM"))

        # ── BOSS DEFEAT MASK (re-assert every tick) ───────────
        # The Lua WRITES this same byte the instant a boss's HP hits 0 (outward
        # detection). We must NOT overwrite it with a server-only mask, or we'd
        # wipe a freshly-set defeat bit before its check has sent — which is
        # exactly what made Slime Time (single-frame 99->0) never send while
        # Bombs Away (won the tick-ordering race) happened to work. Instead we OR
        # the server-confirmed bits onto whatever the Lua currently has set: we
        # only ever ADD confirmed defeats, never CLEAR a just-detected one. The
        # check-send path dedups against the server, so re-asserting is safe.
        boss_bits = {
            "Bombs Away! - Defeat Reward 1":           0,
            "Slime Time - Defeat Reward 1":            1,
            "Toy Barn Encounter - Defeat Reward 1":    2,
            "The Evil Emperor Zurg - Defeat Reward 1": 3,
        }
        server_boss_mask = 0
        for loc_name, bit in boss_bits.items():
            if loc_name in checked_names:
                server_boss_mask |= (1 << bit)
        # Only WRITE when the server knows a defeat the byte is missing. The
        # read and the write are a few frames apart, so an unconditional write
        # could land on top of a defeat the Lua set in between and wipe it --
        # which is how a Toy Barn Encounter win could go unsent. (3.0.0: the Lua
        # also re-asserts its own detections every frame, so either side alone
        # now heals it.)
        try:
            cur_boss_mask = (await read(ctx.bizhawk_ctx, [SHARED_BOSS_DEFEATS]))[0][0]
            if (cur_boss_mask | server_boss_mask) != cur_boss_mask:
                writes.append((SHARED_BOSS_DEFEATS[0], [cur_boss_mask | server_boss_mask], "MainRAM"))
        except Exception:
            pass

        # ── MISSING PARTS (re-assert every tick) ──────────────
        # Keep Potato Head's collected/exchanged state in sync with the server so
        # his dialog persists through a mid-level reset (previously only restored
        # once on connect). Re-asserting already-checked locations is safe: the
        # check-send path dedups against checked_locations.
        for collected_addr, exchanged_addr, found_loc, given_loc in PARTS_RESTORE:
            if found_loc in checked_names:
                writes.append((collected_addr[0], [1], "MainRAM"))
            if given_loc in checked_names:
                writes.append((exchanged_addr[0], [1], "MainRAM"))

        await write(ctx.bizhawk_ctx, writes)

    # ── CHECK LOCATIONS ───────────────────────────────────────

    async def _scout_locations(self, ctx: "BizHawkClientContext") -> None:
        """Scout the locations that ACTUALLY EXIST in this seed so
        ctx.locations_info gets filled with {location_id: NetworkItem}. The
        on-screen 'sent' feed reads that to show the item at a checked location.

        Only the server-known set is valid: ctx.missing_locations together with
        ctx.checked_locations. Scouting IDs that weren't placed in this generation
        crashes the server with a KeyError, so we never scout the apworld's full
        list. Runs once per connection."""
        if getattr(self, "_scouts_sent", False):
            return
        valid = set(getattr(ctx, "missing_locations", set())) \
            | set(getattr(ctx, "checked_locations", set()))
        if not valid:
            # Server hasn't sent the location sets yet; try again next tick.
            return
        self._scouts_sent = True
        try:
            await ctx.send_msgs([{
                "cmd": "LocationScouts",
                "locations": list(valid),
                "create_as_hint": 0,
            }])
        except Exception:
            # If the send fails, allow a retry on a later tick.
            self._scouts_sent = False

    async def _check_locations(self, ctx: "BizHawkClientContext") -> None:
        new_checks = set()

        reads = await read(ctx.bizhawk_ctx, [
            LEVEL_ID_ADDR,
            SHARED_EAR_COLLECTED,
            SHARED_EYE_COLLECTED,
            SHARED_ARM_COLLECTED,
            SHARED_FOOT_COLLECTED,
            SHARED_MOUTH_COLLECTED,
            SHARED_REX_LOW,
            SHARED_REX_HIGH,
            SHARED_EAR_EXCHANGED,
            SHARED_EYE_EXCHANGED,
            SHARED_ARM_EXCHANGED,
            SHARED_FOOT_EXCHANGED,
            SHARED_MOUTH_EXCHANGED,
            SHARED_BOSS_DEFEATS,
            CUTSCENE_ACTIVE_ADDR,
            SHARED_HINT_MASK,
        ])

        level_id    = reads[0][0]

        # Pause ALL location-check scanning while a cutscene is ACTUALLY on screen
        # (the Lua gates this flag on the game's real cutscene-state byte): the
        # cutscene corrupts collectible/token memory, which fired phantom checks.
        if reads[14][0] == 1:
            return

        # Guard: only scan for checks during real gameplay. On the title screen,
        # BIOS boot, or loading screens the RAM holds uninitialised/garbage values
        # that can look like collected items. We require having seen the map (16)
        # or a real level (1-15) at least once this session before trusting reads.
        if 1 <= level_id <= 16:
            self._gameplay_started = True

        if not getattr(self, "_gameplay_started", False):
            return

        valid_state = (1 <= level_id <= 16) or (level_id in BOSS_DEFEAT_SCREENS)
        if not valid_state:
            self._last_seen_level = level_id
            self._level_stable_ticks = 0
            return

        # Level-load settling guard: when the level ID changes, the game is still
        # loading and collectible memory is transient. Wait for the level ID to be
        # stable across several consecutive watcher ticks before trusting reads.
        if level_id != self._last_seen_level:
            self._last_seen_level = level_id
            self._level_stable_ticks = 0
            # Per-visit coin/enemy state dies with the visit. _process_coins also
            # clears it when it sees the level change -- but it only runs AFTER the
            # 15-tick stability guard below, so a level -> map -> level round trip
            # quicker than that (or a BizHawk reset / savestate back into the same
            # level) never changed _coin_level_cur at all. The previous visit's
            # "seen alive" set and tick count then survived into the new load
            # window with BOTH timer-mode gates already satisfied -- which is
            # exactly the window those gates exist to cover. Clear it here, where
            # the level change is detected unconditionally.
            self._coin_ticks_in_level = 0
            self._coin_seen_alive = set()
            self._coin_seen_small = set()
            self._coin_dead_streak = {}
            self._enemy_cd_max = {}
            self._enemy_cd_seen_alive = set()
            # The visit starts HERE now, so _process_coins must not treat its
            # first run as a level change and throw away what was observed
            # during the guard.
            self._coin_level_cur = level_id
            self._coin_visit_tick = 0
            if getattr(self, "coin_log", False):
                logger.info(f"[TS2 coinlog] level {level_id}: entered (client tick 0)")
            return
        self._level_stable_ticks += 1
        self._coin_visit_tick = getattr(self, "_coin_visit_tick", 0) + 1
        # Hide the coins the SERVER already has, without waiting out the guard
        # below. Same argument as the Lua's apply_despawn_seeds: the guard is
        # there to stop DETECTION trusting load-window reads, and this decides
        # nothing from a read -- the set comes from checked_locations.
        await self._suppress_known_coins(ctx, level_id)
        if self._level_stable_ticks < 15:
            if COIN_OBSERVE_EARLY:
                await self._observe_coins_early(ctx, level_id)
            # 3.3.0: the characters don't wait for the guard. Several stand right
            # where Buzz starts, and the Lua rewrites a dialog only on the frame
            # it opens -- so a character talked to in the first ~7 s used to give
            # the game's own line ("a pizza planet token") and no hint. Their
            # names come from the server, not from a read, so they go out from
            # the first tick. Claims still wait for the guard (see early=True).
            await self._npc_publish(ctx, level_id)
            return

        ear_coll    = reads[1][0]
        eye_coll    = reads[2][0]
        arm_coll    = reads[3][0]
        foot_coll   = reads[4][0]
        mouth_coll  = reads[5][0]
        rex_low     = reads[6][0]
        rex_high    = reads[7][0]
        ear_exch    = reads[8][0]
        eye_exch    = reads[9][0]
        arm_exch    = reads[10][0]
        foot_exch   = reads[11][0]
        mouth_exch  = reads[12][0]

        # ── BOSS DEFEATS ──────────────────────────────────────
        # Use the bitmask the Lua sets when the boss's HP actually reaches 0
        # DURING the fight (not the boss-defeated screen, which fired regardless
        # of HP and mismatched the reward). Lua bit assignments:
        #   bit0 = Bombs Away (level 6)
        #   bit1 = Slime Time (level 3)
        #   bit2 = Toy Barn Encounter (level 9)
        #   bit3 = Evil Emperor Zurg (level 12)
        boss_defeat_mask = reads[13][0]
        boss_bit_rewards = {
            0: ["Bombs Away! - Defeat Reward 1", "Bombs Away! - Defeat Reward 2"],
            1: ["Slime Time - Defeat Reward 1", "Slime Time - Defeat Reward 2"],
            2: ["Toy Barn Encounter - Defeat Reward 1", "Toy Barn Encounter - Defeat Reward 2"],
            3: ["The Evil Emperor Zurg - Defeat Reward 1", "The Evil Emperor Zurg - Defeat Reward 2"],
        }
        for bit, loc_names in boss_bit_rewards.items():
            if (boss_defeat_mask >> bit) & 1:
                for loc_name in loc_names:
                    loc_id = self._location_map(ctx).get(loc_name)
                    if loc_id is not None:
                        new_checks.add(loc_id)

        # ── PROSPECTOR GOAL ───────────────────────────────────
        if level_id == 15:
            # Prospector level — check for defeat (we rely on Lua boss script)
            pass

        # ── MISSING PARTS ─────────────────────────────────────
        # Two separate checks per part:
        #   "Missing X"            -> sent when Buzz picks up the part (collected)
        #   "Give Potato Head His X"-> sent when Buzz turns it in (exchanged)
        part_checks = [
            (ear_coll,   ear_exch,   "Andy's House - Missing Ear",            "Andy's House - Give Potato Head His Ear"),
            (eye_coll,   eye_exch,   "Construction Yard - Missing Eye",       "Construction Yard - Give Potato Head His Eye"),
            (arm_coll,   arm_exch,   "Al's Toy Barn - Missing Arm",           "Al's Toy Barn - Give Potato Head His Arm"),
            (foot_coll,  foot_exch,  "Elevator Hop - Missing Foot",           "Elevator Hop - Give Potato Head His Foot"),
            (mouth_coll, mouth_exch, "Airport Infiltration - Missing Mouth",  "Airport Infiltration - Give Potato Head His Mouth"),
        ]
        for collected, exchanged, found_loc, given_loc in part_checks:
            if collected == 1:
                loc_id = self._location_map(ctx).get(found_loc)
                if loc_id is not None:
                    new_checks.add(loc_id)
            if exchanged == 1:
                loc_id = self._location_map(ctx).get(given_loc)
                if loc_id is not None:
                    new_checks.add(loc_id)

        # ── REX SANITY ────────────────────────────────────────
        # Only scan rex when actually IN a rex level. During the map-load hitch
        # the game corrupts the rex bytes (0x1FE9C4/C5) and the client could read
        # that garbage between the game's write and the Lua's clean re-write,
        # firing phantom rex checks (this bug recurred on map loading). Rex levels
        # are the toy/coin levels: 1,2,4,5,7,8,10,11,13,14.
        # Capture the connect-time rex baseline on the first scan after connect
        # (before the player could reach a Rex), so stale leftover bits from a
        # previous seed / save state are masked out of sends below.
        if self.slot_data.get("rexsanity", 0) and self._rex_baseline_low is None:
            self._rex_baseline_low = rex_low
            self._rex_baseline_high = rex_high

        REX_LEVELS = {1, 2, 4, 5, 7, 8, 10, 11, 13, 14}
        if self.slot_data.get("rexsanity", 0) and level_id in REX_LEVELS:
            # Only consider bits that turned on AFTER connect (genuine new talks).
            eff_low  = rex_low  & ~(self._rex_baseline_low or 0)
            eff_high = rex_high & ~(self._rex_baseline_high or 0)
            rex_level_map_low = {
                "Andy's House - Talk to Rex":       (eff_low, 0),
                "Andy's Neighborhood - Talk to Rex":(eff_low, 1),
                "Construction Yard - Talk to Rex":  (eff_low, 2),
                "Alleys and Gullies - Talk to Rex": (eff_low, 3),
                "Al's Toy Barn - Talk to Rex":      (eff_low, 4),
                "Al's Space Land - Talk to Rex":    (eff_low, 5),
            }
            rex_level_map_high = {
                "Elevator Hop - Talk to Rex":       (eff_high, 0),
                "Al's Penthouse - Talk to Rex":     (eff_high, 1),
                "Airport Infiltration - Talk to Rex":(eff_high, 2),
                "Tarmac Trouble - Talk to Rex":     (eff_high, 3),
            }
            for loc_name, (byte_val, bit) in {**rex_level_map_low, **rex_level_map_high}.items():
                if (byte_val >> bit) & 1:
                    loc_id = self._location_map(ctx).get(loc_name)
                    if loc_id is not None:
                        new_checks.add(loc_id)

        # ── HINT BLOCK SANITY ─────────────────────────────────
        # The Lua publishes the CURRENT level's touched-block mask (bit i = block i
        # of this level was touched). Map each set bit to that level's hint location
        # and send it. One-direction (Lua only sets bits from genuine detection), so
        # no phantom risk; already-sent checks are deduped against checked_locations.
        if self.slot_data.get("hint_block_sanity", 0):
            hint_raw = reads[15]
            hint_mask = hint_raw[0] | (hint_raw[1] << 8)
            hint_locs = HINT_LOCATIONS.get(level_id)
            if hint_locs and hint_mask:
                for i, loc_name in enumerate(hint_locs):
                    if (hint_mask >> i) & 1:
                        loc_id = self._location_map(ctx).get(loc_name)
                        if loc_id is not None:
                            new_checks.add(loc_id)
        toy_level_map = {
            1:  ("Sheep",           "Andy's House",         ["Basement","Living Room","Kitchen","Attic","Garage"]),
            2:  ("Soldier",         "Andy's Neighborhood",  ["Molehill","Clothes Line","Swing","Pool Plant","Tree"]),
            4:  ("Worker Tike",     "Construction Yard",    ["Wheelbarrow","Filing Cabinets","Bulldozer","Construction Floor 1","Boss Arena"]),
            5:  ("Duck",            "Alleys and Gullies",   ["Pool Behind Construction","Hidden Near Race","Incline Parasol","Window Sill","Rain Gutter"]),
            7:  ("Chick",           "Al's Toy Barn",        ["Complete Race","Gumball Machines","Shipping Boxes","Near Basketballs","End of Long Aisle"]),
            8:  ("Alien",           "Al's Space Land",      ["Ballpit","Planet Mobile","End of Race","Middle of Zurg Aisle","End of Zurg Aisle"]),
            10: ("Mouse",           "Elevator Hop",         ["Electrical Room","Next to Rex","Control Room","Side of Elevator Shaft","Top of Elevator"]),
            11: ("Critter",         "Al's Penthouse",       ["Living Room","Kitchen","Bathroom","Train Bed","Woody Room"]),
            13: ("Passenger Tike",  "Airport Infiltration", ["Near Start","Top of Conveyor Belts","Near Boss Arena","Top of Jet","Scaffolding"]),
            14: ("Luggage",         "Tarmac Trouble",       ["Top of Plane","Zone 2 Cart","Zone 8","Zone 6 Conveyor Belt","Zone 4"]),
        }

        # ── MISSING TOYS ──────────────────────────────────────
        # Only scan the toys for the level we are currently in. On the map and
        # other levels the shared masks are not meaningful for this level.
        for level_id_key, (toy_type, level_name, locations) in toy_level_map.items():
            if level_id != level_id_key:
                continue
            addr = SHARED_TOY_COLLECTED.get(level_id_key)
            if addr is None:
                continue
            toy_data = await read(ctx.bizhawk_ctx, [addr])
            collected_mask = toy_data[0][0]
            for i, loc_suffix in enumerate(locations):
                if (collected_mask >> i) & 1:
                    loc_name = f"{level_name} - {toy_type} - {loc_suffix}"
                    loc_id = self._location_map(ctx).get(loc_name)
                    if loc_id is not None:
                        new_checks.add(loc_id)

        # ── BATTERY SANITY ────────────────────────────────────
        if self.slot_data.get("batterysanity", 0):
            battery_locations = {
                1:  [
                    "Andy's House - Battery - Andy's Room",
                    "Andy's House - Battery - Attic",
                    "Andy's House - Battery - Basement",
                    "Andy's House - Battery - Garage",
                    "Andy's House - Battery - Living Room",
                    "Andy's House - Battery - Handrail",
                ],
                2:  [
                    "Andy's Neighborhood - Battery - Lawnmower Yard",
                    "Andy's Neighborhood - Battery - Washing Machine",
                    "Andy's Neighborhood - Battery - Pool Yard",
                    "Andy's Neighborhood - Battery - Swing",
                    "Andy's Neighborhood - Battery - Top of Tree",
                ],
                6:  [
                    "Bombs Away! - Battery - Back Right",
                    "Bombs Away! - Battery - Back Left",
                    "Bombs Away! - Battery - Front Left",
                    "Bombs Away! - Battery - Front Right",
                ],
                4:  [
                    "Construction Yard - Battery - Bulldozer",
                    "Construction Yard - Battery - Boss Arena Front Left",
                    "Construction Yard - Battery - Boss Arena Back Left",
                    "Construction Yard - Battery - Boss Arena Back Right",
                ],
                5:  [
                    "Alleys and Gullies - Battery - Behind Construction",
                    "Alleys and Gullies - Battery - Balcony Fence",
                    "Alleys and Gullies - Battery - Boss Arena",
                ],
                7:  [
                    "Al's Toy Barn - Battery - Gumball Machine",
                    "Al's Toy Barn - Battery - Ventilation Shaft",
                    "Al's Toy Barn - Battery - Between Bicycles",
                    "Al's Toy Barn - Battery - Cardboard Boxes",
                    "Al's Toy Barn - Battery - Boss Arena",
                ],
                8:  [
                    "Al's Space Land - Battery - Boss Arena",
                    "Al's Space Land - Battery - Arcade Cabinet",
                    "Al's Space Land - Battery - Blue Shelves",
                    "Al's Space Land - Battery - Red Shelf",
                    "Al's Space Land - Battery - Race Blue Shelf",
                ],
                9:  [
                    "Toy Barn Encounter - Battery - South",
                    "Toy Barn Encounter - Battery - North",
                    "Toy Barn Encounter - Battery - East",
                    "Toy Barn Encounter - Battery - West",
                ],
                11: [
                    "Al's Penthouse - Battery - Under Table",
                    "Al's Penthouse - Battery - Bathroom",
                    "Al's Penthouse - Battery - Kitchen",
                    "Al's Penthouse - Battery - Train Bed",
                    "Al's Penthouse - Battery - Television",
                ],
                13: [
                    "Airport Infiltration - Battery - Luggage Pile",
                    "Airport Infiltration - Battery - Near Hidden Token",
                    "Airport Infiltration - Battery - Boss Arena",
                ],
                14: [
                    "Tarmac Trouble - Battery - Road Opposite Zone 8",
                    "Tarmac Trouble - Battery - Helicopter Pad",
                    "Tarmac Trouble - Battery - Zone 3",
                    "Tarmac Trouble - Battery - Green Slime Maze",
                    "Tarmac Trouble - Battery - Boss Arena",
                ],
            }
            for level_key, locs in battery_locations.items():
                if level_id != level_key:
                    continue
                addr = SHARED_BATTERY.get(level_key)
                if addr is None:
                    continue
                batt_data = await read(ctx.bizhawk_ctx, [addr])
                mask = batt_data[0][0]
                for i, loc_name in enumerate(locs):
                    if (mask >> i) & 1:
                        loc_id = self._location_map(ctx).get(loc_name)
                        if loc_id is not None:
                            new_checks.add(loc_id)

        # ── LIFE SANITY ───────────────────────────────────────
        if self.slot_data.get("lifesanity", 0):
            life_locations = {
                1:  ["Andy's House - Life - Crib", "Andy's House - Life - Living Room", "Andy's House - Life - Garage"],
                2:  ["Andy's Neighborhood - Life - Top of Swing"],
                4:  ["Construction Yard - Life - Top of Bulldozer", "Construction Yard - Life - Roof of Green Building"],
                5:  ["Alleys and Gullies - Life - Pool Behind Construction", "Alleys and Gullies - Life - Lily Pad Behind Race", "Alleys and Gullies - Life - Window Sill"],
                7:  ["Al's Toy Barn - Life - Tennis Ball Isle"],
                8:  ["Al's Space Land - Life - Planet Mobile"],
                11: ["Al's Penthouse - Life - Fireplace"],
                14: ["Tarmac Trouble - Life - Zone 6"],
            }
            for level_key, locs in life_locations.items():
                if level_id != level_key:
                    continue
                addr = SHARED_LIFE.get(level_key)
                if addr is None:
                    continue
                life_data = await read(ctx.bizhawk_ctx, [addr])
                mask = life_data[0][0]
                for i, loc_name in enumerate(locs):
                    if (mask >> i) & 1:
                        loc_id = self._location_map(ctx).get(loc_name)
                        if loc_id is not None:
                            new_checks.add(loc_id)

        # ── GREEN LASER SANITY ────────────────────────────────
        if self.slot_data.get("green_laser_sanity", 0):
            laser_locations = {
                1:  "Andy's House - Green Laser",
                2:  "Andy's Neighborhood - Green Laser",
                3:  "Slime Time - Green Laser",
                4:  "Construction Yard - Green Laser",
                5:  "Alleys and Gullies - Green Laser",
                7:  "Al's Toy Barn - Green Laser",
                8:  "Al's Space Land - Green Laser",
                10: "Elevator Hop - Green Laser",
                11: "Al's Penthouse - Green Laser",
                13: "Airport Infiltration - Green Laser",
                14: "Tarmac Trouble - Green Laser",
            }
            for level_key, loc_name in laser_locations.items():
                if level_id != level_key:
                    continue
                addr = SHARED_LASER_SANITY.get(level_key)
                if addr is None:
                    continue
                laser_data = await read(ctx.bizhawk_ctx, [addr])
                if laser_data[0][0] & 1:
                    loc_id = self._location_map(ctx).get(loc_name)
                    if loc_id is not None:
                        new_checks.add(loc_id)

        # ── COINS ─────────────────────────────────────────────
        # Per-coin detection + suppression for ALL bundle sizes (see
        # _process_coins). It detects each coin in RAM, despawns collected ones so
        # they can't respawn on re-entry, and issues checks: bundle-1 sends a
        # descriptive location per coin (persisted by checked_locations); bundle
        # >=2 / 0(ALL) persist the per-coin set in AP datastorage and derive
        # Coin Bundle checks from its popcount. The method sends its own
        # LocationChecks. The old SHARED_COINS counter read is gone — the client
        # now owns coin counting; the Lua's update_coins (currency/UI/auto-release)
        # still runs untouched, exactly as it already did alongside bundle-1.
        # It also runs with Coinsanity OFF when the shop is open: there the coins
        # are the currency, so the same detection and despawn is what stops a
        # level being farmed for money by walking out and back in. No checks are
        # issued in that mode — coins are not locations — but the collected set
        # is still persisted, and its size is published as the player's wallet.
        if self.slot_data.get("coinsanity", 0) or self._coin_wallet_mode():
            await self._process_coins(ctx, level_id)

        # ── HAMM'S SHOP ───────────────────────────────────────
        if self.slot_data.get("hamm_checks", 1) == 2:
            await self._process_shop(ctx, level_id)

        # ── MISSING TOY REWARD ────────────────────────────────
        # Unconditional: the dialog is rewritten in every seed. The option only
        # decides whether it names the item or its class, and whether talking to
        # the character hints it.
        await self._process_toy_reward(ctx, level_id)

        # ── POTATO HEAD REWARD (3.0.0) ────────────────────────
        # Same deal for Potato Head: every seed names who the reward is for and
        # its class; Potato Head Reward Hint names it and hints it.
        await self._process_potato_reward(ctx, level_id)

        # ── PIZZA PLANET TOKENS (Hamm's/Missing Toys/Race/Hidden/Boss) ─────
        # The Lua publishes collected token bits per hover_id. Only the current
        # level's hover is meaningful, so map level_id -> hover_id and read that.
        token_hover = TOKEN_HOVER_BY_LEVEL.get(level_id)
        if token_hover is not None:
            t_addr = SHARED_TOKENS_COLLECTED.get(token_hover)
            level_name = TOKEN_LEVEL_NAME_BY_LEVEL.get(level_id)
            if t_addr is not None and level_name is not None:
                tok_data = await read(ctx.bizhawk_ctx, [t_addr])
                tok_bits = tok_data[0][0]
                for bit_val, token_name in TOKEN_BIT_TO_NAME.items():
                    if tok_bits & bit_val:
                        loc_name = f"{level_name} - {token_name}"
                        loc_id = self._location_map(ctx).get(loc_name)
                        if loc_id is not None:
                            new_checks.add(loc_id)

        # Send new checks.
        #
        # IMPORTANT: dedup against the SERVER-AUTHORITATIVE ctx.checked_locations,
        # never an optimistic local set. The old code marked checks done in
        # self.checked_locations *before* the send was confirmed; if that send was
        # ever dropped (a transient stall, or a race during a level transition),
        # the location was buried forever — it could never re-fire, because the
        # local set said "already done." That silently lost checks (batteries that
        # never sent) and, for session-only state like the boss-defeat bitmask,
        # soft-locked the seed (after a reset the boss isn't re-fought, so the bit
        # never returns and the reward is unrecoverable).
        #
        # Fix: re-send every detected-but-unconfirmed check each tick. AP's
        # LocationChecks is idempotent, so resending costs nothing once the server
        # has recorded them (they fall out of this diff the moment ctx.checked_locations
        # updates). A dropped send simply retries on the next tick — self-healing.
        unconfirmed = new_checks - set(ctx.checked_locations)
        if unconfirmed:
            await self._send_checks(ctx, unconfirmed)

    # ── DEATH LINK ────────────────────────────────────────────

    async def _suppress_enemies_by_timer(self, ctx, enemies):
        """Keep a killed enemy dead by holding its respawn countdown open instead
        of re-killing it every tick.

        Four bytes below an enemy's health byte is a u16 countdown. It is loaded
        when the enemy dies and decremented once per frame; when it reaches zero
        the game brings the enemy back. Measured against a frozen dump to the
        frame: 35 enemies killed on one frame all read 1800 - elapsed exactly, and
        three killed 139 frames later all read 1800 - elapsed exactly.

        Rewriting a positive value into that countdown every tick means it never
        reaches zero, so the respawn never happens and the enemy never has to be
        force-killed again. Health is then written once per level entry, when the
        game legitimately spawns everything alive, instead of on a 30-second loop
        for as long as the player is in the level.

        The value to hold is LEARNED, not assumed: a live enemy carries the full
        countdown, so entering a level teaches us it before anything is killed.
        Nothing here hardcodes 1800.

        Enemies with no countdown fall back to the old every-tick health write:
          * health bytes that are not at the start of an actor record (the Zurg
            Boats and one Propeller Zurg Robot), where addr-4 is unrelated memory
          * things that never show a countdown at all -- Al's Toy Barn's Drawer
            Locks read 0 while alive and healthy, so they do not respawn on a
            timer and there is nothing to hold open
        """
        timed = [c for c in enemies if _enemy_has_countdown_slot(c["addr"])]
        plain = [c for c in enemies if not _enemy_has_countdown_slot(c["addr"])]

        # health is at addr, countdown at addr-4: one 5-byte read covers both.
        vals = None
        if timed:
            try:
                vals = await read(ctx.bizhawk_ctx,
                                  [(c["addr"] + ENEMY_CD_OFFSET, 5, "MainRAM") for c in timed])
            except Exception:
                vals = None

        out = []
        for c in plain:
            out.append((c["addr"], [0], "MainRAM"))

        if vals is None or len(vals) != len(timed):
            # Could not read this tick -- do exactly what the old path did rather
            # than leave a checked enemy walking around.
            for c in timed:
                out.append((c["addr"], [0], "MainRAM"))
            return out

        for c, raw in zip(timed, vals):
            addr = c["addr"]
            cd   = raw[0] | (raw[1] << 8)
            hp   = raw[4]
            # Seeing it ALIVE is the proof that this record is real and fully
            # built. Until then addr-4 might be anything -- a half-initialised
            # record during a load, or another level's leftovers -- and writing
            # a countdown into it is exactly the kind of blind poke that caused
            # the trouble this whole investigation is about.
            if hp != 0:
                self._enemy_cd_seen_alive.add(addr)
                best = max(self._enemy_cd_max.get(addr, 0), cd)
                self._enemy_cd_max[addr] = best
            else:
                best = self._enemy_cd_max.get(addr, 0)

            settled = self._coin_ticks_in_level >= TS2_SUPPRESS_TIMER_SETTLE
            if addr not in self._enemy_cd_seen_alive or not settled:
                # Not proven yet -- behave exactly like the old code.
                out.append((addr, [0], "MainRAM"))
                continue

            # 0 means this one has no countdown at all (Al's Toy Barn's Drawer
            # Locks read 0 while alive and healthy). Anything absurd means we are
            # not reading what we think we are. Either way: old behaviour.
            if best <= 0 or best > 3600:
                out.append((addr, [0], "MainRAM"))
                continue

            # Hold the countdown open. Any positive value rewritten every tick
            # prevents expiry; the largest we have seen is the natural one.
            if cd != best:
                out.append((addr + ENEMY_CD_OFFSET,
                            [best & 0xFF, (best >> 8) & 0xFF], "MainRAM"))
            # Health is touched ONLY when the game has actually brought it back.
            if hp != 0:
                out.append((addr, [0], "MainRAM"))
        return out

    # ── HAMM'S SHOP ───────────────────────────────────────────

    def _coin_wallet_mode(self) -> bool:
        """Should physical coins persist and stop respawning?

        Every Coinsanity-off seed, whatever Hamm is set to. With Coinsanity ON
        the coins are already despawned by _process_coins and the counter is
        driven by the items AP sent, so there is nothing here to do.

        This is the same detection, despawn, enemy suppression and DataStorage
        persistence that bundled Coinsanity has always used — it simply was not
        switched on for anyone else. Shopsanity is where coins respawning stops
        being cosmetic and starts breaking logic (a re-farmable level makes every
        price in it free), but the fix is worth having everywhere.
        """
        return (bool(self.slot_data.get("coin_wallet", 1))
                and not self.slot_data.get("coinsanity", 0))

    def _shop_slot_name(self, level_name: str, slot: int) -> str:
        # Delegates to the apworld's own formatter: this name has to match the
        # datapackage exactly or every lookup here fails silently.
        try:
            from .locations import shop_location_name
            return shop_location_name(level_name, slot)
        except Exception:
            return f"{level_name} - Hamm's Shop - Slot {slot}"

    @staticmethod
    def _shop_trim(text: str, width: int) -> str:
        """Cut to `width`, marking the cut with "..." the way the page does.

        Mirrors shop_fit() in ts2.lua so a truncated name looks the same
        wherever it is trimmed -- a bare chop reads as a a real (if odd) name,
        an ellipsis reads as "there is more of this"."""
        if len(text) <= width:
            return text
        if width <= 3:
            return text[:width]
        return text[:width - 3] + "..."

    @staticmethod
    def _shop_clean(text: str) -> str:
        """Fold a string to what the game's dialog font can actually draw.

        Every other string the connector writes is lowercase, so anything else
        is a gamble on a glyph that may not exist; unrenderable characters come
        out as noise rather than as nothing, which is worse than losing them."""
        text = text.lower()
        # ASCII only. str.isalnum() is true for accented and non-Latin letters,
        # which the dialog font cannot draw — and the buffer write masks to 7
        # bits, so an "ö" left in here would not be dropped, it would come out as
        # some unrelated glyph. A player called "Renée" reads better as "rene"
        # than as line noise.
        text = "".join(
            ch if ((ch.isascii() and ch.isalnum()) or ch in " '!?,.-:>") else " "
            for ch in text
        )
        return " ".join(text.split())

    def _shop_hints_on(self) -> bool:
        """Does talking to Hamm hint his stock to the multiworld?"""
        return bool(self.slot_data.get("hamm_shop_hints", 1))

    def _shop_reads_as_progression(self, ctx, loc_id) -> bool:
        """Does this slot read as a progressive item to the player?

        True for progression AND for traps, because shop_class_name calls a trap
        "progressive item" on purpose -- so this is the same answer whether the
        page is showing real names or classes, and a trap is highlighted exactly
        like the thing it is pretending to be."""
        try:
            info = getattr(ctx, "locations_info", {}).get(loc_id)
        except Exception:
            info = None
        if info is None:
            return False
        return shop_class_name(int(getattr(info, "flags", 0) or 0)) == SHOP_CLASS_PROGRESSION

    def _shop_item_label(self, ctx, loc_id, exact=None):
        """What to print in a shop slot, packed as "owner|item".

        `exact` picks name-or-class: None means "ask the shop's own hints
        setting", which is every shop caller. The missing-toy reward passes its
        own option instead, because it is a separate toggle over the same
        machinery.

        Comes from ctx.locations_info, which the connect-time LocationScouts
        already fills — so this costs no extra traffic and, deliberately, does
        NOT create hints. Returns None when the scout has not landed yet, and
        the Lua falls back to a generic label rather than showing a blank.

        The two halves share the slot's 36 bytes because they always did: the
        recipient is capped at SHOP_PLAYER_W and the item keeps the rest, since
        the item is what the player is judging and the recipient only has to be
        recognisable. What changed is where they land — the page now has a
        column for the owner, instead of the name line carrying "item > player"
        and a long item swallowing the player.

        With hints off the item half is its CLASS instead of its name, so the
        page still tells you whether a slot is worth saving for without telling
        you what it is."""
        try:
            info = getattr(ctx, "locations_info", {}).get(loc_id)
        except Exception:
            info = None
        if info is None:
            return None
        recipient = getattr(info, "player", 0)
        if self._shop_hints_on() if exact is None else exact:
            name = None
            try:
                name = ctx.item_names.lookup_in_slot(info.item, recipient)
            except Exception:
                name = None
            if not name:
                try:
                    name = ctx.item_names.lookup_in_game(info.item)
                except Exception:
                    name = None
            if not name:
                return None
        else:
            name = shop_class_name(int(getattr(info, "flags", 0) or 0))
        name = self._shop_clean(name)
        who = self._shop_trim(self._shop_clean(self._player_name(ctx, recipient)),
                              SHOP_PLAYER_W)
        # '|' is the separator the Lua splits on, so neither half may contain
        # one. Nothing in AP normally does, but a player is free to name a slot
        # whatever they like.
        who, name = who.replace("|", ""), name.replace("|", "")
        room = SHOP_NAME_W - len(who) - 1
        if room < 4:                                # nothing useful would survive
            return name[:SHOP_NAME_W]
        return f"{who}|{self._shop_trim(name, room)}"

    def _toy_hint_on(self) -> bool:
        return bool(self.slot_data.get("missing_toy_reward_hint", 0))

    def _mission_for(self, category: str, check: str):
        """This seed's Star Command Mission on `check`, or None (3.2.0)."""
        for m in self._missions():
            if m.category == category and m.check == check and not m.shop:
                return m
        return None

    def _reward_label(self, ctx, loc_id: int, exact: bool, mission) -> str:
        """The "owner|item" a reward offer shows, with "|M" on the end when the
        check is also a Star Command Mission: the character then offers the
        item AND a Mission Star (3.2.0). The item is trimmed two columns more to
        make room, so the buffer never overflows."""
        label = self._shop_item_label(ctx, loc_id, exact=exact) or ""
        if not label or mission is None:
            return label
        if "|" in label:
            who, name = label.split("|", 1)
            name = self._shop_trim(name, max(4, SHOP_NAME_W - len(who) - 3))
            return f"{who}|{name}|M"
        return f"{self._shop_trim(label, SHOP_NAME_W - 2)}|M"

    async def _hint_reward(self, ctx, loc_id, mission) -> bool:
        """Hint a reward offer: the check, and its Mission Star location if it
        has one, the way Hamm's shop hints a Mission Star slot. False on error."""
        ids = []
        if loc_id is not None and loc_id not in ctx.checked_locations:
            ids.append(loc_id)
        if mission is not None:
            mid = self._location_map(ctx).get(mission.location)
            if mid is not None and mid not in ctx.checked_locations:
                ids.append(mid)
        if not ids:
            return True
        try:
            await ctx.send_msgs([{"cmd": "LocationScouts", "locations": ids, "create_as_hint": 2}])
        except Exception:
            return False
        return True

    async def _npc_publish(self, ctx, level_id: int) -> None:
        """3.3.0: the toy owners', Potato Head's and Hamm's offers during the
        level-load guard. Publishing only, plus a hint for an offer shown in
        THIS level (the Lua stamps the level it is in; a stamp that names any
        other level waits for the guard like everything else)."""
        if self.slot_data.get("hamm_checks", 1) == 2:
            await self._process_shop(ctx, level_id, early=True)
        await self._process_toy_reward(ctx, level_id, early=True)
        await self._process_potato_reward(ctx, level_id, early=True)

    async def _process_toy_reward(self, ctx, level_id: int, early: bool = False) -> None:
        """Tell the Lua what the five missing toys are worth, and hint it if asked.

        The same two halves the shop uses -- who it is for, and what it is -- so
        the dialog can say "klubb's ^progressive item^" where the game said "a
        pizza planet token". With Missing Toy Reward Hint on it names the item
        outright and talking to the character hints it for the whole multiworld,
        which is exactly what Hamm does under Shopsanity.

        Published for the CURRENT level only and tagged with it, because that is
        the only one whose character the player can be standing in front of."""
        level_name = TOKEN_LEVEL_NAME_BY_LEVEL.get(level_id)
        if level_name not in COIN_DESC_LEVEL_ORDER:
            return
        loc_id = self._location_map(ctx).get(f"{level_name} - Missing Toys Token")
        if loc_id is None:
            return
        label = self._reward_label(ctx, loc_id, self._toy_hint_on(),
                                   self._mission_for("missing_toys", f"{level_name} - Missing Toys Token"))
        buf = [ord(c) & 0x7F for c in label[:SHOP_NAME_W]]
        buf += [0] * (SHOP_NAME_W - len(buf))
        stamp = (level_id, tuple(buf))
        writes = []
        if stamp != getattr(self, "_toy_name_last", None):
            self._toy_name_last = stamp
            writes.append((TOY_NAME_BASE, buf, "MainRAM"))
        # The tag goes out every tick, for the same reason the shop's does: it is
        # one byte, and it is the only thing telling the Lua the buffer describes
        # the level it is standing in.
        writes.append((TOY_NAME_LVL_ADDR[0], [level_id], "MainRAM"))
        try:
            await write(ctx.bizhawk_ctx, writes)
        except Exception:
            return

        # ── HINT: the Lua stamps the level when it rewrites the dialog ──
        if not self._toy_hint_on():
            return
        try:
            seen = (await read(ctx.bizhawk_ctx, [TOY_HINT_LVL_ADDR]))[0][0]
        except Exception:
            return
        if not seen or seen in self._toy_hinted or (early and seen != level_id):
            return
        self._toy_hinted.add(seen)
        hint_name = TOKEN_LEVEL_NAME_BY_LEVEL.get(seen)
        hid = (self._location_map(ctx).get(f"{hint_name} - Missing Toys Token")
               if hint_name else None)
        if hid is None:
            return
        mission = self._mission_for("missing_toys", f"{hint_name} - Missing Toys Token")
        if not await self._hint_reward(ctx, hid, mission):
            self._toy_hinted.discard(seen)

    def _potato_hint_on(self) -> bool:
        return bool(self.slot_data.get("potato_head_reward_hint", 0))

    async def _process_potato_reward(self, ctx, level_id: int, early: bool = False) -> None:
        """Tell the Lua what Potato Head gives for his part, and hint it if asked.
        A copy of _process_toy_reward pointed at "Give Potato Head His X" and the
        POTATO_* buffer; see there for the why."""
        loc_name = POTATO_LOC_BY_LEVEL.get(level_id)
        if loc_name is None:
            return
        loc_id = self._location_map(ctx).get(loc_name)
        if loc_id is None:
            return
        label = self._reward_label(ctx, loc_id, self._potato_hint_on(),
                                   self._mission_for("potato_head", loc_name))
        buf = [ord(c) & 0x7F for c in label[:SHOP_NAME_W]]
        buf += [0] * (SHOP_NAME_W - len(buf))
        stamp = (level_id, tuple(buf))
        writes = []
        if stamp != getattr(self, "_potato_name_last", None):
            self._potato_name_last = stamp
            writes.append((POTATO_NAME_BASE, buf, "MainRAM"))
        writes.append((POTATO_NAME_LVL_ADDR[0], [level_id], "MainRAM"))
        try:
            await write(ctx.bizhawk_ctx, writes)
        except Exception:
            return

        if not self._potato_hint_on():
            return
        try:
            seen = (await read(ctx.bizhawk_ctx, [POTATO_HINT_LVL_ADDR]))[0][0]
        except Exception:
            return
        if not seen or seen in self._potato_hinted or (early and seen != level_id):
            return
        self._potato_hinted.add(seen)
        hid = self._location_map(ctx).get(POTATO_LOC_BY_LEVEL.get(seen, ""))
        if hid is None:
            return
        mission = self._mission_for("potato_head", POTATO_LOC_BY_LEVEL.get(seen, ""))
        if not await self._hint_reward(ctx, hid, mission):
            self._potato_hinted.discard(seen)

    async def _process_shop(self, ctx: "BizHawkClientContext", level_id: int, early: bool = False) -> None:
        """Wrapper: report once per connection, and never fail silently.

        game_watcher catches every exception and logs one line with no
        traceback, so a fault in here looked exactly like "the shop just does
        not do names or hints" -- which cost several rounds of guessing. This
        says what it found, once, and prints a real traceback if it breaks."""
        try:
            await self._process_shop_inner(ctx, level_id, early)
        except Exception:
            if not getattr(self, "_shop_error_logged", False):
                self._shop_error_logged = True
                import traceback
                logger.error("[TS2] Hamm's Shop failed:\n" + traceback.format_exc())

    async def _shop_report(self, ctx, level_id, level_name, slots, resolved,
                           labelled, hint_byte) -> None:
        """Speak up ONCE per connection, and only when something is wrong.

        A silent shop has several causes that look identical from in-game, and
        the worst of them -- the client not knowing the shop's location IDs --
        also loses purchases. Saying nothing on the happy path keeps the log
        clean; saying something on the unhappy one saves an evening.

        ONLY from inside a coin level. `resolved` counts shop slots looked up
        for the CURRENT level, and levels without a Hamm never look any up -- so
        reporting from a boss level or the Level Select compared 0 against the
        stock size and cried wolf. Connecting anywhere but a coin level did
        exactly that. Wait for a level that actually has a shop; the one-shot
        latch is only taken then, so the real check still happens."""
        if level_name not in COIN_DESC_LEVEL_ORDER:
            return
        if getattr(self, "_shop_reported", False):
            return
        self._shop_reported = True
        try:
            info = len(getattr(ctx, "locations_info", {}) or {})
        except Exception:
            info = -1
        if resolved < slots:
            say_red(ctx, "[TS2] Hamm's Shop: this seed's shop location IDs are not "
                         "in the client's map - names, hints, sold state and "
                         "CLAIMS will all fail. Is the .apworld current?")
        elif labelled < slots and info == 0:
            logger.info("[TS2] Hamm's Shop: no scout data yet - item names appear "
                        "once the server answers the connect-time LocationScouts.")

    async def _process_shop_inner(self, ctx: "BizHawkClientContext", level_id: int,
                                  early: bool = False) -> None:
        """Publish the shop's state to the Lua and collect claims from it.

        Two one-way channels, deliberately separate:
          SOLD    us  -> Lua   which slots the SERVER says are already claimed
          BOUGHT  Lua -> us    which slots were claimed this session

        (There was a third, DENY, carrying a refused purchase and its reason.
        Nothing is bought any more, so there is nothing to refuse; it and its
        three addresses went in 2.3.0.)
        """
        li_of = {lvl: i for i, lvl in enumerate(COIN_DESC_LEVEL_ORDER)}
        loc_map = self._location_map(ctx)
        id_to_name = {v: k for k, v in loc_map.items()}
        slots = max(0, min(SHOP_MAX_SLOTS, int(self.slot_data.get("hamm_shop_items", 0))))
        if slots == 0:
            return

        writes = []

        # ── SOLD: authoritative, from checked_locations, every tick ──
        sold_bytes = []
        for lvl in COIN_DESC_LEVEL_ORDER:
            mask = 0
            for slot in range(1, slots + 1):
                lid = loc_map.get(self._shop_slot_name(lvl, slot))
                if lid is not None and lid in ctx.checked_locations:
                    mask |= 1 << (slot - 1)
            sold_bytes += [mask & 0xFF, (mask >> 8) & 0xFF]
        if sold_bytes != self._shop_sold_last:
            self._shop_sold_last = sold_bytes
            writes.append((SHOP_SOLD_BASE, sold_bytes, "MainRAM"))

        # ── NAMES: only the level the player is standing in ──
        # 260 bytes for ten names is more than the shared block can spare ten
        # times over, and the page is only ever drawn for the current level, so
        # one level's worth is published and tagged with the level it describes.
        # The Lua ignores the buffer unless that tag matches.
        level_name = TOKEN_LEVEL_NAME_BY_LEVEL.get(level_id)
        n_resolved, n_labelled = 0, 0
        if level_name in li_of:
            buf = []
            prog_mask = 0
            for slot in range(1, SHOP_MAX_SLOTS + 1):
                label = None
                if slot <= slots:
                    lid = loc_map.get(self._shop_slot_name(level_name, slot))
                    if lid is not None:
                        n_resolved += 1
                        label = self._shop_item_label(ctx, lid)
                        if label:
                            n_labelled += 1
                        if self._shop_reads_as_progression(ctx, lid):
                            prog_mask |= 1 << (slot - 1)
                label = (label or "")[:SHOP_NAME_W]
                buf += [ord(c) & 0x7F for c in label] + [0] * (SHOP_NAME_W - len(label))
            stamp = (level_id, tuple(buf))
            if stamp != self._shop_names_last:
                self._shop_names_last = stamp
                writes.append((SHOP_NAMES_BASE, buf, "MainRAM"))
            # The tag goes out every tick even when the names have not changed.
            # It is one byte, and it is the only thing telling the Lua the buffer
            # is about the level it is standing in — cacheing it would leave the
            # page unnamed after anything else cleared it (a settings rewrite
            # does exactly that, deliberately, to invalidate a previous seed's).
            # The mask rides with the tag rather than the names: it is one byte,
            # and like the tag it must be right even on a tick where the names
            # themselves have not changed.
            writes.append((SHOP_PROG_MASK_ADDR[0], [prog_mask & 0xFF], "MainRAM"))
            writes.append((SHOP_NAME_LVL_ADDR[0], [level_id], "MainRAM"))

        if writes:
            try:
                await write(ctx.bizhawk_ctx, writes)
            except Exception:
                pass

        # ── BOUGHT: the Lua's purchases, turned into checks ──
        try:
            # 3.3.0: during the level-load guard only the page goes out; claims
            # are read once the level has settled, as they always were.
            raw = (None,) if early else await read(ctx.bizhawk_ctx, [(SHOP_BOUGHT_BASE, 20, "MainRAM")])
            bought = raw[0]
        except Exception:
            bought = None
        send = set()
        if bought and len(bought) == 20:
            for lvl, li in li_of.items():
                mask = bought[li * 2] | (bought[li * 2 + 1] << 8)
                if not mask:
                    continue
                for slot in range(1, slots + 1):
                    if mask & (1 << (slot - 1)):
                        lid = loc_map.get(self._shop_slot_name(lvl, slot))
                        if lid is not None:
                            send.add(lid)
        # Dedup against the SERVER-authoritative set and re-derive every tick, so
        # a dropped send simply re-fires rather than burying the check forever.
        send -= set(ctx.checked_locations)
        if send:
            await self._send_checks(ctx, send)

        # ── HINTS: reveal a level's stock the first time Hamm is opened ──
        # The Lua stamps the level id the moment it renders the page. Scouting
        # with create_as_hint=2 turns those slots into real multiworld hints, so
        # everyone can see what Hamm is holding, not just the player standing in
        # front of him. Once per level per connection; the flag is cleared here
        # so a second talk in the same level is silent.
        try:
            hint_lvl = (await read(ctx.bizhawk_ctx, [SHOP_HINT_LVL_ADDR]))[0][0]
        except Exception:
            hint_lvl = 0
        if early and hint_lvl != level_id:
            hint_lvl = 0                        # left for after the guard
        if hint_lvl:
            try:
                await write(ctx.bizhawk_ctx, [(SHOP_HINT_LVL_ADDR[0], [0], "MainRAM")])
            except Exception:
                pass
            hlvl = TOKEN_LEVEL_NAME_BY_LEVEL.get(hint_lvl)
            if hlvl in li_of and hint_lvl not in self._shop_hinted:
                ids = []
                for slot in range(1, slots + 1):
                    lid = loc_map.get(self._shop_slot_name(hlvl, slot))
                    # Only ever scout what this seed actually placed: scouting an
                    # id that was never created raises a KeyError on the server.
                    if lid is not None and (lid in ctx.missing_locations
                                            or lid in ctx.checked_locations):
                        ids.append(lid)
                if ids:
                    self._shop_hinted.add(hint_lvl)
                    try:
                        await ctx.send_msgs([{
                            "cmd": "LocationScouts",
                            "locations": ids,
                            # 0 is a plain scout: it fills locations_info so the
                            # page can still name the item CLASS, without
                            # telling the rest of the multiworld anything.
                            "create_as_hint": 2 if self._shop_hints_on() else 0,
                        }])
                    except Exception:
                        self._shop_hinted.discard(hint_lvl)

        await self._shop_report(ctx, level_id, level_name, slots,
                                n_resolved, n_labelled, hint_lvl)

    async def _suppress_known_coins(self, ctx, level_id: int) -> None:
        """Re-assert the collected value for coins the server already has.

        Suppression and detection share _process_coins, and _process_coins waits
        out the 15-tick settling guard -- so a coin you collected on a previous
        visit sat there in plain sight until the guard expired, and then vanished
        under the player. The guard is about not TRUSTING reads during the load;
        this function makes no decision from a read, so it can run immediately.

        Enemy and plane drops get the plain health-0 write here, under
        TS2_SUPPRESS_ENEMIES_EARLY. Timer mode is the better mechanism but it has
        to watch a countdown while the enemy is alive before it can pin one, so it
        cannot act this early; until it can, the client falls back to exactly this
        write anyway. The kind-by-kind rules are copied from _process_coins rather
        than simplified -- a miniboss MUST respawn for its Boss token, and a plane
        box only goes once every plane in its area is checked.

        Idempotent and re-run every tick, because a write that lands before the
        game has placed the coin is simply overwritten."""
        try:
            _table, _planes, _levelmeta = _coin_desc_tables()
            coins = _table.get(level_id)
            if not coins:
                return
            _name, li = _levelmeta[level_id]
            bundle = self.slot_data.get("coinsanity_checks_bundle_size", 0)
            if self._coin_wallet_mode():
                bundle = -1
            if bundle == 1:
                collected = {c["idx"] for c in coins
                             if c["id"] in self.checked_locations}
            else:
                if not self._coins_loaded:
                    return
                collected = set(self._coins_collected.get(li, set()))
            collected_ids = {c["id"] for c in coins if c["idx"] in collected}
            writes = []
            for c in coins:
                if c["idx"] not in collected:
                    continue
                kind = c["kind"]
                if kind == "miniboss":
                    continue                    # must respawn for its Boss token
                if kind == "plane_box":
                    planes = _planes.get((level_id, c["area"]))
                    if planes and planes.issubset(collected_ids):
                        writes.append((c["addr"], [0], "MainRAM"))
                    continue
                if c["size"] == 4:
                    writes.append((c["addr"], [0x00, 0x00, 0x00, 0x80], "MainRAM"))
                elif TS2_SUPPRESS_ENEMIES_EARLY and TS2_SUPPRESS_ENEMIES:
                    writes.append((c["addr"], [0], "MainRAM"))
            if writes:
                await write(ctx.bizhawk_ctx, writes)
        except Exception:
            return

    async def _observe_coins_early(self, ctx, level_id: int) -> None:
        """During the settle guard, note which coins have shown they are there.
        Read-only and decides nothing: _process_coins still makes every
        collected call, after the guard and the arm delay.

        4-byte coins are watched from the first tick. 1-byte drops (enemies,
        planes) only once the Lua says the level is live: an unspawned enemy
        reads 0 just like a dead one, and the load can leave non-zero garbage in
        those bytes, so a sighting before play starts proves nothing. (3.0.0 --
        this is what lets an enemy killed in the first seconds send.)"""
        try:
            if not (self.slot_data.get("coinsanity", 0) or self._coin_wallet_mode()):
                return
            _table, _planes, _meta = _coin_desc_tables()
            live_raw = await read(ctx.bizhawk_ctx, [LEVEL_LIVE_ADDR])
            live = live_raw[0][0] == level_id
            coins = [c for c in (_table.get(level_id) or [])
                     if c["id"] not in self.checked_locations
                     and c["addr"] not in self._coin_seen_alive
                     and (c["size"] == 4 or live)]
            if not coins:
                return
            vals = await read(ctx.bizhawk_ctx, [(c["addr"], c["size"], "MainRAM") for c in coins])
            for c, raw in zip(coins, vals):
                if c["size"] == 4:
                    v = raw[0] | (raw[1] << 8) | (raw[2] << 16) | (raw[3] << 24)
                    if v != 0x80000000:
                        self._coin_seen_alive.add(c["addr"])
                elif raw[0] != 0:
                    self._coin_seen_alive.add(c["addr"])
                    if raw[0] < 0x80:
                        self._coin_seen_small.add(c["addr"])
                    self._coin_log(level_id, f"idx {c['idx']} ({c['kind']}) seen alive while the level is live")
        except Exception:
            return

    def _coin_log(self, level_id, msg) -> None:
        if getattr(self, "coin_log", False):
            logger.info(f"[TS2 coinlog] level {level_id} tick {getattr(self, '_coin_visit_tick', 0)} "
                        f"(~{getattr(self, '_coin_visit_tick', 0) * 0.5:.1f}s): {msg}")

    async def _process_coins(self, ctx: "BizHawkClientContext", level_id: int) -> None:
        """Per-coin detection + suppression (despawn) for ALL coinsanity bundle
        sizes. Detection and suppression are identical across modes; only the
        source of the "already collected" set, how checks are issued, and how the
        set is persisted differ:

          * bundle 1   : each coin is its own descriptive AP check. The collected
                         set comes from checked_locations (which IS the persistence);
                         newly collected coins send descriptive LocationChecks.
          * bundle >=2 : individual coins aren't AP checks. The collected set is the
                         server-backed self._coins_collected (loaded via the connect
                         Get); newly collected coins are added to it, the set is
                         persisted to AP datastorage, and "Coin Bundle N" checks are
                         derived from its popcount (matching the apworld's bundle
                         thresholds, including the partial last bundle).
          * bundle 0   : ALL — one "Coin Bundle 1" check once every coin is collected.

        Suppression re-asserts each collected coin's collected value EVERY tick, so
        coins never respawn on level re-entry — for every bundle size, which is the
        fix. The Lua's update_coins (coin currency, UI suppression, and the
        auto-release seeding) is untouched and coexists exactly as it already does
        in bundle-1 mode."""
        _table, _area_planes, _levelmeta = _coin_desc_tables()

        # Reset per-visit state on any level change so the next entry re-arms.
        if self._coin_level_cur != level_id:
            self._coin_level_cur = level_id
            self._coin_ticks_in_level = 0
            self._coin_seen_alive = set()
            self._coin_seen_small = set()
            self._coin_dead_streak = {}
            self._enemy_cd_max = {}
            self._enemy_cd_seen_alive = set()

        if level_id not in _levelmeta:
            return  # not in a coin level
        coins = _table.get(level_id) or []
        if not coins:
            return
        level_name, li = _levelmeta[level_id]
        bundle = self.slot_data.get("coinsanity_checks_bundle_size", 0)
        # WALLET MODE (shop on, Coinsanity off). Coins are money, not locations,
        # so nothing here issues a check -- but detection, despawn and the
        # DataStorage-backed collected set all run exactly as they do for a
        # bundled Coinsanity seed. That set IS the wallet: _process_shop
        # publishes its size, and the Lua subtracts what has been spent. -1
        # rather than a separate flag so every "bundle != 1" branch below
        # (server-backed set, persistence) already does the right thing.
        if self._coin_wallet_mode():
            bundle = -1

        self._coin_ticks_in_level += 1
        armed = self._coin_ticks_in_level >= COIN_DESC_ARM_TICKS

        # ── COLLECTED SET for this level (mode-dependent source) ──
        if bundle == 1:
            # checked_locations is the record; derive collected coin idx from it.
            collected_idx = {c["idx"] for c in coins if c["id"] in self.checked_locations}
        else:
            # Server-backed set. Wait for the connect Get to merge in before acting,
            # so we never under-count bundles or persist a partial set over the
            # server's fuller one. (Detection is cheap to defer a few frames.)
            if not self._coins_loaded:
                return
            collected_idx = set(self._coins_collected.get(li, set()))

        # Descriptor ids for the currently-collected coins (detection skip + suppress).
        collected_ids = {c["id"] for c in coins if c["idx"] in collected_idx}

        # ── DETECTION — only read coins NOT yet collected (shrinks as we progress) ──
        new_idx = set()
        unchecked = [c for c in coins if c["id"] not in collected_ids]
        if self._coin_ticks_in_level == 1:
            self._coin_log(level_id, f"detection starts: {len(unchecked)} unchecked, "
                           f"{sum(1 for c in unchecked if c['addr'] in self._coin_seen_alive)} already seen alive")
        # Is the level visibly loaded? Most of its unchecked 4-byte coins showing
        # their value means the 0x80000000 load transient is over.
        _regs = [c for c in unchecked if c["size"] == 4]
        level_loaded = bool(_regs) and (
            sum(1 for c in _regs if c["addr"] in self._coin_seen_alive)
            >= COIN_LOADED_FRACTION * len(_regs))
        if unchecked:
            try:
                vals = await read(ctx.bizhawk_ctx,
                                  [(c["addr"], c["size"], "MainRAM") for c in unchecked])
            except Exception:
                vals = None
            if vals and len(vals) == len(unchecked):
                for c, raw in zip(unchecked, vals):
                    if c["size"] == 4:
                        v = raw[0] | (raw[1] << 8) | (raw[2] << 16) | (raw[3] << 24)
                        # Uncollected regular coins hold a varied per-coin value
                        # (often a signed coordinate, high bit set but NOT collected).
                        # The word becomes EXACTLY 0x80000000 only when collected.
                        # Require having seen it non-collected first this visit so a
                        # transient 0x80000000 during level load can't phantom-fire.
                        seen = c["addr"] in self._coin_seen_alive
                        if v != 0x80000000:
                            self._coin_seen_alive.add(c["addr"])
                            self._coin_dead_streak.pop(c["addr"], None)
                            seen = True
                        collected = (v == 0x80000000) and seen
                        # AT-START fallback: a coin grabbed before we ever polled it
                        # alive reads 0x80000000 from level entry onward. If it stays
                        # the collected sentinel continuously, well past the brief
                        # load transient (never showing a coordinate -> never "seen
                        # alive"), treat it as collected. See COIN_LOAD_SETTLE_TICKS.
                        if v == 0x80000000 and not seen:
                            n = self._coin_dead_streak.get(c["addr"], 0) + 1
                            self._coin_dead_streak[c["addr"]] = n
                            if n >= COIN_LOAD_SETTLE_TICKS or (
                                    level_loaded and n >= COIN_AT_START_FAST_TICKS):
                                collected = True
                                if armed:
                                    self._coin_log(level_id, f"coin idx {c['idx']} taken before it was "
                                                   f"ever seen (sentinel for {n} ticks, level "
                                                   f"{'loaded' if level_loaded else 'NOT confirmed loaded'})")
                    else:
                        v = raw[0]
                        if v != 0:
                            self._coin_seen_alive.add(c["addr"])
                        if 0 < v < 0x80:
                            self._coin_seen_small.add(c["addr"])
                        collected = (v == 0) and (c["addr"] in self._coin_seen_alive)
                        # 3.3.0: a killed enemy's health goes NEGATIVE (231 =
                        # -25) for its explosion, and only reaches 0 when the
                        # explosion ends -- which the game pauses whenever the
                        # enemy is off screen, so walking away left it at 231
                        # and the check never went. Negative counts as killed,
                        # but only after this visit has seen it alive at an
                        # ordinary health (1-127), so load garbage can't fire it.
                        if (v >= 0x80 and c["kind"] in ("enemy", "plane")
                                and c["addr"] in self._coin_seen_small):
                            collected = True
                    if armed and collected:
                        new_idx.add(c["idx"])
                    elif collected:
                        self._coin_log(level_id, f"coin idx {c['idx']} reads collected but detection "
                                       f"is not armed yet ({self._coin_ticks_in_level}/{COIN_DESC_ARM_TICKS})")

        # ── PLANE BOXES PAY OUT THEIR PLANES (3.0.0) ──
        # Breaking a plane box before shooting down its planes used to leave
        # those plane coins uncollectable until the box respawned. The box now
        # counts as every plane in its level+area, exactly as if they had been
        # shot down: their checks go out (or their coins join the collected set)
        # and the suppression below keeps them grounded.
        if new_idx:
            for c in coins:
                if c["idx"] in new_idx and c["kind"] == "plane_box":
                    planes = _area_planes.get((level_id, c["area"])) or set()
                    new_idx |= {p["idx"] for p in coins
                                if p["id"] in planes and p["idx"] not in collected_idx}

        if new_idx:
            self._coin_log(level_id, "collected idx " + ", ".join(str(i) for i in sorted(new_idx)))
            collected_idx |= new_idx
            collected_ids |= {c["id"] for c in coins if c["idx"] in new_idx}
            if bundle != 1:
                self._coins_collected.setdefault(li, set()).update(new_idx)
                self._coins_pending.update((li, i) for i in new_idx)
                self._coins_dirty = True

        # ── SUPPRESSION (despawn) — re-assert collected value EVERY tick ──
        writes = []
        enemies = []
        for c in coins:
            if c["idx"] not in collected_idx:
                continue
            kind = c["kind"]
            if kind == "miniboss":
                continue                       # must respawn for its Boss token
            if kind == "plane_box":
                planes = _area_planes.get((level_id, c["area"]))
                if planes and planes.issubset(collected_ids):
                    writes.append((c["addr"], [0], "MainRAM"))
                continue
            if c["size"] == 4:                 # regular: rewrite 0x80000000 (coins
                writes.append((c["addr"], [0x00, 0x00, 0x00, 0x80], "MainRAM"))
            else:                              # enemy / plane -- handled below
                enemies.append(c)

        # 3.3.0: planes, and enemies with no respawn countdown (the Zurg Boats),
        # come back over and over (a plane box keeps relaunching its planes).
        # This tick's health write only lands twice a second, so in between a
        # boat could surface and hurt Buzz and a plane sat in its spawn
        # animation. The Lua keeps these at 0 on EVERY frame from this list.
        every_frame = [c["addr"] for c in enemies
                       if c["kind"] == "plane" or not _enemy_has_countdown_slot(c["addr"])][:KEEP_GONE_MAX]
        buf = [KEEP_GONE_TAG, level_id & 0xFF, len(every_frame)]
        for a in every_frame:
            buf += [a & 0xFF, (a >> 8) & 0xFF, (a >> 16) & 0xFF]
        writes.append((KEEP_GONE_ADDR, buf, "MainRAM"))

        if enemies and TS2_SUPPRESS_MODE == "timer":
            # Timer mode is enemies-only for now: the toy planes are on the same
            # actor grid and would qualify, but the countdown field was only ever
            # verified on enemies. Everything else keeps the health write.
            writes += await self._suppress_enemies_by_timer(
                ctx, [c for c in enemies if c["kind"] == "enemy"])
            for c in enemies:
                if c["kind"] != "enemy":
                    writes.append((c["addr"], [0], "MainRAM"))
        elif enemies and TS2_SUPPRESS_ENEMIES:
            for c in enemies:
                writes.append((c["addr"], [0], "MainRAM"))

        # ── CHECK ISSUANCE (mode-dependent; none at all in wallet mode) ──
        if bundle < 0:
            pass
        elif bundle == 1:
            send = {c["id"] for c in coins if c["idx"] in new_idx} - self.checked_locations
            if send:
                # Mark only what actually went. Marking the whole set and then
                # filtering the send would bury a held-back coin forever: the
                # local set would say "already done" and it could never re-fire.
                went = await self._send_checks(ctx, send)
                self.checked_locations |= went
                if went != send:
                    self._coin_log(level_id, f"{len(send - went)} coin check(s) HELD BACK (level not unlocked?)")
                if went:
                    self._coin_log(level_id, f"sent {len(went)} coin check(s)")
        else:
            maxc  = len(coins)
            total = len(collected_idx)
            send  = set()
            if bundle == 0:                    # ALL: one bundle for the whole level
                if total >= maxc:
                    lid = self._location_map(ctx).get(f"{level_name} - Coin Bundle 1")
                    if lid is not None:
                        send.add(lid)
            else:
                # Bundle bn completes at min(bn*bundle, maxc); the partial last
                # bundle (when maxc % bundle != 0) needs ALL coins. Mirrors the
                # apworld's ceil(maxc/bundle) bundle layout.
                full_bundles  = maxc // bundle
                bundles_done  = min(total // bundle, full_bundles)
                if (maxc % bundle) and total >= maxc:
                    bundles_done += 1
                for bn in range(1, bundles_done + 1):
                    lid = self._location_map(ctx).get(f"{level_name} - Coin Bundle {bn}")
                    if lid is not None:
                        send.add(lid)
            # Dedup against the SERVER-authoritative set and re-derive every tick:
            # a dropped send simply re-fires next tick (idempotent, self-healing).
            send -= set(ctx.checked_locations)
            if send:
                await self._send_checks(ctx, send)

        # ── PERSIST the per-coin set (bundled modes only, after load) ──
        # One key per coin, merged with "update": a union, so two clients on
        # one slot (co-op) can never overwrite each other's pickups. Only the
        # coins not yet stored are sent. See _merge_coin_store.
        if bundle != 1 and self._coins_dirty and self._coins_loaded and self._coins_key:
            self._coins_dirty = False
            pending = set(self._coins_pending)
            payload = {f"{li_}:{i}": 1 for li_, i in sorted(pending)}
            if payload:
                try:
                    await ctx.send_msgs([{
                        "cmd": "Set",
                        "key": self._coins_key,
                        "default": {},
                        "want_reply": False,
                        "operations": [{"operation": "update", "value": payload}],
                    }])
                    self._coins_pending -= pending
                except Exception:
                    self._coins_dirty = True       # retry next tick

        # ── WALLET: publish coins collected per level ──
        # Lives here rather than in _process_shop so it is published for every
        # Coinsanity-off seed, shop or no shop: the Lua holds the in-game counter
        # at collected-minus-spent, which is what gives the player their coins
        # back on re-entry instead of the level's usual reset to zero.
        if self._coin_wallet_mode() and self._coins_loaded:
            wallet = []
            for i in range(len(COIN_DESC_LEVEL_ORDER)):
                wallet.append(min(255, len(self._coins_collected.get(i, set()))))
            writes.append((SHOP_WALLET_BASE, wallet, "MainRAM"))

        if writes:
            try:
                await write(ctx.bizhawk_ctx, writes)
            except Exception:
                pass

    async def _handle_death_link(self, ctx: "BizHawkClientContext") -> None:
        data = await read(ctx.bizhawk_ctx, [BUZZ_DEATH_ADDR, SHARED_DEATH_LINK_QUEUE,
                                            LEVEL_ID_ADDR])
        death        = data[0][0]   # 0x0A136E == 2 means Buzz has died (in-level)
        pending_recv = data[1][0]   # deaths still queued for the Lua to apply
        level_id     = data[2][0]
        in_level     = 1 <= level_id <= 15

        is_dead = (death == 2)

        # SEND our own death. Do NOT send if this death was caused by a death link
        # we applied (self._death_from_link) or one still queued/just applied
        # (pending_recv) — that would bounce the death back to the sender.
        if is_dead:
            if (not self.death_link_sent and not self._death_from_link
                    and pending_recv == 0):
                self.death_link_sent = True
                try:
                    await ctx.send_death("Buzz Lightyear has fallen!")
                except Exception:
                    await ctx.send_msgs([{
                        "cmd": "Bounce",
                        "tags": ["DeathLink"],
                        "data": {
                            "time": asyncio.get_event_loop().time(),
                            "cause": "Buzz Lightyear has fallen!",
                            "source": ctx.slot_info[ctx.slot].name,
                        }
                    }])
        else:
            # Buzz is alive again — reset the per-death latches.
            self.death_link_sent = False
            self._death_from_link = False

        # RECEIVE deaths. Only apply them while IN A LEVEL (1-15); otherwise leave
        # them queued in self._pending_deaths until the player loads into a level
        # (killing Buzz on the map / loading screen does nothing useful).
        # RECEIVE deaths. Only apply them while IN A LEVEL (1-15), Buzz is alive,
        # and the level has been STABLE for a while (the same settling guard the
        # check-scanner uses). Without the stability gate, a death could be applied
        # on the level's loading screen — Buzz "dies" before you have control, the
        # death byte sticks, and you can't press Start/X to continue past the load.
        stable = getattr(self, "_level_stable_ticks", 0) >= 15
        if (getattr(self, "_pending_deaths", 0) > 0 and in_level
                and not is_dead and stable):
            self._pending_deaths -= 1
            cur = (await read(ctx.bizhawk_ctx, [SHARED_DEATH_LINK_QUEUE]))[0][0]
            await write(ctx.bizhawk_ctx, [
                (SHARED_DEATH_LINK_QUEUE[0], [min(cur + 1, 255)], "MainRAM")
            ])
            # Mark that the death now about to occur came from a link, so the send
            # logic above won't bounce it back.
            self._death_from_link = True

    # ── CHECK GOAL ────────────────────────────────────────────

    async def _check_level_lock(self, ctx: "BizHawkClientContext") -> None:
        """Say something when the Lua throws a player out of a locked level.

        The Lua does the ejecting -- it is the only side that can act on the
        frame it matters -- but the player is not looking at the emulator's
        console, they are looking at the AP client. So the connector bumps a
        sequence byte and this turns it into words."""
        try:
            data = await read(ctx.bizhawk_ctx, [EJECT_SEQ_ADDR, EJECT_LVL_ADDR])
            seq, lvl = data[0][0], data[1][0]
        except Exception:
            return
        # First tick of a connection takes a baseline rather than reacting: the
        # byte survives in RAM from before we attached.
        #
        # The baseline is taken WHATEVER the value, including zero. Skipping it
        # when the byte read 0 -- the normal case on a fresh boot -- left
        # _eject_seen at None until an eject actually happened, and then the
        # baseline swallowed that first eject instead of announcing it. Which is
        # the only case that matters.
        seen = getattr(self, "_eject_seen", None)
        if seen is None:
            self._eject_seen = seq
        elif seq and seq != seen:
            self._eject_seen = seq
            self._announce_eject(ctx, lvl)

        # ── The client ejects too ────────────────────────────
        # The Lua cannot be the only thing doing this. Unload it, walk into a
        # level you do not own, load it back: its per-visit state starts fresh and
        # it has no idea you were ever somewhere you should not be. The client is
        # a separate process and never stopped watching.
        #
        # It does not wait for the player to move, either -- being in the level at
        # all is enough.
        try:
            pos = await read(ctx.bizhawk_ctx, [LEVEL_ID_ADDR, BUZZ_X_ADDR, BUZZ_Y_ADDR])
            here, bx, by = pos[0][0], pos[1][0], pos[2][0]
        except Exception:
            return
        if not (1 <= here <= 15):
            self._lock_level, self._lock_ticks, self._lock_fired = None, 0, 0
            self._lock_xy, self._lock_moves = None, 0
            return
        if self._hover_unlocked(TOKEN_HOVER_BY_LEVEL.get(here)):
            self._lock_level, self._lock_ticks, self._lock_fired = None, 0, 0
            self._lock_xy, self._lock_moves = None, 0
            return
        # ── Everything below throws a player out of a level, so every gate here
        # exists to make sure we are reading a settled game and not a load screen.
        #
        # Holding a check back costs nothing (it is re-offered next tick). Ejecting
        # wrongly costs the player their level. So the eject side is gated far
        # harder than _send_checks is:
        #   - gameplay must have started (not BIOS/title garbage),
        #   - the level id must have been stable for the same 15 ticks the check
        #     scanner waits for before it trusts anything,
        #   - the unlock mask must have read the SAME non-zero value for 15 ticks
        #     (_unlock_streak). A mask half-written during a load can name a level
        #     you own as locked; it cannot do so for a quarter of a second running.
        if not getattr(self, "_gameplay_started", False):
            return
        if getattr(self, "_level_stable_ticks", 0) < 15:
            self._lock_ticks = 0
            return
        if getattr(self, "_unlock_streak", 0) < 15:
            self._lock_ticks = 0
            return
        if getattr(self, "_unlock_ticks", 0) < LEVEL_LOCK_SETTLE_TICKS:
            self._lock_ticks = 0
            return
        # Confirm over several ticks of our own on top of all that.
        if getattr(self, "_lock_level", None) != here:
            self._lock_level, self._lock_ticks, self._lock_fired = here, 0, 0
            self._lock_xy, self._lock_moves = None, 0
        # Wait for Buzz to move. Writing the exit value during the load does
        # nothing, and doing it anyway printed the whole sermon at a player who
        # was then left standing in the level -- worse than not acting at all.
        # Nothing below here, the message included, happens until he moves.
        if getattr(self, "_lock_xy", None) != (bx, by):
            if getattr(self, "_lock_xy", None) is not None:
                self._lock_moves = getattr(self, "_lock_moves", 0) + 1
            self._lock_xy = (bx, by)
        if getattr(self, "_lock_moves", 0) < LEVEL_LOCK_MOVE_TICKS:
            return
        self._lock_ticks = getattr(self, "_lock_ticks", 0) + 1
        need = (LEVEL_LOCK_RETRY_TICKS if getattr(self, "_lock_fired", 0)
                else LEVEL_LOCK_CONFIRM_TICKS)
        if self._lock_ticks < need:
            return
        try:
            await write(ctx.bizhawk_ctx, [(LEVEL_RESULT_ADDR[0], [5], "MainRAM")])
        except Exception:
            return
        self._lock_ticks = 0
        self._lock_fired = getattr(self, "_lock_fired", 0) + 1
        self._announce_eject(ctx, here)

    def _announce_eject(self, ctx, lvl: int) -> None:
        """Say it once per visit, whichever side did the ejecting."""
        if getattr(self, "_eject_said_for", None) == lvl:
            return
        self._eject_said_for = lvl
        name = EJECT_LEVEL_NAMES.get(lvl) or TOKEN_LEVEL_NAME_BY_LEVEL.get(lvl, f"level {lvl}")
        # Every level lands on the map: the Lua and the client both write 5, the
        # game's own "leave this level" result.
        say_red(ctx, f"[TS2] {name} is not unlocked yet - returning you to the map.")
        for line in EJECT_SERMON:
            say_red(ctx, line)

    async def _refresh_unlocks(self, ctx) -> None:
        """Cache which levels are unlocked, from the bitmask everything else uses.

        Read rather than derived from items so it covers LINEAR mode too, where
        unlocks come from the Lua's area progression and no unlock item is ever
        received.

        Fails OPEN. An all-zero mask means it has not been populated yet -- during
        a load, before the first settings write, on a fresh boot -- and treating
        that as "you own nothing" would suppress every check in the seed and throw
        the player out of levels they legitimately have."""
        # LINEAR mode does not read RAM at all. The Lua is the only writer there,
        # and its init clears the mask -- so reloading the Lua inside a level (the
        # exact move these failsafes are here to catch) would leave the mask at 0
        # and both of them inert until the player walked back to the map. Derived
        # from items instead, by the same rule the Lua uses.
        if self.slot_data.get("game_mode", 0) != 0:
            mask = self._linear_unlock_mask(ctx)
        else:
            try:
                data = await read(ctx.bizhawk_ctx,
                                  [SHARED_LEVEL_UNLOCKS_LOW, SHARED_LEVEL_UNLOCKS_HIGH])
                low, high = data[0][0], data[1][0]
            except Exception:
                self._unlock_mask = None
                self._unlock_streak = 0
                return
            mask = None if (low == 0 and high == 0) else (low, high)
        # Streak of consecutive ticks this exact mask has been in RAM. The eject
        # path needs it; _send_checks does not (deferring is free).
        self._unlock_ticks = getattr(self, "_unlock_ticks", 0) + 1
        if mask is not None and mask == getattr(self, "_unlock_mask", None):
            self._unlock_streak = getattr(self, "_unlock_streak", 0) + 1
        else:
            self._unlock_streak = 0
        self._unlock_mask = mask

    def _linear_unlock_mask(self, ctx):
        """The linear-mode unlock bitmask, derived the way the Lua derives it.

        area = min(tickets, 4); the area's regular levels, plus any boss whose own
        token gate is met, plus the Final Showdown at four tickets and its gate.

        Never returns None. Area 0 is a FLOOR -- Andy's House and Andy's
        Neighborhood are open in every linear seed from the first frame -- so an
        empty item list is a real answer here, not a missing one. (Bailing on an
        empty list left both failsafes inert for the whole of area 1 in a fresh
        linear seed, which is where a new player actually is.)"""
        tokens, tickets = 0, 0
        for it in getattr(ctx, "items_received", None) or ():
            nm = ctx.item_names.lookup_in_game(it.item)
            if nm == "Pizza Planet Token":
                tokens = min(tokens + 1, 99)
            elif nm == "Final Showdown Ticket":
                tickets = min(tickets + 1, 4)
        area = min(tickets, 4)
        hovers = set(LINEAR_AREA_UNLOCKED.get(area, ()))
        hovers |= set(LINEAR_AREA_SPECIAL.get(area, ()))
        for h in LINEAR_AREA_BOSS.get(area, ()):
            gate = self.slot_data.get(LINEAR_BOSS_GATE_KEY[h])
            if gate is not None and tokens >= gate:
                hovers.add(h)
        final_gate = self.slot_data.get(LINEAR_BOSS_GATE_KEY[21])
        if tickets >= 4 and final_gate is not None and tokens >= final_gate:
            hovers.add(21)
        low = high = 0
        for h in hovers:
            if h <= 14:
                low |= 1 << (h - 7)
            else:
                high |= 1 << (h - 15)
        return None if (low == 0 and high == 0) else (low, high)

    def _hover_unlocked(self, hover: int) -> bool:
        mask = getattr(self, "_unlock_mask", None)
        if mask is None or hover is None:
            return True                      # unknown -> never punish
        low, high = mask
        if hover <= 14:
            return bool(low & (1 << (hover - 7)))
        return bool(high & (1 << (hover - 15)))

    def _location_hover(self, ctx, loc_id):
        """Which level a location belongs to, as a hover id. None = not level-bound."""
        cache = getattr(self, "_loc_hover", None)
        if cache is None:
            cache = {}
            names = sorted(LEVEL_NAME_TO_HOVER, key=len, reverse=True)
            for name, lid in self._location_map(ctx).items():
                for lv in names:
                    if name.startswith(lv + " - "):
                        cache[lid] = LEVEL_NAME_TO_HOVER[lv]
                        break
            # PER-COIN locations are NOT in _location_map. It holds the ten
            # "<level> - Coin Bundle N" names; individual coins live in their own
            # id space (LOC_BASE + 5000 + li*150 + idx) built straight from
            # logic_data, and never appear there under any name.
            #
            # Going by _location_map alone meant every single coin in a Coinsanity
            # seed -- the largest category of checks in the game -- looked like a
            # location belonging to no level, and so was never held back. Which is
            # exactly what shipped: a Tarmac Trouble coin sending from a level the
            # player had just been ejected from.
            #
            # The descriptor tables know each coin's level id outright, so this
            # needs no name matching and cannot drift from the id scheme.
            try:
                table, _planes, _meta = _coin_desc_tables()
                for lid, coins in table.items():
                    hover = TOKEN_HOVER_BY_LEVEL.get(lid)
                    if hover is None:
                        continue
                    for c in coins:
                        cache[c["id"]] = hover
            except Exception as e:
                logger.error(f"[TS2] coin hover map failed: {e}")
            self._loc_hover = cache
        return cache.get(loc_id)

    async def _send_checks(self, ctx, ids) -> set:
        """Send location checks, minus any belonging to a level this slot has not
        unlocked. Returns what actually went.

        The second failsafe. Ejecting a player who walks into a locked level only
        helps while the Lua is running -- unload it, play the level, load it back,
        and the checks would have gone through on the next scan. This closes that:
        a check from a level you do not own does not send, whatever route the
        player took to stand in it.

        Filtering, never dropping. Every caller re-derives its set from game state
        each tick, so a check held back here is simply offered again next tick --
        and the moment the unlock arrives it sends on its own."""
        ids = set(ids)
        if not ids:
            return set()
        blocked = {i for i in ids if not self._hover_unlocked(self._location_hover(ctx, i))}
        if blocked:
            if not getattr(self, "_lock_block_logged", False):
                self._lock_block_logged = True
                logger.debug("[TS2] Held back %d check(s) from levels this slot has "
                             "not unlocked.", len(blocked))
            ids -= blocked
        if ids:
            await ctx.send_msgs([{"cmd": "LocationChecks", "locations": list(ids)}])
        return ids

    # ── STAR COMMAND MISSIONS (3.0.0) ─────────────────────────

    def _missions(self) -> list:
        """This seed's missions as Mission tuples (cached per slot_data)."""
        raw = self.slot_data.get("missions") or []
        key = id(raw)
        if getattr(self, "_missions_key", None) != key:
            from .missions import Mission
            self._missions_cache = [m for m in (Mission.from_slot(v) for v in raw) if m]
            self._missions_key = key
        return self._missions_cache

    def _mission_done(self, ctx, m) -> bool:
        lid = self._location_map(ctx).get(m.location)
        return lid is not None and lid in ctx.checked_locations

    def _missions_met(self, ctx) -> tuple:
        """(met, what's missing) for the Star Command Missions part of the goal."""
        met, why, _short = self._missions_status(ctx)
        return met, why

    def _stars_received(self, ctx) -> int:
        """How many Mission Star items the slot has received (4.0.0)."""
        n = 0
        for item in ctx.items_received:
            if ctx.item_names.lookup_in_game(item.item) == "Mission Star":
                n += 1
        return n

    def _extra_stars(self, ctx) -> int:
        """Mission Stars received beyond the finished missions (4.0.0): a star
        an admin sent with /send, or one from start_inventory. Generation counts
        the star ITEMS for a combined pool, so the client has to as well (#39),
        and a sent star is how an admin finishes the missions for a player who
        can't. Each finished mission's own star arrives as an item too, so only
        the stars above that count are extra."""
        done = sum(1 for m in self._missions() if self._mission_done(ctx, m))
        return max(0, self._stars_received(ctx) - done)

    def _missions_status(self, ctx) -> tuple:
        """(met, what's missing, how many stars short in total).

        4.0.0: extra Mission Stars (see _extra_stars) count too. Combined: all
        of them. Per category: the stars are identical, so the extras fill
        whichever categories are short."""
        required = self.slot_data.get("mission_required") or {}
        if not required:
            return True, "", 0
        ms = self._missions()
        extra = self._extra_stars(ctx)
        if "combined" in required:
            need = int(required["combined"])
            got = sum(1 for m in ms if self._mission_done(ctx, m)) + extra
            if got >= need:
                return True, "", 0
            return False, f"{need} Mission Stars (you have {got})", need - got
        from .missions import CATEGORY_BY_KEY
        short, total = [], 0
        for cat, need in required.items():
            got = sum(1 for m in ms if m.category == cat and self._mission_done(ctx, m))
            gap = int(need) - got
            if gap > 0 and extra > 0:
                used = min(gap, extra)
                extra -= used
                got += used
                gap -= used
            if gap > 0:
                label = CATEGORY_BY_KEY[cat].label if cat in CATEGORY_BY_KEY else cat
                short.append(f"{need} {label} Mission Stars (you have {got})")
                total += gap
        return (not short), ", ".join(short), total

    async def _process_missions(self, ctx) -> None:
        """Send each mission's location once its underlying check is in.

        Re-derived from the server's checked set every tick, so a dropped send,
        a reconnect, or a check collected by someone else (!collect) all heal
        on their own. Hamm-under-Shopsanity missions ARE the shop slot and need
        nothing here."""
        try:
            ms = self._missions()
            if not ms:
                return
            lm = self._location_map(ctx)
            send = set()
            for m in ms:
                if m.shop:
                    continue
                under, mine = lm.get(m.check), lm.get(m.location)
                if under is None or mine is None:
                    continue
                if under in ctx.checked_locations and mine not in ctx.checked_locations:
                    send.add(mine)
            if send:
                # No "mission complete" line: the Mission Star location already
                # shows up in the item feed when it goes out.
                await self._send_checks(ctx, send)
        except Exception:
            if not getattr(self, "_missions_error_logged", False):
                self._missions_error_logged = True
                import traceback
                logger.error("[TS2] Star Command Missions failed:\n" + traceback.format_exc())

    def _hints_bytes(self, ctx) -> bytes:
        """The pause menu's RANDOMIZER HINTS block (see HINTS_ADDR)."""
        from .missions import CATEGORY_BY_KEY, COIN_LEVELS
        sd = self.slot_data
        ms = self._missions()
        buf = bytearray(HINTS_LEN)
        buf[0] = HINTS_TAG
        buf[1] = (1 if sd.get("rexsanity", 0) == 2 else 0) | (2 if ms else 0)
        if ms:
            # Out of logic only when Universal Tracker is there and has worked
            # the logic out (an empty list before its first pass is "unknown").
            core = getattr(ctx, "tracker_core", None)
            in_logic = getattr(core, "locations_available", None) if core is not None else None
            in_logic = set(in_logic) if in_logic else None
            names = self._location_map(ctx)
            done_n = 0
            for m in ms:
                cat = CATEGORY_BY_KEY.get(m.category)
                if cat is None or m.level not in COIN_LEVELS:
                    continue
                if self._mission_done(ctx, m):
                    v = 3
                    done_n += 1
                elif in_logic is not None and names.get(m.location) not in in_logic:
                    v = 2
                else:
                    v = 1
                k = COIN_LEVELS.index(m.level) * 6 + cat.index
                buf[4 + k // 4] |= v << ((k % 4) * 2)
            extra = self._extra_stars(ctx)
            required = sd.get("mission_required") or {}
            need = int(required["combined"]) if "combined" in required else sum(int(v) for v in required.values())
            buf[2] = min(255, done_n + extra)
            buf[3] = min(255, need)
            buf[0x13] = min(255, extra)
        return bytes(buf)

    def _token_icon_bytes(self, ctx) -> bytes:
        """Per Level Select card, the token checks this slot has (TOKEN_ICONS_ADDR)."""
        buf = bytearray(TOKEN_ICONS_LEN)
        names = self._location_map(ctx)
        done = ctx.checked_locations
        for level_id, hover in TOKEN_HOVER_BY_LEVEL.items():
            level_name = TOKEN_LEVEL_NAME_BY_LEVEL.get(level_id)
            if level_name is None or not 7 <= hover <= 21:
                continue
            bits = 0
            for bit_val, token_name in TOKEN_BIT_TO_NAME.items():
                lid = names.get(f"{level_name} - {token_name}")
                if lid is not None and lid in done:
                    bits |= bit_val
            buf[hover - 7] = bits
        return bytes(buf)

    async def _publish_hints(self, ctx) -> None:
        """Keep the hints block current, and answer a Rex hint asked for from
        the pause menu (the same answer /hint_rex gives, remembered the same way)."""
        try:
            new = self._hints_bytes(ctx)
            cur, ask = await read(ctx.bizhawk_ctx, [(HINTS_ADDR, HINTS_LEN, "MainRAM"),
                                                    (REX_ASK_ADDR, 1, "MainRAM")])
            writes = []
            if bytes(cur) != new:
                writes.append((HINTS_ADDR, list(new), "MainRAM"))
            icons = self._token_icon_bytes(ctx)
            cur_icons = (await read(ctx.bizhawk_ctx, [(TOKEN_ICONS_ADDR, TOKEN_ICONS_LEN, "MainRAM")]))[0]
            if bytes(cur_icons) != icons:
                writes.append((TOKEN_ICONS_ADDR, list(icons), "MainRAM"))
            idx = ask[0]
            if idx:
                from .missions import COIN_LEVELS
                text = "rex isn't hiding in this seed"
                if 1 <= idx <= len(COIN_LEVELS) and self.slot_data.get("rexsanity", 0) == 2:
                    lvl = COIN_LEVELS[idx - 1]
                    spot = rex_hint_spot(ctx, self.slot_data, lvl)
                    if spot is None:
                        text = f"no hiding spot is recorded for {lvl}"
                    else:
                        text = f"{lvl}: hiding spot {spot[0]}, {spot[1]}"
                        logger.info(f"[TS2] Rex in {lvl} is hiding in Hiding Spot {spot[0]}: {spot[1]}.")
                data = text.lower().encode("ascii", "replace")[:REX_ANSWER_LEN - 1]
                writes += [(REX_ANSWER_ADDR, list(data.ljust(REX_ANSWER_LEN, b"\0")), "MainRAM"),
                           (REX_ANSWER_LVL_ADDR, [idx], "MainRAM"),
                           (REX_ASK_ADDR, [0], "MainRAM")]
            if writes:
                await write(ctx.bizhawk_ctx, writes)
        except Exception as e:
            logger.debug(f"[TS2] hints block: {e}")

    def missions_text(self, ctx, markup: bool = True) -> str:
        """The Missions tab / /missions listing, grouped by level."""
        ms = self._missions()
        if not ms:
            return "This seed has no Star Command Missions."
        from .missions import CATEGORY_BY_KEY, COIN_LEVELS
        required = self.slot_data.get("mission_required") or {}

        def b(t): return f"[b]{t}[/b]" if markup else t
        def col(t, c): return f"[color={c}]{t}[/color]" if markup else t
        done_col, todo_col = "55dd55", "dddddd"

        lines = []
        total_done = sum(1 for m in ms if self._mission_done(ctx, m))
        met, why = self._missions_met(ctx)
        head = f"Star Command Missions -- {total_done} of {len(ms)} done"
        lines.append(b(head))
        if "combined" in required:
            lines.append(f"Goal needs {required['combined']} Mission Stars, of any kind.")
        else:
            for cat, need in required.items():
                c = CATEGORY_BY_KEY.get(cat)
                got = sum(1 for m in ms if m.category == cat and self._mission_done(ctx, m))
                pool = sum(1 for m in ms if m.category == cat)
                label = c.label if c else cat
                txt = f"  {label}: {got}/{need} needed ({pool} in your pool)"
                lines.append(col(txt, done_col) if got >= int(need) else txt)
        extra = self._extra_stars(ctx)
        if extra:
            lines.append(f"Plus {extra} Mission Star{'s' if extra != 1 else ''} received outside a mission"
                         " (sent, or a starting item). They count toward any category.")
        lines.append(col("Mission Stars complete!", done_col) if met else f"Still needed: {why}")
        lines.append("")
        for lv in COIN_LEVELS:
            here = [m for m in ms if m.level == lv]
            if not here:
                continue
            lines.append(b(lv))
            for m in here:
                c = CATEGORY_BY_KEY.get(m.category)
                what = m.check.split(" - ", 1)[1] if " - " in m.check else m.check
                if m.shop:
                    what = f"Hamm's Shop: {what.split(' - ', 1)[-1]}"
                # "[" starts a Kivy markup tag, so the tab spells the box out.
                if self._mission_done(ctx, m):
                    lines.append(col(("  &bl;x&br; " if markup else "  [x] ") + what + "  -- done", done_col))
                else:
                    lines.append(col(("  &bl; &br; " if markup else "  [ ] ") + what, todo_col))
            lines.append("")
        return "\n".join(lines).rstrip()

    def _goal_conditions_met(self, ctx) -> tuple:
        """Has this slot actually earned the goal? Returns (met, why_not).

        Counted from items received, which is the only record that cannot be
        reached by walking somewhere the game should not have let you walk.

        OPEN mode is the seed's Goal Conditions, the same seven-way check
        _write_settings uses to decide whether to unlock the Final Showdown.
        LINEAR mode has no such option -- the level chain is the gate -- so the
        requirement is the linear Final Showdown token gate, which is exactly what
        rules.py makes reaching it cost."""
        token_count, tickets = 0, 0
        owned = set()
        for it in ctx.items_received:
            name = ctx.item_names.lookup_in_game(it.item)
            if name is None:
                continue
            owned.add(name)
            if name == "Pizza Planet Token":
                token_count += 1
            elif name == "Final Showdown Ticket":
                tickets += 1

        stars_ok, stars_why = self._missions_met(ctx)

        if self.slot_data.get("game_mode", 0) == 1:          # linear
            gate = self.slot_data.get("linear_final_showdown_token_gate", 0)
            missing = []
            if token_count < gate:
                missing.append(f"{gate} Pizza Planet Tokens (you have {token_count})")
            if not stars_ok:
                missing.append(stars_why)
            return (not missing), ", ".join(missing)

        goal     = self.slot_data.get("goal_conditions", 0)
        tok_gate = self.slot_data.get("final_showdown_token_gate", 50)
        boss_req = self.slot_data.get("defeated_bosses_required", 4)
        tokens_ok = token_count >= tok_gate
        bosses_ok = tickets >= boss_req
        levels_ok = "Final Showdown Unlock" in owned

        need = {
            0: (1, 0, 0), 1: (0, 1, 0), 2: (0, 0, 1),
            3: (1, 1, 0), 4: (1, 0, 1), 5: (0, 1, 1), 6: (1, 1, 1),
        }.get(goal, (1, 0, 0))
        missing = []
        if need[0] and not tokens_ok:
            missing.append(f"{tok_gate} Pizza Planet Tokens (you have {token_count})")
        if need[1] and not bosses_ok:
            missing.append(f"{boss_req} bosses defeated (you have {tickets})")
        if need[2] and not levels_ok:
            missing.append("the Final Showdown Unlock item")
        if not stars_ok:
            missing.append(stars_why)
        return (not missing), ", ".join(missing)

    # ── SOULS (3.4.0) ─────────────────────────────────────────

    def _souls_state(self, ctx) -> tuple:
        """(hide mask, Final Showdown souls still missing, how its three bosses
        go: 'each' / 'combined' / '') from the items received."""
        from .souls import SOULS, SOUL_PREFIX, GROUP_OPTION, FS_SOULS, WOODY, JESSIE
        sd = self.slot_data or {}
        groups = {g for g, key in GROUP_OPTION.items() if sd.get(key, 0)}
        owned = set()
        for it in ctx.items_received:
            name = ctx.item_names.lookup_in_game(it.item)
            if name:
                owned.add(name)
        mask = 0
        for i, s in enumerate(SOULS):
            if s.group in groups and SOUL_PREFIX + s.name not in owned:
                mask |= 1 << i
        need, mode = [], ""
        if sd.get("require_final_showdown_souls", 0):
            if "miniboss" in groups:
                need, mode = list(FS_SOULS), "each"
            elif "boss" in groups:
                need, mode = ["Soul of Stinky Pete"], "combined"
        wj = sd.get("require_woody_jessie_souls", 0)
        if wj in (1, 3):
            need.append(WOODY)
        if wj in (2, 3):
            need.append(JESSIE)
        missing = [n for n in need if n not in owned]
        return mask, missing, mode

    def _souls_writes(self, ctx) -> list:
        from .souls import FS_SOULS
        mask, missing, mode = self._souls_state(ctx)
        tfs = (1 if missing else 0) | (min(len(missing), 15) << 4)
        if mode == "each":
            for bit, name in zip((1, 2, 3), FS_SOULS):
                if name in missing:
                    tfs |= 1 << bit
        elif mode == "combined" and FS_SOULS[0] in missing:
            tfs |= 0x0E
        return [
            (SOULS_MASK_ADDR[0], list(mask.to_bytes(8, "little")), "MainRAM"),
            (SOULS_TFS_ADDR[0], [tfs], "MainRAM"),
            (SOULS_TAG_ADDR[0], [SOULS_TAG], "MainRAM"),
        ]

    async def _check_goal(self, ctx: "BizHawkClientContext") -> None:
        if ctx.finished_game:
            return
        if not getattr(self, "_gameplay_started", False):
            return
        data = await read(ctx.bizhawk_ctx, [LEVEL_ID_ADDR])
        level_id = data[0][0]
        # Prospector defeat screen is level 47
        if level_id != 47:
            return
        # Seeing that screen is NOT the same as having earned the goal. A player
        # who slips into the Final Showdown without the requirements -- by racing
        # the map cursor, or by being ejected from it -- lands here too, and this
        # used to send the completion on the spot and end their run. The screen
        # says where they are; the items say whether they were allowed.
        met, missing = self._goal_conditions_met(ctx)
        # 3.4.0: the Final Showdown souls. The fight can't start without them,
        # so getting here without them means the lock was beaten (a savestate).
        _souls_missing = self._souls_state(ctx)[1]
        if met and _souls_missing:
            met, missing = False, ", ".join(_souls_missing)
        if not met:
            # Log only. A player who got here has already been told they were
            # thrown out of a level they had not unlocked; explaining the goal
            # arithmetic on top of that just tells them exactly what to farm.
            # Missions are the exception: the Final Showdown stays shut without
            # the stars, so getting here without them means the lock was beaten
            # (a savestate, a reload mid-level) -- say what is still missing.
            if not getattr(self, "_goal_refused", False):
                self._goal_refused = True
                if not self._missions_met(ctx)[0]:
                    logger.info("[TS2] The Prospector is beaten, but the goal also needs your "
                                "Star Command Missions: " + self._missions_met(ctx)[1] +
                                ". Finish them (see the Missions tab) and come back.")
                else:
                    logger.debug("[TS2] Goal not counted: missing " + missing)
            return
        await ctx.send_msgs([{"cmd": "StatusUpdate", "status": ClientStatus.CLIENT_GOAL}])

    # ── ON-SCREEN ITEM FEED ───────────────────────────────────

    def _player_name(self, ctx, slot) -> str:
        """Best-effort player name for a slot number."""
        try:
            names = getattr(ctx, "player_names", None)
            if names and slot in names:
                return names[slot]
        except Exception:
            pass
        return f"Player {slot}"

    async def _push_feed(self, ctx, message: str) -> None:
        """Write a message to the on-screen feed buffer and bump the sequence
        byte so the Lua picks it up and shows it top-right. The message is encoded
        as alternating text|color|text|color... segments; color codes are single
        letters (w=white, g=green item, c=cyan player, y=yellow location)."""
        msg = message[:120]
        self._feed_seq = (self._feed_seq + 1) % 256
        data = list(msg.encode("ascii", "replace")) + [0]  # null-terminated
        await write(ctx.bizhawk_ctx,
                    [(FEED_TEXT_BASE, data, "MainRAM"),
                     (FEED_SEQ_ADDR[0], [self._feed_seq], "MainRAM")])

    async def _update_item_feed(self, ctx: "BizHawkClientContext") -> None:
        # ── Select-button mode cycle ──────────────────────────
        # The Lua bumps FEED_CYCLE_ADDR on each debounced Select press. Read it and
        # advance the mode (Off->Sent->Received->Both->Off) whenever it changes,
        # announcing the new mode on screen. This runs even when the feed is Off so
        # the player can cycle it back on.
        MODE_NAMES = {0: "Off", 1: "Sent", 2: "Received", 3: "Both"}
        try:
            cyc = (await read(ctx.bizhawk_ctx, [FEED_CYCLE_ADDR]))[0][0]
        except Exception:
            cyc = None
        if cyc is not None:
            if self._feed_cycle_seen is None:
                # First read: establish baseline without cycling.
                self._feed_cycle_seen = cyc
            elif cyc != self._feed_cycle_seen:
                # One or more presses since last tick: advance one step per press.
                steps = (cyc - self._feed_cycle_seen) % 256
                self._feed_cycle_seen = cyc
                self.feed_mode = (self.feed_mode + steps) % 4
                # Keep baselines current so the mode we land on doesn't immediately
                # dump a backlog of activity that happened under the previous mode.
                self._feed_item_index = len(ctx.items_received)
                self._feed_checked = set(ctx.checked_locations)
                # Announce the new mode and RETURN this tick. Returning is what makes
                # the announcement appear INSTANTLY: if we fell through, a pending
                # received-item / sent-check message would overwrite the feed buffer
                # in the same tick (only the last write per tick survives for the Lua
                # to read), so the mode text would only show when nothing else was
                # queued. The pending event surfaces on the next tick instead.
                await self._push_feed(
                    ctx, f"Item Feed: |w|{MODE_NAMES.get(self.feed_mode, '?')}|g|")
                return

        mode = getattr(self, "feed_mode", self.slot_data.get("on_screen_item_feed", 2))

        # First pass after connect: sync baselines WITHOUT announcing the backlog
        # of already-received items / already-checked locations. (Done regardless
        # of mode so toggling on later doesn't dump the whole history.)
        if not getattr(self, "_feed_inited", False):
            self._feed_item_index = len(ctx.items_received)
            self._feed_checked = set(ctx.checked_locations)
            self._feed_inited = True
            return

        if mode == 0:
            # Off: keep baselines current so cycling back on doesn't dump a backlog.
            self._feed_item_index = len(ctx.items_received)
            self._feed_checked = set(ctx.checked_locations)
            return

        # Show only ONE message per tick (the most recent new event), so messages
        # don't stomp each other; the rest will surface on following ticks.

        # RECEIVED items (mode 2 = received, 3 = both)
        if mode in (2, 3) and len(ctx.items_received) > self._feed_item_index:
            item = ctx.items_received[self._feed_item_index]
            self._feed_item_index += 1
            iname = ctx.item_names.lookup_in_game(item.item) or "Unknown"
            sender = self._player_name(ctx, getattr(item, "player", 0))
            # Color the item by category (AP NetworkItem.flags bitfield):
            #   trap (0b100) -> red, progression (0b001) -> green,
            #   filler (flags == 0) -> light blue, anything else -> purple.
            flags = getattr(item, "flags", 0)
            if flags & 0b100:
                icol = "r"   # trap
            elif flags & 0b001:
                icol = "g"   # progression
            elif flags == 0:
                icol = "b"   # filler (light blue)
            else:
                icol = "p"   # useful / other -> purple
            await self._push_feed(ctx, f"Got |w|{iname}|{icol}| from |w|{sender}|c|")
            return

        # SENT checks (mode 1 = sent, 3 = both)
        if mode in (1, 3):
            new_checked = set(ctx.checked_locations) - self._feed_checked
            if new_checked:
                loc_id = sorted(new_checked)[0]
                self._feed_checked.add(loc_id)
                # Prefer showing WHAT ITEM was at this location (and who it went to)
                # rather than the location's own name. ctx.locations_info is filled
                # by the LocationScouts we send on connect.
                info = None
                try:
                    info = getattr(ctx, "locations_info", {}).get(loc_id)
                except Exception:
                    info = None
                if info is not None:
                    recipient_slot = getattr(info, "player", 0)
                    # Skip self->self sends: when an item we placed is for ourselves,
                    # the "Got ... from [you]" received line already covers it, so the
                    # "Sent ... to [you]" line is redundant. Sends to OTHER players
                    # still show.
                    if ctx.slot_concerns_self(recipient_slot):
                        return
                    # Look the item up in the RECIPIENT'S game (lookup_in_slot), not
                    # our own — an item sent to another player belongs to their
                    # game's item table, so lookup_in_game would return "Unknown".
                    iname = None
                    try:
                        iname = ctx.item_names.lookup_in_slot(info.item, recipient_slot)
                    except Exception:
                        iname = None
                    if not iname:
                        iname = ctx.item_names.lookup_in_game(info.item) or "Unknown"
                    recipient = self._player_name(ctx, recipient_slot)
                    flags = getattr(info, "flags", 0)
                    if flags & 0b100:
                        icol = "r"   # trap
                    elif flags & 0b001:
                        icol = "g"   # progression
                    elif flags == 0:
                        icol = "b"   # filler
                    else:
                        icol = "p"   # useful / other
                    # "Sent <item> to <recipient>"
                    await self._push_feed(ctx, f"Sent |w|{iname}|{icol}| to |w|{recipient}|c|")
                else:
                    # Fallback: location not scouted yet — show the location name.
                    loc_name = ctx.location_names.lookup_in_game(loc_id) \
                        if hasattr(ctx, "location_names") else str(loc_id)
                    await self._push_feed(ctx, f"Sent |w|{loc_name}|y|")
                return