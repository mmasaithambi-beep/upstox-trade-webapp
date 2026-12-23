"""Score headlines for NIFTY with a word list that knows what each move means.

"Crude falls" is good for India and "rupee falls" is bad, so a direction word is
always read together with its subject. Rules are fixed and readable: the same
headline always gets the same score, and `explain` shows why.

kind   recap   reports what the Indian market already did. This is price, not news.
       driver  something that may move the market: oil, RBI, Fed, FII flows, rupee...
       other   single stocks, gold, forex pairs, tips and price pages. Not used.
tone   from -1 (bad for NIFTY) to +1 (good); 0 is neutral or unclear.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

VERSION = "words-2"


def _words(text: str) -> str:
    return r"\b(?:" + "|".join(text.split()).replace("_", r"[\s-]+") + r")\b"


UP = _words(
    "rise rises rose rising gain gains gained gaining climb climbs climbed climbing jump jumps "
    "jumped jumping surge surges surged surging soar soars soared soaring rally rallies rallied "
    "rallying rebound rebounds rebounded recover recovers recovered higher up advance advances "
    "advanced strengthen strengthens strengthened spike spikes spiked accelerate accelerates "
    "hot hotter upgrade upgrades upgraded firm firms expands expand improves improve hardens"
)
DOWN = _words(
    "fall falls fell falling fallen drop drops dropped dropping slip slips slipped slipping "
    "decline declines declined declining tumble tumbles tumbled plunge plunges plunged crash "
    "crashes crashed sink sinks sank slide slides slid sliding lower down ease eases eased easing "
    "cool cools cooled cooling slow slows slowed slowing slump slumps slumped shed sheds weaken "
    "weakens weakened weaker soften softens softened retreat retreats retreated plummets dip dips "
    "dipped lose loses lost contracts contract shrinks downgrade downgrades downgraded"
)

INDIA_MARKET = (
    r"\b(?:nifty|sensex|dalal street|gift nifty|bank nifty"
    r"|ind(?:ia|ian)(?:n)? (?:stock |share |equity )?(?:markets?|shares|stocks|equities)"
    r"|(?:stock|share) markets?|closing bell|opening bell|equit(?:y|ies)|markets)\b"
)
# What a rise in each subject means for NIFTY.
DRIVERS: dict[str, tuple[str, int]] = {
    "oil": (r"\b(?:crude|brent|wti|oil)\b", -1),
    "inflation": (r"\b(?:inflation|cpi|wpi|pce)\b", -1),
    "yields": (r"\b(?:yields?)\b", -1),
    "dollar": (r"\b(?:us dollar|dollar index|dxy|greenback)\b", -1),
    "volatility": (r"\b(?:vix|volatility)\b", -1),
    "deficit": (r"\b(?:deficit|unemployment|tariffs?)\b", -1),
    "rupee": (r"\brupee\b", +1),
    "growth": (r"\b(?:gdp|growth|gst collections?|pmi|industrial output|iip|exports)\b", +1),
    "flows": (r"\b(?:fiis?|fpis?|foreign (?:investors?|inflows?|outflows?|funds?))\b", +1),
    "us_markets": (r"\b(?:wall street|dow(?: jones)?|nasdaq|s&p 500|asian markets|global markets)\b", +1),
    "policy": (r"\b(?:rbi|repo|mpc|monetary policy|rate (?:hikes?|cuts?)|budget|sebi)\b", 0),
    "fed": (r"\b(?:fed|federal reserve|fomc)\b", 0),
    "geopolitics": (r"\b(?:war|ceasefire|sanctions|missile|west asia|middle east|border tension)\b", 0),
}
# Phrases whose meaning does not depend on a separate direction word. They are matched
# first and removed, so "erases losses" is not also read as "losses".
PHRASES: tuple[tuple[str, str, int], ...] = (
    ("losses end", r"\b(?:eras\w+|recoup\w*|par(?:e|es|ed)|trim\w*|snap\w*|halt\w*|end\w*)\b[^,;:]{0,25}"
     r"\b(?:loss(?:es)?|slide|losing (?:streak|run)|fall|decline)\b", +1),
    ("gains end", r"\b(?:eras\w+|par(?:e|es|ed)|trim\w*|give\w* up|surrender\w*|snap\w*)\b[^,;:]{0,25}"
     r"\b(?:gains?|rally|winning (?:streak|run)|advance)\b", -1),
    ("losses extend", r"\bextend\w*\b[^,;:]{0,20}\b(?:loss(?:es)?|fall|decline|slide|losing streak)\b", -1),
    ("gains extend", r"\bextend\w*\b[^,;:]{0,20}\b(?:gains?|rally|advance|winning streak)\b", +1),
    ("rate hike", r"\b(?:rate[\s-]+hikes?|hikes? (?:repo|rates?|interest)|raises? (?:repo|rates?|interest)"
     r"|(?:fed|rbi|repo)\b[^,;:]{0,15}\b(?:hikes?|raises?|raising|increase[sd]?)|rate[\s-]+rises?)\b", -1),
    ("rate cut", r"\b(?:rate[\s-]+cuts?|cuts? (?:repo|rates?|interest)|lowers? (?:repo|rates?|interest))\b", +1),
    ("dovish", r"\b(?:less hawkish|dovish)\b", +1),
    ("hawkish", r"\bhawkish\b", -1),
    ("foreign selling", r"\b(?:fiis?|fpis?|foreign\w*)\b[^,;:]{0,25}\b(?:sell\w*|sold|outflows?|exit\w*|pull\w* out|offload\w*)\b", -1),
    ("foreign buying", r"\b(?:fiis?|fpis?|foreign\w*)\b[^,;:]{0,25}\b(?:buy\w*|bought|inflows?|pump\w*|return\w*)\b", +1),
    ("sticky inflation", r"\b(?:inflation|pce|cpi)\b[^,;:]{0,30}\b(?:\w+[\s-]+(?:month|week|year)|record) highs?\b", -1),
    ("good open", r"\b(?:positive|strong|firm|gap[\s-]up) (?:start|open(?:ing)?)\b", +1),
    ("weak open", r"\b(?:negative|weak|soft|gap[\s-]down) (?:start|open(?:ing)?)\b", -1),
    ("record high", r"\b(?:record|all[\s-]+time|fresh|lifetime) (?:closing )?highs?\b", +1),
    ("multi-month low", r"\b(?:record|\w+[\s-]+(?:month|week|year)) lows?\b", -1),
    ("easing tension", r"\b(?:ceasefire|peace (?:deal|talks)|truce|trade deal)\b", +1),
    ("turmoil", r"\b(?:recession|crisis|turmoil|bloodbath|sell[\s-]?off|panic|war|strikes? on|escalat\w+)\b", -1),
    ("losses", r"\b(?:loss(?:es)?|in (?:the )?red)\b", -1),
    ("positive mood", r"\b(?:in (?:the )?green|comeback|bull run|upbeat|optimism|resilient|brightest)\b", +1),
)
NOT_NEWS = (
    r"share price\b(?!.*\b(?:rise|fall|jump|surge|crash)\w*)|\blive (?:nse|updates?)\b|price & chart"
    r"|\bstock price\b|\bholidays?\b|\bto watch\b|\bstocks? (?:to buy|picks?|ideas?)\b"
    r"|\bin the indian stock market\b|\boption premium\b|\btrading guide\b|\btrade setup\b|\bprediction\b|\bkey levels?\b|\bbuy or sell\b|\bipo\b"
)
OTHER_ASSETS = r"\b(?:gold|silver|bitcoin|crypto|euro|yen|sterling|rupiah|xau|forex|petrol|diesel)\b"
NEGATION = r"\b(?:not|never|fails? to|unlikely to|no longer|\w+n't)(?:\s+\w+)?\s*$"
QUESTION = r"^(?:why|what|how|will|should|can|is|are)\b"
# Causes and contrasts start a new statement: "Sensex falls / as oil climbs".
CLAUSES = r"[;:,|]|\b(?:as|while|despite|but|after|amid|on|even as|and)\b"


@dataclass(frozen=True)
class Tone:
    kind: str
    tone: float
    why: tuple[str, ...]


def _subject(text: str, start: int, end: int) -> tuple[str, int] | None:
    """What a direction word at text[start:end] is about: the nearest subject before it,
    or, failing that, one within two words after it ("rising crude")."""
    subjects = [(name, pattern, meaning) for name, (pattern, meaning) in DRIVERS.items() if meaning]
    subjects.append(("market", INDIA_MARKET, +1))
    before = [(m.end(), name, meaning) for name, pattern, meaning in subjects
              for m in re.finditer(pattern, text[:start])]
    if before:
        return max(before)[1:]
    after = re.match(r"(?:\W+\w+){0,3}", text[end:]).group()
    found = [(m.start(), name, meaning) for name, pattern, meaning in subjects
             for m in re.finditer(pattern, after)]
    return min(found)[1:] if found else None


def _statements(text: str) -> list[tuple[str, int]]:
    """Every (reason, +1/-1) found in one clause."""
    found = {}
    for name, pattern, sign in PHRASES:
        text, n = re.subn(pattern, " ", text)
        if n:
            found[name] = sign
    for m in re.finditer(f"(?P<up>{UP})|{DOWN}", text):
        subject = _subject(text, m.start(), m.end())
        if subject:
            sign = (1 if m["up"] else -1) * subject[1]
            negated = re.search(NEGATION, text[:m.start()])
            found[f"{subject[0]} {'not ' if negated else ''}{m.group()}"] = -sign if negated else sign
    return list(found.items())


def explain(title: str) -> Tone:
    text = title.lower().replace("’", "'")
    latin = len(re.findall(r"[a-z]", text))
    if latin < 0.5 * max(1, len(re.findall(r"\w", text))) or re.search(NOT_NEWS, text):
        return Tone("other", 0.0, ())
    market = re.search(INDIA_MARKET, text)
    index_named = re.search(r"\b(?:nifty|sensex|indian (?:shares|stocks|equities|markets?)|equities)\b", text)
    drivers = [name for name, (pattern, _) in DRIVERS.items() if re.search(pattern, text)]
    if not index_named and (re.search(OTHER_ASSETS, text) or not (drivers or market)):
        return Tone("other", 0.0, ())
    if not index_named and not drivers and re.search(r"\b(?:shares|stock)\b", text) and \
            not re.search(r"\bmarkets?\b", text):
        return Tone("other", 0.0, ())

    foreign = re.search(r"\b(?:us|u\.s\.|wall street|dow|nasdaq|asian|global)\b", text)
    # "Stock markets decline on crude" is price news even though it names a driver.
    moved = not foreign and any(
        s[0].startswith("market ") for c in re.split(CLAUSES, text) for s in _statements(c))
    kind = "recap" if index_named or moved or not drivers else "driver"
    # A question states nothing. Drop it, and score whatever was stated before it.
    if text.rstrip().endswith("?"):
        text = re.sub(r"(?:^|[;:,|.])[^;:,|.]*\?\s*$", "", text.rstrip())
    if not text or re.search(QUESTION, text):
        return Tone(kind, 0.0, ("question",))
    found = [s for clause in re.split(CLAUSES, text) for s in _statements(clause)]
    if kind == "recap":
        # The market's own move decides; its causes are explanation, not extra evidence.
        own = [s for s in found if s[0].startswith("market ")]
        found = own or found
    tone = sum(sign for _, sign in found) / len(found) if found else 0.0
    return Tone(kind, round(tone, 3), tuple(f"{name} ({sign:+d})" for name, sign in found))
