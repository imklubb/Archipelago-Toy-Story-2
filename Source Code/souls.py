"""souls.py - 3.4.0 "Souls": every character, missing toy, enemy, lock, miniboss
and boss has a soul. Until its soul is received (and only when that group is
turned on), that kind never appears in any level: it can't be talked to, hit or
picked up, and a miniboss or boss fight can't start.

ORDER IS FIXED. A soul's position in SOULS is its item id offset and its bit in
the hide mask the client writes for ts2.lua (TS2S.SOULS in the Lua uses the same
order); add new souls only at the end.
"""
from typing import Dict, List, NamedTuple, Tuple

SOUL_PREFIX = "Soul of "

# Groups (the option that turns each on)
NPC, TOY, ENEMY, LOCK, MINIBOSS, BOSS = "npc", "toy", "enemy", "lock", "miniboss", "boss"
GROUPS = (NPC, TOY, ENEMY, LOCK, MINIBOSS, BOSS)
GROUP_OPTION = {
    NPC: "npc_souls", TOY: "missing_toy_souls", ENEMY: "enemy_souls",
    LOCK: "lock_souls", MINIBOSS: "miniboss_souls", BOSS: "boss_souls",
}


class Soul(NamedTuple):
    name: str          # without "Soul of "
    group: str
    filler: bool = False   # nothing in logic needs it (Woody unless the goal does)


SOULS: List[Soul] = [
    # Characters (NPCs)
    Soul("Woody", NPC, True),
    Soul("Bo Peep", NPC),
    Soul("RC Car", NPC),
    Soul("Mr. Potato Head", NPC),
    Soul("Hamm", NPC),
    Soul("Sarge", NPC),
    Soul("Foreman Tike", NPC),
    Soul("Slinky", NPC),
    Soul("Mother Duck", NPC),
    Soul("Mama Chicken", NPC),
    Soul("Papa Chicken", NPC),
    Soul("Mothership", NPC),
    Soul("Flying Saucer", NPC),
    Soul("Mama Mouse", NPC),
    Soul("Papa Mouse", NPC),
    Soul("Jessie", NPC),
    Soul("Bullseye", NPC),
    Soul("Rocky Gibraltar", NPC),
    Soul("Pilot Tike", NPC),
    Soul("Luggage Handler Tike", NPC),
    Soul("Rex", NPC),
    # Missing toys
    Soul("Sheep", TOY),
    Soul("Soldier", TOY),
    Soul("Worker Tike", TOY),
    Soul("Duck", TOY),
    Soul("Chick", TOY),
    Soul("Alien", TOY),
    Soul("Mouse", TOY),
    Soul("Critter", TOY),
    Soul("Passenger Tike", TOY),
    Soul("Luggage", TOY),
    # Enemies
    Soul("Bouncer Zurg Robot", ENEMY),
    Soul("Propeller Zurg Robot", ENEMY),
    Soul("Lawnmower", ENEMY, True),
    Soul("Zurg Car", ENEMY),
    Soul("Floating Zurg Robot", ENEMY),
    Soul("Zurg Soldier", ENEMY),
    Soul("Plane", ENEMY),
    Soul("Zurg Boat", ENEMY),
    Soul("Snake", ENEMY),
    Soul("Vulture", ENEMY),
    Soul("Gunman", ENEMY),
    Soul("Hula Hoop", ENEMY, True),
    # Locks
    Soul("Lock", LOCK),
    # Minibosses
    Soul("Tin Robot", MINIBOSS),
    Soul("Zurg Kite", MINIBOSS),
    Soul("Jackhammer", MINIBOSS),
    Soul("Clown Top", MINIBOSS),
    Soul("Dinosaur", MINIBOSS),
    Soul("Buzz Lightyear Buggy", MINIBOSS),
    Soul("Spider Gunro", MINIBOSS),
    Soul("Gunslinger", MINIBOSS),
    Soul("Stinky Pete", MINIBOSS),
    Soul("Blacksmith", MINIBOSS),
    # Bosses
    Soul("Slime Time", BOSS),
    Soul("Bombs Away", BOSS),
    Soul("Toy Barn Encounter", BOSS),
    Soul("Zurg", BOSS),
]

SOUL_BY_ITEM: Dict[str, Soul] = {SOUL_PREFIX + s.name: s for s in SOULS}
SOUL_INDEX: Dict[str, int] = {SOUL_PREFIX + s.name: i for i, s in enumerate(SOULS)}
SOUL_ITEMS: List[str] = [SOUL_PREFIX + s.name for s in SOULS]
SOUL_ID_OFFSET = 100        # item id = BASE_ID + 100 + index

# The Final Showdown's three bosses. With Miniboss Souls on they are three
# separate souls; with only Boss Souls on, "Soul of Stinky Pete" stands for all
# three (the combined Final Showdown soul).
FS_SOULS = ("Soul of Stinky Pete", "Soul of Gunslinger", "Soul of Blacksmith")
WOODY, JESSIE = "Soul of Woody", "Soul of Jessie"

# Goal option values (RequireWoodyJessieSouls)
GOAL_WJ_OFF, GOAL_WJ_WOODY, GOAL_WJ_JESSIE, GOAL_WJ_BOTH = 0, 1, 2, 3


def parse_required(text: str) -> Tuple[str, ...]:
    """The sheet's "Required Souls" cell -> the soul item names, all required.
    Anything that is not "Soul of ..." (e.g. the goal row's note) is ignored."""
    out = []
    for part in (text or "").replace(" and ", "|").split("|"):
        part = part.strip()
        if part.startswith(SOUL_PREFIX):
            if part not in SOUL_BY_ITEM:
                raise ValueError("unknown soul in the logic sheet: %r" % part)
            out.append(part)
    return tuple(out)


def enabled_groups(options) -> set:
    return {g for g, opt in GROUP_OPTION.items() if getattr(options, opt).value}


def final_showdown_souls(options) -> Tuple[List[str], str]:
    """The souls the Final Showdown needs, and how the three bosses go there:
    'each' (three souls), 'combined' (Stinky Pete stands for all three) or ''."""
    need, mode = [], ""
    if options.require_final_showdown_souls.value:
        if options.miniboss_souls.value:
            need, mode = list(FS_SOULS), "each"
        elif options.boss_souls.value:
            need, mode = ["Soul of Stinky Pete"], "combined"
    wj = options.require_woody_jessie_souls.value
    if wj in (GOAL_WJ_WOODY, GOAL_WJ_BOTH):
        need.append(WOODY)
    if wj in (GOAL_WJ_JESSIE, GOAL_WJ_BOTH):
        need.append(JESSIE)
    return need, mode


def souls_in_pool(options) -> List[str]:
    """Every soul item this seed creates (once each)."""
    groups = enabled_groups(options)
    out = [SOUL_PREFIX + s.name for s in SOULS if s.group in groups]
    need, _mode = final_showdown_souls(options)
    for n in need:
        if n not in out:
            out.append(n)
    return out
