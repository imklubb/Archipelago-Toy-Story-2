from dataclasses import dataclass
from Options import (
    Choice, Toggle, DefaultOnToggle, Range, PerGameCommonOptions, OptionGroup,
    StartInventoryPool,
)


# ============================================================
# GAME
# ============================================================

class GameMode(Choice):
    """How would you like to experience Toy Story 2?
    Open Mode has all of the levels at your disposal at the very start.
    Find the level unlocks to gain access to them!
    Linear Mode has you playing the game in order. Each area is fully
    unlocked after defeating a boss to allow you more options and to keep
    you from getting stuck. In this mode you have to fight every boss."""
    display_name = "Game Mode"
    option_open = 0
    option_linear = 1
    default = 0


class Skips(Choice):
    """Determines the logic for certain checks.
    Easy is incredibly easy skips that anyone can do. They may require trial and error,
    but you won't have to try for too long.
    Hard is for the glitch hunters and rule breakers out there.
    Insane is for the most demanding tricks, on top of all Easy and Hard skips."""
    display_name = "Skips"
    option_off = 0
    option_easy = 1
    option_hard = 2
    option_insane = 3
    default = 0


# ============================================================
# PIZZA PLANET TOKENS
# ============================================================

class PizzaPlanetTokenPool(Range):
    """Determines how many Pizza Planet Tokens are in the item pool.
    Highly recommend adding more sanities the more tokens you add."""
    display_name = "Pizza Planet Token Pool"
    range_start = 1
    range_end = 99
    default = 50


# ============================================================
# OPEN MODE
# ============================================================

class StartingLevels(Range):
    """NOTE: This does nothing if you didn't select Open Mode.
    How many levels would you like to start your game with?"""
    display_name = "Starting Levels"
    range_start = 1
    range_end = 5
    default = 1


class OmitAirportInfiltration(Toggle):
    """NOTE: This does nothing if you didn't select Open Mode.
    Airport Infiltration has nothing going for it if you don't have Stomp.
    This makes it so you won't get it as a starting level."""
    display_name = "Omit Airport Infiltration From Pool"


class OmitElevatorHop(Toggle):
    """NOTE: This does nothing if you didn't select Open Mode.
    Elevator Hop has nothing going for it if you don't have Visor.
    This makes it so you won't get it as a starting level."""
    display_name = "Omit Elevator Hop From Pool"


class GoalConditions(Choice):
    """NOTE: This does nothing if you didn't select Open Mode.
    Determines what you need to save Woody. Options:
    Pizza Planet Tokens; Defeated Bosses; Level Unlock;
    Pizza Planet Tokens & Defeated Bosses;
    Pizza Planet Tokens & Level Unlock;
    Defeated Bosses & Level Unlock;
    Pizza Planet Tokens, Defeated Bosses, & Level Unlock."""
    display_name = "Goal Conditions"
    option_pizza_planet_tokens = 0
    option_defeated_bosses = 1
    option_level_unlock = 2
    option_pizza_planet_tokens_and_defeated_bosses = 3
    option_pizza_planet_tokens_and_level_unlock = 4
    option_defeated_bosses_and_level_unlock = 5
    option_pizza_planet_tokens_and_defeated_bosses_and_level_unlock = 6
    default = 0


class FinalShowdownTokenGate(Range):
    """NOTE: This does nothing if you didn't select it as your game mode
    or goal condition.
    Determines how many Pizza Planet Tokens are needed for your goal.
    Selecting a higher number than your total pool will force the pool to a
    higher number.
    Note: a gate can never require more tokens than there are check
    locations to hold them. If it would, the gate is automatically lowered
    to fit so the seed still generates and stays winnable. The number of
    available locations depends on which sanities you enable, so turn on
    more sanities (Coinsanity, Lifesanity, Batterysanity, etc.) if you want
    higher gates to stick."""
    display_name = "Final Showdown Token Gate"
    range_start = 1
    range_end = 99
    default = 20


class DefeatedBossesRequired(Range):
    """NOTE: This does nothing if you didn't select it as your game mode
    or goal condition.
    Determines how many bosses you have to defeat to reach your goal."""
    display_name = "Defeated Bosses Required"
    range_start = 1
    range_end = 4
    default = 4


# ============================================================
# LINEAR MODE
# ============================================================

class BombsAwayTokenGate(Range):
    """NOTE: This does nothing if you didn't select Linear Mode.
    Determines how many Pizza Planet Tokens are needed to fight Bombs Away!
    Selecting a higher number than your total pool will force the pool to a
    higher number.
    Note: a gate can never require more tokens than there are check
    locations to hold them. If it would, the gate is automatically lowered
    to fit so the seed still generates and stays winnable. The number of
    available locations depends on which sanities you enable, so turn on
    more sanities (Coinsanity, Lifesanity, Batterysanity, etc.) if you want
    higher gates to stick."""
    display_name = "Bombs Away! Token Gate"
    range_start = 1
    range_end = 20
    default = 1


class SlimeTimeTokenGate(Range):
    """NOTE: This does nothing if you didn't select Linear Mode.
    Determines how many Pizza Planet Tokens are needed to fight Slime Time.
    Selecting a higher number than your total pool will force the pool to a
    higher number.
    Note: a gate can never require more tokens than there are check
    locations to hold them. If it would, the gate is automatically lowered
    to fit so the seed still generates and stays winnable. The number of
    available locations depends on which sanities you enable, so turn on
    more sanities (Coinsanity, Lifesanity, Batterysanity, etc.) if you want
    higher gates to stick."""
    display_name = "Slime Time Token Gate"
    range_start = 2
    range_end = 40
    default = 5


class ToyBarnEncounterTokenGate(Range):
    """NOTE: This does nothing if you didn't select Linear Mode.
    Determines how many Pizza Planet Tokens are needed to fight Toy Barn
    Encounter.
    Selecting a higher number than your total pool will force the pool to a
    higher number.
    Note: a gate can never require more tokens than there are check
    locations to hold them. If it would, the gate is automatically lowered
    to fit so the seed still generates and stays winnable. The number of
    available locations depends on which sanities you enable, so turn on
    more sanities (Coinsanity, Lifesanity, Batterysanity, etc.) if you want
    higher gates to stick."""
    display_name = "Toy Barn Encounter Token Gate"
    range_start = 3
    range_end = 60
    default = 10


