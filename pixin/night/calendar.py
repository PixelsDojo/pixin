"""The weekly content calendar (confirmed by the owner): about 2 posts a day, 7 days a week: one daily Pixels post (tip or news) plus one
themed slot. Extras (AMA thread, news, events, the monthly giveaway reminder) come ON TOP and never replace a slot."""
import datetime
import os

try:
    from zoneinfo import ZoneInfo
    SAST = ZoneInfo("Africa/Johannesburg")
except Exception:                                   # no timezone database in this image: SAST is a fixed +2 hours, no daylight saving
    SAST = datetime.timezone(datetime.timedelta(hours=2), "SAST")

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

# themed slot per weekday: (slot name, what it is, the on-site page it links to when it is a promo)
THEMED = {
    0: ("companion_promo", "Companion promo (weekly)", "https://www.pixelsdojo.xyz/companion"),
    1: ("wiki_article_1", "Wiki article #1 + social share", None),
    2: ("creator_spotlight", "Creator spotlight: the best creator post of the week, added to Dojo Picks + shared", None),
    3: ("nft_promo", "NFT printing promo (weekly)", "https://www.pixelsdojo.xyz/merch"),
    4: ("wiki_article_2", "Wiki article #2 + social share", None),
    5: ("hints_or_board", "Hints and tips (recycled wiki) or community board requests round-up", None),
    6: ("week_ahead", "Week ahead: upcoming events + what's new", None),
}


def now_sast(now=None):
    return (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(SAST)


def day_str(d):
    return d.strftime("%Y-%m-%d")


BEGINNER_EVERY_WEEKS = int(os.environ.get("PIXIN_BEGINNER_TIP_EVERY_WEEKS", "2") or 2)         # 1 = every Saturday, 2 = every other Saturday
COMMUNITY_EVERY = int(os.environ.get("PIXIN_COMMUNITY_EVERY", "2") or 2)                       # of the Saturdays that are NOT beginner-tip Saturdays: 1 = every one is a community round-up, 2 = every other one (hints in between)
ANCHOR = datetime.date(2026, 11, 28)                                                           # the first beginner-tip Saturday; every count of Saturdays starts here (an ISO week number breaks at the 53-week year 2026)
COMMUNITY_PAGE = "https://www.pixelsdojo.xyz/community-requests"


def saturday_index(date):
    """Whole weeks since the anchor Saturday (negative before it)."""
    return (date - ANCHOR).days // 7


def _rotation():
    """(beginner every N weeks, community every N). The behaviour file when it is valid, otherwise the repo settings."""
    try:
        from . import behaviour
        got = behaviour.saturday()
    except Exception:
        got = None
    if not got:
        return max(1, BEGINNER_EVERY_WEEKS), max(1, COMMUNITY_EVERY)
    return max(1, got["beginner_every_weeks"]), max(1, got["community_every"])


def _themed_map():
    try:
        from . import behaviour
        got = behaviour.themed()
    except Exception:
        got = None
    return got or THEMED


def beginner_week(date):
    """Is this Saturday a beginner-tip Saturday? (every BEGINNER_EVERY_WEEKS weeks, counted from the anchor 28 Nov 2026)"""
    every, _community = _rotation()
    return date.weekday() == 5 and saturday_index(date) % every == 0


def community_saturday(date):
    """Is this Saturday a community requests round-up? Of the Saturdays that are not beginner-tip Saturdays, every COMMUNITY_EVERY-th one, starting with the first (5 Dec 2026).
    Never before the anchor, and never on another day: the community hub is not called on any other day."""
    if isinstance(date, str):
        date = datetime.date.fromisoformat(date)
    w = saturday_index(date)
    every, community_every = _rotation()
    if date.weekday() != 5 or w < 0 or (date.weekday() == 5 and w % every == 0):
        return False
    free = w - (w // every + 1)                                          # how many non-beginner Saturdays came before this one
    return free % community_every == 0


def slots_for(date):
    """The two regular slots of a day. date: a datetime.date or a 'YYYY-MM-DD' string. On a beginner-tip Saturday the themed slot is the Beginner tip
    (instead of the hints / community board round-up); on a community round-up Saturday it is the community requests round-up (instead of the hints); everything else is
    for mid to advanced players."""
    if isinstance(date, str):
        date = datetime.date.fromisoformat(date)
    wd = date.weekday()
    name, label, link = _themed_map()[wd]
    if beginner_week(date):
        name, label, link = "beginner_tip", "Beginner tip (for players who are new; instead of the hints round-up)", None
    elif community_saturday(date):
        name, label, link = "community_roundup", "Community requests round-up (what players ask for most; instead of the hints post this Saturday)", COMMUNITY_PAGE
    return [
        {"slot": "daily", "label": "Daily Pixels post (tip or news)", "link": None, "weekday": DAYS[wd]},
        {"slot": name, "label": label, "link": link, "weekday": DAYS[wd]},
    ]


def pretty(date):
    if isinstance(date, str):
        date = datetime.date.fromisoformat(date)
    return "%s %d %s" % (DAYS[date.weekday()], date.day, date.strftime("%b"))
