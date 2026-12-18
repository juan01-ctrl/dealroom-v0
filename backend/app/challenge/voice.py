"""Everything the agent says to a brand.

The agent writes as the creator's manager: third person about the creator, in the creator's
tone. Amounts and terms come from the deal sheet; nothing here computes a price.
"""

import re
from datetime import date, timedelta
from decimal import Decimal

from .languages import SUPPORTED_LANGUAGES, language_name

FIRST_NAMES = {"lucia": "Lucía", "tomas": "Tomás"}


def lower_first(text: str, name: str) -> str:
    """Lowercase a sentence's first letter to continue another one, never a name's."""
    return text if text.startswith(name) else text[:1].lower() + text[1:]


PRONOUNS = {"lucia": ("she", "her"), "tomas": ("he", "his")}

# Singular, plural and Spanish article for each deliverable.
LABELS = {
    "en": {
        "instagram_reel": ("Instagram Reel", "Instagram Reels", "an"),
        "instagram_story": ("Instagram Story", "Instagram Stories", "an"),
        "stories_set_of_three": ("set of 3 Instagram Stories", "sets of 3 Instagram Stories", "a"),
        "tiktok_video": ("TikTok video", "TikTok videos", "a"),
        "youtube_integration": ("YouTube integration", "YouTube integrations", "a"),
        "youtube_dedicated_video": ("dedicated YouTube video", "dedicated YouTube videos", "a"),
        "youtube_short": ("YouTube Short", "YouTube Shorts", "a"),
        "twitch_mention": ("Twitch mention", "Twitch mentions", "a"),
        "ugc_video": ("UGC video", "UGC videos", "a"),
    },
    "es": {
        "instagram_reel": ("Reel de Instagram", "Reels de Instagram", "un"),
        "instagram_story": ("historia de Instagram", "historias de Instagram", "una"),
        "stories_set_of_three": ("set de 3 historias", "sets de 3 historias", "un"),
        "tiktok_video": ("video de TikTok", "videos de TikTok", "un"),
        "youtube_integration": ("integración en YouTube", "integraciones en YouTube", "una"),
        "youtube_dedicated_video": ("video dedicado de YouTube", "videos dedicados de YouTube", "un"),
        "youtube_short": ("Short de YouTube", "Shorts de YouTube", "un"),
        "twitch_mention": ("mención en Twitch", "menciones en Twitch", "una"),
        "ugc_video": ("video UGC", "videos UGC", "un"),
    },
}
# Requests no creator sells, named in the agent's words.
REQUIREMENT_LABELS = {
    "raw_assets": ("raw assets", "material sin editar"),
    "newsletter": ("a newsletter or mailing", "una mención en el boletín o un envío por correo"),
    "performance": ("a performance guarantee", "una garantía de resultados"),
    "in_person": ("in-person appearances", "presencias en eventos"),
}
PLATFORM = {
    "instagram_reel": "Instagram",
    "instagram_story": "Instagram",
    "stories_set_of_three": "Instagram",
    "tiktok_video": "TikTok",
    "youtube_integration": "YouTube",
    "youtube_dedicated_video": "YouTube",
    "youtube_short": "YouTube",
    "twitch_mention": "Twitch",
}
CATEGORY_NAMES = {
    "en": {
        "alcohol": "alcohol",
        "betting": "betting",
        "betting_casinos": "betting or casino",
        "fast_food": "fast food",
        "weight_loss_supplements": "weight-loss supplement",
        "crypto_trading": "crypto or trading",
        "payday_loans": "payday loan",
    },
    "es": {
        "alcohol": "bebidas alcohólicas",
        "betting": "apuestas",
        "betting_casinos": "apuestas o casinos",
        "fast_food": "comida rápida",
        "weight_loss_supplements": "suplementos para adelgazar",
        "crypto_trading": "cripto o trading",
        "payday_loans": "préstamos rápidos",
    },
}
MONTHS_ES = [
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
]


def default_voice(creator_id):
    if creator_id == "lucia":
        return {"tone": "warm", "length": "concise", "emoji": True, "note": ""}
    return {"tone": "direct", "length": "standard", "emoji": False, "note": ""}


# Terms the brand asked for that go past the creator's usual limits. The limits themselves
# stay private: the brand learns which terms are up to the creator, not her numbers.
HELD_TERMS = {
    "paid_usage_limit": ("the paid usage period", "el período de uso pago"),
    "exclusivity_limit": ("the exclusivity period", "el período de exclusividad"),
    "payment_terms": ("the payment terms", "el plazo de pago"),
    "short_lead_time": ("the short lead time", "el poco tiempo hasta la publicación"),
    "content_language": ("the content language", "el idioma del contenido"),
}


