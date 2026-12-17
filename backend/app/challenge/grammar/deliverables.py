"""Deliverables in brand messages: platform formats, quantities and platforms with no rate line."""

import re

from .common import NEGATION_BEFORE, first_match
from .coverage import unconsumed
from .numbers import spoken_numbers

DELIVERABLES = {
    "instagram_reel": "Instagram Reel",
    "instagram_story": "Instagram Story",
    "stories_set_of_three": "Stories set of three",
    "tiktok_video": "TikTok video",
    "youtube_integration": "YouTube integration",
    "youtube_dedicated_video": "dedicated YouTube video",
    "youtube_short": "YouTube Short",
    "twitch_mention": "Twitch mention",
    # Content made for the brand's own channels. No creator sells it as a format yet: naming it
    # gets the format menu, never a silence or a quote for something else.
    "ugc_video": "UGC video",
}
DELIVERABLE_LABELS_ES = {
    "instagram_reel": "Reel de Instagram",
    "instagram_story": "historia de Instagram",
    "stories_set_of_three": "set de 3 historias",
    "tiktok_video": "video de TikTok",
    "youtube_integration": "integración en YouTube",
    "youtube_dedicated_video": "video dedicado de YouTube",
    "youtube_short": "Short de YouTube",
    "twitch_mention": "mención en Twitch",
    "ugc_video": "video UGC",
}
LINE_PATTERNS = {
    # "2 reals": a common misspelling of the plural.
    "instagram_reel": r"(?:(?:instagram|IG)\s+)?(?:reels?|reals)",
    "instagram_story": (
        r"(?:(?:(?:individual|standalone)\s+)?(?:"
        r"(?:Instagram|IG)\s+stor(?:y|ies|ys)(?:\s+frames?)?|story\s+frames?|stor(?:ies|ys))"
        r"|historias?(?:\s+individuales?)?(?:\s+de\s+Instagram)?)"
    ),
    "stories_set_of_three": (
        r"(?:sets? of (?:three|3|tres) (?:(?:instagram|IG) )?(?:stor(?:ies|ys)|historias)"
        r"|(?:three|3|tres) (?:(?:instagram|IG) )?(?:stor(?:ies|ys)|story frames|historias)(?: de instagram)?"
        r"(?!\s+(?:individuales?|frames?)\b)"
        r"|story sets?|sets? de (?:3|tres) historias(?: de Instagram)?|sets? of (?:(?:instagram|IG) )?stor(?:ies|ys)|sets? de historias)"
    ),
    "tiktok_video": r"(?:tiktok videos?|tiktoks|videos? (?:de|en) tiktok)",
    "youtube_integration": (
        r"(?:youtube (?:video )?integrations?|integrated youtube (?:segment|mention)s?"
        r"|integrations? (?:in|into|on) (?:a |an |one |one of (?:your|his|her|their) |your |his |her |their |the )?youtube videos?"
        r"|integraci[oó]n(?:es)? (?:en|de) youtube"
        r"|integraci[oó]n(?:es)? (?:en|dentro de) (?:un |el |tu |su |uno de sus |uno de tus )?v[ií]deos? (?:de|en) youtube)"
    ),
    "youtube_dedicated_video": (
        r"(?:dedicated (?:youtube )?videos?|full (?:youtube )?review videos?"
        r"|videos? dedicados?(?: (?:de|en|a) youtube)?)"
    ),
    "youtube_short": r"(?:youtube shorts?|YT shorts?|shorts? (?:de|en) youtube)",
    "twitch_mention": r"(?:twitch (?:stream )?mentions?|twitch shout-?outs?|menci[oó]n(?:es)? (?:en|de) twitch)",
    "ugc_video": (
        r"(?:ugc(?: content)?(?: videos?)?|user[- ]generated (?:content|videos?)|videos? ugc"
        r"|contenido ugc)"
    ),
}
QUANTITY = {
    "a": 1,
    "an": 1,
    "one": 1,
    "uno": 1,
    "un": 1,
    "una": 1,
    "another": 1,
    "otro": 1,
    "otra": 1,
    "two": 2,
    "both": 2,
    "dos": 2,
    "ambos": 2,
    "ambas": 2,
    "three": 3,
    "tres": 3,
    "four": 4,
    "cuatro": 4,
    "five": 5,
    "cinco": 5,
    "six": 6,
    "seis": 6,
    "seven": 7,
    "siete": 7,
    "eight": 8,
    "ocho": 8,
    "nine": 9,
    "nueve": 9,
    "ten": 10,
    "diez": 10,
    # "A couple of Shorts" is two, as the number reader and the model's reading take it.
    "a couple of": 2,
    "couple of": 2,
    "un par de": 2,
}


