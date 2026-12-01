"""Star Command Missions (3.0.0).

An extra goal layered on top of the seed's normal one. Each enabled category
draws a pool of MISSIONS from the checks of that kind -- "Race Token - Al's Toy
Barn", "Give Potato Head His Ear" -- and completing a mission earns a Mission
Star on top of whatever the check itself holds. The goal then also needs the
required number of stars.

How the star rides along with the check: every mission gets its own location,
"<level> - Star Command Mission - <what>", holding a locked Mission Star. Its
access rule is the underlying check's, and the client sends it the moment the
underlying check is in. So the star is a real item -- it shows up in the item
feed, PopTracker counts it like any other, and logic treats it like any other
item (a mission in a locked level cannot be done).

The one exception is Hamm under Shopsanity: there is no single Hamm check, so his
mission is his dearest shop slot, and that slot IS the Mission Star (locked
there) rather than holding a star on top of a random item.

Location IDs are fixed per (level, category) and registered for every possible
mission, so the datapackage does not change with the options.
"""
from typing import Dict, List, NamedTuple, Optional

from .locations import LOC_BASE

MISSION_LOC_BASE = LOC_BASE + 8000
MISSION_STAR = "Mission Star"

COIN_LEVELS = [
    "Andy's House", "Andy's Neighborhood", "Construction Yard", "Alleys and Gullies",
    "Al's Toy Barn", "Al's Space Land", "Elevator Hop", "Al's Penthouse",
    "Airport Infiltration", "Tarmac Trouble",
]

POTATO_PART = {
    "Andy's House": "Ear", "Construction Yard": "Eye", "Al's Toy Barn": "Arm",
    "Elevator Hop": "Foot", "Airport Infiltration": "Mouth",
}


class Category(NamedTuple):
    key: str        # option prefix and slot_data key
    index: int      # fixed: part of the location ID
    label: str      # shown in the client and PopTracker
    what: str       # the underlying check, after "<level> - "


CATEGORIES: List[Category] = [
    Category("race",         0, "Race Token",              "Race Token"),
    Category("hamm",         1, "Hamm",                    "Hamm's 50 Coins Token"),
    Category("boss",         2, "Boss Token",              "Boss Token"),
    Category("hidden",       3, "Hidden Token",            "Hidden Token"),
    Category("missing_toys", 4, "Missing Toys Token",      "Missing Toys Token"),
    Category("potato_head",  5, "Returning Parts",         "Give Potato Head His {part}"),
]
CATEGORY_BY_KEY: Dict[str, Category] = {c.key: c for c in CATEGORIES}


def category_levels(cat: Category) -> List[str]:
    if cat.key == "potato_head":
        return [lv for lv in COIN_LEVELS if lv in POTATO_PART]
    return list(COIN_LEVELS)


def underlying_name(cat: Category, level: str) -> str:
    """The check a mission is about (for Hamm, the vanilla token)."""
    return f"{level} - " + cat.what.format(part=POTATO_PART.get(level, ""))


def mission_location_name(cat: Category, level: str) -> str:
    what = cat.what.format(part=POTATO_PART.get(level, ""))
    return f"{level} - Star Command Mission - {what}"


def mission_location_id(cat: Category, level: str) -> int:
    return MISSION_LOC_BASE + COIN_LEVELS.index(level) * 10 + cat.index


# Every possible mission location, for the datapackage.
ALL_MISSION_LOCATIONS: Dict[str, int] = {
    mission_location_name(c, lv): mission_location_id(c, lv)
    for c in CATEGORIES for lv in category_levels(c)
}
TOTAL_MISSIONS = len(ALL_MISSION_LOCATIONS)


class Mission(NamedTuple):
    category: str            # Category.key
    level: str
    check: str               # the underlying check's location name
    location: str            # where the Mission Star is (mission location, or the shop slot)
    shop: bool               # True = Hamm under Shopsanity: `location` is the dearest slot

    def to_slot(self) -> list:
        return [self.category, self.level, self.check, self.location, 1 if self.shop else 0]

    @staticmethod
    def from_slot(v) -> Optional["Mission"]:
        try:
            return Mission(str(v[0]), str(v[1]), str(v[2]), str(v[3]), bool(v[4]))
        except Exception:
            return None
