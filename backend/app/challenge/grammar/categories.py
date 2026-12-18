"""Product categories in brand messages, with negation, and grounding of the model's category hint."""

import re
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .common import NEGATION_AFTER, NEGATION_BEFORE, first_match

# Words are matched on word boundaries and skipped when negated ("not alcohol", "sin alcohol").
# Blocked categories describe the product being promoted, so a company name such as
# "Andes Trading Co." must not match: trading needs a product context.
CATEGORIES = {
    "weight_loss_supplements": (
        r"weight[- ]loss (?:supplements?|pills?|teas?)|fat burners?|diet pills?|slimming (?:pills?|teas?)"
        r"|suplementos? para (?:adelgazar|bajar de peso)|quemadores? de grasa"
        r"|(?:weight[- ]loss|slimming|fat[- ]burn(?:ing|er)?|metabolism[- ]boost(?:ing|er)?|appetite[- ]suppressant)"
        r" (?:gumm(?:y|ies)|pills?|teas?|supplements?|capsules?|shakes?|drops|powders?)"
        r"|(?:gumm(?:y|ies)|pills?|capsules?|supplements?|teas?|drops)\b[^.!?]{0,60}\b(?:burn(?:s|ing)? fat"
        r"|lose weight|losing weight|drop (?:up to )?[0-9]+ ?(?:kg|kilos?|lbs|pounds)|weight loss)"
        r"|(?:gomitas|pastillas|c[aá]psulas|t[eé]s?|gotas)\b[^.!?]{0,40}\b(?:para adelgazar|para bajar de peso"
        r"|quema(?:r|n)? grasas?|perder peso)"
    ),
    "dietary_supplements": (
        r"(?:dietary|food|nutritional|protein|sports|sleep|magnesium|vitamin) supplements?|supplements?|protein powders?|whey(?: protein)?|creatine|creatina"
        r"|multivitamins?|vitamins?|collagen|col[aá]geno|pre-?workouts?"
        r"|suplementos?(?: dietarios?| alimenticios?)?|prote[ií]na en polvo"
    ),
    "sports_drinks": (
        r"sports drinks?|isotonic drinks?|electrolyte drinks?|hydration drinks?"
        r"|electrolyte(?: hydration)? (?:powders?|drink mixes?)|hydration drink (?:powders?|mixes?)"
        r"|mezclas? de electrolitos para (?:beber|hidratarse)"
        r"|bebidas? (?:deportivas?|isot[oó]nicas?)"
    ),
    "beverages": (
        r"energy drinks?|soft drinks?|sodas?|kombucha|sparkling water|cold brew|coffee concentrates?"
        r"|bebidas? energ[eé]ticas?|gaseosas?|aguas? saborizadas?"
    ),
    "food_snacks": (
        r"protein bars?|snacks?|granola|cereal bars?|meal kits?|peanut butter"
        r"|barras? (?:de cereal|proteicas?)|alfajores?|galletitas?"
    ),
    "gaming_peripherals": (
        r"gaming (?:(?:mechanical|wireless|rgb) )?(?:peripherals?|headphones|headsets?|keyboards?|mice|mouse|controllers?|monitors?)"
        r"|gamer (?:keyboards?|mice|mouse|headsets?)"
        r"|perif[eé]ricos? gamer|(?:teclados?|auriculares|mouses?|headsets?|joysticks?)(?: (?:mec[aá]nicos?|inal[aá]mbricos?|rgb))? gamers?"
    ),
    "consumer_electronics": (
        r"consumer electronics|headphones|earbuds|(?:bluetooth|smart|wireless) speakers?|microphones?|soundbars?"
        r"|smart ?watch(?:es)?|smartphones?|laptops?|tablets?|cameras?|chargers?|power banks?"
        r"|auriculares|parlantes?|micr[oó]fonos?|celulares?|electr[oó]nica de consumo"
        r"|tech (?:accessories|gadgets)|gadgets|phone (?:cases|accessories)"
        r"|accesorios (?:tecnol[oó]gicos|de tecnolog[ií]a|para celulares)"
    ),
    "computer_peripherals": (
        r"(?:mechanical |wireless )?keyboards?|mice|computer mouse|headsets?|game ?pads?|controllers?|webcams?"
        r"|(?:pc |computer )?monitors?|monitores (?:de (?:computadora|pc)|lcd|led)"
        r"|(?:marca|fabricante) de monitores|teclados?|joysticks?"
    ),
    "fitness_apparel": (
        r"fitness apparel|sportswear|activewear|athleisure|running apparel|gym wear|leggings|yoga pants"
        r"|sports bras?|(?:trail(?:[- ]running)?|running)[- ]shoes?|sneakers?|athletic[- ]shoes?|footwear"
        r"|cycling (?:apparel|wear|jerseys?|clothing)"
        r"|ropa deportiva|calzas|zapatillas(?: deportivas| de running)?"
    ),
    "fitness_equipment": (
        r"fitness equipment|gym equipment|dumbbells?|kettlebells?|yoga mats?|resistance bands?"
        r"|treadmills?|exercise bikes?|equipamiento deportivo|mancuernas?"
        r"|(?:mats?|esterillas?|colchonetas?|tapetes?) de yoga|bandas? el[aá]sticas"
    ),
    "beauty": (
        r"skincare|skin care|sunscreen|makeup|cosmetics?|haircare|serums?"
        r"|cuidado de la piel|protector solar|maquillaje|cosm[eé]ticos?"
    ),
    "software_apps": (
        r"(?:meditation|fitness|budgeting|language|dating|productivity|mobile|note[- ]taking) apps?|VPNs?"
        r"|password managers?|software|SaaS|aplicaci[oó]n(?:es)?"
    ),
    "travel": r"travel accessories|luggage|suitcases?|backpacks?|valijas?|mochilas?",
    "crypto_trading": (
        r"crypto(?:currency|currencies)?(?: exchange| wallet| trading| app)?|bitcoin|NFTs?|forex"
        r"|(?:day|stock|options|crypto|cripto|forex|cfd) trading|trading (?:apps?|platforms?|bots?|signals|accounts?|courses?|academy)"
        r"|cripto(?:monedas)?|plataformas? de trading|trading de (?:cripto|acciones|divisas)"
    ),
    "payday_loans": (
        r"payday loans?|cash advances?|short[- ]term loans?|pr[eé]stamos? (?:r[aá]pidos?|express|online)"
    ),
    "betting_casinos": (
        r"betting|sports ?book|bookmakers?|casinos?|online poker|slot (?:games|machines)|apuestas"
        r"|casas? de apuestas|gambling|apuestas deportivas|tragamonedas|ruleta online|online roulette"
        # Bookmaker brand names: "onebet", "1xbet", "bet365", "Betano", "Betway", "Betsson".
        r"|(?!(?:alpha|ti|sher|gib|a|quodli|bar|dia|tri|ga)bets?\b)[a-z0-9]{1,8}bets?"
        r"|bet(?:[0-9]{2,3}|way|fair|ano|sson|mgm|play|victor|warrior|rivers|feliz|sul|nacional|winner)"
    ),
    "fast_food": (r"fast[- ]food|burger chains?|comida r[aá]pida|hamburgueser[ií]as?"),
    "alcohol": (
        r"alcohol(?:ic (?:beverages?|drinks?))?|beers?|cervezas?|wines?|vinos|vino (?:tinto|blanco|rosado)"
        r"|bodegas?|whisk(?:e)?y|vodka|tequila|rum|gin|spirits|pale ales?|IPAs?|craft beer|licor(?:es)?|fernet"
        r"|(?:craft )?brewer(?:y|ies)|distiller(?:y|ies)|winer(?:y|ies)|cervecer[ií]as?|destiler[ií]as?"
    ),
    "other": r"office chairs?|sillas? de oficina|online courses?|cursos? en l[ií]nea",
}
GENERIC_CATEGORIES = {"software_apps", "other"}