class EvilEmperorZurgTokenGate(Range):
    """NOTE: This does nothing if you didn't select Linear Mode.
    Determines how many Pizza Planet Tokens are needed to fight The Evil
    Emperor Zurg.
    Selecting a higher number than your total pool will force the pool to a
    higher number.
    Note: a gate can never require more tokens than there are check
    locations to hold them. If it would, the gate is automatically lowered
    to fit so the seed still generates and stays winnable. The number of
    available locations depends on which sanities you enable, so turn on
    more sanities (Coinsanity, Lifesanity, Batterysanity, etc.) if you want
    higher gates to stick."""
    display_name = "The Evil Emperor Zurg Token Gate"
    range_start = 4
    range_end = 80
    default = 15


class LinearFinalShowdownTokenGate(Range):
    """NOTE: This does nothing if you didn't select Linear Mode.
    Determines how many Pizza Planet Tokens are needed for your goal.
    Selecting a higher number than your total pool will force the pool to a
    higher number.
    Note: a gate can never require more tokens than there are check
    locations to hold them. If it would, the gate is automatically lowered
    to fit so the seed still generates and stays winnable. The number of
    available locations depends on which sanities you enable, so turn on
    more sanities (Coinsanity, Lifesanity, Batterysanity, etc.) if you want
    higher gates to stick."""
    display_name = "Final Showdown Token Gate"
    range_start = 5
    range_end = 99
    default = 20


# ============================================================
# SANITY
# ============================================================

class Movesanity(Choice):
    """Movesanity shuffles every single thing Buzz can do into the item pool,
    which means you START WITH NO MOVES and must find them as checks -- including
    Double Jump, Ledge Grab, and Pole Climb.
    Because almost every location needs those basic moves, you MUST pair this with
    other sanities (lifesanity, batterysanity, green_laser_sanity, rexsanity,
    hint_block_sanity, coinsanity) and/or more starting_levels so there are enough
    no-move locations at the start to place your first moves. If your settings are
    too sparse (e.g. Movesanity with no other sanities and a single starting level),
    generation will stop and tell you to enable more sanities or pick a LITE option.
    Movesanity LITE (Weapons) only shuffles Buzz's attack abilities:
    Laser, Spin, Stomp, and Visor. You still start with all movement moves.
    Movesanity LITE (Traversal) only shuffles Buzz's movement abilities:
    Double Jump, Pole Climb, Ledge Grab, Pole Vault, Push, and Rope Sliding.
    You still start with all attack abilities."""
    display_name = "Movesanity"
    option_off = 0
    option_on = 1
    option_lite_weapons = 2
    option_lite_traversal = 3
    default = 0


class Coinsanity(Toggle):
    """Coins send checks! They aren't individually id'd, it's based on the
    amount you gather in one go through a level. Keep that in mind when
    selecting your bundle amounts. You'll be gathering the same coins a lot.
    Your coins are also items that are sent to you based on your Coinsanity
    Received Bundle Size as well. Make Hamm proud and get him some coins!

    Note: enemies automatically drop coins, and those coins are automatically
    collected for you - you don't need to pick them up yourself."""
    display_name = "Coinsanity"


class CoinsanityChecksBundleSize(Range):
    """If Coinsanity is not turned on, this does nothing.

    How many coins you gather in one go through a level to send each check.
    At 1, every coin is its own check. At 10, a level holding 63 coins has
    checks at 10, 20, 30, 40, 50, 60 and 63 - the last check always lands on
    the level's final coin.

    Ignored when Coinsanity Checks All Coins is on."""
    display_name = "Coinsanity Checks Bundle Size"
    range_start = 1
    range_end = 25
    default = 1

    @classmethod
    def from_text(cls, text: str) -> "CoinsanityChecksBundleSize":
        # Before 3.1.2 this was a Choice with an "all" option. Keep old yamls
        # working: "all" now means Coinsanity Checks All Coins, which
        # generate_early applies when it sees this flag.
        if text.strip().lower() == "all":
            opt = cls(cls.default)
            opt.legacy_all = True
            return opt
        return super().from_text(text)


class CoinsanityChecksAllCoins(Toggle):
    """If Coinsanity is not turned on, this does nothing.

    Turn this on and each level sends a single coin check, for gathering
    every coin in it in one go. Coinsanity Checks Bundle Size is ignored."""
    display_name = "Coinsanity Checks All Coins"


class CoinsanityReceivedBundleSize(Range):
    """If Coinsanity is not turned on, this does nothing.

    How many coins each Coin Bundle item gives you.

    This is the setting that decides how many Coin Bundle ITEMS exist: a level
    worth 99 coins sends 99 of them at size 1, but only 20 at size 5. Those items
    have to fit in your check locations alongside everything else, so a small
    size here is the most common reason a coin-heavy yaml fails to generate.

    With Hamm Checks set to Shopsanity, size 1 has a second cost: a shop slot
    priced at 40 coins needs 40 bundles in hand, so nearly every Coin Bundle
    becomes progression and generation slows to a crawl. 5 or higher is strongly
    recommended with a shop."""
    display_name = "Coinsanity Received Bundle Size"
    range_start = 1
    range_end = 50
    default = 5


class CoinTotalPerLevel(Choice):
    """If Coinsanity is not turned on, this does nothing.

    How many coins each level is worth as far as Archipelago is concerned.

    Vanilla - each level is worth what it actually holds: 63 in Elevator Hop,
    99 in Andy's Neighborhood, and everything in between. Levels are uneven,
    which is faithful but means a small level's shop is a cheap shop.
    (Alleys and Gullies physically holds 103, but the coin counter is two
    digits, so it counts as 99 like everything else at the top.)

    Uniform 99 - every level is worth 99, whatever it physically contains. That
    evens out how much money each level is worth and puts every shop on the same
    footing.

    Random Range - every level gets its own random total between Coin Total
    Random Range Minimum and Maximum below, rolled with the seed. A level can
    end up worth more or less than it really holds; Hamm's shop prices follow
    each level's own total. With Hamm Checks on Vanilla, no level goes below 50,
    since Hamm's token needs 50 coins.

    Uniform 99 ADDS items to the pool, because a level that holds 63 coins still
    has to be sent 99 coins' worth of bundles. How many depends on your received
    bundle size: at size 5 it is 200 Coin Bundle items instead of 168, which is
    nothing - but at size 1 it is 990 instead of 818, and those 172 extra items
    have to displace something. If generation complains it has nowhere to put
    them, raise the received bundle size first; that is far and away the biggest
    lever.

    Only the coins SENT to you change. The coins lying around in the level are
    the ones the game shipped with, so the "collect N coins" checks are still
    counted against what is really there - which is also why this does nothing
    without Coinsanity: with it off there is no way to hand you a coin that the
    level does not contain."""
    display_name = "Coin Total Per Level"
    option_vanilla = 0
    option_uniform_99 = 1
    option_random_range = 2
    default = 0


