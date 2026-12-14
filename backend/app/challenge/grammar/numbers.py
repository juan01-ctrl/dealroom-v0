"""Numbers and durations written in words, in English and Spanish.

One normaliser for every place that checks a figure against the brand's words, so a reading
the model got right ("sixty days of ads", "dos meses de pauta") is confirmed by the same rule
whichever way the brand wrote it.
"""

import re

_EN_UNITS = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
_EN_TENS = {
    20: "twenty",
    30: "thirty",
    40: "forty",
    50: "fifty",
    60: "sixty",
    70: "seventy",
    80: "eighty",
    90: "ninety",
}
_ES_UNITS = [
    "cero",
    "uno",
    "dos",
    "tres",
    "cuatro",
    "cinco",
    "seis",
    "siete",
    "ocho",
    "nueve",
    "diez",
    "once",
    "doce",
    "trece",
    "catorce",
    "quince",
    "dieciséis",
    "diecisiete",
    "dieciocho",
    "diecinueve",
    "veinte",
    "veintiuno",
    "veintidós",
    "veintitrés",
    "veinticuatro",
    "veinticinco",
    "veintiséis",
    "veintisiete",
    "veintiocho",
    "veintinueve",
]
_ES_TENS = {
    30: "treinta",
    40: "cuarenta",
    50: "cincuenta",
    60: "sesenta",
    70: "setenta",
    80: "ochenta",
    90: "noventa",
}


def _english() -> dict[str, int]:
    words = {word: value for value, word in enumerate(_EN_UNITS)}
    for tens, word in _EN_TENS.items():
        words[word] = tens
        for unit in range(1, 10):
            for joint in ("-", " "):
                words[f"{word}{joint}{_EN_UNITS[unit]}"] = tens + unit
    below = {word: value for word, value in words.items() if 0 < value < 100}
    for hundred in ("one hundred", "a hundred"):
        words[hundred] = 100
        for word, value in below.items():
            words[f"{hundred} {word}"] = words[f"{hundred} and {word}"] = 100 + value
    words["a couple of"] = 2
    return words


def _spanish() -> dict[str, int]:
    words = {}
    for value, word in enumerate(_ES_UNITS):
        words[word] = value
        words[word.translate(str.maketrans("áéíóú", "aeiou"))] = value
    words["un"] = words["una"] = 1
    words["veintiún"] = words["veintiun"] = words["veintiuna"] = 21
    for tens, word in _ES_TENS.items():
        words[word] = tens
        for unit in range(1, 10):
            words[f"{word} y {_ES_UNITS[unit]}"] = tens + unit
        words[f"{word} y un"] = words[f"{word} y una"] = tens + 1
    below = {word: value for word, value in words.items() if 0 < value < 100}
    words["cien"] = 100
    for word, value in below.items():
        words[f"ciento {word}"] = 100 + value
    words["un par de"] = 2
    return words


def _words() -> dict[str, int]:
    return _spanish() | _english()


_NUMBERS = _words()
_PATTERN = re.compile(
    r"\b(?:" + "|".join(re.escape(word) for word in sorted(_NUMBERS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)
# "a month", "an hour of ads": the article is one only before a unit of time.
_ARTICLE_UNIT = re.compile(r"\b(?:a|an|un|una)\s+(?=(?:week|month|semana|mes)\b)", re.IGNORECASE)


def spoken_numbers(text: str) -> str:
    """Number words as digits: "forty-five days" -> "45 days", "dos meses" -> "2 meses"."""
    text = _ARTICLE_UNIT.sub("1 ", text)
    return _PATTERN.sub(lambda match: str(_NUMBERS[match.group(0).casefold()]), text)


_UNIT = re.compile(r"\b([0-9]{1,3})\s*[- ]?\s*(weeks?|semanas?|months?|mes(?:es)?)\b", re.IGNORECASE)


def in_days(text: str) -> str:
    """Spoken numbers as digits and weeks or months as days (a month is 30 days)."""
    text = spoken_numbers(text)

    def days(match: re.Match) -> str:
        count, unit = int(match.group(1)), match.group(2).casefold()
        per = 7 if unit.startswith(("week", "seman")) else 30
        spanish = unit.startswith(("seman", "mes"))
        return f"{count * per} {'días' if spanish else 'days'}"

    return _UNIT.sub(days, text)


# Amounts written out with hundreds or thousands ("two thousand five hundred twenty dollars",
# "dos mil quinientos veinte dólares"). Smaller numbers are counts and durations, read above.
_ES_HUNDREDS = {
    "cien": 100,
    "ciento": 100,
    "doscientos": 200,
    "trescientos": 300,
    "cuatrocientos": 400,
    "quinientos": 500,
    "seiscientos": 600,
    "setecientos": 700,
    "ochocientos": 800,
    "novecientos": 900,
}
_SMALL = (
    {word: value for value, word in enumerate(_EN_UNITS)}
    | {word: value for word, value in ((w, v) for v, w in _EN_TENS.items())}
    | {word: value for value, word in enumerate(_ES_UNITS)}
    | {word.translate(str.maketrans("áéíóú", "aeiou")): value for value, word in enumerate(_ES_UNITS)}
    | {word: value for word, value in ((w, v) for v, w in _ES_TENS.items())}
    | {"un": 1, "una": 1, "a": 1}
    | _ES_HUNDREDS
)
_SCALE = {"hundred": 100, "thousand": 1000, "mil": 1000}
_AMOUNT_WORD = (
    r"(?:" + "|".join(re.escape(word) for word in sorted(_SMALL | _SCALE, key=len, reverse=True)) + r")"
)
_AMOUNT_WORDS = re.compile(
    rf"\b{_AMOUNT_WORD}(?:(?:\s+|-|\s+and\s+|\s+y\s+){_AMOUNT_WORD})*\b", re.IGNORECASE
)


def _amount_value(phrase: str) -> int | None:
    tokens = [token for token in re.split(r"[\s-]+", phrase.casefold()) if token not in {"and", "y"}]
    if not any(token in _SCALE or token in _ES_HUNDREDS for token in tokens):
        return None
    total = current = 0
    for token in tokens:
        if token in ("hundred",):
            current = (current or 1) * 100
        elif token in ("thousand", "mil"):
            total += (current or 1) * 1000
            current = 0
        elif token in _SMALL:
            current += _SMALL[token]
        else:
            return None
    return total + current


def spoken_amounts(text: str) -> str:
    """Amounts written in words as digits: "two thousand five hundred twenty dollars" -> "2520
    dollars". A phrase without hundreds or thousands stays as written."""

    def digits(match: re.Match) -> str:
        phrase = match.group(0)
        # "a" alone, or leading an ordinary sentence, is an article.
        lead = re.match(r"(?i)a\s+", phrase)
        if lead and not re.match(r"(?i)a\s+(?:hundred|thousand)\b", phrase):
            rest = phrase[lead.end() :]
            value = _amount_value(rest)
            return phrase[: lead.end()] + (str(value) if value else rest)
        value = _amount_value(phrase)
        return str(value) if value else phrase

    return _AMOUNT_WORDS.sub(digits, text)
