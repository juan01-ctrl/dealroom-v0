"""Content languages: what a brand names, as a code that can be compared with a creator's list.

The model reports the language the brand asked for as an ISO 639-1 code with the words it came
from. Code re-reads those words: the language they name wins over the code the model picked, and
a language the creator doesn't make content in becomes a stated reason, never a silent drop.
"""

import re

# The languages content is priced in. A creator's own list is a subset of these.
SUPPORTED_LANGUAGES = ("en", "es")

# code: (English name, Spanish name, words a brand may use for it)
LANGUAGES: dict[str, tuple[str, str, str]] = {
    "en": ("English", "inglés", r"english|ingl[eé]s"),
    "es": ("Spanish", "español", r"spanish|espa[ñn]ol|castellano"),
    "pt": ("Portuguese", "portugués", r"portuguese|portugu[eéê]s[ea]?|brazilian portuguese"),
    "fr": ("French", "francés", r"french|franc[eé]s[a]?|fran[cç]ais"),
    "de": ("German", "alemán", r"german|alem[aá]n|deutsch"),
    "it": ("Italian", "italiano", r"italian[oa]?"),
    "zh": ("Chinese", "chino", r"chinese|chino|mandarin|mandar[ií]n"),
    "ja": ("Japanese", "japonés", r"japanese|japon[eé]s"),
    "ko": ("Korean", "coreano", r"korean|coreano"),
    "ar": ("Arabic", "árabe", r"arabic|[aá]rabe"),
    "ru": ("Russian", "ruso", r"russian|ruso"),
    "hi": ("Hindi", "hindi", r"hindi"),
    "nl": ("Dutch", "neerlandés", r"dutch|holand[eé]s|neerland[eé]s"),
    "tr": ("Turkish", "turco", r"turkish|turco"),
    "pl": ("Polish", "polaco", r"polish|polaco"),
    "ca": ("Catalan", "catalán", r"catalan|catal[aá]n|catal[àa]"),
}
# A locale tag names its language: "PT-BR", "en_US". A bare two-letter code is too ambiguous
# ("es" is a Spanish word), so only tagged codes count.
LOCALE = r"\b(" + "|".join(LANGUAGES) + r")[-_][a-z]{2}\b"
NAMES = r"\b(" + "|".join(words for _, _, words in LANGUAGES.values()) + r")\b"
# The words name the people or the market, not the language the content is made in.
NOT_CONTENT = (
    r"[- ]?(?:speaking|speakers|audience|market|subtitles|captions|hablantes?|community|"
    r"followers|p[uú]blico|mercado|subt[ií]tulos)\b"
)
CHAT = (
    r"\b(?:(?:let['’]s )?(?:speak|chat|reply|write|communicate|talk)(?: to us| with us)?(?: in)?"
    r"|(?:respond[eé]\w*|hablemos|conversemos|sigamos|escribinos|escr[ií]banos) en)\s+$"
)
# "in Portuguese", "en portugués", "em português", "Portuguese-language", "a Portuguese Reel".
CONTENT_CUE_BEFORE = r"\b(?:in|en|em|into)\s+(?:the\s+)?$"
CONTENT_CUE_AFTER = r"^[- ](?:language|version|content|video|reels?|stor(?:y|ies)|tiktoks?|shorts?)\b"


def code_for_word(word: str) -> str | None:
    word = word.casefold()
    if tag := re.fullmatch(LOCALE, word, re.IGNORECASE):
        return tag[1].casefold()
    for code, (_, _, words) in LANGUAGES.items():
        if re.fullmatch(words, word, re.IGNORECASE):
            return code
    return None


def named_languages(text: str) -> dict[str, str]:
    """Every language the text names, in order, as code → the words used."""
    named: dict[str, str] = {}
    for match in re.finditer(f"{LOCALE}|{NAMES}", text or "", re.IGNORECASE):
        if (code := code_for_word(match[0])) and code not in named:
            named[code] = match[0]
    return named


def language_code(value: str | None) -> str | None:
    """The model's code as ISO 639-1: "pt", "pt-BR" and "Portuguese" are all "pt"."""
    value = (value or "").strip().casefold()
    base = re.split(r"[-_ ]", value, maxsplit=1)[0]
    if base in LANGUAGES:
        return base
    named = named_languages(value)
    return next(iter(named)) if len(named) == 1 else None


def language_name(code: str, spanish: bool = False) -> str:
    english, castellano, _ = LANGUAGES.get(code, (code, code, ""))
    return castellano if spanish else english


def content_languages(source: str) -> dict[str, str]:
    """Languages the message asks the content to be in, as code → the words that ask.

    "1 Reel in Portuguese" and "a Portuguese-language video" ask; "our Portuguese-speaking
    audience" and "let's chat in Portuguese" don't.
    """
    found: dict[str, str] = {}
    for match in re.finditer(f"{LOCALE}|{NAMES}", source or "", re.IGNORECASE):
        before, after = source[: match.start()], source[match.end() :]
        if re.match(NOT_CONTENT, after, re.IGNORECASE) or re.search(CHAT, before, re.IGNORECASE):
            continue
        cue_before = re.search(CONTENT_CUE_BEFORE, before, re.IGNORECASE)
        cue_after = re.match(CONTENT_CUE_AFTER, after, re.IGNORECASE)
        if not (re.fullmatch(LOCALE, match[0], re.IGNORECASE) or cue_before or cue_after):
            continue
        if (code := code_for_word(match[0])) and code not in found:
            start = cue_before.start() if cue_before else match.start()
            end = match.end() + (cue_after.end() if cue_after and not cue_before else 0)
            found[code] = source[start:end]
    return found