class CoinTotalRandomMin(Range):
    """Only used when Coin Total Per Level is Random Range (and Coinsanity is on).

    The fewest coins a level can be worth. If it is set above the maximum, the
    two are swapped."""
    display_name = "Coin Total Random Range Minimum"
    range_start = 1
    range_end = 99
    default = 50


class CoinTotalRandomMax(Range):
    """Only used when Coin Total Per Level is Random Range (and Coinsanity is on).

    The most coins a level can be worth. 99 is the most the coin counter can
    show."""
    display_name = "Coin Total Random Range Maximum"
    range_start = 1
    range_end = 99
    default = 99


class HammChecks(Choice):
    """What Hamm does with your coins.

    Off - Hamm takes no coins and sends no checks. Nothing gates on coins any
    more, so every Coin Bundle item becomes pure filler.

    Vanilla - the original behaviour. Handing Hamm 50 coins in a level sends
    that level's "Hamm's 50 Coins Token" check. Ten checks in all.

    Shopsanity - Hamm opens a shop instead. Each slot is its own check, so a coin
    level is worth up to ten checks, and coins turn from a one-time toll into a
    ladder of thresholds.

    A PRICE IS WHAT YOU MUST BE HOLDING, NOT WHAT YOU HAND OVER. Nothing is
    bought and nothing is spent. Talk to Hamm and he counts your coins, hands you
    everything you already qualify for, and you keep every one of them. So no
    slot can ever cost you another, there is no order to get wrong, and once you
    can reach a number every slot at or under it is yours.

    Claimed slots leave the page, so what you are reading is always what is left.

    Shopsanity works with or without Coinsanity. With Coinsanity on it counts
    the coins AP sends you; with it off it counts the coins you pick up in the
    level, which are kept between visits and cannot be farmed again.

    Shopsanity replaces the 50-coin token entirely - you cannot have both."""
    display_name = "Hamm Checks"
    option_off = 0
    option_vanilla = 1
    option_shopsanity = 2
    default = 1


class HammShopItems(Range):
    """If Hamm Checks is not set to Shopsanity, this does nothing.

    How many items Hamm stocks per coin level - so ten times this many checks
    in total."""
    display_name = "Hamm's Shop Items"
    range_start = 1
    range_end = 6
    default = 5


class HammShopPricePressure(Range):
    """If Hamm Checks is not set to Shopsanity, this does nothing.

    How high the DEAREST slot in a level asks you to climb, as a percentage of
    that level's coins. At 70% the most expensive item wants about seven tenths
    of everything the level holds and the other slots sit below that; at 100%
    one slot asks for every coin in the level. A level's coins means its real
    total - 63 in Elevator Hop, 99 in Andy's Neighborhood - so each shop is
    priced to the level it sits in.

    Since prices are thresholds you are never asked to hand over, this sets how
    much of a level you have to comb rather than how much you have to give up.
    No price is ever set above what the level can actually yield."""
    display_name = "Hamm's Shop Price Pressure"
    range_start = 25
    range_end = 100
    default = 70


class HammShopPriceSpread(Choice):
    """If Hamm Checks is not set to Shopsanity, this does nothing.

    How the slots sit underneath the price pressure.

    Escalating - an even staircase up to the ceiling, slot 1 cheapest. Hands you
    items steadily as you comb the level and turns the last one into a goal.
    Shuffled - thresholds rolled with the seed and dealt out at random. The
    dearest slot is still at the ceiling, but you will not know which it is
    until you look.

    With a large Coinsanity Received Bundle Size there are only a few bundles
    per level to climb with, so several slots open together and the spread
    matters less."""
    display_name = "Hamm's Shop Price Spread"
    option_escalating = 0
    option_shuffled = 1
    default = 0


class HammShopHints(DefaultOnToggle):
    """If Hamm Checks is not set to Shopsanity, this does nothing.

    On (the default), talking to Hamm for the first time in a level hints
    everything he is holding there, so the whole multiworld can see it and not
    just the player standing in front of him.

    Off keeps his stock private. The page shows each slot's CLASS instead of its
    name - "progressive item", "useful item", "filler item" - which is still
    enough to judge whether a slot is worth combing the level for, without
    telling you what it is.

    The recipient is shown either way, so you can see whose item a slot is
    holding even when you cannot see what it is."""
    display_name = "Hamm's Shop Hints"


class Lifesanity(Toggle):
    """All lives are checks now! That means lives will no longer grant you a
    life, but a check instead! They also don't respawn so play carefully!"""
    display_name = "Lifesanity"


class Batterysanity(Toggle):
    """All batteries are checks now! Batteries will still give health, but
    they won't respawn."""
    display_name = "Batterysanity"


class GreenLaserSanity(Toggle):
    """Green Lasers are checks now! But just like the other sanities, these
    won't respawn. Use them wisely!"""
    display_name = "Green Laser Sanity"


class Rexsanity(Choice):
    """Hey Buzz! Need a hint? Talking to Rex now gives checks!

    Off: Rex isn't a check.
    On: talking to Rex in each level is a check, and he's where he always is.
    Hide 'n Seek: Rex is still one check per level, but he's hiding! In every
    level he's moved to one of five hiding spots, picked at random for your
    seed, and he never stands in his usual place. His yell is muted, so he
    won't give himself away. The spot's own requirements are what the logic
    uses, and the PopTracker pack and the tracker map show his pin off to the
    side of the map instead of where he is: you have to go find him.

    Hide 'n Seek is meant for players who already know the game fairly well.
    Some of the spots are tucked away in corners of the levels you may never
    have looked at."""
    display_name = "Rexsanity"
    option_off = 0
    option_on = 1
    option_hide_n_seek = 2
    alias_false = 0
    alias_true = 1
    default = 0


class HintBlockSanity(Toggle):
    """Hints? Who needs them? I'd rather get a useful item! This turns all hint blocks into checks!"""
    display_name = "Hint Block Sanity"


# ============================================================
# TRAPS AND FILLER
# ============================================================

class MissingToyBundleSize(Choice):
    """How the missing toys are RECEIVED. 1 = each toy arrives individually (five
    separate "Sheep" / "Soldier" / etc. items per level, the original behaviour).
    5 = each level's toys arrive together as a single item (e.g. one "5 Sheep")
    that grants all five at once. The in-level toy CHECK locations are identical
    either way; only the received items change."""
    display_name = "Missing Toy Bundle Size"
    option_1 = 1
    option_5 = 5
    default = 1