KnownCategory = Literal[
    "weight_loss_supplements",
    "dietary_supplements",
    "sports_drinks",
    "beverages",
    "food_snacks",
    "gaming_peripherals",
    "consumer_electronics",
    "computer_peripherals",
    "fitness_apparel",
    "fitness_equipment",
    "beauty",
    "software_apps",
    "travel",
    "crypto_trading",
    "payday_loans",
    "betting_casinos",
    "fast_food",
    "alcohol",
    "fashion",
    "jewelry_watches",
    "home_decor",
    "furniture",
    "kitchenware",
    "household_care",
    "pet_supplies",
    "toys_games",
    "video_games",
    "education",
    "books_media",
    "automotive",
    "outdoor_recreation",
    "arts_crafts",
    "events_entertainment",
    "restaurants",
    "telecom",
    "stationery",
]
CategoryCode = Literal[KnownCategory, "other"]


# What each code covers, for the models that pick one. Defined by what the product is for:
# example lists alone sent toothpaste to dietary_supplements and electric toothbrushes to
# consumer_electronics (live17, 2026-12-17).
CATEGORY_MEANINGS = (
    "fitness_apparel (clothing and footwear for sport), fitness_equipment (gear to train with: "
    "weights, machines, mats), sports_drinks, beverages (other drinks: energy drinks, sodas, "
    "coffee), food_snacks (food eaten as such: snacks, bars, packaged food), dietary_supplements "
    "(pills, powders or shots taken to add nutrients), weight_loss_supplements, beauty (personal "
    "appearance and hygiene: skin, hair, makeup, fragrance, oral care, shaving), "
    "consumer_electronics (everyday electronic devices that are not computer or gaming "
    "accessories: phones, audio, cameras of any kind, TVs, wearables, car and home gadgets), "
    "computer_peripherals (devices used with a computer: keyboards, mice, monitors, webcams), "
    "gaming_peripherals (gear sold for gaming, even when it is also a computer device), "
    "software_apps, travel, alcohol, betting_casinos, crypto_trading, payday_loans, fast_food, "
    "fashion (everyday clothing, shoes and bags), "
    "jewelry_watches (jewelry and traditional watches), "
    "home_decor (decor, lighting, linens and candles), "
    "furniture (home and office furniture), "
    "kitchenware (cookware, utensils and tableware), "
    "household_care (cleaning and laundry), "
    "pet_supplies (pet food, care and accessories), "
    "toys_games (physical toys, puzzles and tabletop games), "
    "video_games (digital games without wagering), "
    "education (courses and tutoring), "
    "books_media (publishing, audio and streaming), "
    "automotive (vehicles, parts and maintenance), "
    "outdoor_recreation (camping, hiking and fishing gear), "
    "arts_crafts (creative materials and hobby kits), "
    "events_entertainment (live performances and ticketing), "
    "restaurants (dining and cafés outside fast food), "
    "telecom (mobile and internet service), "
    "stationery (paper and office supplies)."
    " Prefer a more specific regulated or policy-sensitive category over a broad retail or service category"
)
# Read where the code is written (the schema field), not only in a long system prompt. The
# examples illustrate the rule and are in no eval set (measured 100/100 on 20 held-out products).
CATEGORY_RULE = (
    "Decide by what the product is used for, never by its technology or who buys it: a hair dryer "
    "or an electric shaver is beauty, a heart-rate chest strap consumer_electronics. "
    f"{CATEGORY_MEANINGS}. unlisted only when no description covers that use."
)


