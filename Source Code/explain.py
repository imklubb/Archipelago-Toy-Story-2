"""3.2.2: Universal Tracker's /explain for Toy Story 2.

UT calls ToyStory2World.explain_rule(target, state) before its own default; a
list of JSON message lists comes back, one per line, with every requirement in
green (have it) or salmon (don't). It reads the same parsed sheet logic the
access rules run on (rules._COMPILED), so what it says is what the logic does:

    <location> -- in logic / not in logic yet
    Level: <how the level opens>
    Logic: <the sheet's logic>
    Easy skip: ...          (only the tiers the player's Skips setting turns on)
    Also needs: ...         (50 coins, the 5 missing toys, a Potato Head part)

Rexsanity: Hide 'n Seek: "Talk to Rex" explains the spot the seed hid him in,
as "(Hiding Spot N, Location: Unknown)" until the player uses the client's
/hint_rex for that level, then with the spot's name. The client keeps the
hinted levels in DataStorage; UT hands them to the world through its
found_entrances_datastorage_key / reconnect_found_entrances hook.

Anything this can't explain (a region, an entrance, a name it can't place)
returns None, and UT falls back to its own handling."""
import math
import re
from typing import TYPE_CHECKING, Dict, List, Optional, Tuple

from .logic_data import ALL_LOCATIONS, COIN_DATA
from .rex_spots import REX_SPOTS, spot_location_key
from . import rules as R

if TYPE_CHECKING:
    from BaseClasses import CollectionState
    from . import ToyStory2World

GREEN, RED = "green", "salmon"
HINT_KEY = "ts2_rex_hints_{team}_{player}"
TIERS = ((R.SKIPS_EASY, "Easy skip"), (R.SKIPS_HARD, "Hard skip"), (R.SKIPS_INSANE, "Insane skip"))

# Short names players use for the levels (also /hint_rex's, in ts2_client.py).
LEVEL_SHORT = {
    "ah": "Andy's House", "an": "Andy's Neighborhood", "cy": "Construction Yard",
    "aag": "Alleys and Gullies", "ag": "Alleys and Gullies", "atb": "Al's Toy Barn",
    "asl": "Al's Space Land", "eh": "Elevator Hop", "ap": "Al's Penthouse",
    "ai": "Airport Infiltration", "tt": "Tarmac Trouble",
}

Part = Dict[str, str]
Line = List[Part]


def _t(text: str) -> Part:
    return {"type": "text", "text": text}


def _c(ok: bool, text: str) -> Part:
    return {"type": "color", "color": GREEN if ok else RED, "text": text}


def _render(ast, state, player: int, level: str, out: Line, parent: Optional[str] = None) -> None:
    """The sheet expression, word for word, each move/gadget coloured."""
    k = ast[0]
    if k == "true":
        out.append(_c(True, "nothing"))
        return
    if k == "leaf":
        out.append(_c(R._ev(ast, state, player, level), ast[1]))
        return
    wrap = parent is not None and parent != k
    if wrap:
        out.append(_t("("))
    sep = " and " if k == "and" else " or "
    for i, child in enumerate(ast[1]):
        if i:
            out.append(_t(sep))
        _render(child, state, player, level, out, k)
    if wrap:
        out.append(_t(")"))


# ---------------------------------------------------------------- name lookup
def _catalogue(world: "ToyStory2World") -> Dict[str, Tuple]:
    """Every location of this seed -> what explains it. Built once per world."""
    cat = getattr(world, "_explain_catalogue", None)
    if cat is not None:
        return cat
    names = {loc.name for loc in world.multiworld.get_locations(world.player)}
    cat = {}
    for loc in ALL_LOCATIONS:
        for reg in (loc.name, re.sub(r" \(([^)]+)\)", r" - \1", loc.name)):
            if reg in names:
                cat[reg] = ("sheet", loc.name)
                break
    for lvl, n in (getattr(world, "_rex_spots", None) or {}).items():
        reg = f"{lvl} - Talk to Rex"
        if reg in names:
            cat[reg] = ("rex", lvl, int(n))
    for m in getattr(world, "_missions", ()) or ():
        if not m.shop and m.location in names:
            cat[m.location] = ("mission", m.check)
    for name in names:
        if " - Hamm's Shop - Slot " in name:
            lvl, slot = name.split(" - Hamm's Shop - Slot ")
            cat[name] = ("shop", lvl, int(slot))
        elif " - Coin Bundle " in name:
            lvl, num = name.rsplit(" - Coin Bundle ", 1)
            if lvl in COIN_DATA and num.isdigit():
                cat[name] = ("bundle", lvl, int(num))
    if "Prospector Showdown - Defeat GOAL" in names:
        cat["Prospector Showdown - Defeat GOAL"] = ("goal",)
    world._explain_catalogue = cat
    return cat