class MissingToyRewardHint(DefaultOnToggle):
    """The character who wants the missing toys tells you what you will get.

    Every seed already replaces the "pizza planet token" in their dialog with
    who the reward is for and what KIND of thing it is -- "progressive item",
    "useful item", "filler item" -- so it is always worth knowing whether the
    five toys are worth chasing yet.

    On (the default), they name the item outright instead of its class, and
    talking to them hints it for the whole multiworld, exactly as Hamm does with
    his shop under Shopsanity. Off, the reward stays a surprise and nothing is
    hinted.

    As in the shop, a trap always claims to be a "progressive item"."""
    display_name = "Missing Toy Reward Hint"


class PotatoHeadRewardHint(DefaultOnToggle):
    """Mr. Potato Head tells you what you will get for his missing part.

    Every seed already has him say who the reward is for and what KIND of
    thing it is -- "progressive item", "useful item", "filler item" -- in place
    of "an ap item", the same way the missing toy owners do.

    On (the default), he names the item outright instead of its class, and
    talking to him hints it for the whole multiworld, exactly like the Missing
    Toy Reward Hint. Off, the reward stays a surprise and nothing is hinted.

    A trap always claims to be a "progressive item"."""
    display_name = "Potato Head Reward Hint"


class FillerReplacedWithTraps(Range):
    """Determines the percentage of filler items that will be replaced
    with traps."""
    display_name = "Filler Replaced With Traps"
    range_start = 0
    range_end = 100
    default = 0


class TrapWeight(Choice):
    """Base class for trap weights."""
    option_off = 0
    option_low = 1
    option_medium = 2
    option_high = 3
    default = 1


class CutsceneTrapWeight(TrapWeight):
    """Hope you like Toy Story 2, because you're gonna be watching it a lot!"""
    display_name = "Cutscene Trap Weight"


class NarrowVisionTrapWeight(TrapWeight):
    """I can't see! I can't see!"""
    display_name = "Narrow Vision Trap Weight"


class DamageBuzzTrapWeight(TrapWeight):
    """Ouch!"""
    display_name = "Damage Buzz Trap Weight"


class FreezeBuzzTrapWeight(TrapWeight):
    """Buzz must have run out of batteries!"""
    display_name = "Freeze Buzz Trap Weight"


class InvincibleEnemiesTrapWeight(TrapWeight):
    """I swear I hit him!"""
    display_name = "Invincible Enemies Trap Weight"


class DizzyBuzzTrapWeight(TrapWeight):
    """I don't feel so good..."""
    display_name = "Dizzy Buzz Trap Weight"


class EjectBuzzTrapWeight(TrapWeight):
    """Buzz flies out of the level, just like he does after a token. Never
    happens in a boss fight: it does nothing there."""
    display_name = "Eject Buzz Trap Weight"


class NoTimeToLoseTrapWeight(TrapWeight):
    """Buzz really wants you to know there's no time to lose. For ten
    seconds. Only in levels where Buzz has that line."""
    display_name = "No Time to Lose Trap Weight"


class WhoaTrapWeight(TrapWeight):
    """WHOA! WHOA! WHOA! Ten seconds of Buzz falling, without the falling."""
    display_name = "WHOA! Trap Weight"


class BuzzIsHearingVoicesTrapWeight(TrapWeight):
    """Everyone in the level talks at once, for ten seconds."""
    display_name = "Buzz Is Hearing Voices Trap Weight"


class JumpScareTrapWeight(TrapWeight):
    """VOLUME WARNING: this trap is LOUD.

    Buzz's visor face fills the whole screen, shaking, while he yells "No
    time to lose!" as loud as the game can play it. Lasts under a second.
    If loud sounds or jump scares bother you, set this to Off or turn on
    Quieter Jump Scare below.

    Mid-run, type /jumpscare in the client to switch between full, quiet and
    off (or /jumpscare full, /jumpscare quiet, /jumpscare off)."""
    display_name = "Jump Scare Trap Weight"


class QuieterJumpScare(Toggle):
    """Please turn this on if you're sensitive to loud sounds or jump scares.

    Plays the Jump Scare Trap's yell once at a lower volume instead of three
    times at once at full volume. The face still fills the screen.

    You can change this mid-run with /jumpscare in the client (full, quiet or
    off)."""
    display_name = "Quieter Jump Scare"
    default = 0


class FillerWeight(Choice):
    """Base class for filler weights. Set to 'off' to never see this filler. If
    EVERY filler (including Determination to Save Woody) is set to 'off',
    Determination to Save Woody is forced to High automatically, since Archipelago
    must always have filler available to fill empty locations."""
    option_off = 0
    option_low = 1
    option_medium = 2
    option_high = 3
    default = 1


class OneLifeFillerWeight(FillerWeight):
    """How often 1 Life appears among the filler items."""
    display_name = "1 Life Filler Weight"
    default = 1  # Low


class ExtraBatteryFillerWeight(FillerWeight):
    """How often Extra Battery appears among the filler items."""
    display_name = "Extra Battery Filler Weight"
    default = 2  # Medium


class InvincibleBuzzFillerWeight(FillerWeight):
    """How often Invincible Buzz appears among the filler items.
    Grants Buzz 15 seconds of invincibility. Can't touch this!"""
    display_name = "Invincible Buzz Filler Weight"
    default = 1  # Low


class BuzzQuipFillerWeight(FillerWeight):
    """How often Buzz Quip appears among the filler items. Buzz says one of
    his lines. That's it."""
    display_name = "Buzz Quip Filler Weight"
    default = 3  # High


class DeterminationFillerWeight(Choice):
    """How often "Determination to Save Woody" appears among the filler items.
    It does absolutely nothing when received — pure flavor filler. Set to 'off'
    if you'd rather never see it. Defaults high so seeds heavy on useful filler
    get diluted with something that gives no advantage."""
    display_name = "Determination to Save Woody Filler Weight"
    option_off = 0
    option_low = 1
    option_medium = 2
    option_high = 3
    default = 3  # High


class LocalFiller(DefaultOnToggle):
    """Force THIS slot's own dynamic filler (1 Life, Extra Battery, Invincible
    Buzz, Determination to Save Woody) to be placed in your own world instead of
    being sent to other players. Handy when this game produces a lot of filler and
    you'd rather find more of it yourself, or when sharing a multiworld with games
    that have far fewer locations. Traps are unaffected and still travel normally."""
    display_name = "Local Filler"


# ============================================================
# QOL
# ============================================================

class SkipCutscenes(DefaultOnToggle):
    """Sets all the cutscene flags to 'watched' when starting the game.
    This does not bypass the Cutscene Trap."""
    display_name = "Skip Cutscenes"