def unmatched_platform(source, platform):
    for mention in re.finditer(rf"\b{platform}s?\b", source, re.IGNORECASE):
        before = source[max(0, mention.start() - 40) : mention.start()]
        if (
            not first_match(NEGATION_BEFORE, before)
            and not first_match(r"\b(?:no|not|without|sin|skip|drop|remove)\s+(?:the\s+|a\s+)?$", before)
            and not first_match(
                # "can it also be cross-posted to TikTok?" reuses a deliverable; it is not a new line.
                r"\b(?:cross[- ]?post(?:ed|ing)?|repost(?:ed|ing)?|shared?|publicad[oa]s?|compartid[oa]s?)"
                r"(?:\s+(?:it|them|that|this))?\s+(?:to|on|en|a)\s+(?:the\s+)?$",
                before,
            )
            # "120 days paid usage on Meta and TikTok": the platform is where ads run.
            and not first_match(
                r"\b(?:paid usage|paid media|paid ads?|ads?|whitelist\w*|pauta|uso pago|boost\w*|usage)\b"
                r"[^.!?]{0,40}\b(?:on|en|in|across|via|for|para)\s+(?:\w+\s*(?:and|y|&|,|/)\s*)?$",
                before,
            )
        ):
            return True
    return False


VAGUE_QUANTITY = (
    r"\b(?:a few|few|some|several|multiple|a bunch of|a handful of"
    r"|unos|unas|algunos|algunas|varios|varias)\s+(?:(?:instagram|IG|tiktok|youtube)\s+)?"
    r"(?:reels|stor(?:ies|ys)|historias|videos|tiktoks|shorts|posts|integrations|integraciones)\b"
)

QUANTITY_PATTERN = rf"(?:{'|'.join(QUANTITY)}|[0-9]+)"
QUANTITY_SEPARATOR = r"(?:\s*[x×]\s*|\s+)"
# Match bundles first so "three Instagram Stories" produces one rate-card line.
MATCH_ORDER = (
    "stories_set_of_three",
    *(code for code in LINE_PATTERNS if code != "stories_set_of_three"),
)
_AMBIGUOUS_COUNT = (
    rf"(?:\b{QUANTITY_PATTERN}\s*(?:[-–—/]|\b(?:to|or|o|a)\b)\s*"
    rf"|\b(?:between|entre)\s+{QUANTITY_PATTERN}\s+(?:and|y)\s*"
    r"|[0-9][.,]|(?<!\w)[-−])$"
)
_ALTERNATIVE = re.compile(r"\s*,?\s*(?:or(?:\s+(?:even|else))?|o(?:\s+bien)?|/)\s*", re.IGNORECASE)
_TRAILING_ALTERNATIVE_COUNT = re.compile(
    rf"\s*,?\s*(?:or|o|/)\s*(?P<count>{QUANTITY_PATTERN})(?=\s*(?:$|[.!?;,]|(?:in|on|for|en|el|para)\b))",
    re.IGNORECASE,
)
_BARE_STORIES = re.compile(r"(?:stor(?:ies|ys)|historias?)", re.IGNORECASE)
_PLURAL_STORIES = re.compile(r"\b(?:stor(?:ies|ys)|historias|frames)\b", re.IGNORECASE)
_BARE_SHORTS = re.compile(
    rf"\b(?P<quantity>[0-9]{{1,2}}|{'|'.join(word for word in QUANTITY if word not in {'a', 'an', 'another', 'otro', 'otra'})})"
    r"\s+(?P<label>shorts?)\b(?!\s+(?:videos?|clips?|films?|stor(?:y|ies)|time|term|period|notice|break|list|pants|sleeves?)\b)",
    re.IGNORECASE,
)
_BARE_INTEGRATION = re.compile(
    rf"\b(?:(?P<quantity>{QUANTITY_PATTERN}){QUANTITY_SEPARATOR})?(?:(?:la|the)\s+)?"
    r"(?P<label>integraci[oó]n|integration)\b"
    r"(?!\s+(?:de|en|of|in|on|con|with)\s+(?:instagram|ig|tiktok|twitch|podcast))",
    re.IGNORECASE,
)
_UNSUPPORTED_FORMAT = (
    rf"\b{QUANTITY_PATTERN}{QUANTITY_SEPARATOR}(?:Instagram|IG)\s+(?:posts?|carousels?)\b"
)