def _words(text: str) -> set:
    return set(re.findall(r"[a-z0-9#']+", text.lower().replace("’", "'"))) - {"-"}


def _find(world: "ToyStory2World", target: str) -> Optional[str]:
    """The location the player meant, or None (a region, an entrance, unclear)."""
    cat = _catalogue(world)
    target = (target or "").strip()
    if not target:
        return None
    if target in cat:
        return target
    lower = {n.lower(): n for n in cat}
    if target.lower() in lower:
        return lower[target.lower()]
    # Every word typed, in any order ("talk to rex construction yard"): the
    # shortest location name holding them all, if that is a clear winner.
    words = set()
    for w in _words(target):                     # "cy" -> construction yard, ...
        words |= _words(LEVEL_SHORT.get(w, w))
    if words:
        def has_all(name):                       # "hamm" finds "hamm's", "mob" "mobile"
            nw = _words(name)
            return all(any(x.startswith(w) for x in nw) for w in words)
        hits = sorted((n for n in cat if has_all(n)), key=len)
        if hits and (len(hits) == 1 or len(hits[0]) < len(hits[1])):
            return hits[0]
    try:
        from Utils import get_intended_text
    except Exception:
        return None
    others = {r.name for r in world.multiworld.get_regions(world.player)}
    result, usable, _response = get_intended_text(target, list(cat) + sorted(others))
    return result if usable and result in cat else None


# ---------------------------------------------------------------- pieces
def _level_line(world, level: str, state) -> Line:
    player = world.player
    ok = R.can_access_level(state, player, level, world)
    if world.options.game_mode.value == R.GAME_MODE_OPEN:
        if level in (getattr(world, "_starting_levels", None) or []):
            return [_t("Level: "), _c(True, level), _t(" (a starting level)")]
        if level == "Prospector Showdown":
            return [_t("Level: "), _c(ok, level), _t(" (opens with your goal conditions)")]
        return [_t("Level: "), _c(ok, f"{level} Unlock")]
    return [_t("Level: "), _c(ok, level), _t(" (open)" if ok else " (not open yet)")]


def _reach_lines(world, key: str, state, label: str = "Logic", videos: bool = True) -> List[Line]:
    """The base logic, then each skip tier the player's Skips setting allows."""
    player = world.player
    lvl, la, ea, ha, ia, _misc = R._COMPILED[key]
    skips = world.options.skips.value
    first: Line = [_t(f"{label}: ")]
    _render(la, state, player, lvl, first)
    if videos:
        first += _video_parts(key, "Base")
    lines = [first]
    for (tier, name), ast in zip(TIERS, (ea, ha, ia)):
        if ast is not None and skips >= tier:
            line: Line = [_t(f"{name}: ")]
            _render(ast, state, player, lvl, line)
            if videos:
                line += _video_parts(key, name.split()[0])
            lines.append(line)
    return lines


def _video_parts(key: str, tier: str) -> Line:
    """3.4.1: a clickable [video] per link the players' sheet has for this skip."""
    try:
        from . import skip_videos
        skip_videos.start()
        return skip_videos.key_parts(key, tier)
    except Exception:
        return []