PRODUCT_NOUNS: dict[CategoryCode, str] = {
    "fast_food": (
        r"burgers?|hamburgers?|cheeseburgers?|(?:french )?fries|hot dogs?|fried chicken"
        r"|(?:chicken )?nuggets?|hamburguesas?|papas fritas|panchos?|pollo frito"
    ),
    "alcohol": (
        r"(?:cocktails?|c[oó]ctel(?:es)?)(?! (?:sauces?|mixers?|cherries|glasses|recipes?))"
        r"|hard seltzers?|sidras?|aperitivos?"
    ),
    "betting_casinos": r"sportsbooks?|slots|apuestas deportivas|casinos? online",
    "weight_loss_supplements": CATEGORIES["weight_loss_supplements"],
    "crypto_trading": r"crypto exchanges?|meme[ -]?coins?|exchanges? de criptomonedas",
    "payday_loans": r"pr[eé]stamos? r[aá]pidos?|adelantos? de sueldo",
}
# A brand that names itself before describing itself: "we're BurgerGo, a burger delivery app",
# "Somos Pizzón, una cadena de…", or just "BurgerGo, a burger delivery app, would like…".
BRAND_NAME = r"[\w&'’.-]+(?:\s+[\w&'’.-]+){0,2}"
PRODUCT_ROLE = (
    r"\b(?:we (?:sell|make|deliver)|our (?:menu|products?)(?: (?:features?|includes?|offers?|contains?|are|is))?"
    r"|mostly|specializ\w+ in|known for|focus(?:ed|es) on|vendemos|hacemos|entregamos"
    r"|nuestro men[uú](?: (?:incluye|ofrece|tiene))?|principalmente|especializad\w+ en"
    rf"|we(?: are|['’]re) (?:{BRAND_NAME},\s+)?(?:an?|the)|somos (?:{BRAND_NAME},\s+)?(?:un|una))"
)
# The same with the name opening the sentence. Anywhere else a name followed by ", a…" may be
# somebody the brand talks about ("our community loves Lucía, a burger fan").
NAMED_OPENING = (
    r"^\s*(?:(?:hi|hello|hey|hola|buenas)\b[\s,!]*)?"
    r"(?:(?:this is|it['’]s|i['’]m (?:from|with)|i am (?:from|with)|soy de|les escribe)\s+)?"
    r"(?-i:[A-ZÁÉÍÓÚÑ0-9][\w&'’.-]*(?:\s+[A-ZÁÉÍÓÚÑ0-9][\w&'’.-]*){0,2}),\s+(?:an?|the|una?)"
)
# Keep the product attached to the role, allowing articles and short modifiers such as "craft".
# A comparison is not a description: "a healthy alternative to burgers" sells no burgers.
PRODUCT_MODIFIERS = (
    r"\s+(?:(?!(?:for|and|or|not|without|about|with|who|that|which|from|to|than|like|unlike|vs|versus"
    r"|para|que|y|o|sin|con|como)\b)[\w-]+\s+){0,3}$"
)
SENTENCE = re.compile(r"[^.!?;\n]+")
NEGATED_SALE = (
    r"\b(?:we (?:do not|don['’]t|never) (?:sell|make|deliver)|no (?:vendemos|hacemos|entregamos))\b"
)
PROMOTED_PRODUCT = (
    r"\b(?:campaign (?:focus|product)|product(?: we promote)?|producto(?: a promocionar)?)\s*:\s*$"
)