class QuickLoads(DefaultOnToggle):
    """Fast-forwards the loading screens into and out of every level, pressing
    X for you where the game waits for it. After a boss win it also skips the
    victory screen and answers the save screen with "don't save". Sound is
    muted while it fast-forwards. The final fight's ending and cutscenes always
    play at normal speed, and your own emulator speed and sound come back as
    soon as the load is done.

    You can turn it on or off at any time while playing by typing /speedup in
    the Toy Story 2 Client ("/speedup on" or "/speedup off" also work). The
    client says which state it is in each time."""
    display_name = "Quick Loads"


class RememberedShortcuts(DefaultOnToggle):
    """Shortcuts you open stay open. Once you've hit them, these are already
    done the next time you enter the level:

    Andy's Neighborhood: the rope.
    Construction Yard: the three elevator switches.
    Al's Space Land: the cup on the arcade cabinet.
    Elevator Hop: the halfway switch, the top switch, and the elevator power.
    Al's Penthouse: the six cannons.

    They're remembered for the whole seed, on any computer you play it on."""
    display_name = "Remembered Shortcuts"


class DisableFallingAnimation(Toggle):
    """Makes it so Buzz always lands on his feet!"""
    display_name = "Disable Falling Animation"


class DiscLauncherFillPockets(DefaultOnToggle):
    """When you pick up Disc Launchers they will
    now go to the maximum you can hold!"""
    display_name = "Disc Launcher Pick Ups Fill Pockets"


class StartEveryLevelWithFullHealth(DefaultOnToggle):
    """I feel like this should have been in the vanilla game!"""
    display_name = "Start Every Level With Full Health"


class EasierBatteryPlacement(Choice):
    """Moves two awkwardly placed batteries somewhere easier to get to. Mostly
    matters with Batterysanity on, but the batteries move either way.

    Alleys and Gullies: the boss-arena battery is lowered.
    Andy's Neighborhood: the Top of Tree battery is moved to an easier spot.

    Logic is the same either way -- the new spots need nothing the old ones
    didn't."""
    display_name = "Easier Battery Placement"
    option_none = 0
    option_alleys_and_gullies = 1
    option_andys_neighborhood = 2
    option_both = 3
    default = 1


class NeverGameOver(DefaultOnToggle):
    """No longer forces the game to reset on game over. Instead if you're one
    hit away with no lives, you're booted back to the map with 5 lives. Highly
    recommended for Coinsanity!"""
    display_name = "Never Game Over"


class OnScreenItemFeed(Choice):
    """Show Archipelago item activity on-screen (top-left) in BizHawk.
    Off shows nothing. Sent shows checks you send out. Received shows items you
    get. Both shows everything. Pressing Select will cycle this feature's modes."""
    display_name = "On-Screen Item Feed"
    option_off = 0
    option_sent = 1
    option_received = 2
    option_both = 3
    default = 3


# ============================================================
# MUSIC RANDOMIZER
# ============================================================

class MusicRandomizerMode(Choice):
    """Normal: Randomizes the game's music one to one! That includes the
    minigame and miniboss songs and the level select music. The title screen
    isn't randomized.
    Chaos: You never know what you're going to get! You could be listening
    to the Game Over music on loop for all I know!
    Oops All Bangers: What's your favorite song? What if you heard that for
    every single level in the game?"""
    display_name = "Music Randomizer Mode"
    option_off = 0
    option_normal = 1
    option_chaos = 2
    option_oops_all_bangers = 3
    default = 0


class OopsAllBangersSong(Choice):
    """Better choose wisely, you're gonna be hearing this for a while."""
    display_name = "Oops All Bangers Song"
    option_andys_house = 0
    option_andys_neighborhood = 1
    option_bombs_away = 2
    option_construction_yard = 3
    option_alleys_and_gullies = 4
    option_slime_time = 5
    option_als_toy_barn = 6
    option_als_space_land = 7
    option_toy_barn_encounter = 8
    option_elevator_hop = 9
    option_als_penthouse = 10
    option_the_evil_emperor_zurg = 11
    option_airport_infiltration = 12
    option_tarmac_trouble = 13
    option_prospector_showdown = 14
    option_miniboss_theme = 15
    option_minigame_theme = 16
    option_game_over = 17
    option_credits = 18
    option_youve_got_a_friend_in_me = 19
    option_title_screen = 20
    option_level_complete = 21
    default = 19


class SkipSong(DefaultOnToggle):
    """Man this song sucks. Wouldn't it be nice if you could skip it?
    Well now you can! If you're in a level, you can hold Triangle and press
    L2 and R2 to change the song! Unless you're in Oops All Bangers Mode.
    You dug your grave and now you have to lay in it."""
    display_name = "Skip Song"


# ============================================================
# CHALLENGE (3.1.0; was "Death Link")
# ============================================================

class DeathLink(Toggle):
    """If Buzz dies you kill everyone else that has Death Link on and vice
    versa. Highly recommended to turn on Never Game Over if you play with
    Death Link."""
    display_name = "Death Link"


class ProgressiveBatteryCapacity(Toggle):
    """Buzz's health starts capped at 3. Each Progressive Battery Capacity
    item you find raises the cap: 3, 6, 9, 12, then the full 14.
    Nothing heals Buzz past his current cap.

    This makes the game a lot harder. I recommend raising the Extra Battery
    filler weight and keeping Start Every Level With Full Health on (full
    health then means your current cap), especially with Batterysanity on,
    since that takes the batteries out of the levels."""
    display_name = "Progressive Battery Capacity"


class ExtraBatteryCapacity(Toggle):
    """Needs Progressive Battery Capacity on; does nothing without it.

    Adds two more Progressive Battery Capacity items that take Buzz past his
    normal maximum: 3, 6, 9, 12, 14, 17, 20. The health bar stretches to fit,
    so it looks a little odd above 14, but it works."""
    display_name = "Extra Battery Capacity"


class RechargeableBatteryCapacity(Toggle):
    """Needs Progressive Battery Capacity on; does nothing without it.

    Adds one more Progressive Battery Capacity item, beyond the last cap (14,
    or 20 with Extra Battery Capacity). Once you have it, Buzz is
    invincible: any damage he takes is put straight back.

    Death links still kill him."""
    display_name = "Rechargeable Battery Capacity"


class LivesCarryMoreWeight(Toggle):
    """When Buzz dies, he is sent back out to the Level Select once he
    respawns, so the level (or boss fight) starts over from the beginning.

    This is very hard, especially with Progressive Battery Capacity on. I
    recommend raising the 1 Life and Extra Battery filler weights, and
    turning on Never Game Over."""
    display_name = "Lives Carry More Weight"