_ITEM_CONNECTOR = re.compile(r"[\s,;]*(?:\b(?:and|n|plus|y|e)\b|&|\+)?[\s,;]*", re.IGNORECASE)
_COUNTED_WORD = re.compile(
    rf"\b(?:{'|'.join(QUANTITY)}|[0-9]{{1,2}})\s+([^\W\d_]{{3,}})\b", re.IGNORECASE
)
# Words a count can be followed by in a brief that are not deliverables.
_NOT_ITEMS = (
    r"(?:days?|d[ií]as|weeks?|semanas?|months?|mes(?:es)?|years?|a[nñ]os?|k|usd|dollars?|d[oó]lares"
    r"|times?|veces|rounds?|rondas?|revisions?|revisiones|hours?|horas|minutes?|minutos|seconds?"
    r"|segundos|mins?|secs?|percent|por|of|de|people|personas|followers|seguidores|views|vistas"
    r"|feb\w*|jan\w*|mar\w*|apr\w*|may|jun\w*|jul\w*|aug\w*|sep\w*|oct\w*|nov\w*|dec\w*"
    r"|ene\w*|abr\w*|ago\w*|dic\w*|st|nd|rd|th)"
)


def unread_items(source: str) -> list[str]:
    """Counted words listed next to a deliverable that the grammar cannot place.

    "2 reals n 3 storys" read as the Stories alone would quote part of the brief as if it were
    all of it: an item next to a known one, with a count, is never dropped silently (audit
    plan 3.3, U4).
    """
    known = [
        match.span()
        for code in MATCH_ORDER
        for match in re.finditer(
            rf"\b(?:{QUANTITY_PATTERN}{QUANTITY_SEPARATOR})?(?:{LINE_PATTERNS[code]})\b",
            source,
            re.IGNORECASE,
        )
    ]
    unread = []
    for match in _COUNTED_WORD.finditer(source):
        if re.fullmatch(_NOT_ITEMS, match[1], re.IGNORECASE):
            continue
        if any(start < match.end() and match.start() < end for start, end in known):
            continue
        # The item as written, up to the next separator: "a TikTok", "one YouTube Short".
        item = re.split(r"[,;.!?&+]|\s(?:and|n|plus|y|e|for|on|in|para|en)\s", source[match.start() :])[
            0
        ]
        if detect_deliverables(item)[0]:
            continue
        # Listed: only a separator ("and", ",", "n", "&") between it and a known item.
        listed = any(
            (end <= match.start() and _ITEM_CONNECTOR.fullmatch(source[end : match.start()]))
            or (match.end() <= start and _ITEM_CONNECTOR.fullmatch(source[match.end() : start]))
            for start, end in known
        )
        if listed:
            unread.append(match.group(0))
    return unread