def _coins_have(world, level: str, coins: int, state) -> Line:
    """`coins` of this level's coins, Coinsanity-aware (as rules.hamm_coins_rule)."""
    player = world.player
    skips = world.options.skips.value
    if world.options.coinsanity.value:
        recv = world.options.coinsanity_received_bundle_size.value or 5
        need = math.ceil(coins / recv)
        have = state.count(f"Coin Bundle - {level}", player)
        return [_c(have >= need, f"{coins} coins: Coin Bundle - {level} x{need}"),
                _t(f" (have {have})")]
    n = sum(1 for c in COIN_DATA.get(level, []) if R._reach(state, player, c.name, skips))
    return [_c(n >= coins, f"{coins} coins"), _t(f" ({n} of this level's coins in logic)")]


def _misc_lines(world, key: str, state) -> List[Line]:
    player = world.player
    lvl, misc = R._COMPILED[key][0], R._COMPILED[key][5] or ""
    lines: List[Line] = []
    m = R._COINOFF_RE.match(misc)
    if misc == "50 Coins" or m:
        lines.append([_t("Also needs: ")] + _coins_have(world, lvl, 50, state))
        if m and not world.options.coinsanity.value:
            line: Line = [_t("And without Coinsanity: ")]
            _render(R._parse(m.group(1)), state, player, lvl, line)
            lines.append(line)
    elif misc == "5 Missing Toys":
        base = R.MISSING_TOYS_TOKEN_ITEM.get(lvl)
        if base:
            if getattr(world.options, "missing_toy_bundle_size", None) and \
                    world.options.missing_toy_bundle_size.value == 5:
                item = R.TOY_BUNDLE_NAME[base]
                lines.append([_t("Also needs: "), _c(state.has(item, player), item)])
            else:
                have = state.count(base, player)
                lines.append([_t("Also needs: "), _c(have >= 5, f"5 {base}"), _t(f" (have {have})")])
    elif misc.startswith("Missing "):
        lines.append([_t("Also needs: "), _c(state.has(misc, player), misc)])
    return lines


def _souls_lines(world, key: str, state) -> List[Line]:
    """3.4.0: the souls this check needs (only the groups the seed has on)."""
    req = (getattr(world, "_soul_req", None) or {}).get(key)
    if not req:
        return []
    line: Line = [_t("Souls: ")]
    for i, s in enumerate(req):
        if i:
            line.append(_t(", "))
        line.append(_c(state.has(s, world.player), s))
    return [line]


def _status(world, name: str, state) -> Part:
    try:
        ok = world.multiworld.get_location(name, world.player).can_reach(state)
    except Exception:
        return _t("")
    return _c(ok, "in logic" if ok else "not in logic yet")


# ---------------------------------------------------------------- per kind
def _explain_sheet(world, name: str, key: str, state, header_extra: str = "",
                   videos: bool = True) -> List[Line]:
    level = R._COMPILED[key][0]
    out = [[_t(f"{name}{header_extra} -- "), _status(world, name, state)],
           _level_line(world, level, state)]
    out += _reach_lines(world, key, state, videos=videos)
    out += _souls_lines(world, key, state)
    out += _misc_lines(world, key, state)
    return out


def _explain_rex(world, name: str, level: str, n: int, state) -> List[Line]:
    hinted = level in (getattr(world, "_rex_hinted", None) or set())
    spots = REX_SPOTS.get(level, [])
    where = spots[n - 1].area if hinted and 0 < n <= len(spots) else "Unknown"
    # (no skip videos until the spot is hinted: they'd show where he is)
    out = _explain_sheet(world, name, spot_location_key(level, n), state,
                         f" (Hiding Spot {n}, Location: {where})", videos=hinted)
    if not hinted:
        out.append([_t(f"Use /hint_rex {level} in the Toy Story 2 client to find out where he's hiding.")])
    return out


def _explain_shop(world, name: str, level: str, slot: int, state) -> List[Line]:
    gates = world._shop_gates(level)
    coins = gates[slot - 1] if 0 < slot <= len(gates) else 0
    out = [[_t(f"{name} -- "), _status(world, name, state)],
           _level_line(world, level, state),
           [_t("Needs: ")] + _coins_have(world, level, coins, state)]
    out += _reach_lines(world, f"{level} - Hamm's 50 Coins Token", state, "To reach Hamm")
    out += _souls_lines(world, f"{level} - Hamm's 50 Coins Token", state)
    return out