class LivesCarryMoreWeightSparesDeathLinks(Toggle):
    """Needs Lives Carry More Weight on; does nothing without it.

    A death that came from someone else's death link doesn't send you out of
    the level. You still lose the life."""
    display_name = "Lives Carry More Weight: Spare Death Links"


# ============================================================
# SOULS (3.4.0)
# ============================================================
# Every character, missing toy, enemy, lock, miniboss and boss has a soul.
# Until you find its soul, that kind doesn't show up in any level.

class NPCSouls(Toggle):
    """Every character has a soul: Hamm, Rex, Mr. Potato Head, Bo Peep, the race
    starters and everyone who wants their missing toys back.

    Until you find a character's soul they're nowhere to be found, in every
    level, so you can't talk to them, race them, shop with them or hand them
    anything. Woody's soul is filler (unless the goal asks for him, see Require
    Woody and/or Jessie Soul to Goal)."""
    display_name = "NPC Souls"


class MissingToySouls(Toggle):
    """Every level's missing toys have a soul: the Sheep, the Soldiers, the
    Worker Tikes and so on. Until you find it, that level's toys aren't there to
    pick up."""
    display_name = "Missing Toy Souls"


class EnemySouls(Toggle):
    """Every kind of enemy has a soul: Bouncing Zurg Robots, Propeller Zurg
    Robots, Zurg Cars, Snakes, Vultures and the rest. The Plane Boxes share one
    soul with the planes they launch.

    Until you find a kind's soul, none of them show up, in any level. That's
    nice and quiet, but you can't defeat them either, so the coins they drop wait
    for their soul. The Lawnmower and Hula Hoop souls are filler."""
    display_name = "Enemy Souls"


class LockSouls(Toggle):
    """The locks in Al's Toy Barn and Al's Penthouse have a soul. Until you find
    it, the locks aren't there to open, and neither is what's behind them."""
    display_name = "Lock Souls"


class MinibossSouls(Toggle):
    """Every miniboss has a soul: the Tin Robot, the Zurg Kite, the Jackhammer,
    the Clown Top, the Dinosaur, the Buzz Lightyear Buggy, Spider Gunro, the
    Gunslinger, Stinky Pete and the Blacksmith.

    Until you find a miniboss's soul it isn't there, and its fight won't start
    when you walk into its arena, so its Boss Token waits for its soul. Find the
    soul and the fight starts the next time you walk in (even mid-visit)."""
    display_name = "Miniboss Souls"


class BossSouls(Toggle):
    """Every boss has a soul: Slime Time, Bombs Away, Toy Barn Encounter and
    Zurg. Until you find a boss's soul you can still enter its level, but the
    fight never starts.

    Toy Barn Encounter's boss can't be beaten until the robots it calls in are
    defeated, so with Enemy Souls on it also needs their souls."""
    display_name = "Boss Souls"


class RequireFinalShowdownSouls(Toggle):
    """The Final Showdown fight waits for its soul(s).

    With Miniboss Souls on, that's all three: Stinky Pete, the Gunslinger and
    the Blacksmith, the same souls you need for their own Boss Tokens. With only
    Boss Souls on, it's one soul, "Soul of Stinky Pete", which brings all three.
    With neither on, this does nothing.

    Off: the Final Showdown starts as normal, with all three there, even if
    you're missing their souls.

    You can still enter the Final Showdown as soon as your goal lets you; until
    the souls are in, the fight just won't start. The level's name on the Level
    Select tells you how many souls you're still missing."""
    display_name = "Require Final Showdown Soul(s)"


class RequireWoodyJessieSouls(Choice):
    """The Final Showdown fight also waits for Woody's and/or Jessie's soul.

    Their souls are added to the pool for this even with NPC Souls off. With
    NPC Souls off, Jessie still shows up in Al's Penthouse as normal; her soul
    only matters for the Final Showdown.

    Off: neither. Woody's soul is filler (with NPC Souls on).
    Woody / Jessie / Both: the fight won't start until you have them. The
    level's name on the Level Select tells you how many souls you're still
    missing."""
    display_name = "Require Woody and/or Jessie Soul to Goal"
    option_off = 0
    option_woody = 1
    option_jessie = 2
    option_both = 3
    default = 0


# ============================================================
# DEBUG (3.1.2)
# ============================================================

class TurnDebugOff(Toggle):
    """Debug logging is ON by default. Turn this on to switch it off.

    While it's on, ts2.lua writes a plain text file called ts2_debug.txt in a
    ts2_debug folder next to ts2.lua (normally Archipelago\\data\\lua\\ts2_debug),
    which you can delete whenever you like. It's a running
    diary of your session: the script and BizHawk versions, connecting to the
    client, every level you enter and leave, items and traps arriving, death
    links, deaths, boss health during boss fights, the messages in the
    on-screen item feed, savestate loads, a short status line every 10 seconds,
    and any script error.

    If the game ever freezes in the middle of a level, it also notes the freeze
    and saves a snapshot of the game's memory as ts2_freeze_dump.bin in the same
    folder.

    None of this leaves your computer unless you send it. It records what the
    game was doing, plus the item feed messages, which include player names.
    If something goes wrong, like a crash, please send me ts2_debug.txt (and
    ts2_freeze_dump.bin if there is one) with your report. It's the best
    chance I have of finding the cause. Once the log passes 5 MB, it's renamed
    to ts2_debug.old.txt and a fresh one starts."""
    display_name = "Turn Debug Off"


# ============================================================
# PER GAME OPTIONS
# ============================================================



# ============================================================
# STAR COMMAND MISSIONS (3.0.0)
# ============================================================
# An extra goal on top of the normal one. Each category below can be switched
# on; it then draws "Pool" missions at random from the checks of that kind, and
# the goal needs "Required" of them done. Every mission done earns a Mission
# Star on top of the check's own item. The client's Missions tab lists yours,
# level by level.

def _mission_options(key: str, label: str, what: str, count: int, pool: int, req: int):
    on = type(f"{key.title().replace('_', '')}Missions", (Toggle,), {
        "__doc__": f"""Star Command Missions: {label}.

    Turns {what} into missions. The seed picks a pool of them at random (see
    {label} Mission Pool); completing one earns a Mission Star on top of its
    normal item, and the goal also needs {label} Missions Required of them.

    Ignored (except for which kinds can be drawn) when Combine Mission Pools is
    on.""",
        "display_name": f"{label} Missions",
    })
    size = type(f"{key.title().replace('_', '')}MissionPool", (Range,), {
        "__doc__": f"""How many {label} missions the seed picks, out of the {count} there are.""",
        "display_name": f"{label} Mission Pool",
        "range_start": 1, "range_end": count, "default": pool,
    })
    need = type(f"{key.title().replace('_', '')}MissionsRequired", (Range,), {
        "__doc__": f"""How many of your {label} missions the goal needs. Can't be more than
    the pool; a higher number is lowered to the pool size.""",
        "display_name": f"{label} Missions Required",
        "range_start": 1, "range_end": count, "default": req,
    })
    return on, size, need