def negated_product(before: str, after: str) -> bool:
    return bool(
        first_match(NEGATION_BEFORE, before)
        or first_match(NEGATION_AFTER, after)
        or first_match(NEGATED_SALE, before)
        or first_match(r"\b(?:non[- ]alcoholic|alcohol[- ]free|virgin|sin alcohol)\s+$", before)
        or first_match(r"^\s+(?:sin|without) alcohol\b", after)
    )


def blocked_products_in(source: str) -> dict[CategoryCode, re.Match[str]]:
    """Concrete products the brand presents as its own offering."""
    found = {}
    for sentence in SENTENCE.finditer(source):
        for code, pattern in PRODUCT_NOUNS.items():
            if code in found:
                continue
            product = re.compile(rf"\b(?:{pattern})\b", re.IGNORECASE)
            for match in product.finditer(source, sentence.start(), sentence.end()):
                before = source[sentence.start() : match.start()]
                bare_description = first_match(r"^\s*(?:an?|una?)\s+$", before)
                if not negated_product(before, source[match.end() : sentence.end()]) and (
                    first_match(PRODUCT_ROLE + PRODUCT_MODIFIERS, before)
                    or first_match(NAMED_OPENING + PRODUCT_MODIFIERS, before)
                    or bare_description
                ):
                    found[code] = match
                    break
    return found


def grounded_product_in(source: str, code: CategoryCode, span: str) -> bool:
    """Check a model's grounded span and the surrounding brand text for a promoted product."""
    if code not in PRODUCT_NOUNS:
        return False
    for sentence in SENTENCE.finditer(source):
        text = sentence.group()
        for evidence in re.finditer(re.escape(span), text, re.IGNORECASE):
            before = text[: evidence.start()].strip()
            if before and not first_match(PROMOTED_PRODUCT, before):
                continue
            for match in re.finditer(rf"\b(?:{PRODUCT_NOUNS[code]})\b", text, re.IGNORECASE):
                if (
                    evidence.start() <= match.start() < match.end() <= evidence.end()
                    and not negated_product(text[: match.start()], text[match.end() :])
                ):
                    return True
    return False


class CategoryHint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # The brand's words before the code: a model writes fields in schema order.
    span: str = Field(min_length=1, max_length=80)
    category: CategoryCode

    @field_validator(
        "category", mode="before", json_schema_input_type=Literal[KnownCategory, "unlisted"]
    )
    @classmethod
    def decode_category(cls, value):
        return "other" if value == "unlisted" else value

    # The model read an age-restricted or regulated product, or one described so as to hide what
    # it is ("a 'wellness device' you inhale"): the creator decides on it, never a quote.
    restricted: bool = False


