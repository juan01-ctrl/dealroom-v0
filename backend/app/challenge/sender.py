"""Find the person who identifies themselves in an inbound brand message."""

import re

# Title-cased name components, including accents, apostrophes and hyphens.
_WORD = r"[A-ZÀ-ÖØ-Þ][^\W\d_]{1,27}(?:[-'’][A-ZÀ-ÖØ-Þ][^\W\d_]{0,27})*"
_NAME = rf"{_WORD}(?:[ \t]+{_WORD}){{0,3}}"
_INTRO = re.compile(
    rf"\b(?i:i['’]m|i am|my name is|soy|me llamo|mi nombre es)[ \t]+({_NAME})"
    r"(?=[ \t]+(?i:from|at|with|de|and i\b|y\b)\b|[ \t]*[,.!]|[ \t]*$)",
    re.MULTILINE,
)
_SIGNOFF = re.compile(
    r"^(?:best(?: regards)?|kind regards|regards|thanks(?: again)?|thank you|cheers|"
    r"saludos(?: cordiales)?|un saludo|muchas gracias|gracias)[,!]?(?:[ \t]+(.+))?$",
    re.IGNORECASE,
)
_SIGNED_NAME = re.compile(rf"{_NAME}")
_ROLE_LINE = re.compile(
    r"^(?:partnerships|marketing|communications|brand manager|creator relations|"
    r"alianzas|comunicaci[oó]n|equipo de marketing)\b",
    re.IGNORECASE,
)
_QUOTED_THREAD = re.compile(
    r"^(?:On .+ wrote:|El .+ escribi[oó]:|[- ]*(?:Original Message|Forwarded message)[- ]*)[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
_NONPERSON = {
    "best",
    "cheers",
    "coffee",
    "communications",
    "founder",
    "gracias",
    "hello",
    "hi",
    "hola",
    "looking",
    "marketing",
    "partnerships",
    "regards",
    "saludos",
    "support",
    "team",
    "thank",
    "thanks",
    "you",
}


def sender_name(message: str) -> str | None:
    """Use an introduction or signature in the current text when they agree."""
    current = _QUOTED_THREAD.split(message.replace("\r\n", "\n"), maxsplit=1)[0]
    lines = [line.strip() for line in current.splitlines() if not line.lstrip().startswith(">")]
    names = _INTRO.findall("\n".join(lines))

    tail = [line for line in lines if line][-5:]
    for index in range(len(tail) - 1, -1, -1):
        if signoff := _SIGNOFF.fullmatch(tail[index]):
            names.append(signoff[1] or (tail[index + 1] if index + 1 < len(tail) else ""))
            break
    else:
        blocks = "\n".join(lines).strip().rsplit("\n\n", maxsplit=1)
        if len(blocks) == 2:
            signature = blocks[-1].splitlines()
            if len(signature) == 1 or _ROLE_LINE.match(signature[1]):
                names.append(signature[0])

    first_names = {}
    for name in names:
        if _SIGNED_NAME.fullmatch(name) and not any(
            word.casefold() in _NONPERSON for word in name.split()
        ):
            first = name.split()[0]
            first_names.setdefault(first.casefold(), first)

    return next(iter(first_names.values())) if len(first_names) == 1 else None


def greet_sender(reply: str, message: str, language: str) -> str:
    if name := sender_name(message):
        greeting = "Hola" if language == "es" else "Hi"
        return f"{greeting} {name},\n\n{reply}"
    return reply