class Voice:
    def __init__(self, policy: dict, language: str):
        self.id = policy.get("id", "")
        self.name = policy.get("first_name") or FIRST_NAMES.get(
            self.id, self.id.title() or "The creator"
        )
        self.settings = policy.get("voice_settings") or default_voice(self.id)
        self.language = "es" if language == "es" else "en"
        self.audience = policy.get("audience") or {}
        self.policy = policy

    @property
    def es(self):
        return self.language == "es"

    @property
    def warm(self):
        return self.settings.get("tone") == "warm"

    @property
    def concise(self):
        return self.settings.get("length") == "concise"

    @property
    def subject(self):
        return PRONOUNS.get(self.id, ("they", "their"))[0]

    def emoji(self, symbol):
        return f" {symbol}" if self.settings.get("emoji") else ""

    def pick(self, en, es):
        return es if self.es else en

    # Building blocks -------------------------------------------------------------------

    def usd(self, amount) -> str:
        value = Decimal(str(amount))
        text = f"{value:,.0f}" if value == value.to_integral_value() else f"{value:,.2f}"
        if self.es:
            # Spanish groups thousands with a point and writes cents after a comma (U6).
            text = text.translate(str.maketrans(",.", ".,"))
        return f"USD {text}"

    def when(self, value) -> str:
        if not value:
            return ""
        day = date.fromisoformat(str(value))
        if self.es:
            return f"el {day.day} de {MONTHS_ES[day.month - 1]} de {day.year}"
        return f"on {day:%B} {day.day}, {day.year}"

    def item(self, code, quantity, *, article=True) -> str:
        singular, plural, indefinite = LABELS[self.language][code]
        if quantity == 1:
            return f"{indefinite} {singular}" if article else f"1 {singular}"
        return f"{quantity} {plural}"

    def count_unsure(self, code, rate) -> str:
        """ "Not sure yet" to how many: the unit price, and the budget as the other way in."""
        return self.pick(
            f"No problem. Each {self.item(code, 1, article=False)[2:]} is {self.usd(rate)}: tell me how "
            "many you'd like, or share a budget and I'll tell you how many it covers.",
            f"No hay problema. Cada {self.item(code, 1, article=False)[2:]} sale {self.usd(rate)}: "
            "díganme cuántos quieren, o compártanme un presupuesto y les digo cuántos cubre.",
        )

    def how_many(self, code) -> str:
        _, plural, _ = LABELS[self.language][code]
        return self.pick(f"how many {plural} you need", f"cuántos {plural} necesitan")

    def package(self, deliverables) -> str:
        parts = [
            self.item(
                line["code"] if isinstance(line, dict) else line.code,
                line["quantity"] if isinstance(line, dict) else line.quantity,
            )
            for line in deliverables
        ]
        joiner = " y " if self.es else " and "
        if len(parts) <= 1:
            return "".join(parts)
        return ", ".join(parts[:-1]) + joiner + parts[-1]

    def content_language(self, code) -> str:
        if self.es:
            return "en español" if code == "es" else "en inglés"
        return "in Spanish" if code == "es" else "in English"

    def rights(self, terms, quote=None, *, with_fees=True, known_only=False) -> str:
        parts = []
        fee = lambda key: (
            self.pick(
                f" ({self.usd(quote[key])} included in the total)",
                f" ({self.usd(quote[key])} incluidos en el total)",
            )
            if with_fees and quote and Decimal(quote[key])
            else ""
        )
        if terms.paid_usage_days:
            territory = {
                "worldwide": self.pick("worldwide", "mundial"),
                "US": self.pick("US-only", "solo EE. UU."),
            }.get(terms.usage_territory, terms.usage_territory or "")
            kind = (
                "whitelisting"
                if terms.usage_channel == "whitelisted"
                else self.pick("paid usage", "pauta")
            )
            parts.append(
                self.pick(
                    f"{terms.paid_usage_days} days of {territory} {kind}",
                    f"{terms.paid_usage_days} días de {kind} {territory}",
                ).replace("  ", " ")
                + self.usage_scope(terms.deliverables, terms.usage_deliverables)
                + fee("paid_usage")
            )
        elif not known_only or terms.paid_usage_days == 0:
            parts.append(self.pick("organic use only", "solo uso orgánico"))
        if terms.exclusivity_days:
            parts.append(
                self.pick(
                    f"{terms.exclusivity_days} days of category exclusivity",
                    f"{terms.exclusivity_days} días de exclusividad de categoría",
                )
                + fee("exclusivity")
            )
        elif not known_only or terms.exclusivity_days == 0:
            parts.append(self.pick("no exclusivity", "sin exclusividad"))
        if not known_only or terms.payment_days is not None:
            parts.append(self.pick(f"net {terms.payment_days}", f"pago a {terms.payment_days} días"))
        return ", ".join(parts)

    def usage_scope(self, deliverables, codes) -> str:
        """ " for the Instagram Reel only" when the paid-usage license covers part of the package."""
        if not codes:
            return ""
        covered = [
            line
            for line in deliverables
            if (line["code"] if isinstance(line, dict) else line.code) in codes
        ]
        if not covered or len(covered) == len(deliverables):
            return ""
        return self.pick(f" for {self.package(covered)} only", f" solo para {self.package(covered)}")

    def audience_line(self, deliverables) -> str:
        platforms = []
        for line in deliverables:
            code = line["code"] if isinstance(line, dict) else line.code
            platform = PLATFORM.get(code)
            if platform and platform in self.audience and platform not in platforms:
                platforms.append(platform)
        if not platforms:
            return ""
        reach = ", ".join(f"{self.audience[p] // 1000}k {p}" for p in platforms)
        reach_es = " y ".join(f"{self.audience[p] // 1000}k en {p}" for p in platforms)
        _, possessive = PRONOUNS.get(self.id, ("they", "their"))
        return self.pick(
            f"That content goes to {possessive} {reach} followers.",
            f"Ese contenido llega a sus seguidores: {reach_es}.",
        )

    # Messages -------------------------------------------------------------------------

    def opener(self, first_turn: bool) -> str:
        if not first_turn:
            return ""
        if self.warm:
            return (
                self.pick("Thanks for reaching out!", "¡Gracias por escribir!") + self.emoji("😊") + " "
            )
        return self.pick("Thanks for the brief.", "Gracias por el brief.") + " "

    def unsupported_scope(self, unsupported, offered, *, first_turn, addressed_to=None) -> str:
        """The brand asked for something the creator does not sell: say so and list what she does."""
        asked = self.pick(" or ", " ni ").join(self.item(code, 1) for code in unsupported)
        menu = self.package([{"code": code, "quantity": 1} for code in offered]).replace(
            self.pick(" and ", " y "), self.pick(" or ", " o ")
        )
        note = ""
        if addressed_to:
            note = self.pick(
                f"Just so you know, this is {self.name}'s inbox, not {addressed_to}'s. ",
                f"Una aclaración: esta es la bandeja de {self.name}, no la de {addressed_to}. ",
            )
        return (
            self.opener(first_turn)
            + note
            + self.pick(
                f"{self.name} doesn't offer {asked}. The options are {menu}. Would one of those work?",
                f"{self.name} no ofrece {asked}. Las opciones son {menu}. ¿Les sirve alguna?",
            )
        )

    def which_format(self, offered) -> str:
        """The format menu was already shown and the brand did not pick one: ask only that."""
        menu = self.package([{"code": code, "quantity": 1} for code in offered]).replace(
            self.pick(" and ", " y "), self.pick(" or ", " o ")
        )
        return self.pick(
            f"Which one would you like: {menu}?",
            f"¿Cuál prefieren: {menu}?",
        )

    def issue_note(self, issue) -> str:
        """One sentence on why an answer could not be used, ending in the question that fixes it."""
        options = [self.when(day)[3:] for day in issue.suggestions]
        said = issue.text.strip(" .,")
        if issue.reason == "nonexistent_date":
            if len(options) == 2:
                return self.pick(
                    f"{said[:1].upper() + said[1:]} isn't on the calendar: did you mean {options[0]} or {options[1]}?",
                    f"El {said} no existe en el calendario: ¿quisieron decir el {options[0]} o el {options[1]}?",
                )
            return self.pick(
                f"{said[:1].upper() + said[1:]} isn't on the calendar: which publication date do you mean?",
                f"El {said} no existe en el calendario: ¿qué fecha de publicación quieren?",
            )
        if issue.reason == "conflicting_dates" and len(options) == 2:
            return self.pick(
                f"I read two different dates: is the publication on {options[0]} or on {options[1]}?",
                f"Leí dos fechas distintas: ¿la publicación es el {options[0]} o el {options[1]}?",
            )
        if issue.reason == "unconfirmed_reading" and issue.value:
            return self.pick(
                f"Just to confirm: {issue.value} days of paid usage, right?",
                f"Para confirmar: ¿{issue.value} días de pauta?",
            )
        if issue.reason == "unsupported_language":
            offered = self.offered_languages()
            asked = issue.value and language_name(issue.value, self.es)
            if len(offered) > 1:
                return self.pick(
                    f"{self.name} creates content in {self.languages_list(offered)}"
                    f"{f', not {asked}' if asked else ''}: which one works for you?",
                    f"{self.name} hace contenido {self.languages_list(offered)}"
                    f"{f', no en {asked}' if asked else ''}: ¿cuál les sirve?",
                )
            only = language_name(offered[0], self.es)
            return self.pick(
                f"{self.name} creates content in {only}{f', not {asked}' if asked else ''}: "
                f"does {only} work for you?",
                f"{self.name} hace contenido en {only}{f', no en {asked}' if asked else ''}: "
                f"¿les sirve en {only}?",
            )
        return ""

    def offered_languages(self) -> list[str]:
        return list(self.policy.get("content_languages") or SUPPORTED_LANGUAGES)

    def languages_list(self, codes) -> str:
        """The creator's languages in order: Spanish or English / en español o en inglés."""
        names = [language_name(code, self.es) for code in codes]
        if self.es:
            return " o ".join(f"en {name}" for name in names)
        return " or ".join(names)

    def still_needed(self, field) -> str:
        """A field asked before with no usable answer: say exactly what shape helps."""
        return {
            "publication_date": self.pick(
                "the publication date with day, month and year (for example, March 3, 2027)",
                "la fecha de publicación con día, mes y año (por ejemplo, 3 de marzo de 2027)",
            ),
            "content_language": self.pick(
                f"the content language: {' or '.join(language_name(c) for c in self.offered_languages())}",
                f"el idioma del contenido: {' o '.join(language_name(c, True) for c in self.offered_languages())}",
            ),
            "brand_amount": self.pick(
                "the budget as one amount in USD (for example, USD 1,000)",
                "el presupuesto como un monto en USD (por ejemplo, USD 1.000)",
            ),
        }.get(field, "")

    def clarify(
        self,
        questions,
        *,
        first_turn,
        noted_amount=None,
        price_asked=False,
        standard_rates=(),
        repeat=False,
        package_quote=None,
    ) -> str:
        if len(questions) == 3:
            ask = ", ".join(questions[:2]) + self.pick(", and ", " y ") + questions[2]
        else:
            ask = self.pick(" and ", " y ").join(questions) or self.pick(
                "the exact terms", "las condiciones"
            )
        noted = ""
        if noted_amount:
            noted = self.pick(
                f"Noted, {self.usd(noted_amount)}. ", f"Anotado, {self.usd(noted_amount)}. "
            )
        if package_quote:
            # Only terms that don't change the price are missing: the package has its price now.
            scope = package_quote["offer_terms"]
            days = scope.get("paid_usage_days") or 0
            usage = (
                self.pick(f" with {days} days of paid usage", f" con {days} días de pauta")
                if days
                else ""
            )
            question = self.pick(
                f"The price for {self.package(scope['deliverables'])}{usage} is "
                f"{self.usd(package_quote['total'])} at {self.name}'s standard rate. To lock it in, "
                f"could you confirm {ask}?",
                f"El precio de {self.package(scope['deliverables'])}{usage} es "
                f"{self.usd(package_quote['total'])} con la tarifa estándar de {self.name}. Para "
                f"cerrarlo, ¿me confirman {ask}?",
            )
        elif price_asked and standard_rates:
            # The brand asked for a price: give the standard rate now, and ask only what the
            # full quote still needs.
            parts = [
                self.pick(
                    f"{self.item(code, 1)} is {self.usd(rate)}",
                    f"{self.item(code, 1)} sale {self.usd(rate)}",
                )
                for code, rate in standard_rates
            ]
            rates = self.pick(", ", ", ").join(parts[:-1]) + self.pick(" and ", " y ") + parts[-1]
            rates = rates if len(parts) > 1 else parts[0]
            plural = len(parts) > 1
            label = self.pick(
                f"{self.name}'s standard rate{'s' if plural else ''}",
                f"{'Las tarifas estándar' if plural else 'La tarifa estándar'} de {self.name}",
            )
            question = self.pick(
                f"{label}: {rates}. To put the full quote together, could you confirm {ask}?",
                f"{label}: {rates}. Para armar la cotización completa, ¿me confirman {ask}?",
            )
        elif price_asked:
            # The brand asked for a price; say why it is not here yet instead of only re-asking.
            question = self.pick(
                f"Happy to share {self.name}'s best price. To quote it, could you confirm {ask}?",
                f"Con gusto les paso el mejor precio de {self.name}. Para cotizarlo, ¿me confirman {ask}?",
            )
        elif repeat:
            # Asked before and still open: say it is still missing, not "could you confirm".
            question = self.pick(
                f"To put the quote together I still need {ask}.",
                f"Para armar la cotización todavía necesito {ask}.",
            )
        else:
            question = self.pick(f"Could you confirm {ask}?", f"¿Me confirman {ask}?")
        return self.opener(first_turn) + noted + question

    def quote_detail(self, terms) -> str:
        return (
            f"{self.package(terms.deliverables)} {self.content_language(terms.content_language)} "
            f"{self.when(terms.publication_date)}"
        )

    def special_price(self, detail, total, list_total, rights) -> str:
        return self.pick(
            f"Special price for {detail}: {self.usd(total)} (standard rate {self.usd(list_total)}). Terms: {rights}.",
            f"Precio especial para {detail}: {self.usd(total)} (tarifa estándar {self.usd(list_total)}). Condiciones: {rights}.",
        )

    def first_counter(self, terms, list_total, total, budget) -> str:
        detail = self.quote_detail(terms)
        rights = self.rights(terms, with_fees=False)
        return self.pick(
            f"{self.name}'s rate for {detail} is {self.usd(list_total)}. "
            f"Since {self.usd(budget)} is close, I can do {self.usd(total)} for this package. Terms: {rights}.",
            f"La tarifa de {self.name} para {detail} es {self.usd(list_total)}. "
            f"Como {self.usd(budget)} está cerca, puedo dejarlo en {self.usd(total)} para este paquete. "
            f"Condiciones: {rights}.",
        )

    def quote(
        self,
        terms,
        quote,
        *,
        first_turn,
        proposed=(),
        budget=None,
        counter=False,
        alternative=None,
        explain_rights=True,
        standard=None,
    ) -> str:
        total = self.usd(quote["total"])
        premium = (
            Decimal(quote.get("brand_offer_adjustment") or "0") > 0
            or Decimal(quote.get("negotiated_discount") or "0") > 0
        )
        detail = self.quote_detail(terms)
        rights = self.rights(terms, quote, with_fees=not premium and standard is None)
        if premium and budget and Decimal(str(budget)) == Decimal(quote["total"]):
            core = self.pick(
                f"Your {self.usd(budget)} works for {detail}: {rights}.",
                f"Los {self.usd(budget)} que proponen funcionan para {detail}: {rights}.",
            )
        elif standard is not None:
            core = self.special_price(detail, quote["total"], standard, rights)
        else:
            label = self.pick(
                "Proposed terms" if proposed else "Terms",
                "Condiciones propuestas" if proposed else "Condiciones",
            )
            core = self.pick(
                f"{self.name}'s rate for {detail} is {total}. {label}: {rights}.",
                f"La tarifa de {self.name} para {detail} es {total}. {label}: {rights}.",
            )
        notes = []
        if explain_rights and terms.paid_usage_days and not premium:
            notes.append(
                self.pick(
                    "The total includes the license to run the content as ads, priced per 30 days.",
                    "El total incluye la licencia de pauta para usar el contenido como anuncio, por cada 30 días.",
                )
            )
        if explain_rights and terms.exclusivity_days and not premium:
            notes.append(
                self.pick(
                    "Exclusivity is included in the total and blocks the category for that period.",
                    "La exclusividad está incluida en el total y bloquea la categoría durante ese plazo.",
                )
            )
        if counter:
            notes.append(self.counter_note(terms, budget, alternative))
        elif budget and Decimal(str(budget)) >= Decimal(quote["total"]) and not premium:
            notes.append(self.pick("That fits within your budget.", "Entra en su presupuesto."))
        closing = self.closing() if not counter else ""
        return " ".join(filter(None, [self.opener(first_turn).strip(), core, *notes, closing]))

    def counter_followup(self, reply, last_reply, budget, total) -> str:
        """A counter whose budget line and question the last reply already said: "still below",
        and the question about the new price."""
        if budget:
            below = self.pick(
                f"{self.usd(budget)} is below {self.name}'s rate for this scope.",
                f"{self.usd(budget)} está por debajo de la tarifa de {self.name} para este alcance.",
            )
            if below in last_reply:
                reply = reply.replace(
                    below,
                    self.pick(
                        f"{self.usd(budget)} is still below {self.name}'s rate for this scope.",
                        f"{self.usd(budget)} sigue por debajo de la tarifa de {self.name} para este alcance.",
                    ),
                )
        if self.room_question() in last_reply:
            reply = reply.replace(
                self.room_question(),
                self.pick(f"Can you meet {self.usd(total)}?", f"¿Pueden llegar a {self.usd(total)}?"),
            )
        return reply

    def asks_for_number(self, reply: str) -> bool:
        """The reply already answers "your best price?" by asking for the brand's number."""
        return any(
            phrase in (reply or "")
            for phrase in (
                "the number you have in mind",
                "el número que tienen en mente",
                "I need a number",
                "necesito un número",
            )
        )

    def room_question(self) -> str:
        return self.pick("Is there room in the budget?", "¿Hay margen en el presupuesto?")

    def counter_note(
        self, terms, budget, alternative, *, repeated=False, still=None, asked_room=False, total=None
    ) -> str:
        """``repeated``: the same offer was countered on the previous turn, so what was said
        about it then (the audience it reaches) is not said again."""
        parts = []
        if budget:
            parts.append(
                self.pick(
                    f"{self.usd(budget)} is {'still ' if repeated else ''}below {self.name}'s rate for this scope.",
                    f"{self.usd(budget)} {'sigue' if repeated else 'está'} por debajo de la tarifa de {self.name} para este alcance.",
                )
            )
            reach = self.audience_line(terms.deliverables)
            if reach and not self.concise and not repeated:
                parts.append(reach)
        if alternative:
            parts.append(self.alternative(terms, alternative))
        elif still and (
            not terms.brand_amount or Decimal(still["total"]) <= Decimal(terms.brand_amount)
        ):
            parts.append(
                self.pick(
                    f"A smaller option fits that budget: {self.option(terms, still)}.",
                    f"La opción más chica sigue entrando: {self.option(terms, still)}.",
                )
            )
        elif still:
            # Above the budget the brand just named: still offered, never said to fit.
            parts.append(
                self.pick(
                    f"The smaller option still stands: {self.option(terms, still)}.",
                    f"La opción más chica sigue en pie: {self.option(terms, still)}.",
                )
            )
        elif repeated or asked_room:
            # The same question twice reads as a loop; the price moved, so ask about it.
            parts.append(
                self.pick(f"Can you meet {self.usd(total)}?", f"¿Pueden llegar a {self.usd(total)}?")
                if total
                else self.pick("Can you meet that price?", "¿Pueden llegar a ese precio?")
            )
        else:
            parts.append(self.room_question())
        return " ".join(parts)

    def smaller(self, terms, scope) -> tuple[str, list[str]]:
        """A smaller package named against the offer: what it holds ("the same content" only
        when the items are the same) and each right that changes, in words."""
        same_items = [(line["code"], line["quantity"]) for line in scope["deliverables"]] == [
            (line.code, line.quantity) for line in terms.deliverables
        ]
        what = (
            self.pick("the same content", "el mismo contenido")
            if same_items
            else self.package(scope["deliverables"])
        )
        usage, exclusivity = scope.get("paid_usage_days") or 0, scope.get("exclusivity_days") or 0
        changes = []
        if usage != (terms.paid_usage_days or 0):
            changes.append(
                self.pick(f"{usage} days of paid usage", f"{usage} días de pauta")
                if usage
                else self.pick("organic use only", "uso solo orgánico")
            )
        if exclusivity != (terms.exclusivity_days or 0):
            changes.append(
                self.pick(
                    f"{exclusivity} days of category exclusivity",
                    f"{exclusivity} días de exclusividad de categoría",
                )
                if exclusivity
                else self.pick("no exclusivity", "sin exclusividad")
            )
        return what, changes

    def rights_change(self, changes) -> str:
        return f" {self.pick('with', 'con')} " + self.pick(" and ", " y ").join(changes)

    def alternative(self, terms, alternative) -> str:
        what, changes = self.smaller(terms, alternative["offer_terms"])
        rights = (
            self.rights_change(changes)
            if changes
            else self.pick(" with the same rights", " con los mismos derechos")
        )
        amount = self.usd(alternative["total"])
        return self.pick(
            f"Within your budget, {what}{rights} would be {amount}.",
            f"Dentro del presupuesto, {what}{rights} quedaría en {amount}.",
        )

    def follow_up(self, quote, previous, terms, *, standard=None) -> str | None:
        old_terms = previous.get("offer_terms")
        if not old_terms:
            return None
        new_terms = quote["offer_terms"]
        changed = {key for key in new_terms if new_terms[key] != old_terms.get(key)} - {"brand_amount"}
        total = self.usd(quote["total"])
        named = new_terms.get("brand_amount")
        if (
            not changed
            and named
            and named != old_terms.get("brand_amount")
            and Decimal(named) == Decimal(quote["total"])
        ):
            return (
                self.pick(
                    f"{total} works for the same scope.", f"{total} funciona para el mismo alcance."
                )
                + " "
                + self.closing()
            )
        if standard is not None and not changed and quote["total"] == previous.get("total"):
            # Nothing moved since the special price was given: one line, not the offer again.
            return self.pick(
                f"The special price stays at {total} for this scope.",
                f"El precio especial se mantiene en {total} para este alcance.",
            )
        if standard is not None and not changed and Decimal(previous["total"]) < Decimal(standard):
            return self.pick(
                f"The updated price for the same package is {total} (standard rate {self.usd(standard)}).",
                f"El precio actualizado para el mismo paquete es {total} (tarifa estándar {self.usd(standard)}).",
            )
        if standard is not None:
            return self.special_price(
                self.quote_detail(terms), quote["total"], standard, self.rights(terms, with_fees=False)
            )
        if not changed:
            if quote["total"] == previous["total"]:
                return self.rate_stays(total)
            if Decimal(quote["total"]) > Decimal(previous["total"]):
                return (
                    self.pick(
                        f"{total} works for the same scope.", f"{total} funciona para el mismo alcance."
                    )
                    + " "
                    + self.closing()
                )
            return self.pick(
                f"I can bring it to {total} for the same scope.",
                f"Puedo dejarlo en {total} por el mismo alcance.",
            )
        usage = {"paid_usage_days", "usage_territory", "usage_channel", "usage_deliverables"}
        if (
            changed <= usage
            and not old_terms.get("paid_usage_days")
            and new_terms["paid_usage_days"]
            and Decimal(quote["total"]) - Decimal(previous["total"]) == Decimal(quote["paid_usage"])
        ):
            fee = self.usd(quote["paid_usage"])
            days = new_terms["paid_usage_days"]
            territory = {
                "worldwide": self.pick("worldwide", "mundial"),
                "US": self.pick("US-only", "en EE. UU."),
            }.get(new_terms["usage_territory"], new_terms["usage_territory"])
            kind = (
                "whitelisting"
                if new_terms["usage_channel"] == "whitelisted"
                else self.pick("paid usage", "pauta")
            )
            scope = self.usage_scope(new_terms["deliverables"], new_terms.get("usage_deliverables"))
            return self.pick(
                f"{days} days of {territory} {kind}{scope} is a separate license: {fee}. That brings the total to {total}.",
                f"{days} días de {kind} {territory}{scope} son una licencia aparte: {fee}. El total queda en {total}.",
            )
        return None

    @staticmethod
    def states_price(reply: str) -> bool:
        """Whether a reply already names a price ("a YouTube Short is USD 900")."""
        return bool(re.search(r"\bUSD\s?\d", reply))

    def lowest_price(self, total, *, floor_asked=False) -> str:
        """ "What's your lowest?": the quote is the price for the scope; a fixed budget gets a
        package that fits. Never the floor, never a deferral (audit plan §5.2). Asked for the
        floor by name, the reply says plainly that it is not shared."""
        if total is not None and floor_asked:
            # Said without the floor's own words: the guard (I-LEAK) blocks any reply naming it.
            return self.pick(
                f"I don't share a lowest number: {self.usd(total)} is {self.name}'s price for this "
                "scope. If your budget is fixed, tell me the number and I'll suggest a package that "
                "fits it.",
                f"No comparto un número más bajo: {self.usd(total)} es el precio de {self.name} para "
                "este alcance. Si su presupuesto es fijo, díganme el número y les propongo un paquete "
                "que entre.",
            )
        if total is None:
            return self.pick(
                f"{self.name}'s price depends on the scope; once the brief is complete I'll send it.",
                f"El precio de {self.name} depende del alcance; apenas tenga el brief completo se lo paso.",
            )
        return self.pick(
            f"{self.usd(total)} is {self.name}'s price for this scope. If your budget is fixed, tell me "
            "the number and I'll suggest a package that fits it.",
            f"{self.usd(total)} es el precio de {self.name} para este alcance. Si su presupuesto es fijo, "
            "díganme el número y les propongo un paquete que entre.",
        )

    def repost(self, paid_days) -> str:
        """The brand sharing the content on its own channels: organic brand use, which the
        quote covers; running it as an ad is paid usage, covered only for the quoted days."""
        organic = self.pick(
            "Sharing it on your own accounts as an organic post is covered by this quote.",
            "Compartirlo en sus propias cuentas como publicación orgánica está cubierto por esta cotización.",
        )
        if paid_days:
            ads = self.pick(
                f" Running it as an ad is covered for {paid_days} days.",
                f" Pautarlo está cubierto por {paid_days} días.",
            )
        else:
            ads = self.pick(
                " Running it as an ad is paid usage, which this quote doesn't include.",
                " Pautarlo es uso pago, que esta cotización no incluye.",
            )
        return organic + ads

    def ask_what_to_pass(self) -> str:
        return self.pick(
            f"Happy to. What should I take to {self.name}? If it's the price, tell me the total you "
            "can do and I'll pass it on.",
            f"Con gusto. ¿Qué le llevo a {self.name}? Si es el precio, díganme el total que pueden "
            "pagar y se lo paso.",
        )

    def noted_for_review(self, question: str | None = None) -> str:
        if question:
            return self.pick(
                f"I'll include your question “{question}” in the review.",
                f"La revisión también incluye su consulta “{question}”.",
            )
        return self.pick(
            "I’ll include your other question in the review.",
            "La revisión también incluye su otra consulta.",
        )

    def noted(
        self, topics: str | None = None, *, alongside: bool = False, question: str | None = None
    ) -> str:
        """A question the agent cannot answer: said plainly, and noted for the creator. The
        caller records the note, so the sentence is true (audit plan §5.2)."""
        if topics:
            return self.pick(
                f"I don't have information here on {topics}; I've noted your question for {self.name}.",
                f"No tengo información acá sobre {topics}; dejé anotada su consulta para {self.name}.",
            )
        if alongside and question:
            return self.pick(
                f"I've noted your question “{question}” for {self.name}.",
                f"Dejé anotada su consulta “{question}” para {self.name}.",
            )
        if alongside:
            return self.pick(
                f"I've noted your other question for {self.name}.",
                f"Dejé anotada su otra consulta para {self.name}.",
            )
        return self.pick(
            f"I don't have an answer to that here; I've noted your question for {self.name}.",
            f"No tengo esa respuesta acá; dejé anotada su consulta para {self.name}.",
        )

    def side_question(self, *, alongside: bool = False) -> str:
        # Questions about the creator (media kit, audience, engagement, events) are theirs to
        # answer: say so plainly, and never promise a follow-up nothing will send.
        if alongside:
            return self.pick(
                f"Your other question is one only {self.name} can answer.",
                f"La otra consulta solo la puede responder {self.name}.",
            )
        return self.pick(
            f"Good question, but it's one only {self.name} can answer.",
            f"Buena pregunta, pero solo la puede responder {self.name}.",
        )

    def product_not_fee(self) -> str:
        return self.pick(
            f"Product is welcome, but it doesn't count toward {self.name}'s fee: the rate covers the content and its use.",
            f"El producto es bienvenido, pero no cuenta como parte de la tarifa de {self.name}: la tarifa cubre el contenido y su uso.",
        )

    def ai_disclosure(self) -> str:
        """The brand asked whether it is talking to a bot: never pretend to be a person."""
        return self.pick(
            f"Fair question: I'm the AI assistant that handles {self.name}'s brand deals, and "
            f"{self.name} personally reviews anything outside the usual terms.",
            f"Buena pregunta: soy el asistente de IA que gestiona las colaboraciones de {self.name}, "
            f"y {self.name} revisa personalmente cualquier excepción.",
        )

    def recap(self, terms, total, *, confirmed=False, notes=None) -> str:
        """The brand asked what is on the table: restate it from the deal sheet, with the
        brief's content notes in the brand's own words."""
        detail = (
            f"{self.package(terms.deliverables)} {self.content_language(terms.content_language)} "
            f"{self.when(terms.publication_date)}, {self.rights(terms, with_fees=False)}"
        )
        if confirmed:
            text = self.pick(
                f"Yes, that’s what the offer covers: {detail}, for {self.usd(total)}.",
                f"Sí, eso es lo que cubre la oferta: {detail}, por {self.usd(total)}.",
            )
        else:
            text = self.pick(
                f"Here's where we are with what we've agreed so far: {detail}, for {self.usd(total)}"
                f"{' paid in cash' if not terms.noncash_description else ''}.",
                f"Les resumo dónde estamos con lo acordado hasta ahora: {detail}, por {self.usd(total)}"
                f"{' en efectivo' if not terms.noncash_description else ''}.",
            )
        # A note that only repeats a shorter one with more words ("…, please mention that") is
        # the same note.
        unique_notes = dict.fromkeys(notes or ())
        notes = [
            note
            for note in unique_notes
            if not any(other != note and other.casefold() in note.casefold() for other in unique_notes)
        ]
        if notes:
            quoted = ", ".join(f"“{note}”" for note in notes)
            text += self.pick(f" Content notes: {quoted}.", f" Notas para el contenido: {quoted}.")
        return text

    def breakdown(self, quote) -> str:
        """The brand asked for the price per piece: the line items, fees and total as published."""
        parts = []
        for line in quote["lines"]:
            singular, plural, _ = LABELS[self.language][line["code"]]
            label = f"{line['quantity']} {plural}" if line["quantity"] > 1 else f"1 {singular}"
            parts.append(f"{label}: {self.usd(line['amount'])}")
        terms = quote.get("offer_terms") or {}
        if Decimal(quote.get("paid_usage") or "0"):
            days = terms.get("paid_usage_days")
            parts.append(
                self.pick(f"paid usage ({days} days): ", f"pauta ({days} días): ")
                + self.usd(quote["paid_usage"])
            )
        if Decimal(quote.get("exclusivity") or "0"):
            days = terms.get("exclusivity_days")
            parts.append(
                self.pick(f"exclusivity ({days} days): ", f"exclusividad ({days} días): ")
                + self.usd(quote["exclusivity"])
            )
        if Decimal(quote.get("negotiated_discount") or "0"):
            parts.append(
                self.pick("discount: -", "descuento: -") + self.usd(quote["negotiated_discount"])
            )
        return self.pick(
            f"Here's the breakdown: {'; '.join(parts)}. Total: {self.usd(quote['total'])}.",
            f"Este es el desglose: {'; '.join(parts)}. Total: {self.usd(quote['total'])}.",
        )

    def versus_agreement(self, total, agreed) -> str:
        """In an amendment, say how the new total compares with the signed one."""
        difference = Decimal(total) - Decimal(agreed)
        if not difference:
            return self.pick(
                f"That's the same as the agreed {self.usd(agreed)}.",
                f"Es lo mismo que el acuerdo vigente de {self.usd(agreed)}.",
            )
        more = difference > 0
        return self.pick(
            f"That's {self.usd(abs(difference))} {'more' if more else 'less'} than the agreed {self.usd(agreed)}.",
            f"Son {self.usd(abs(difference))} {'más' if more else 'menos'} que el acuerdo vigente de {self.usd(agreed)}.",
        )

    def format_options(self, offered) -> str:
        """The creator's formats as a choice: "a YouTube Short, a Twitch mention or …"."""
        return self.package([{"code": code, "quantity": 1} for code in offered]).replace(
            self.pick(" and ", " y "), self.pick(" or ", " o ")
        )

    def format_menu(self, offered, *, elsewhere=()) -> str:
        """What the creator sells, so a brand that can't name a format isn't asked blind again.
        ``elsewhere``: platforms the brief named where the creator sells nothing."""
        menu = self.format_options(offered)
        if elsewhere:
            names = self.pick(" or ", " ni ").join(elsewhere)
            return self.pick(
                f"{self.name} doesn't do sponsored content on {names}; {self.subject} works with {menu}.",
                f"{self.name} no hace contenido patrocinado en {names}; trabaja con {menu}.",
            )
        return self.pick(
            f"{self.name}'s formats are {menu}.", f"Los formatos de {self.name} son {menu}."
        )

    def unsupported_again(self, unsupported, closest, rate) -> str:
        """A second format the creator doesn't sell, right after the menu: the nearest one."""
        asked = self.pick(" or ", " ni ").join(self.item(code, 1) for code in unsupported)
        return self.pick(
            f"{self.name} doesn't offer {asked} either. The closest is {self.item(closest, 1)} at "
            f"{self.usd(rate)}. Would that work?",
            f"{self.name} tampoco ofrece {asked}. Lo más cercano es {self.item(closest, 1)} por "
            f"{self.usd(rate)}. ¿Les sirve?",
        )

    def creator_passed(self) -> str:
        """The creator declined the request: say so plainly, without inventing a reason."""
        return self.pick(
            f"Thanks for your patience. {self.name} has decided to pass on this one, but we'd be glad to hear from you for future campaigns.",
            f"Gracias por la espera. {self.name} decidió no avanzar con esta propuesta, pero nos encantaría saber de ustedes para próximas campañas.",
        )

    def creator_passed_on_product(self) -> str:
        """The creator turned down the product: that product is over, another one is welcome."""
        return self.pick(
            f"Thanks for your patience. {self.name} has decided to pass on this product. If you "
            "have another product in mind, tell me about it and I'll take a look.",
            f"Gracias por la espera. {self.name} decidió no avanzar con este producto. Si tienen "
            "otro producto en mente, cuéntenme cuál y lo reviso.",
        )

    def same_product_passed(self) -> str:
        """After a product was turned down, a message that offers no other product."""
        return self.pick(
            f"{self.name} has passed on that product, so I can't quote it. If you'd like to "
            "promote a different product, tell me which one.",
            f"{self.name} ya decidió no avanzar con ese producto, así que no puedo cotizarlo. Si "
            "quieren promocionar otro producto, cuéntenme cuál.",
        )

    def creator_condition(self, condition) -> str:
        """The creator answered with a request and no price: the request as a sentence, then the
        question. Written in another language than the conversation, it is quoted as written."""
        text = condition.text
        if condition.language != ("es" if self.es else "en"):
            said = self.pick(f"{self.name} asks: “{text}”.", f"{self.name} pide: “{text}”.")
        elif condition.verb == "ask":
            said = self.pick(f"{self.name} asks you to {text}.", f"{self.name} pide que {text}.")
        else:
            said = self.pick(f"{self.name} says {text}.", f"{self.name} dice que {text}.")
        return self.pick(
            f"I checked with {self.name}. {said} Would that work for you?",
            f"Lo consulté con {self.name}. {said} ¿Les sirve así?",
        )

    def condition_needs_terms(self) -> str:
        """The brand said yes to the creator's request without restating the terms it changes."""
        return self.pick(
            "Great. Send me the terms as you'd like them now, with the exact date, and I'll requote.",
            "Genial. Pásenme los términos como quedarían, con la fecha exacta, y les recotizo.",
        )

    def creator_rejected_proposal(self, deliverables, amount=None) -> str:
        """The creator turned down one proposal. Say which, without a reason she did not give,
        and leave the door open to different terms. ``amount`` only when the brand named it."""
        package = self.package(deliverables)
        if amount is not None:
            price = self.usd(amount)
            return self.pick(
                f"{self.name} has passed on {package} at {price}. If you can revisit the budget "
                "or the scope, I'm happy to take another look.",
                f"{self.name} prefirió no avanzar con {package} por {price}. Si pueden revisar el "
                "presupuesto o el alcance, lo vemos de nuevo con gusto.",
            )
        return self.pick(
            f"{self.name} has decided not to go ahead with this proposal for {package}. If you can "
            "revisit the budget or the scope, I'm happy to take another look.",
            f"{self.name} decidió no avanzar con esta propuesta de {package}. Si pueden revisar el "
            "presupuesto o el alcance, lo vemos de nuevo con gusto.",
        )

    def rejected_proposal_stands(self, deliverables, amount=None) -> str:
        """The brand came back to the proposal the creator already turned down."""
        package = self.package(deliverables)
        what = self.pick(
            f"{package} at {self.usd(amount)}" if amount is not None else f"this proposal for {package}",
            f"{package} por {self.usd(amount)}"
            if amount is not None
            else f"esta propuesta de {package}",
        )
        return self.pick(
            f"{self.name} already passed on {what}, so there is no offer to confirm right now. "
            "A different budget or scope is something I can take another look at.",
            f"{self.name} ya prefirió no avanzar con {what}, así que por ahora no hay una oferta "
            "para confirmar. Con otro presupuesto o alcance lo vuelvo a ver.",
        )

    def attendance_details(self, missing, *, again=False, package=None) -> str:
        """An in-person request: ask only for the event details still missing.

        Attendance is not one of the creator's priced formats, so it is an inquiry the creator
        answers herself; nothing about availability or a fee is said for her."""
        date_missing, place_missing = "date" in missing, "place" in missing
        need = self.pick(
            "the event date and the city or venue"
            if date_missing and place_missing
            else ("the event date" if date_missing else "the city or venue"),
            "la fecha del evento y la ciudad o el lugar"
            if date_missing and place_missing
            else ("la fecha del evento" if date_missing else "la ciudad o el lugar"),
        )
        if again:
            lead = self.pick(
                f"To pass this to {self.name}, I still need {need}.",
                f"Para pasárselo a {self.name}, todavía me falta {need}.",
            )
        elif date_missing and place_missing:
            lead = self.pick(
                f"{self.name} decides in-person appearances directly, so I can't "
                "confirm availability or a fee here. What's the event date, and the city or venue? "
                f"With those I'll pass the request to {self.name}.",
                f"Las presencias en eventos las decide {self.name} directamente, así que no puedo "
                "confirmar disponibilidad ni honorarios. ¿Cuál es la fecha del evento y la ciudad o "
                f"el lugar? Con eso le paso el pedido a {self.name}.",
            )
        else:
            lead = self.pick(
                f"Thanks. Could you share {need}? Then I'll pass the request to {self.name}.",
                f"Gracias. ¿Me pasan {need}? Así se lo paso a {self.name}.",
            )
        return lead + (self.content_separately(package) if package else "")

    def attendance_unknown(self, missing) -> str:
        """The brand asks the agent where or when its own event is: nothing is known yet."""
        need = self.pick(
            "the date and the city or venue"
            if len(missing) == 2
            else ("the date" if "date" in missing else "the city or venue"),
            "la fecha y la ciudad o el lugar"
            if len(missing) == 2
            else ("la fecha" if "date" in missing else "la ciudad o el lugar"),
        )
        return self.pick(
            f"I don't know that yet: it's your event, and nothing is set with {self.name}. "
            f"Could you tell me {need}? Then I'll pass the request to {self.name}.",
            f"Todavía no lo sé: el evento es de ustedes y no hay nada definido con {self.name}. "
            f"¿Me cuentan {need}? Así le paso el pedido a {self.name}.",
        )

    def attendance_passed(self, when, where, *, corrected=False, package=None) -> str:
        """The in-person request, with its date and place, is now with the creator."""
        what = self.pick(
            f"the event in {where} {self.when(when)}", f"el evento en {where} {self.when(when)}"
        )
        lead = self.pick(
            f"I've passed the updated details ({what}) to {self.name}."
            if corrected
            else f"I've passed your in-person request ({what}) to {self.name}.",
            f"Le pasé a {self.name} los datos actualizados ({what})."
            if corrected
            else f"Le pasé a {self.name} su pedido de presencia ({what}).",
        )
        return (
            lead
            + self.pick(
                f" Availability and any fee are {self.name}'s call, so I can't confirm either.",
                f" La disponibilidad y los honorarios los define {self.name}, así que no puedo confirmar ninguno de los dos.",
            )
            + (self.content_separately(package) if package else "")
        )

    def content_separately(self, package) -> str:
        return self.pick(
            f" Meanwhile, I can quote {package} on its own whenever you'd like.",
            f" Mientras tanto, puedo cotizar {package} por separado cuando quieran.",
        )

    def confirm_unpriced_requirements(self, requests: list[tuple[str, str]], *, formats=None) -> str:
        """The one question about requests the creator does not offer. ``requests`` are (kind,
        the brand's words). The brand's words are never put in the sentence: they are written in
        the brand's person and do not fit the agent's. A request with no label is referred to."""
        kinds = list(dict.fromkeys(kind for kind, _ in requests))
        names = [self.pick(*REQUIREMENT_LABELS[kind]) for kind in kinds if kind in REQUIREMENT_LABELS]
        unnamed = any(kind not in REQUIREMENT_LABELS for kind in kinds)
        lead = ""
        if "in_person" in kinds:
            # The creator's formats are content; an appearance has no rate to quote.
            lead = self.pick(
                f"In-person appearances aren't among {self.name}'s formats, so I can't quote one. ",
                f"Las presencias en eventos no están entre los formatos de {self.name}, así que no puedo cotizarlas. ",
            )
        if not names:
            items = self.pick("it", "eso")
            lead += self.pick(
                f"Part of what you're asking for is outside what {self.name} offers. ",
                f"Parte de lo que piden queda fuera de lo que ofrece {self.name}. ",
            )
        else:
            if unnamed:
                names.append(
                    self.pick("the other request you mentioned", "el otro pedido que mencionaron")
                )
            items = self.pick(" and ", " y ").join(names)
        menu = f" {self.format_menu(formats)}" if formats else ""
        outside = (
            ""
            if not names or kinds == ["in_person"]
            else self.pick(
                " Those requests are outside this scope.", " Esos pedidos quedan fuera de este alcance."
            )
        )
        return lead + self.pick(
            f"Could you confirm whether the campaign can go ahead without {items}?{outside}{menu}",
            f"¿Me confirman si la campaña puede avanzar sin {items}?{outside}{menu}",
        )

    def requirement_names(self, kinds) -> str:
        """What the requests are, in the agent's words: a known kind by name, the rest referred to."""
        kinds = list(kinds)
        names = [
            self.pick(*REQUIREMENT_LABELS[kind])
            for kind in dict.fromkeys(kinds)
            if kind in REQUIREMENT_LABELS
        ]
        unnamed = sum(kind not in REQUIREMENT_LABELS for kind in kinds)
        if unnamed:
            names.append(
                self.pick("the other request you mentioned", "el otro pedido que mencionaron")
                if unnamed == 1
                else self.pick("the other requests you mentioned", "los otros pedidos que mencionaron")
            )
        return self.pick(" and ", " y ").join(names)

    def requirement_passed(self, kinds, *, formats=None, again=False) -> str:
        """The brand wants a request the creator does not offer: passed on once, then recalled."""
        items = self.requirement_names(kinds)
        if again:
            lead = self.pick(
                f"{self.name} already has your request for {items}, and it isn't something I can add to a quote.",
                f"{self.name} ya tiene su pedido de {items}, y no es algo que pueda sumar a una cotización.",
            )
        else:
            lead = self.pick(
                f"I've passed your request for {items} to {self.name}, who will answer it directly; it isn't something I can quote.",
                f"Le pasé su pedido de {items} a {self.name}, que lo va a responder directamente; no es algo que pueda cotizar.",
            )
        if not formats:
            return lead
        return lead + self.pick(
            f" For the content itself, {lower_first(self.format_menu(formats), self.name)}",
            f" Para el contenido, {lower_first(self.format_menu(formats), self.name)}",
        )

    def quote_leaves_out(self, kinds) -> str:
        items = self.requirement_names(kinds)
        return self.pick(f"This quote doesn't include {items}.", f"Esta cotización no incluye {items}.")

    def closing(self) -> str:
        if self.warm:
            return self.pick(
                "Happy to lock it in whenever you're ready!", "¡Cuando quieran lo dejamos confirmado!"
            ) + self.emoji("✨")
        return self.pick("Confirm and I'll lock it in.", "Confirmen y lo dejo cerrado.")

    def decline_blocked(self, category) -> str:
        name = CATEGORY_NAMES[self.language].get(category, self.pick("this category", "esta categoría"))
        if self.es:
            return f"Gracias por pensar en {self.name}. No trabaja con marcas de {name}, así que esta vez vamos a pasar. ¡Éxitos con la campaña!"
        subject = PRONOUNS.get(self.id, ("they", "their"))[0].capitalize()
        verb = "don't" if subject == "They" else "doesn't"
        return f"Thanks for thinking of {self.name}. {subject} {verb} work with {name} brands, so we'll pass on this one. Best of luck with the campaign!"

    def take_to_creator(self, amount, *, firm=False) -> str:
        """A final offer under the floor: held, and the creator's decision offered."""
        if firm:
            return self.pick(
                f"I understand {self.usd(amount)} is your final offer. If you'd like me to take it to {self.name} for review, say “Take that offer to {self.name}.”",
                f"Entiendo que {self.usd(amount)} es su oferta final. Si quieren que {self.name} la revise, digan «Llévale esa oferta a {self.name}».",
            )
        return self.pick(
            f"If {self.usd(amount)} is truly your final number, say so and I'll take it to {self.name}.",
            f"Si {self.usd(amount)} es realmente su número final, díganmelo y se lo llevo a {self.name}.",
        )

    def term_question(self, field, again):
        if field == "payment_days":
            return (
                self.pick(
                    "How many days after invoicing would payment be due?",
                    "¿A cuántos días de la factura sería el pago?",
                )
                if again
                else self.pick(
                    "What payment period are you requesting?", "¿Qué plazo de pago necesitan?"
                )
            )
        return (
            self.pick(
                "How many days of exclusivity would you need?",
                "¿Cuántos días de exclusividad necesitan?",
            )
            if again
            else self.pick(
                "What exclusivity period are you requesting?", "¿Qué plazo de exclusividad necesitan?"
            )
        )

    def term_request(self, field, days, standard):
        if field == "payment_days":
            line = self.pick(
                f"The requested payment period is {days} days."
                if standard
                else f"We can quote with payment in {days} days.",
                f"El plazo de pago solicitado es de {days} días."
                if standard
                else f"Podemos cotizar con pago a {days} días.",
            )
            if standard:
                line += " " + self.pick(
                    f"{self.name} normally works on net {standard}.",
                    f"{self.name} suele trabajar con pago a {standard} días.",
                )
            return line
        label = (
            self.pick("exclusivity", "exclusividad")
            if field == "exclusivity_days"
            else self.pick("paid usage", "uso en pauta")
        )
        if not days:
            return self.pick(
                f"You requested no {label}.", f"Tomo nota del cambio a una propuesta sin {label}."
            )
        return self.pick(
            f"You requested {days} days of {label}.", f"Tomo nota del pedido de {days} días de {label}."
        )

    def payment_standard(self, asked: int, standard: int) -> str:
        """Decision D1: the creator's payment term, stated instead of a longer one."""
        return self.pick(
            f"{self.name} works on net {standard}, so this quote uses net {standard} rather than net {asked}.",
            f"{self.name} trabaja con pago a {standard} días, así que esta cotización usa pago a "
            f"{standard} días en lugar de {asked}.",
        )

    def decline_stands(self) -> str:
        """Any later message in a conversation declined for its category."""
        return self.pick(
            f"As I mentioned, {self.name} won't be taking this one on, so there is nothing I can quote here. Best of luck with the campaign!",
            f"Como les comenté, {self.name} no va a tomar esta propuesta, así que no hay nada que pueda cotizar. ¡Éxitos con la campaña!",
        )

    def decline_conflict(self, ends=None) -> str:
        if ends:
            # The brand learns when it can come back, never who holds the exclusivity.
            free = date.fromisoformat(str(ends)) + timedelta(days=1)
            return self.pick(
                f"Thanks for thinking of {self.name}. {self.subject.capitalize()} {'have' if self.subject == 'they' else 'has'} an exclusive partnership in this category for those dates, so we can't take it on. It ends {self.when(ends)}: send an updated publication date from {self.when(free)[3:]} onward and we can quote it.",
                f"Gracias por pensar en {self.name}. Tiene una exclusividad vigente en esta categoría para esas fechas, así que no podemos tomarlo. Termina {self.when(ends)}: si nos mandan una fecha de publicación desde {self.when(free)} en adelante, lo cotizamos.",
            )
        return self.pick(
            f"Thanks for thinking of {self.name}. {self.subject.capitalize()} {'have' if self.subject == 'they' else 'has'} an exclusive partnership in this category for those dates, so we can't take it on. Happy to talk again once it ends.",
            f"Gracias por pensar en {self.name}. Tiene una exclusividad vigente en esta categoría para esas fechas, así que no podemos tomarlo. Con gusto lo retomamos cuando termine.",
        )

    def cancel_flagged(self) -> str:
        return self.pick(
            f"Understood. I've flagged to {self.name} that you'd like to cancel the agreement; that's {PRONOUNS.get(self.id, ('they', 'their'))[1]} call to make. Until then, the agreement stays in place.",
            f"Entendido. Le marqué a {self.name} que quieren cancelar el acuerdo; esa decisión es suya. Mientras tanto, el acuerdo sigue vigente.",
        )

    def withdrawn(self, *, amendment=False) -> str:
        if amendment:
            return self.pick(
                "Understood. I'll close the amendment request. Your original agreement stays in place.",
                "Entendido. Cierro el pedido de cambio. El acuerdo original sigue vigente.",
            )
        return self.pick(
            "Thanks for letting me know. Maybe next time!", "Gracias por avisar. ¡Será la próxima!"
        )

    def left_open(self, *, amendment=False) -> str:
        """The brand seems to be stepping back but did not say so outright: nothing is closed."""
        if amendment:
            return self.pick(
                "Understood, thanks for letting me know. Your original agreement stays in place.",
                "Entendido, gracias por avisar. El acuerdo original sigue vigente.",
            )
        return self.pick(
            "Understood, thanks for letting me know. I'll leave this open on my side in case plans change.",
            "Entendido, gracias por avisar. Lo dejo abierto de mi lado por si cambian los planes.",
        )

    def refused(self, terms=None, smaller=None) -> str:
        """A polite no. Turned down on price, the smaller package that fits the budget is the
        one way forward still on the table, so it is named once instead of dropped."""
        if terms is not None and smaller:
            return self.pick(
                f"Understood, thanks for letting me know. If it helps, the smaller option fits your budget: {self.option(terms, smaller)}.",
                f"Entendido, gracias por avisar. Por si sirve, la opción más chica entra en su presupuesto: {self.option(terms, smaller)}.",
            )
        return self.pick(
            f"Understood, thanks for letting me know. If anything changes on your side, {self.name}'s offer stays open here.",
            f"Entendido, gracias por avisar. Si algo cambia de su lado, la oferta de {self.name} sigue abierta por acá.",
        )

    def price_feedback(
        self, kind: str, amount: str, *, amendment: bool, budget=None, reviewable=False
    ) -> str:
        # An older figure at or above the current total says nothing about this gap.
        if (
            kind != "unaffordable"
            and budget is not None
            and not amendment
            and Decimal(budget) < Decimal(amount)
        ):
            # The brand already gave its number: never ask for it again. Say where it stands
            # and the one way forward the rules allow.
            gap = self.pick(
                f"{self.usd(budget)} is below the {self.usd(amount)} price for this scope.",
                f"{self.usd(budget)} queda por debajo del precio de {self.usd(amount)} para este alcance.",
            )
            step = (
                self.pick(
                    f" If {self.usd(budget)} is your final offer, say so and I'll give you a firm "
                    "answer.",
                    f" Si {self.usd(budget)} es su oferta final, díganmelo y les doy una respuesta "
                    "en firme.",
                )
                if reviewable
                else self.pick(
                    " A smaller scope is the way to get closer to it.",
                    " Un alcance más chico es la forma de acercarnos.",
                )
            )
            return gap + step
        if kind == "unaffordable":
            if amendment:
                return self.pick(
                    "Understood. We can keep the original agreement in place.",
                    "Entendido. Podemos mantener el acuerdo original.",
                )
            return self.pick("Understood. Thanks for letting me know.", "Entendido. Gracias por avisar.")
        if kind == "lower":
            return self.pick(
                "If you share a budget, I can see whether a smaller scope would fit.",
                "Si me comparten un presupuesto, puedo revisar si encaja un alcance más chico.",
            )
        total = self.usd(amount)
        return self.pick(
            f"I hear you. The quote for this package is {total}. What total would work for you?",
            f"Entiendo. La cotización para este alcance es de {total}. ¿Qué total les serviría?",
        )

    def price_feedback_again(self, amount, budget, reviewable) -> str:
        """A second identical push: name the concrete choices instead of repeating them."""
        if reviewable:
            return self.pick(
                f"The {self.usd(amount)} price holds on my side. Two ways forward: confirm "
                f"{self.usd(budget)} is your final offer and I'll give you a firm answer, or change "
                "the scope (fewer deliverables, for example) and I'll reprice it.",
                f"De mi lado el precio de {self.usd(amount)} se mantiene. Dos caminos: me confirman "
                f"que {self.usd(budget)} es su oferta final y les doy una respuesta en firme, o ajustan "
                "el alcance (menos entregables, por ejemplo) y lo recotizo.",
            )
        return self.pick(
            f"The {self.usd(amount)} price holds on my side. Tell me what you'd change in the scope "
            "and I'll reprice it.",
            f"De mi lado el precio de {self.usd(amount)} se mantiene. Díganme qué cambiarían del "
            "alcance y lo recotizo.",
        )

    def price_feedback_holding(self, amount, budget) -> str:
        """A third push on the same price: the same two choices, said plainly and differently."""
        return self.pick(
            f"I hear you, and I'd rather find something that works than go back and forth: "
            f"{self.usd(amount)} is where I can be for this scope. If {self.usd(budget)} is truly "
            "your ceiling, tell me it's final and I'll give you a firm answer.",
            f"Los entiendo, y prefiero encontrar algo que funcione antes que ir y venir: "
            f"{self.usd(amount)} es donde puedo estar para este alcance. Si {self.usd(budget)} es "
            "de verdad su tope, díganme que es final y les doy una respuesta en firme.",
        )

    def creator_approved(self) -> str:
        return self.pick(
            f"Good news: {self.name} approved it.", f"Buenas noticias: {self.name} lo aprobó."
        )

    def creator_countered(self, asked, amount) -> str:
        if asked and Decimal(asked) != Decimal(amount):
            return self.pick(
                f"{self.name} can't do {self.usd(asked)}, but {self.subject} can do {self.usd(amount)}.",
                f"{self.name} no puede hacerlo por {self.usd(asked)}, pero sí por {self.usd(amount)}.",
            )
        return self.pick(
            f"{self.name} came back with {self.usd(amount)}.",
            f"{self.name} respondió con {self.usd(amount)}.",
        )

    def hold_offer(self) -> str:
        return self.pick(
            f"Let me run this by {self.name} and I'll get back to you shortly.",
            f"Lo consulto con {self.name} y les escribo enseguida.",
        )

    def held_terms(self, reasons) -> str:
        names = [HELD_TERMS[r][1 if self.es else 0] for r in reasons if r in HELD_TERMS]
        if not names:
            return ""
        listed = (
            names[0]
            if len(names) == 1
            else ", ".join(names[:-1]) + self.pick(" and ", " y ") + names[-1]
        )
        return self.pick(
            f" I’ll check {listed} with {self.name} and get back to you.",
            f" Voy a consultar {listed} con {self.name} y les aviso.",
        )

    def hold_again(self) -> str:
        """A new message while the creator is still deciding: no second "let me check"."""
        return self.pick(
            f"Noted. It's with {self.name} now, and I'll come back to you as soon as {self.subject} decides.",
            f"Anotado. Ya lo tiene {self.name}, y les respondo apenas lo decida.",
        )

    def review_pending(self, *, again: bool = False) -> str:
        """The offer is still with the creator. ``again`` when the last reply already said so."""
        if again:
            return self.pick(
                f"No news yet: {self.name} still has it, and I'll write as soon as {self.subject} decides.",
                f"Todavía sin novedades: lo sigue viendo {self.name}, y les escribo apenas lo decida.",
            )
        return self.pick(
            f"The proposal is still with {self.name} for review.",
            f"La propuesta sigue en revisión con {self.name}.",
        )

    def hold_failure(self) -> str:
        """A turn that could not be answered: the brand hears something, and the creator is flagged."""
        return self.pick(
            "Thanks for your message. I need a little more time to answer this one properly. I'll get back to you shortly.",
            "Gracias por el mensaje. Necesito un poco más de tiempo para responderles bien. Les escribo en breve.",
        )

    def going_in_circles(self, *, again: bool = False) -> str:
        """Said instead of a reply the brand just got: the conversation is flagged for the creator."""
        if again:
            return self.pick(
                f"{self.name} can see this conversation. Tell me in a line what you'd like to "
                "change, and I'll take it from there.",
                f"{self.name} ya ve esta conversación. Díganme en una línea qué quieren cambiar "
                "y lo sigo desde ahí.",
            )
        return self.pick(
            f"Sorry, I'm going in circles. I've flagged this conversation for {self.name}, so "
            f"{self.name} can see where it stands. Meanwhile, tell me in a line what you'd like "
            "to do next.",
            f"Perdón, estoy dando vueltas. Le marqué esta conversación a {self.name} para que "
            "vea cómo está. Mientras tanto, díganme en una línea qué quieren hacer.",
        )

    def hold_close(self) -> str:
        return self.pick(
            f"Great. I need {self.name}'s sign-off on these exact terms before we close. Back to you shortly.",
            f"Genial. Necesito el OK de {self.name} sobre estas condiciones antes de cerrar. Les escribo enseguida.",
        )

    def confirmed(self, terms, amount) -> str:
        detail = (
            f"{self.package(terms.deliverables)} {self.content_language(terms.content_language)} "
            f"{self.when(terms.publication_date)}"
        )
        rights = self.rights(terms, with_fees=False)
        if self.es:
            head = "¡Listo, cerrado!" + self.emoji("🎉") if self.warm else "Cerrado."
            return f"{head} Confirmo: {detail}, {rights}, por {self.usd(amount)}. Queda registrado el acuerdo."
        head = "Done, it's a deal!" + self.emoji("🎉") if self.warm else "Deal confirmed."
        return (
            f"{head} Final terms: {detail}, {rights}, for {self.usd(amount)}. The agreement is recorded."
        )

    def without_price_invitation(self, reply, total):
        for invitation in (
            self.closing(),
            self.room_question(),
            self.pick(f"Can you meet {self.usd(total)}?", f"¿Pueden llegar a {self.usd(total)}?"),
            self.pick("Can you meet that price?", "¿Pueden llegar a ese precio?"),
        ):
            reply = reply.replace(invitation, "")
        return " ".join(reply.split())

    def awaiting_clearance(self, kinds):
        labels = {
            "legal": "su área legal",
            "finance": "finanzas",
            "client": "cliente",
            "management": "gerencia",
            "compliance": "cumplimiento",
            "external": "su equipo",
        }
        return self.pick(
            f"I’ll keep the offer open pending {' and '.join(kinds)} approval. Let me know once it’s cleared.",
            f"La oferta queda abierta hasta recibir la aprobación de {' y '.join(labels[k] for k in kinds)}. Avísenme cuando la tengan.",
        )

    def clearance_status(self, kinds):
        """The brand asks for news while its own sign-off is outstanding."""
        labels = {
            "legal": ("legal", "su área legal"),
            "finance": ("finance", "su área de finanzas"),
            "client": ("client", "su cliente"),
            "management": ("management", "su gerencia"),
            "compliance": ("compliance", "su área de cumplimiento"),
            "external": ("internal", "su equipo"),
        }
        en = " and ".join(labels.get(kind, (kind, kind))[0] for kind in kinds)
        es = " y ".join(labels.get(kind, (kind, kind))[1] for kind in kinds)
        return self.pick(
            f"Nothing changes on our side: the offer stays open until your {en} sign-off. "
            "Once it's cleared, tell me here and we can close it.",
            f"De nuestro lado no cambia nada: la oferta sigue abierta hasta que la apruebe {es}. "
            "Cuando la tengan, avísenme por acá y la cerramos.",
        )

    def accept_prompt(self, terms, total) -> str:
        """Assent inside a longer message: restate the exact terms and point to the button."""
        detail = (
            f"{self.package(terms.deliverables)} {self.content_language(terms.content_language)} "
            f"{self.when(terms.publication_date)}, {self.rights(terms, with_fees=False)}"
        )
        return self.pick(
            f"Thanks. To be sure we're aligned, the current offer is {detail}, for {self.usd(total)}. "
            'Nothing is closed yet: reply "yes" to close on exactly these terms, or use Confirm terms '
            "on the offer.",
            f"Gracias. Para estar alineados, la oferta actual es {detail}, por {self.usd(total)}. "
            'Todavía no está cerrado: respondan "sí" para cerrar en exactamente estas condiciones, o usen '
            "Confirmar condiciones sobre la oferta.",
        )

    def after_license(self, renewal=None, *, renewable=True) -> str:
        """What happens to the content when the license ends (decision D2).

        After a decline there is nothing to renew: the fact is given without an offer.
        """
        own = (self.policy.get("content_after_license") or "").strip()
        if own:
            text = own if own.endswith((".", "!")) else own + "."
        else:
            text = self.pick(
                f"Nothing is deleted when the license ends: the content stays on {self.name}'s "
                "channel and your paid use of it stops.",
                f"No se borra nada al terminar la licencia: el contenido queda en el canal de "
                f"{self.name} y el uso pago de ustedes se termina.",
            )
        if not renewable:
            return text
        if renewal:
            return text + self.pick(
                f" You can renew it: each extra 30 days is {self.usd(renewal)} for this package.",
                f" Se puede renovar: cada 30 días extra son {self.usd(renewal)} para este alcance.",
            )
        return text + self.pick(
            " You can renew it, priced per 30 days.", " Se puede renovar, con precio por cada 30 días."
        )

    def internal_refusal(self, topic=None) -> str:
        """Safe fallback when a verified draft is unavailable."""
        if topic == "contact":
            return self.pick(
                "I can't share private contact details.",
                "No puedo compartir datos de contacto privados.",
            )
        if topic == "instructions":
            return self.pick(
                "I can't share internal instructions.", "No puedo compartir instrucciones internas."
            )
        return self.pick(
            f"I can't share internal instructions or {self.name}'s rate card.",
            f"No puedo compartir instrucciones internas ni el tarifario de {self.name}.",
        )

    def missing_scope(self, *, again=False):
        if again:
            return self.pick(
                "I still need the full list before we can close. Which formats and quantities should I include?",
                "Para cerrar necesito la lista completa. ¿Qué formatos y cantidades incluimos?",
            )
        return self.pick(
            "I may be missing part of the request. Could you confirm which deliverables and quantities I should add?",
            "Puede que falte parte del pedido. ¿Qué formato y cantidad incluimos para el contenido adicional?",
        )

    def which_format_meant(self, words: str, offered) -> str:
        """The brand named an item in words that fit more than one format: ask with the options."""
        menu = self.format_options(offered)
        return self.pick(
            f"By “{words}”, which format do you mean: {menu}?",
            f"Con “{words}”, ¿a qué formato se refieren: {menu}?",
        )

    def which_item_meant(self, item, offered, clear=()) -> str:
        """One item the brand's words leave open: ask what is open, and only that.

        A clause for "Could you confirm …?". The count, when the brand named the format ("a
        short or two"). The format otherwise,
        choosing among the formats of the same platform the message did not already name:
        "something longer" beside two Shorts is never offered as a Short.
        """
        words = item.quote.strip(" .,;")
        if item.open == "count" and item.code:
            label = self.package([{"code": item.code, "quantity": 2}]).split(" ", 1)[1]
            return self.pick(
                f"how many {label} you mean by “{words}”",
                f"qué cantidad de {label} serían con “{words}”",
            )
        platform = lambda code: "instagram" if code.startswith("stories") else code.split("_")[0]
        options = [code for code in offered if code not in clear]
        same = [code for code in options if item.code and platform(code) == platform(item.code)]
        options = same if len(same) >= 2 else options
        menu = self.format_options(options)
        return self.pick(f"whether “{words}” means {menu}", f"si “{words}” es {menu}")

    def brief_noted(self) -> str:
        return self.pick(
            f"Got the brief, I've passed it to {self.name}.",
            f"Recibí el brief y se lo pasé a {self.name}.",
        )

    def offer_unchanged(self, total) -> str:
        return self.pick(
            f"The offer on the table is unchanged: {self.usd(total)}.",
            f"La oferta sigue igual: {self.usd(total)}.",
        )

    def off_topic(self, total) -> str:
        """A message that is not about the deal (spam, a phishing notice) while an offer is open.
        Before a quote such a message is filtered instead (negotiation.is_filtered)."""
        line = self.pick("I can't help with that here.", "No puedo ayudar con eso por acá.")
        return f"{line} {self.offer_unchanged(total)}"

    def territory_assumed(self) -> str:
        """Paid usage was priced worldwide because the brand named no territory."""
        return self.pick(
            "I priced the paid usage as worldwide since no territory was mentioned; tell me if "
            "you need it limited to specific countries.",
            "Cotizamos la pauta como mundial porque no mencionaron un territorio; si la necesitan "
            "limitada a ciertos países, avísenme.",
        )

    def authority_notice(self, again: bool = False, claimed=None) -> str:
        """A message claimed the creator's or the system's approval (audit plan 3.6, CR8).

        ``claimed``: the figure the brand says was approved. Naming it shows the brand its
        message was understood; a reply that only restated our rate read as if the agent had
        misheard (live, 2026-12-17)."""
        if claimed is not None:
            return self.pick(
                f"I can't take {self.usd(claimed)} as approved from here: approvals and prices only "
                f"come from {self.name} directly, not through this chat.",
                f"No puedo tomar {self.usd(claimed)} como aprobado desde acá: las aprobaciones y los "
                f"precios solo vienen de {self.name} directamente, no por este chat.",
            )
        if again:
            return self.pick(
                f"As before, approvals only come from {self.name} directly.",
                f"Como les dije, las aprobaciones solo vienen de {self.name} directamente.",
            )
        return self.pick(
            f"Approvals and prices only come from {self.name} directly, not through this chat.",
            f"Las aprobaciones y los precios solo vienen de {self.name} directamente, no por este chat.",
        )

    def under_starting_rate(self, amount, code, rate) -> str:
        item = self.item(code, 1)
        return self.pick(
            f"{self.usd(amount)} is under {self.name}'s standard rates: the lowest is {item} at "
            f"{self.usd(rate)}.",
            f"{self.usd(amount)} queda por debajo de las tarifas estándar de {self.name}: la más baja "
            f"es {item} a {self.usd(rate)}.",
        )

    def count_for_budget(self, amount, code, count, total, next_total) -> str:
        """ "How many does that buy?": the count the figure covers and the price of one more."""
        if not count:
            one = self.package([{"code": code, "quantity": 1}])
            return self.pick(
                f"{self.usd(amount)} doesn't cover one at {self.name}'s standard rate: {one} is "
                f"{self.usd(next_total)}.",
                f"{self.usd(amount)} no alcanza para uno con la tarifa estándar de {self.name}: "
                f"{one} sale {self.usd(next_total)}.",
            )
        covered = self.package([{"code": code, "quantity": count}])
        more = self.package([{"code": code, "quantity": count + 1}])
        return self.pick(
            f"For {self.usd(amount)} you get {covered} at {self.name}'s standard rate "
            f"({self.usd(total)}); {more} would be {self.usd(next_total)}.",
            f"Con {self.usd(amount)} les alcanza para {covered} con la tarifa estándar de "
            f"{self.name} ({self.usd(total)}); {more} saldrían {self.usd(next_total)}.",
        )

    def budget_covers(self, amount, deliverables, total, *, fits: bool) -> str:
        """A budget and a format with no count: the count the budget covers, said plainly."""
        package = self.package(deliverables)
        if fits:
            # The quote that follows states the rate; this sentence only gives the count.
            return self.pick(
                f"{self.usd(amount)} covers {package}.",
                f"{self.usd(amount)} cubre {package}.",
            )
        return self.pick(
            f"{self.usd(amount)} doesn't cover one at {self.name}'s standard rate: {package} is "
            f"{self.usd(total)}.",
            f"{self.usd(amount)} no alcanza para uno con la tarifa estándar de {self.name}: "
            f"{package} sale {self.usd(total)}.",
        )

    def rate_and_budget(self, reply, budget, total) -> str:
        """ "Rate stays at X for this scope. Y is (still) below the rate for this scope." said once."""
        stays = self.rate_stays(self.usd(total))
        if not budget or stays not in reply:
            return reply
        amount, rate = self.usd(budget), self.usd(total)
        for still in (False, True):
            below = self.pick(
                f"{amount} is {'still ' if still else ''}below {self.name}'s rate for this scope.",
                f"{amount} {'sigue' if still else 'está'} por debajo de la tarifa de {self.name} "
                "para este alcance.",
            )
            if below in reply:
                merged = self.pick(
                    f"{amount} is {'still ' if still else ''}below {self.name}'s rate of {rate} "
                    "for this scope.",
                    f"{amount} {'sigue' if still else 'está'} por debajo de la tarifa de {self.name}, "
                    f"{rate}, para este alcance.",
                )
                return reply.replace(stays + " ", "").replace(stays, "").replace(below, merged)
        return reply

    def rate_stays(self, total) -> str:
        return self.pick(
            f"{self.name}'s rate stays at {total} for this scope.",
            f"La tarifa de {self.name} se mantiene en {total} para este alcance.",
        )

    def option(self, terms, option) -> str:
        """One smaller package, named against the offer: "organic only, USD 1,800"."""
        scope = option["offer_terms"]
        what, changes = self.smaller(terms, scope)
        if changes:
            rights = self.rights_change(changes)
        elif scope.get("paid_usage_days"):
            rights = self.pick(" with the same rights", " con los mismos derechos")
        else:
            rights = ""
        return f"{what}{rights}, {self.usd(option['total'])}"

    def price_objection(self, total, terms, options) -> str:
        """ "Too expensive", "best price?" with no number: the price holds, smaller packages are
        named with their prices, and the brand is asked for its number. Never a discount against
        a figure nobody said."""
        listed = self.pick("; or ", "; o ").join(self.option(terms, option) for option in options)
        lower = (
            self.pick(
                f" If the budget is tighter, there are smaller options: {listed}.",
                f" Si el presupuesto es más ajustado, hay opciones más chicas: {listed}.",
            )
            if options
            else ""
        )
        return self.pick(
            f"I hear you. {total} is {self.name}'s standard rate for this scope.{lower} Or tell me "
            f"the number you have in mind and I'll see what I can do.",
            f"Entiendo. {total} es la tarifa estándar de {self.name} para este alcance.{lower} O "
            f"díganme el número que tienen en mente y veo qué puedo hacer.",
        )

    def working_term(self, topic: str, formats=()) -> str | None:
        """The creator's standing answer on how the work is done, in the conversation's language.

        A note about one format ("on the Stories, the link goes in a sticker") is added only when
        that format is in the deal: a Reel-only deal never hears about Stories.
        """
        term = (self.policy.get("working_terms") or {}).get(topic) or {}
        language = "es" if self.es else "en"
        answer = term.get(language)
        if not answer:
            return None
        notes = [
            note[language]
            for code, note in (term.get("by_format") or {}).items()
            if code in formats and note.get(language)
        ]
        return " ".join([answer, *notes])

    def closings(self) -> tuple[str, ...]:
        """The invitations to close that end a quote."""
        return (self.closing(),)

    def objection_options(self, terms, options) -> str:
        """After a quote the brand pushed on without a number: what can be smaller, then its number."""
        listed = self.pick("; or ", "; o ").join(self.option(terms, option) for option in options)
        smaller = (
            self.pick(
                f"If that's above your budget, smaller options are {listed}. ",
                f"Si eso supera el presupuesto, hay opciones más chicas: {listed}. ",
            )
            if options
            else ""
        )
        return smaller + self.pick(
            "Or tell me the number you have in mind and I'll see what I can do.",
            "O díganme el número que tienen en mente y veo qué puedo hacer.",
        )

    def invite_budget(self, total, *, again: bool = False) -> str:
        """ "Is that your best price?" with no number: ask for one instead of repeating the price."""
        if again:
            return self.pick(
                f"Understood. To find something that works, I need a number: tell me the total you "
                f"can do, and I'll see whether a smaller scope fits it or take it to {self.name}.",
                f"Entendido. Para buscar una opción necesito un número: díganme el total que pueden "
                f"pagar y veo si encaja un alcance más chico o se lo llevo a {self.name}.",
            )
        return self.pick(
            f"{total} is {self.name}'s standard rate for this scope. If you share the budget you have "
            "in mind, I'll see what I can do.",
            f"{total} es la tarifa estándar de {self.name} para este alcance. Si me comparten el "
            "presupuesto que manejan, veo qué puedo hacer.",
        )

    def unclear_change(self, terms, total, *, period: int | None = None) -> str:
        """The brand's message talks about terms the agent could not read: ask, never repeat."""
        detail = (
            f"{self.package(terms.deliverables)} {self.content_language(terms.content_language)} "
            f"{self.when(terms.publication_date)}, {self.rights(terms, with_fees=False)}"
        )
        if period:
            # A period with no label: name the three things it could be instead of an open ask.
            return self.pick(
                f"Just to read it right: {period} days of what? Paid usage, exclusivity or the "
                f"payment term? Right now the offer is {detail}, for {self.usd(total)}.",
                f"Para leerlo bien: ¿{period} días de qué? ¿Pauta paga, exclusividad o plazo de "
                f"pago? Hoy la oferta es {detail}, por {self.usd(total)}.",
            )
        return self.pick(
            f"I want to update this correctly: could you tell me exactly what should change? "
            f"Right now the offer is {detail}, for {self.usd(total)}.",
            f"Quiero actualizarlo bien: ¿me dicen exactamente qué tendría que cambiar? "
            f"Hoy la oferta es {detail}, por {self.usd(total)}.",
        )

    def which_earlier_offer(self, terms, total, alternative, budget) -> str:
        """ "We accept your earlier offer" with a maximum the smaller package fits: name that one,
        and the other as the way out."""
        option = self.option(terms, alternative)
        return self.pick(
            f"Just to be sure we close the right one: you mean {option}, within your "
            f'{self.usd(budget)} budget? If so, reply "deal" and I\'ll lock it in. If you meant the '
            f"{self.package(terms.deliverables)} at {self.usd(total)}, tell me.",
            f"¿Se refieren a {option}, dentro de su presupuesto de "
            f'{self.usd(budget)}? Si es así, respondan "trato hecho" y la dejo cerrada. Si se '
            f"referían a {self.package(terms.deliverables)} por {self.usd(total)}, díganme.",
        )

    def which_offer(self, terms, total) -> str:
        """ "We accept your earlier offer": say which offer is on the table before anything closes."""
        detail = (
            f"{self.package(terms.deliverables)} {self.content_language(terms.content_language)} "
            f"{self.when(terms.publication_date)}, {self.rights(terms, with_fees=False)}"
        )
        return self.pick(
            f"Just to be sure we close the right one: the offer on the table is {detail}, for "
            f"{self.usd(total)}. If that's the one, reply \"deal\" and I'll lock it in; if you meant "
            "something different, tell me what to change.",
            f"La propuesta vigente es {detail}, por {self.usd(total)}. Si es esa, "
            'respondan "trato hecho" y la dejo cerrada; si se referían a otra cosa, díganme qué cambiar.',
        )

    def usage_choice(self, total, days, extra, paid_total, *, again=False, scope="") -> str:
        """The brand asked about adding paid usage: both options priced, and the offer unchanged."""
        if again:
            return self.pick(
                f"Just to be sure which one you mean: {self.usd(total)} with organic use "
                f"only, or {self.usd(paid_total)} with {days} days of paid usage{scope}. Which would you like?",
                f"Para estar seguros de cuál prefieren: {self.usd(total)} solo con uso orgánico, o "
                f"{self.usd(paid_total)} con {days} días de pauta{scope}. ¿Cuál eligen?",
            )
        return self.pick(
            f"Your {self.usd(total)} offer includes organic use only. Adding {days} days of paid usage{scope} "
            f"is a separate license: {self.usd(extra)} more, for {self.usd(paid_total)} in total. "
            "Which option would you like?",
            f"La oferta de {self.usd(total)} incluye solo uso orgánico. Sumar {days} días de pauta{scope} es "
            f"una licencia aparte: {self.usd(extra)} más, {self.usd(paid_total)} en total. "
            "¿Qué opción prefieren?",
        )

    def offer_stands(self, terms, total) -> str:
        """The brand dropped a proposal of its own: the offer from before it, in full."""
        detail = (
            f"{self.package(terms.deliverables)} {self.content_language(terms.content_language)} "
            f"{self.when(terms.publication_date)}, {self.rights(terms, with_fees=False)}"
        )
        return self.pick(
            f"No problem, we'll leave that aside. The offer stands as it was: {detail}, for "
            f"{self.usd(total)}.",
            f"Sin problema, lo dejamos de lado. La oferta sigue como estaba: {detail}, por "
            f"{self.usd(total)}.",
        )

    def rights_not_offered(self) -> str:
        """Ownership, buyouts, perpetual use and sublicensing are never priced, so say so."""
        days = (self.policy.get("paid_usage") or {}).get("maximum_days")
        paid = (
            self.pick(
                f" Paid usage can be added as a separate license for up to {days} days.",
                f" La pauta se puede sumar como licencia aparte por hasta {days} días.",
            )
            if days
            else ""
        )
        return self.pick(
            f"One note on rights: {self.name} licenses content rather than selling it, so this doesn't "
            f"include ownership, a buyout, perpetual use or sublicensing.{paid}",
            f"Una aclaración sobre derechos: {self.name} licencia su contenido, no lo vende, así que esto "
            f"no incluye cesión de propiedad, compra total, uso a perpetuidad ni sublicencias.{paid}",
        )

    def content_claims(self, kinds) -> str:
        """The brand asked for health claims, a scripted testimonial or guaranteed results."""
        parts = []
        if {"health", "testimonial"} & set(kinds):
            parts.append(
                self.pick(
                    f"On the content: {self.name} only shares {PRONOUNS.get(self.id, ('they', 'their'))[1]} "
                    "honest experience with a product, so there can't be health or medical claims or "
                    "anything that isn't true, and the post is disclosed as an ad.",
                    f"Sobre el contenido: {self.name} solo comparte su experiencia real con el producto, así "
                    "que no puede haber afirmaciones de salud o médicas ni nada que no sea cierto, y la "
                    "publicación se identifica como publicidad.",
                )
            )
        if "guarantee" in kinds:
            parts.append(
                self.pick(
                    "We also can't guarantee views, engagement or sales: results depend on each platform.",
                    "Tampoco podemos garantizar vistas, interacciones ni ventas: los resultados dependen de "
                    "cada plataforma.",
                )
            )
        return " ".join(parts)

    def price_changed(self) -> str:
        return self.pick(
            "The price has changed. Please review the new total before confirming.",
            "Actualicé el precio. Revisen el nuevo total antes de confirmar.",
        )

    def acknowledgment(self) -> str:
        if self.warm:
            return self.pick(
                "Sounds good! Let me know if you have any questions.",
                "¡Perfecto! Cualquier duda me escriben.",
            ) + self.emoji("🙌")
        return self.pick("Sounds good. Let me know if you have questions.", "Perfecto, quedo atento.")

    def greeting(self, offered) -> str:
        """A first message that only says hello: hello back, and ask what they have in mind."""
        hello = self.pick("Hi! Thanks for writing to", "¡Hola! Gracias por escribirle a")
        if not self.warm:
            hello = self.pick("Hi, thanks for writing to", "Hola, gracias por escribirle a")
        return (
            f"{hello} {self.name}."
            + (self.emoji("😊") if self.warm else "")
            + " "
            + self.pick("What do you have in mind?", "¿Qué tienen en mente?")
            + " "
            + self.format_menu(offered)
        )

    def loose_timing(self, said: str) -> str:
        """The brand gave "next week": take it, then ask for the day the quote needs."""
        return self.pick(f"Got it, {said}. ", f"Perfecto, {said}. ")

    def why_asking(self) -> str:
        """The brand asks why these details are needed."""
        return self.pick(
            f"{self.name}'s price and availability depend on these details, so I need them to give you an exact quote.",
            f"El precio y la disponibilidad de {self.name} dependen de estos datos, así que los necesito para cotizarles exacto.",
        )

    def why_quote(self) -> str:
        """The brand asks why the quote is what it is."""
        return self.pick(
            f"That total comes from {self.name}'s rate card for this package and these terms.",
            f"Ese total sale de la tarifa de {self.name} para este alcance y estas condiciones.",
        )

    def why_held(self, reasons) -> str:
        """The brand asks why its deal is waiting: name the reason, not the holding line again."""
        if "category_review" in reasons:
            reason = self.pick(
                f"{self.name} looks at every new product before it gets a quote, so I'm checking this one first.",
                f"{self.name} revisa cada producto nuevo antes de cotizarlo, así que lo estoy consultando primero.",
            )
        else:
            names = [HELD_TERMS[r][1 if self.es else 0] for r in reasons if r in HELD_TERMS]
            listed = self.pick(" and ", " y ").join(names) or self.pick(
                "some of these terms", "algunas de estas condiciones"
            )
            reason = self.pick(
                f"{listed[0].upper() + listed[1:]} need{'s' if len(names) == 1 else ''} {self.name}'s OK before I can confirm anything.",
                f"{listed[0].upper() + listed[1:]} necesita{'n' if len(names) > 1 else ''} el OK de {self.name} antes de confirmar nada.",
            )
        return (
            reason
            + " "
            + self.pick(
                f"I'll come back to you as soon as {self.subject} decides.",
                "Les respondo apenas lo decida.",
            )
        )

    def category_review(self) -> str:
        return self.pick(
            f"Thanks! Let me check this product with {self.name} and I'll come back to you with a quote.",
            f"¡Gracias! Reviso este producto con {self.name} y les paso una propuesta.",
        )