def detect_deliverables(source, *, shorthand=False, ambiguous_formats: set[str] | None = None):
    matches = []
    for code in MATCH_ORDER:
        pattern = LINE_PATTERNS[code]
        if shorthand and code == "instagram_story":
            pattern = rf"(?:{pattern}|story)"
        for match in re.finditer(
            rf"\b(?:(?P<quantity>{QUANTITY_PATTERN}){QUANTITY_SEPARATOR})?(?P<label>{pattern})\b",
            source,
            re.IGNORECASE,
        ):
            before = source[: match.start()]
            if first_match(r"\b(?:no|without|sin)\s*$", before):
                continue
            if (
                code == "youtube_short"
                and not match["quantity"]
                and re.search(r"\bshorts\b", match["label"], re.IGNORECASE)
            ):
                return [], match.group(0)
            if code == "instagram_story":
                if any(
                    other == "stories_set_of_three"
                    and match.start() < bundle.end()
                    and bundle.start() < match.end()
                    for other, bundle in matches
                ):
                    continue
                if not match["quantity"]:
                    if _BARE_STORIES.fullmatch(match["label"]) and not (
                        shorthand and match["label"].casefold() == "historia"
                    ):
                        continue
                    if _PLURAL_STORIES.search(match["label"]):
                        if shorthand:
                            continue
                        return [], match.group(0)
            matches.append((code, match))

    if not any(code == "tiktok_video" for code, _ in matches):
        bare = first_match(
            rf"\b(?P<quantity>{QUANTITY_PATTERN}){QUANTITY_SEPARATOR}tiktoks?\b"
            r"(?!\s+(?:account|channel|shop|page|profile|ads?|live)\b)",
            source,
        )
        if not bare:
            # "Reel + TikTok", "a Reel and a TikTok": a bare platform listed next to a format.
            bare = first_match(
                r"(?:(?<=[+&])|\b(?:and|y|plus|m[aá]s)\s+)\s*(?:(?:a|one|un|una|the|el)\s+)?(?P<quantity>)tiktoks?\b"
                r"(?!\s+(?:account|channel|shop|page|profile|ads?|live)\b)"
                r"|\btiktoks?(?P<q2>)\s*(?:[+&]|\b(?:and|y|plus)\b)\s*(?:(?:a|one|un|una|[0-9]+)\s+)?(?:(?:instagram|ig)\s+)?(?:reels?|stories|historias|youtube)",
                source,
            )
            if bare and unmatched_platform(source, "tiktok") is False:
                bare = None
            # "split between Instagram and TikTok" names platforms, not a second format: the
            # word before the "and"/"+" must be a format.
            if (
                bare
                and bare.group("q2") is None
                and not re.search(
                    r"\b(?:reels?|stor(?:y|ies|ys)|historias?|shorts?|videos?|integra(?:tion|ción|cion)s?|posts?)"
                    r"\s*(?:\([^)]*\)\s*)?[,+&]?\s*(?:and|y|plus|m[aá]s)?\s*(?:(?:a|one|un|una|the|el)\s+)?$",
                    source[: bare.start()][-60:],
                    re.IGNORECASE,
                )
            ):
                bare = None
        if bare:
            matches.append(("tiktok_video", bare))
        elif matches and unmatched_platform(source, "tiktok"):
            # A named platform with no rate line needs clarification.
            return [], source

    if not any(code == "youtube_short" for code, _ in matches):
        # "3 shorts", "dos shorts": a counted bare "shorts" can only be the YouTube format. A
        # bare count is required, so "we sell shorts" or "a short video" is never a deliverable.
        for bare in re.finditer(_BARE_SHORTS, source):
            if not first_match(r"\b(?:no|not|without|sin)\s*$", source[: bare.start()]):
                matches.append(("youtube_short", bare))

    if any(code == "youtube_short" for code, _ in matches) and not any(
        code == "youtube_integration" for code, _ in matches
    ):
        # "integración + 2 Shorts", "an integration and two Shorts": next to YouTube Shorts, a
        # bare integration is the YouTube one.
        for bare in re.finditer(_BARE_INTEGRATION, source):
            if not first_match(r"\b(?:no|not|without|sin)\s*$", source[: bare.start()]):
                matches.append(("youtube_integration", bare))
                break

    if not any(code.startswith("youtube_") for code, _ in matches):
        # "a YouTube video", "YT video", "un video de YouTube": a whole video about the brand.
        # Integrations, Shorts and "dedicated" are matched above, so this is the plain reading.
        generic = first_match(
            rf"(?:\b(?P<quantity>{QUANTITY_PATTERN}){QUANTITY_SEPARATOR}|\b|(?<=\ba))"
            r"(?:(?:youtube|yt) videos?|v[ií]deos? (?:de|en|para) (?:youtube|yt))\b",
            source,
        )
        if generic and not first_match(r"\b(?:no|not|without|sin)\s*$", source[: generic.start()]):
            count = (generic["quantity"] or "one").casefold()
            if (int(count) if count.isdigit() and len(count) <= 4 else QUANTITY.get(count, 0)) != 1:
                return [], generic.group(0)
            matches.append(("youtube_dedicated_video", generic))

    unsupported = first_match(_UNSUPPORTED_FORMAT, source)
    if unsupported and not first_match(r"\b(?:no|without|sin)\s*$", source[: unsupported.start()]):
        return [], unsupported.group(0)

    spans = [match.span() for _, match in matches]
    for token in unconsumed(source, spans, _TRAILING_ALTERNATIVE_COUNT):
        if any(token.start() >= end and not source[end : token.start()].strip() for _, end in spans):
            if ambiguous_formats is not None:
                ambiguous_formats.update(code for code, _ in matches)
            return [], source

    quantities = {}
    end = 0
    for code, match in sorted(matches, key=lambda item: item[1].start()):
        before = source[: match.start()]
        # "the one-Reel price": a count joined to the item by a hyphen describes it, not a range.
        compound = not match["quantity"] and re.search(rf"\b{QUANTITY_PATTERN}-$", before, re.IGNORECASE)
        if (first_match(_AMBIGUOUS_COUNT, before) and not compound) or _ALTERNATIVE.fullmatch(
            source[end : match.start()]
        ):
            if ambiguous_formats is not None:
                ambiguous_formats.update(line for line, _ in matches)
            return [], source
        end = match.end()
        token = (match["quantity"] or "one").casefold()
        count = int(token) if token.isdigit() and len(token) <= 4 else QUANTITY.get(token, 0)
        if not 1 <= count <= 20:
            return [], match.group(0)
        previous = quantities.get(code)
        # An unnumbered reference can repeat a deliverable without changing its count.
        explicit = match["quantity"] is not None or code == "stories_set_of_three"
        if previous and explicit and previous[1] and count != previous[0]:
            return [], source
        if previous is None or explicit:
            quantities[code] = (count, explicit)

    lines = [
        {"code": code, "quantity": quantities[code][0]} for code in LINE_PATTERNS if code in quantities
    ]
    if len(matches) == 1:
        return lines, matches[0][1].group(0)
    return lines, source if matches else ""


def alternative_formats(source: str) -> set[str]:
    """Do not let a partial model span resolve an explicit choice in the source."""
    choices: set[str] = set()
    detect_deliverables(source, ambiguous_formats=choices)
    return choices


def count_answer(text: str) -> int | None:
    """Corroborate a model-selected count when the format was established earlier."""
    words = spoken_numbers(text.casefold().strip(" .!")).split()
    numbers = [word for word in words if word.isdecimal()]
    if (
        len(numbers) != 1
        or len(numbers[0]) > 2
        or set(words) - {numbers[0], "only", "just", "solo", "sólo", "solamente"}
    ):
        return None
    return int(numbers[0])