RaceMissions, RaceMissionPool, RaceMissionsRequired = _mission_options(
    "race", "Race Token", "every level's Race Token", 10, 5, 3)
HammMissions, HammMissionPool, HammMissionsRequired = _mission_options(
    "hamm", "Hamm", "Hamm's 50 Coins Token in every level (with Shopsanity: the most "
    "expensive item in each Hamm's Shop, which then always IS the Mission Star; "
    "with Hamm Checks off there is nothing to draw)", 10, 5, 3)
BossMissions, BossMissionPool, BossMissionsRequired = _mission_options(
    "boss", "Boss Token", "every level's Boss Token", 10, 5, 3)
HiddenMissions, HiddenMissionPool, HiddenMissionsRequired = _mission_options(
    "hidden", "Hidden Token", "every level's Hidden (puzzle) Token", 10, 5, 3)
MissingToysMissions, MissingToysMissionPool, MissingToysMissionsRequired = _mission_options(
    "missing_toys", "Missing Toys", "every level's Missing Toys Token", 10, 5, 3)
PotatoHeadMissions, PotatoHeadMissionPool, PotatoHeadMissionsRequired = _mission_options(
    "potato_head", "Returning Parts", "giving Mr. Potato Head back each of his parts", 5, 3, 2)


class CombineMissionPools(Toggle):
    """Star Command Missions: one shared pool instead of one per category.

    The seed draws Combined Mission Pool missions from every category you
    switched on, and the goal needs Combined Missions Required of them in
    total, whatever kind they are. Each category's own Pool and Required are
    ignored."""
    display_name = "Combine Mission Pools"


class CombinedMissionPool(Range):
    """With Combine Mission Pools on: how many missions the seed picks, from all
    the categories switched on. Lowered to how many those categories have."""
    display_name = "Combined Mission Pool"
    range_start = 1
    range_end = 55
    default = 15


class CombinedMissionsRequired(Range):
    """With Combine Mission Pools on: how many Mission Stars the goal needs.
    Lowered to the pool size if higher."""
    display_name = "Combined Missions Required"
    range_start = 1
    range_end = 55
    default = 10


MISSION_OPTION_CLASSES = [
    RaceMissions, RaceMissionPool, RaceMissionsRequired,
    HammMissions, HammMissionPool, HammMissionsRequired,
    BossMissions, BossMissionPool, BossMissionsRequired,
    HiddenMissions, HiddenMissionPool, HiddenMissionsRequired,
    MissingToysMissions, MissingToysMissionPool, MissingToysMissionsRequired,
    PotatoHeadMissions, PotatoHeadMissionPool, PotatoHeadMissionsRequired,
    CombineMissionPools, CombinedMissionPool, CombinedMissionsRequired,
]


@dataclass
class ToyStory2Options(PerGameCommonOptions):
    # Item & Location (opt-in: not auto-added by AP, must be declared to work)
    start_inventory_from_pool:          StartInventoryPool
    # Game
    game_mode:                          GameMode
    skips:                              Skips
    missing_toy_bundle_size:            MissingToyBundleSize
    missing_toy_reward_hint:           MissingToyRewardHint
    potato_head_reward_hint:            PotatoHeadRewardHint
    # Pizza Planet Tokens
    pizza_planet_token_pool:            PizzaPlanetTokenPool
    # Open Mode
    starting_levels:                    StartingLevels
    omit_airport_infiltration:          OmitAirportInfiltration
    omit_elevator_hop:                  OmitElevatorHop
    goal_conditions:                    GoalConditions
    final_showdown_token_gate:          FinalShowdownTokenGate
    defeated_bosses_required:           DefeatedBossesRequired
    # Linear Mode
    bombs_away_token_gate:              BombsAwayTokenGate
    slime_time_token_gate:              SlimeTimeTokenGate
    toy_barn_encounter_token_gate:      ToyBarnEncounterTokenGate
    evil_emperor_zurg_token_gate:       EvilEmperorZurgTokenGate
    linear_final_showdown_token_gate:   LinearFinalShowdownTokenGate
    # Star Command Missions
    race_missions:                      RaceMissions
    race_mission_pool:                  RaceMissionPool
    race_missions_required:             RaceMissionsRequired
    hamm_missions:                      HammMissions
    hamm_mission_pool:                  HammMissionPool
    hamm_missions_required:             HammMissionsRequired
    boss_missions:                      BossMissions
    boss_mission_pool:                  BossMissionPool
    boss_missions_required:             BossMissionsRequired
    hidden_missions:                    HiddenMissions
    hidden_mission_pool:                HiddenMissionPool
    hidden_missions_required:           HiddenMissionsRequired
    missing_toys_missions:              MissingToysMissions
    missing_toys_mission_pool:          MissingToysMissionPool
    missing_toys_missions_required:     MissingToysMissionsRequired
    potato_head_missions:               PotatoHeadMissions
    potato_head_mission_pool:           PotatoHeadMissionPool
    potato_head_missions_required:      PotatoHeadMissionsRequired
    combine_mission_pools:              CombineMissionPools
    combined_mission_pool:              CombinedMissionPool
    combined_missions_required:         CombinedMissionsRequired
    # Sanity
    movesanity:                         Movesanity
    coinsanity:                         Coinsanity
    coinsanity_checks_bundle_size:      CoinsanityChecksBundleSize
    coinsanity_checks_all_coins:        CoinsanityChecksAllCoins
    coinsanity_received_bundle_size:    CoinsanityReceivedBundleSize
    coin_total_per_level:               CoinTotalPerLevel
    coin_total_random_min:              CoinTotalRandomMin
    coin_total_random_max:              CoinTotalRandomMax
    hamm_checks:                        HammChecks
    hamm_shop_items:                    HammShopItems
    hamm_shop_price_pressure:           HammShopPricePressure
    hamm_shop_price_spread:             HammShopPriceSpread
    hamm_shop_hints:                    HammShopHints
    lifesanity:                         Lifesanity
    batterysanity:                      Batterysanity
    green_laser_sanity:                 GreenLaserSanity
    rexsanity:                          Rexsanity
    hint_block_sanity:                  HintBlockSanity
    # Souls (3.4.0)
    npc_souls:                          NPCSouls
    missing_toy_souls:                  MissingToySouls
    enemy_souls:                        EnemySouls
    lock_souls:                         LockSouls
    miniboss_souls:                     MinibossSouls
    boss_souls:                         BossSouls
    require_final_showdown_souls:       RequireFinalShowdownSouls
    require_woody_jessie_souls:         RequireWoodyJessieSouls
    # Traps and Filler
    filler_replaced_with_traps:         FillerReplacedWithTraps
    cutscene_trap_weight:               CutsceneTrapWeight
    narrow_vision_trap_weight:          NarrowVisionTrapWeight
    damage_buzz_trap_weight:            DamageBuzzTrapWeight
    freeze_buzz_trap_weight:            FreezeBuzzTrapWeight
    invincible_enemies_trap_weight:     InvincibleEnemiesTrapWeight
    dizzy_buzz_trap_weight:             DizzyBuzzTrapWeight
    eject_buzz_trap_weight:             EjectBuzzTrapWeight
    no_time_to_lose_trap_weight:        NoTimeToLoseTrapWeight
    whoa_trap_weight:                   WhoaTrapWeight
    buzz_is_hearing_voices_trap_weight: BuzzIsHearingVoicesTrapWeight
    jump_scare_trap_weight:             JumpScareTrapWeight
    quieter_jump_scare:                 QuieterJumpScare
    one_life_filler_weight:             OneLifeFillerWeight
    extra_battery_filler_weight:        ExtraBatteryFillerWeight
    invincible_buzz_filler_weight:      InvincibleBuzzFillerWeight
    buzz_quip_filler_weight:            BuzzQuipFillerWeight
    determination_filler_weight:        DeterminationFillerWeight
    local_filler:                       LocalFiller
    # QOL
    skip_cutscenes:                     SkipCutscenes
    quick_loads:                        QuickLoads
    disc_launcher_fill_pockets:         DiscLauncherFillPockets
    remembered_shortcuts:               RememberedShortcuts
    on_screen_item_feed:                OnScreenItemFeed
    disable_falling_animation:          DisableFallingAnimation
    start_every_level_with_full_health: StartEveryLevelWithFullHealth
    never_game_over:                    NeverGameOver
    easier_battery_placement:           EasierBatteryPlacement
    # Music Randomizer
    music_randomizer_mode:              MusicRandomizerMode
    oops_all_bangers_song:              OopsAllBangersSong
    skip_song:                          SkipSong
    # Challenge (3.1.0)
    death_link:                         DeathLink
    progressive_battery_capacity:       ProgressiveBatteryCapacity
    extra_battery_capacity:             ExtraBatteryCapacity
    rechargeable_battery_capacity:      RechargeableBatteryCapacity
    lives_carry_more_weight:            LivesCarryMoreWeight
    lives_carry_more_weight_spares_death_links: LivesCarryMoreWeightSparesDeathLinks
    # Debug (3.1.2)
    turn_debug_off:                     TurnDebugOff