def _explain_bundle(world, name: str, level: str, num: int, state) -> List[Line]:
    player, skips = world.player, world.options.skips.value
    size = world.options.coinsanity_checks_bundle_size.value
    total = len(COIN_DATA.get(level, []))
    need = total if size == 0 else min(num * size, total)
    n = sum(1 for c in COIN_DATA.get(level, []) if R._reach(state, player, c.name, skips))
    return [[_t(f"{name} -- "), _status(world, name, state)],
            _level_line(world, level, state),
            [_t("Needs: "), _c(n >= need, f"{need} of this level's coins in logic"), _t(f" (now {n})")],
            [_t("(Each coin's own logic is in the PopTracker pack and on the map page.)")]]


def _explain_goal(world, name: str, state) -> List[Line]:
    player, o = world.player, world.options
    out = [[_t(f"{name} -- "), _status(world, name, state)],
           _level_line(world, "Prospector Showdown", state),
           [_t("Needs: "), _c(R.has_stomp(state, player), "Stomp"), _t(" or "),
            _c(R.has_spin(state, player), "Spin")]]
    need = getattr(world, "_fs_need", None) or []
    if need:
        line: Line = [_t("Final Showdown souls: ")]
        for i, s in enumerate(need):
            if i:
                line.append(_t(", "))
            line.append(_c(state.has(s, player), s))
        out.append(line)
    req = getattr(world, "_mission_required", None) or {}
    if req:
        out.append([_t("Star Command Missions: "),
                    _c(R.missions_met(state, player, world), "enough Mission Stars")])
    if o.game_mode.value == R.GAME_MODE_LINEAR:
        return out
    goal = o.goal_conditions.value
    if goal in (R.GOAL_TOKENS, R.GOAL_T_AND_B, R.GOAL_T_AND_U, R.GOAL_T_B_U):
        have, need = R.token_count(state, player), o.final_showdown_token_gate.value
        out.append([_t("Goal: "), _c(have >= need, f"{need} Pizza Planet Tokens"), _t(f" (have {have})")])
    if goal in (R.GOAL_BOSSES, R.GOAL_T_AND_B, R.GOAL_B_AND_U, R.GOAL_T_B_U):
        have, need = R.boss_defeats(state, player), o.defeated_bosses_required.value
        out.append([_t("Goal: "), _c(have >= need, f"{need} bosses defeated"), _t(f" (now {have})")])
    if goal in (R.GOAL_UNLOCK, R.GOAL_T_AND_U, R.GOAL_B_AND_U, R.GOAL_T_B_U):
        out.append([_t("Goal: "), _c(state.has("Final Showdown Unlock", player), "Final Showdown Unlock")])
    return out


# ---------------------------------------------------------------- entry point
def explain_rule(world: "ToyStory2World", target: str, state: "CollectionState") -> Optional[List[Line]]:
    name = _find(world, target)
    if name is None:
        return None
    entry = _catalogue(world)[name]
    kind = entry[0]
    if kind == "sheet":
        return _explain_sheet(world, name, entry[1], state)
    if kind == "rex":
        return _explain_rex(world, name, entry[1], entry[2], state)
    if kind == "mission":
        under = _find(world, entry[1])
        if under is None:
            return None
        lines = explain_rule(world, under, state) or []
        return [[_t(f"{name}: a Star Command Mission. It's in logic when {under} is.")]] + lines
    if kind == "shop":
        return _explain_shop(world, name, entry[1], entry[2], state)
    if kind == "bundle":
        return _explain_bundle(world, name, entry[1], entry[2], state)
    if kind == "goal":
        return _explain_goal(world, name, state)
    return None


def set_rex_hints(world: "ToyStory2World", value) -> None:
    """The client's DataStorage value: {level name: spot number} per hinted level."""
    world._rex_hinted = set(value.keys()) if isinstance(value, dict) else set()
