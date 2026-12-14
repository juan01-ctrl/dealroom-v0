"""Reply language from function words, for turns the model does not need to read."""

import re

SPANISH = (
    r"\b(?:hola|queremos|necesitamos|aceptamos|acepto|somos|nuestr[oa]s?|para|gracias|presupuesto|fecha|una?|con|sin|que|el|la|"
    r"los|las|de|del|en|por|y|es|espa[ñn]ol|contenido|marca|publicaci[oó]n|pago|d[ií]as|historias)\b"
)
ENGLISH = (
    r"\b(?:we|we['’]re|our|the|for|and|with|budget|one|brand|is|are|to|of|in|on|net|"
    r"thanks|hi|hey|hello|would|you|your|please|an|at|this|that|it|can|us|want|need|about|do|"
    r"publishing|month)\b"
)
# Clear means at least four function words of one language and three times as many as the other.
# Anything closer, or shorter, goes to the model.
CLEAR_MIN = 4
CLEAR_RATIO = 3


def clear_language(source: str) -> str | None:
    spanish = len(re.findall(SPANISH, source, re.IGNORECASE))
    english = len(re.findall(ENGLISH, source, re.IGNORECASE))
    if spanish >= CLEAR_MIN and spanish >= CLEAR_RATIO * english:
        return "es"
    if english >= CLEAR_MIN and english >= CLEAR_RATIO * spanish:
        return "en"
    # A short brief with no function word of the other language at all ("We make a VPN app. 1
    # Twitch mention, in Spanish, net 30.") is clear too: naming the content language must not
    # flip the reply language.
    if spanish >= 2 and english == 0:
        return "es"
    if english >= 2 and spanish == 0:
        return "en"
    return None