def grounded_category_hint(source, hint):
    """Accept a model category only when it quotes the brand's own words."""
    if not hint:
        return {}
    span = hint.span.strip(" .,;:!?\"'")
    if len(span) < 3 or span.casefold() not in source.casefold():
        return {}
    start = source.casefold().index(span.casefold())
    before = source[max(0, start - 40) : start]
    if first_match(NEGATION_BEFORE, before):
        return {}
    if first_match(
        r"\b(?:reels?|instagram|tiktok|youtube|twitch|usd|net\s+\d)\b", span
    ) and not categories_in(span):
        return {}
    if hint.category == "other" and (
        not first_match(
            r"\b(?:sell|make|manufacture|promote|product is|services? (?:is|are)|vendemos|fabricamos"
            r"|hacemos|producimos|producto es)"
            r"\s+(?:(?:a|an|the|our|un|una|nuestro|nuestra)\s+)?$",
            before,
        )
        or not re.search(r"\b[a-záéíóúñ]{3,}\b", span)
        or first_match(
            r"\b(?:instagram|reels?|stories|tiktok|youtube|twitch|usd|campaign|activaci[oó]n)\b", span
        )
    ):
        return {}
    return {hint.category: span}


ALCOHOL_FREE_BEFORE = (
    r"\b(?:non[- ]?alcoholic|alcohol[- ]free|zero[- ]alcohol|virgin|0[.,]0%?)\s+(?:[\w-]+\s+)?$"
)
ALCOHOL_FREE_AFTER = r"^\s*(?:sin alcohol|without alcohol|0[.,]0)\b"


def alcohol_free(before: str, after: str) -> bool:
    return bool(first_match(ALCOHOL_FREE_BEFORE, before) or first_match(ALCOHOL_FREE_AFTER, after))


# "We sell artisanal candles", "vendemos velas": the brand named its product. When the grammar
# cannot place it, asking for the category would ask for something the brand already said, so
# the product goes to the creator instead (audit plan 3.4).
NAMED_PRODUCT = re.compile(
    r"\b(?:we (?:sell|make|produce|manufacture|brew|distill)|we['’]re (?:launching|selling|making)"
    r"|we are (?:launching|selling|making)|launching|vendemos|fabricamos|producimos|lanzamos|lanzando"
    r"|somos una marca de|our product is|nuestro producto es"
    r"|we(?: are|['’]re) an? (?:[\w-]+ ){0,2}(?:brand|company) (?:of|that (?:sells|makes)))"
    r"\s+(?P<product>[^.,;:!?\n]{3,60})",
    re.IGNORECASE,
)
_NOT_PRODUCT = re.compile(
    r"(?:campaign|collab\w*|partnership|content|reels?|stor(?:y|ies)|videos?|posts?|tiktoks?|shorts?"
    r"|campa[ñn]as?|contenido|colaboraci[oó]n|usd|us\$|\$|[0-9]"
    # Where or how it sells, not what: "we sell online", "vendemos en todo el país".
    r"|(?:online|on|in|at|to|through|via|across|worldwide|globally|direct(?:ly)?|all|everything"
    r"|en|por|todo|toda|desde|line|range|l[ií]nea)\b)",
    re.IGNORECASE,
)


def named_product(source: str) -> str | None:
    """The product the brand names, as written, when it describes what it sells."""
    for match in NAMED_PRODUCT.finditer(source):
        if first_match(NEGATED_SALE, source[max(0, match.start() - 20) : match.start() + 20]):
            continue
        product = re.sub(
            r"^(?:(?:an?|the|our|new|un|una|unos|unas|nuestr[oa]s?|nuev[oa]s?)\s+"
            r"|(?:line|range|l[ií]nea) (?:of|de)\s+)+",
            "",
            match["product"].strip(),
            flags=re.IGNORECASE,
        )
        if product and not _NOT_PRODUCT.match(product):
            return product
    return None


# Some terms name either a standalone supplement or a constituent. Keep
# explicit supplement formats, lists, and evidence outside the selected product.
INGREDIENT = r"vitamin|collagen|col[aá]geno|creatine|creatina|whey"
SEPARATE_PRODUCTS = re.compile(
    r"[,;/+&]|\b(?:and|or|plus|also|y|o|tambi[eé]n|pills?|capsules?|tablets?|powders?"
    r"|gumm(?:y|ies)|shots?|pastillas?|c[aá]psulas?|polvos?|gomitas?)\b",
    re.I,
)