# ============================================================
# OPTION GROUPS (launcher GUI categories)
# ============================================================

ts2_option_groups = [
    OptionGroup("Game", [
        GameMode,
        Skips,
        MissingToyBundleSize,
        MissingToyRewardHint,
        PotatoHeadRewardHint,
    ]),
    OptionGroup("Pizza Planet Tokens", [
        PizzaPlanetTokenPool,
    ]),
    OptionGroup("Open Mode", [
        StartingLevels,
        OmitAirportInfiltration,
        OmitElevatorHop,
        GoalConditions,
        FinalShowdownTokenGate,
        DefeatedBossesRequired,
    ]),
    OptionGroup("Linear Mode", [
        BombsAwayTokenGate,
        SlimeTimeTokenGate,
        ToyBarnEncounterTokenGate,
        EvilEmperorZurgTokenGate,
        LinearFinalShowdownTokenGate,
    ]),
    OptionGroup("Star Command Missions", MISSION_OPTION_CLASSES),
    OptionGroup("Sanity", [
        Movesanity,
        Rexsanity,
        Lifesanity,
        Batterysanity,
        GreenLaserSanity,
        HintBlockSanity,
    ]),
    OptionGroup("Coinsanity", [
        Coinsanity,
        CoinsanityChecksBundleSize,
        CoinsanityChecksAllCoins,
        CoinsanityReceivedBundleSize,
        CoinTotalPerLevel,
        CoinTotalRandomMin,
        CoinTotalRandomMax,
        HammChecks,
        HammShopItems,
        HammShopPricePressure,
        HammShopPriceSpread,
        HammShopHints,
    ]),
    OptionGroup("Souls", [
        NPCSouls,
        MissingToySouls,
        EnemySouls,
        LockSouls,
        MinibossSouls,
        BossSouls,
        RequireFinalShowdownSouls,
        RequireWoodyJessieSouls,
    ]),
    OptionGroup("Traps", [
        FillerReplacedWithTraps,
        CutsceneTrapWeight,
        NarrowVisionTrapWeight,
        DamageBuzzTrapWeight,
        FreezeBuzzTrapWeight,
        InvincibleEnemiesTrapWeight,
        DizzyBuzzTrapWeight,
        EjectBuzzTrapWeight,
        NoTimeToLoseTrapWeight,
        WhoaTrapWeight,
        BuzzIsHearingVoicesTrapWeight,
        JumpScareTrapWeight,
        QuieterJumpScare,
    ]),
    OptionGroup("Filler", [
        OneLifeFillerWeight,
        ExtraBatteryFillerWeight,
        InvincibleBuzzFillerWeight,
        BuzzQuipFillerWeight,
        DeterminationFillerWeight,
        LocalFiller,
    ]),
    OptionGroup("QOL", [
        SkipCutscenes,
        QuickLoads,
        DisableFallingAnimation,
        DiscLauncherFillPockets,
        RememberedShortcuts,
        StartEveryLevelWithFullHealth,
        NeverGameOver,
        EasierBatteryPlacement,
        OnScreenItemFeed,
    ]),
    OptionGroup("Music Randomizer", [
        MusicRandomizerMode,
        OopsAllBangersSong,
        SkipSong,
    ]),
    OptionGroup("Challenge", [
        DeathLink,
        ProgressiveBatteryCapacity,
        ExtraBatteryCapacity,
        RechargeableBatteryCapacity,
        LivesCarryMoreWeight,
        LivesCarryMoreWeightSparesDeathLinks,
    ]),
    OptionGroup("Debug", [
        TurnDebugOff,
    ]),
]