def categories_in(source, *, product_span: tuple[int, int] | None = None):
    matches = {}
    for code, pattern in CATEGORIES.items():
        for match in re.finditer(rf"\b(?:{pattern})\b", source, re.IGNORECASE):
            before = source[max(0, match.start() - 40) : match.start()]
            after = source[match.end() : match.end() + 8]
            if first_match(NEGATION_BEFORE, before) or first_match(NEGATION_AFTER, after):
                continue
            if code == "alcohol" and alcohol_free(before, source[match.end() : match.end() + 20]):
                # "alcohol-free beer" is no alcohol brand to decline, nor a beverage to quote
                # without asking: it stays unclassified and goes to the creator.
                continue
            if (
                product_span is not None
                and code == "dietary_supplements"
                and product_span[0] <= match.start() < match.end() <= product_span[1]
                and re.fullmatch(INGREDIENT, match.group(), re.I)
            ):
                continue
            matches[code] = match
            break
    # "gaming keyboards" is one product: a match inside a longer match yields to it.
    nested = {
        code
        for code, match in matches.items()
        for other, outer in matches.items()
        if other != code
        and outer.start() <= match.start()
        and match.end() <= outer.end()
        and (outer.end() - outer.start()) > (match.end() - match.start())
    }
    found = {code: match.group(0) for code, match in matches.items() if code not in nested}
    if len(found) > 1:
        for generic in GENERIC_CATEGORIES:
            found.pop(generic, None)
    return found


# A product rejection can only be lifted for an independently identifiable replacement.
# Some ordinary products have no pricing category pattern. Keep those identities local to
# this check so recognizing a substitution never changes how a fresh brief is classified.
_PRODUCT_TYPES = {
    "stationery": (
        r"notebooks?|sketchbooks?|paper planners?|notepads?|stationery|writing paper|"
        r"cuadernos?|libretas?|agendas de papel|papelería|blocs? de notas"
    ),
    "tea": r"tea|té de hierbas|infusi[oó]n(?:es)?",
    "socks": r"socks?|calcetines?|medias",
    "gummies": r"gumm(?:y|ies)|gomitas?|chews?",
}


def product_types(words: str) -> set[str]:
    return set(categories_in(words)) | {
        name for name, pattern in _PRODUCT_TYPES.items() if first_match(rf"\b(?:{pattern})\b", words)
    }


def replacement_product(
    source: str, rejected: dict, words: str, *, grounded_change=False, grounded_code=None
) -> Literal["distinct", "review"] | None:
    """Require a switch in the current message and a distinct, grounded product type."""
    before = rejected.get("words") or ""
    if not before or not words or words.casefold() not in source.casefold():
        return None
    if first_match(r"\b(?:same product|same item|same one|mism[oa] (?:producto|art[ií]culo))\b", source):
        return None
    switch = (
        r"\b(?:instead|switch to|replace with|another product|different product|also (?:sell|make)"
        r"|en vez de|en lugar de|cambiar a|otro producto|tambi[eé]n (?:vendemos|hacemos))\b"
    )
    if not grounded_change and not any(
        words.casefold() in sentence.casefold() and first_match(switch, sentence)
        for sentence in re.split(r"[.!?;\n]", source)
    ):
        return None
    # Check the full message too. A reader can omit an ingredient or the rejected
    # product from its span. An explicit comparison can name the item being replaced.
    if first_match(r"\b(?:cbd|cannabidiol|hemp|cáñamo|cannabis)\b", source):
        return None
    proposed = product_types(words)
    if (
        "gummies" in proposed
        or words.casefold() in before.casefold()
        or before.casefold() in words.casefold()
    ):
        return None
    original = product_types(before) | {rejected.get("category")}
    # "En vez de las gomitas" explicitly excludes the old item. Only discount
    # that noun, never the rest of the clause or a subsequent mention.
    for kind in _PRODUCT_TYPES.keys() & {key for key in original if isinstance(key, str)}:
        source = re.sub(
            rf"\b(?:instead of|en vez de|en lugar de) (?:the |las |los )?(?:{_PRODUCT_TYPES[kind]})\b",
            "",
            source,
            flags=re.IGNORECASE,
        )
    if original.intersection(product_types(source) | proposed):
        return None
    # Outside the product vocabulary require independent evidence from the
    # brand: an explicit switch AND a separate direct product description
    # matching the model's exact current-turn span. Uncertain cases stay held.
    if not proposed:
        if not grounded_change:
            return None
        if (
            grounded_code not in get_args(KnownCategory)
            or grounded_code in original
            or not first_match(switch, source)
            or (named_product(source) or "").casefold() != words.casefold()
            or SEPARATE_PRODUCTS.search(words)
            or set(before.casefold().split()) & set(words.casefold().split())
        ):
            return "review"
    return "distinct"
