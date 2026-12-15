import re
import hashlib
from urllib.parse import urlsplit, parse_qs
import unicodedata
from decimal import Decimal
from rapidfuzz import fuzz
from api.models import PlatformProduct, GroupedProduct, UnitPricing
from math import isfinite


# --------------------------------------------------
# Configuration
# --------------------------------------------------

MATCH_THRESHOLD = 90

NOISE_WORDS = {
    "offer", "special", "plastic", "the",
    "and", "with", "of"
}

KNOWN_BRANDS = [
    "india gate", "amul", "amulya", "britannia", "mother dairy",
    "nestle", "parle", "nandini", "tata",
    "aashirvaad", "fortune", "saffola", "dabur",
    "lays", "doritos", "haldirams", "haldiram",
    "epigamia", "country delight", "coca cola",
    "pepsi", "thums up", "sprite", "frooti",
    "cadbury", "dairy milk", "kitkat", "oreo",
    "maggi", "sunfeast", "marico", "surf excel",
    "ariel", "vim", "dettol", "colgate", "close up",
    "head & shoulders", "pantene", "dove",
    "nivea", "godrej", "lizol", "harpic",
    "everest", "mdh", "catch", "mtr", "act ii",
    "bingo", "kurkure", "kwality walls", "havmor",
    "vadilal", "heritage", "gokul", "govind",
    "milky mist", "smoodh", "gyan", "phab",
    "avvatar", "desi farms", "alt co",
    "so good", "go daily", "lets try",
    "sunsilk", "tresemme", "loreal", "clinic plus",
    "himalaya", "patanjali", "bisleri", "kinley",
    "plum", "pilgrim", "livon", "parachute", "park avenue"
]

_BRAND_PATTERNS = [
    (brand, re.compile(r"\b" + re.escape(brand) + r"\b"))
    for brand in sorted(KNOWN_BRANDS, key=len, reverse=True)
]

UNIT_PATTERN = (
    r"kilograms?|kg|grams?|gms?|g|"
    r"millilitres?|milliliters?|ml|"
    r"litres?|liters?|ltr|l|"
    r"pieces?|pcs?|units?|nos?"
)

_MULTIPLIER_PATTERN = re.compile(
    rf"(\d+)\s*[x\u00d7*]\s*(\d+(?:\.\d+)?)"
    rf"\s*({UNIT_PATTERN})\b"
)

_SINGLE_PATTERN = re.compile(
    rf"(\d+(?:\.\d+)?)\s*({UNIT_PATTERN})\b"
)

_REVERSE_MULTIPLIER = re.compile(
    rf"(\d+(?:\.\d+)?)\s*({UNIT_PATTERN})"
    rf"\s*[x\u00d7*]\s*(\d+)\b"
)


# --------------------------------------------------
# Product attributes
# --------------------------------------------------

ATTRIBUTE_PATTERNS = {
    "animal": {
        "cow": r"\bcow\b",
        "buffalo": r"\bbuffalo\b",
        "camel": r"\bcamel\b",
        "goat": r"\bgoat\b",
    },
    "milk_type": {
        "double_toned": r"\bdouble\s+toned\b",
        "toned": r"(?<!double )\btoned\b",
        "full_cream": r"\bfull\s+cream\b",
        "skimmed": r"\bskim(?:med)?\b",
    },
    "processing": {
        "fresh": r"\bfresh\b",
        "uht": r"\buht\b|\blong\s+life\b",
        "homogenised": r"\bhomogeni[sz]ed\b",
    },
    "packaging": {
        "pouch": r"\bpouch\b",
        "tetra_pack": r"\btetra\s*pack\b",
        "bottle": r"\bbottle\b",
        "can": r"\bcan\b",
        "jar": r"\bjar\b",
        "tube": r"\btube\b",
        "refill": r"\brefill\b",
    },
    "flavour": {
        "chocolate": r"\bchocolate\b|\bkoko\b",
        "vanilla": r"\bvanilla\b",
        "strawberry": r"\bstrawberry\b",
        "mango": r"\bmango\b",
        "banana": r"\bbanana\b",
        "badam": r"\bbadam\b|\balmond\b",
        "elaichi": r"\belaichi\b|\bcardamom\b",
        "kesar": r"\bkesar\b|\bsaffron\b",
        "caramel": r"\bcaramel\b",
        "orange": r"\borange\b",
        "lemon": r"\blemon\b",
    },
    "product_type": {
        "milkshake": r"\bmilk\s*shake\b",
        "condensed_milk": r"\bcondensed\b",
        "milk_powder": r"\bmilk\s*powder\b|\bwhitener\b",
        "shampoo": r"\bshampoo\b",
        "conditioner": r"\bconditioner\b",
        "hair_mask": r"\bhair\s+mask\b",
        "body_wash": r"\bbody\s+wash\b",
        "face_wash": r"\bface\s+wash\b",
        "toothpaste": r"\btoothpaste\b",
        "toothbrush": r"\btoothbrush\b",
        "cookies": r"\bcookies?\b",
        "biscuits": r"\bbiscuits?\b",
    },
    "variant": {
        "gold": r"\bgold\b",
        "taaza": r"\btaaza\b",
        "moti": r"\bmoti\b",
        "calci": r"\bcalci\b",
        "slim_trim": r"\bslim\b.*\btrim\b",
        "lactose_free": r"\blactose\s+free\b",
        "a2": r"\ba2\b",
        "organic": r"\borganic\b",
        "sugar_free": r"\bsugar\s+free\b",
        "unsweetened": r"\bunsweetened\b",
        "high_protein": r"\bhigh\s+protein\b",
        "intense_repair": r"\bintense\s+repair\b",
        "dryness_care": r"\bdryness\s+care\b",
        "anti_dandruff": r"\b(?:anti[\s-]*dandruff|dandruff care)\b",
        "daily_shine": r"\bdaily shine\b",
        "hair_fall_rescue": r"\bhair\s*fall rescue\b",
        "peptide_bond_strength": r"\bpeptide bond strength\b",
        "baby": r"\bbaby\b",
        "sensitive": r"\bsensitive\b",
        "men": r"\bmen\b",
        "combo": r"\b(?:combo|bundle|kit)\b|\b2\s*in\s*1\b",
    },
}


def extract_attributes(name: str) -> dict[str, set[str]]:
    lowered = normalize_text(name)
    attributes = {}

    for category, patterns in ATTRIBUTE_PATTERNS.items():
        values = {
            value
            for value, pattern in patterns.items()
            if re.search(pattern, lowered)
        }

        if values:
            attributes[category] = values

    return attributes


def attributes_compatible(first: dict, second: dict) -> bool:
    for category in first.keys() & second.keys():
        if first[category] != second[category]:
            return False

    # Do not merge products with missing critical variants.
    strict_categories = {
        "animal", "milk_type", "flavour",
        "product_type", "variant"
    }

    for category in strict_categories:
        if first.get(category, set()) != second.get(category, set()):
            return False

    return True


# --------------------------------------------------
# Brand and name normalization
# --------------------------------------------------

def normalize_text(name: str) -> str:
    name = unicodedata.normalize("NFKD", name.lower())
    name = "".join(c for c in name if not unicodedata.combining(c))
    name = re.sub(r"\b(?:l['\u2019]oreal|loreal)\b", "loreal", name)
    name = re.sub(r"\blet['\u2019]s try\b", "lets try", name)
    name = re.sub(r"\bhairfall\b", "hair fall", name)
    name = re.sub(r"\brozzana\b", "rozana", name)
    name = re.sub(r"\bsambhar\b", "sambar", name)
    name = re.sub(r"\borganically grown\b", "organic", name)
    if re.search(r"\bparle[\s-]+g\b", name):
        name = re.sub(r"\bparle[\s-]+g\b", "parle g", name)
        name = re.sub(r"\bgluco\b", "glucose", name)
        name = re.sub(r"\b(?:cookies?|biscuits?)\b", "biscuit", name)
        name = re.sub(r"\boriginal\b", "", name)
        if re.fullmatch(r'parle g (?:gold|royale)(?: biscuit)?', name.strip()):
            name = re.sub(r' biscuit
    return name


def extract_brand(name: str) -> str | None:
    lowered = normalize_text(name)

    for brand, pattern in _BRAND_PATTERNS:
        if pattern.search(lowered):
            return brand

    return None


def clean_name(name: str) -> str:
    cleaned = normalize_text(name)

    # Remove shelf-life descriptions, not all brackets.
    cleaned = re.sub(
        r"\b\d+\s*days?\s*shelf\s*life\b",
        " ",
        cleaned
    )

    cleaned = re.sub(r"\bzero\s+cholesterol\b", " ", cleaned)

    cleaned = cleaned.replace("homogenized", "homogenised")
    cleaned = cleaned.replace("flavored", "flavoured")
    cleaned = re.sub(r"\bslim\s*['\u2019]?n['\u2019]?\s*trim\b",
                     "slim trim", cleaned)

    cleaned = _MULTIPLIER_PATTERN.sub(" ", cleaned)
    cleaned = _REVERSE_MULTIPLIER.sub(" ", cleaned)
    cleaned = _SINGLE_PATTERN.sub(" ", cleaned)

    cleaned = re.sub(r"[^\w\s]", " ", cleaned)

    words = [
        word for word in cleaned.split()
        if word not in NOISE_WORDS
    ]

    return " ".join(words)


def comparison_name(name: str) -> str:
    cleaned = clean_name(name)

    # Remove only known descriptive suffixes, not arbitrary text.
    if re.search(r"\bshampoo\b", cleaned):
        cleaned = re.sub(
            r"\bfor (?:dull hair|weak hair|dry damaged hair)$",
            "", cleaned
        )

    if re.search(r"\b(?:potato|onion)\b", cleaned):
        cleaned = re.sub(r"\b(?:aloo|hari pyaz|sirka pyaz|pyaz)\b", "", cleaned)

    if cleaned.startswith('india gate '):
        cleaned = re.sub(r'\bfluffy medium grains?\b', 'medium grain', cleaned)
        cleaned = re.sub(r'\bmedium grains\b', 'medium grain', cleaned)
        cleaned = re.sub(r'\bfluffy non sticky\b', '', cleaned)

    # Packaging is checked separately.
    cleaned = re.sub(
        r"\b(tetra pack|pet bottle|pouch|bottle|"
        r"pack|carton|jar|can|fresh|homogenised)\b",
        " ",
        cleaned
    )

    return " ".join(cleaned.split())


# --------------------------------------------------
# Quantity normalization
# --------------------------------------------------

def convert_unit(value: str, unit: str) -> str:
    amount = Decimal(value)

    if unit in {"kg", "kilogram", "kilograms"}:
        amount *= 1000
        suffix = "g"

    elif unit in {
        "l", "ltr", "litre", "litres", "liter", "liters"
    }:
        amount *= 1000
        suffix = "ml"

    elif unit in {"g", "gm", "gms", "gram", "grams"}:
        suffix = "g"

    elif unit in {
        "ml", "millilitre", "millilitres",
        "milliliter", "milliliters"
    }:
        suffix = "ml"

    else:
        suffix = "pcs"

    number = format(amount.normalize(), "f")
    return f"{number}{suffix}"


def normalize_quantity(text: str | None) -> str | None:
    if not text:
        return None

    lowered = text.lower().strip()

    # Preserve variable weights without treating the upper bound as exact.
    range_match = re.search(rf"(\d+(?:\.\d+)?)\s*({UNIT_PATTERN})?\s*[-–—]\s*(\d+(?:\.\d+)?)\s*({UNIT_PATTERN})\b", lowered)
    if range_match:
        low, low_unit, high, high_unit = range_match.groups()
        a = convert_unit(low, low_unit or high_unit)
        b = convert_unit(high, high_unit)
        if re.sub(r"[\d.]", "", a) != re.sub(r"[\d.]", "", b):
            return None
        if Decimal(re.sub(r"[^\d.]", "", a)) > Decimal(re.sub(r"[^\d.]", "", b)):
            return None
        return f"{a}-{b}"

    # Preserve mixed packs rather than silently taking the first size.
    if "+" in lowered:
        parts = [normalize_quantity(part) for part in lowered.split("+")]
        if all(parts):
            return "+".join(sorted(parts))
        return None
    if len(list(_SINGLE_PATTERN.finditer(lowered))) > 1:
        return None

    match = _MULTIPLIER_PATTERN.search(lowered)

    if match:
        count, value, unit = match.groups()
        quantity = convert_unit(value, unit)

        return quantity if int(count) == 1 else f"{count}x{quantity}"

    match = _REVERSE_MULTIPLIER.search(lowered)

    if match:
        value, unit, count = match.groups()
        quantity = convert_unit(value, unit)

        return quantity if int(count) == 1 else f"{count}x{quantity}"

    match = _SINGLE_PATTERN.search(lowered)

    if match:
        value, unit = match.groups()
        return convert_unit(value, unit)

    return None


def product_quantity(product: PlatformProduct) -> str | None:
    title_quantity = normalize_quantity(product.name)
    if product.quantity:
        declared = normalize_quantity(product.quantity)
        if declared and title_quantity and declared != title_quantity:
            return None
        return declared
    return title_quantity


# --------------------------------------------------
# Strict product matching
# --------------------------------------------------

def is_product_match(
    first_cleaned: str,
    first_brand: str | None,
    first_quantity: str | None,
    second_cleaned: str,
    second_brand: str | None,
    second_quantity: str | None,
) -> bool:

    if first_brand != second_brand:
        return False

    # Missing quantity is not safe for comparison.
    if not first_quantity or not second_quantity:
        return False

    if first_quantity != second_quantity:
        return False

    first_attributes = extract_attributes(first_cleaned)
    second_attributes = extract_attributes(second_cleaned)

    if not attributes_compatible(
        first_attributes,
        second_attributes
    ):
        return False

    first_name = comparison_name(first_cleaned)
    second_name = comparison_name(second_cleaned)

    if not first_name or not second_name:
        return False

    if first_name == second_name:
        return True

    # Rice variants and Parle-G formulations require exact canonical names.
    if first_brand == "india gate" or re.search(r"\bparle g\b", first_name):
        return False

    # Unknown brands require an exact normalized name.
    if not first_brand:
        return False

    # Do not fuzzy-merge distinct shampoo formulations or bundles.
    if "shampoo" in first_attributes.get("product_type", set()):
        return False
    if "+" in first_quantity or "combo" in first_attributes.get("variant", set()):
        return False

    similarity = fuzz.token_sort_ratio(
        first_name,
        second_name
    )

    return similarity >= MATCH_THRESHOLD


def products_match(
    first: PlatformProduct,
    second: PlatformProduct
) -> bool:

    return is_product_match(
        first.name,
        extract_brand(first.name),
        product_quantity(first),
        second.name,
        extract_brand(second.name),
        product_quantity(second),
    )


# --------------------------------------------------
# Group construction
# --------------------------------------------------

def stable_listing_id(product: PlatformProduct) -> str | None:
    if not product.product_url:
        return None
    url = urlsplit(product.product_url)
    if not url.hostname or not url.path.strip('/'):
        return None
    source = url.path.rstrip('/')
    if product.platform == 'flipkart':
        pid = parse_qs(url.query).get('pid', [])
        if pid:
            source = pid[0]
    elif product.platform == 'zepto' and '/pvid/' in source:
        source = source.rsplit('/pvid/', 1)[1]
    elif product.platform == 'blinkit' and '/prn/' in source:
        source = source.rsplit('/', 1)[1]
    return hashlib.sha256(f'v1:{product.platform}:{source}'.encode()).hexdigest()


def calculate_unit_pricing(product: PlatformProduct) -> UnitPricing | None:
    quantity = product_quantity(product)
    if not quantity or not isfinite(product.price) or product.price < 0:
        return None
    match = re.fullmatch(r'(?:(\d+)x)?(\d+(?:\.\d+)?)(g|ml|pcs)(?:-(\d+(?:\.\d+)?)\3)?', quantity)
    if not match:
        return None
    count, low, unit, high = match.groups()
    low_amount = Decimal(low) * int(count or 1)
    high_amount = Decimal(high or low) * int(count or 1)
    if low_amount <= 0 or high_amount < low_amount:
        return None
    scale = 1 if unit == 'pcs' else 1000
    price = Decimal(str(product.price)) * scale
    return UnitPricing(unit={'g': 'kg', 'ml': 'litre', 'pcs': 'piece'}[unit], minimum=round(float(price / high_amount), 2), maximum=round(float(price / low_amount), 2), estimated=high is not None)


def build_grouped_product(
    normalized_name: str,
    products: list[PlatformProduct]
) -> GroupedProduct:

    products = [p.model_copy(update={'unit_pricing': calculate_unit_pricing(p), 'listing_id': stable_listing_id(p)}) for p in products]
    available = [
        product for product in products
        if product.in_stock
    ]

    candidates = available or products

    cheapest = min(
        candidates,
        key=lambda item: (item.price, item.platform)
    )

    return GroupedProduct(
        normalized_name=normalized_name,
        brand=extract_brand(cheapest.name),
        quantity=product_quantity(cheapest),
        cheapest_price=cheapest.price,
        cheapest_platform=cheapest.platform,
        platforms=products,
        available=bool(available),
        cheapest_available_price=cheapest.price if available else None,
        cheapest_available_platform=cheapest.platform if available else None,
    )


def group_products(
    raw_products: list[PlatformProduct]
) -> list[GroupedProduct]:

    groups: list[list[PlatformProduct]] = []

    for product in raw_products:

        matched_group = None

        for group in groups:

            # Match against every member to prevent
            # incorrect chain-based product grouping.
            if any(existing.platform == product.platform and
                   (not existing.product_url or existing.product_url != product.product_url)
                   for existing in group):
                continue
            if all(
                products_match(existing, product)
                for existing in group
            ):
                matched_group = group
                break

        if matched_group is None:
            groups.append([product])
            continue

        existing_index = next(
            (
                index
                for index, existing in enumerate(matched_group)
                if existing.platform == product.platform
            ),
            None
        )

        if existing_index is None:
            matched_group.append(product)

        else:
            existing = matched_group[existing_index]

            # Prefer available products, then lower price.
            existing_rank = (
                not existing.in_stock,
                existing.price
            )

            new_rank = (
                not product.in_stock,
                product.price
            )

            if new_rank < existing_rank:
                matched_group[existing_index] = product

    grouped_results = [
        build_grouped_product(group[0].name, group)
        for group in groups
    ]

    grouped_results.sort(
        key=lambda item: (not item.available, item.cheapest_price)
    )

    return grouped_results
, '', name.strip())
    return name


def extract_brand(name: str) -> str | None:
    lowered = normalize_text(name)

    for brand, pattern in _BRAND_PATTERNS:
        if pattern.search(lowered):
            return brand

    return None


def clean_name(name: str) -> str:
    cleaned = normalize_text(name)

    # Remove shelf-life descriptions, not all brackets.
    cleaned = re.sub(
        r"\b\d+\s*days?\s*shelf\s*life\b",
        " ",
        cleaned
    )

    cleaned = re.sub(r"\bzero\s+cholesterol\b", " ", cleaned)

    cleaned = cleaned.replace("homogenized", "homogenised")
    cleaned = cleaned.replace("flavored", "flavoured")
    cleaned = re.sub(r"\bslim\s*['\u2019]?n['\u2019]?\s*trim\b",
                     "slim trim", cleaned)

    cleaned = _MULTIPLIER_PATTERN.sub(" ", cleaned)
    cleaned = _REVERSE_MULTIPLIER.sub(" ", cleaned)
    cleaned = _SINGLE_PATTERN.sub(" ", cleaned)

    cleaned = re.sub(r"[^\w\s]", " ", cleaned)

    words = [
        word for word in cleaned.split()
        if word not in NOISE_WORDS
    ]

    return " ".join(words)


def comparison_name(name: str) -> str:
    cleaned = clean_name(name)

    # Remove only known descriptive suffixes, not arbitrary text.
    if re.search(r"\bshampoo\b", cleaned):
        cleaned = re.sub(
            r"\bfor (?:dull hair|weak hair|dry damaged hair)$",
            "", cleaned
        )

    if re.search(r"\b(?:potato|onion)\b", cleaned):
        cleaned = re.sub(r"\b(?:aloo|hari pyaz|sirka pyaz|pyaz)\b", "", cleaned)

    # Packaging is checked separately.
    cleaned = re.sub(
        r"\b(tetra pack|pet bottle|pouch|bottle|"
        r"pack|carton|jar|can|fresh|homogenised)\b",
        " ",
        cleaned
    )

    return " ".join(cleaned.split())


# --------------------------------------------------
# Quantity normalization
# --------------------------------------------------

def convert_unit(value: str, unit: str) -> str:
    amount = Decimal(value)

    if unit in {"kg", "kilogram", "kilograms"}:
        amount *= 1000
        suffix = "g"

    elif unit in {
        "l", "ltr", "litre", "litres", "liter", "liters"
    }:
        amount *= 1000
        suffix = "ml"

    elif unit in {"g", "gm", "gms", "gram", "grams"}:
        suffix = "g"

    elif unit in {
        "ml", "millilitre", "millilitres",
        "milliliter", "milliliters"
    }:
        suffix = "ml"

    else:
        suffix = "pcs"

    number = format(amount.normalize(), "f")
    return f"{number}{suffix}"


def normalize_quantity(text: str | None) -> str | None:
    if not text:
        return None

    lowered = text.lower().strip()

    # Preserve variable weights without treating the upper bound as exact.
    range_match = re.fullmatch(rf"(\d+(?:\.\d+)?)\s*({UNIT_PATTERN})?\s*[-–—]\s*(\d+(?:\.\d+)?)\s*({UNIT_PATTERN})", lowered)
    if range_match:
        low, low_unit, high, high_unit = range_match.groups()
        a = convert_unit(low, low_unit or high_unit)
        b = convert_unit(high, high_unit)
        if re.sub(r"[\d.]", "", a) != re.sub(r"[\d.]", "", b):
            return None
        if Decimal(re.sub(r"[^\d.]", "", a)) > Decimal(re.sub(r"[^\d.]", "", b)):
            return None
        return f"{a}-{b}"

    # Preserve mixed packs rather than silently taking the first size.
    if "+" in lowered:
        parts = [normalize_quantity(part) for part in lowered.split("+")]
        if all(parts):
            return "+".join(sorted(parts))
        return None
    if len(list(_SINGLE_PATTERN.finditer(lowered))) > 1:
        return None

    match = _MULTIPLIER_PATTERN.search(lowered)

    if match:
        count, value, unit = match.groups()
        quantity = convert_unit(value, unit)

        return quantity if int(count) == 1 else f"{count}x{quantity}"

    match = _REVERSE_MULTIPLIER.search(lowered)

    if match:
        value, unit, count = match.groups()
        quantity = convert_unit(value, unit)

        return quantity if int(count) == 1 else f"{count}x{quantity}"

    match = _SINGLE_PATTERN.search(lowered)

    if match:
        value, unit = match.groups()
        return convert_unit(value, unit)

    return None


def product_quantity(product: PlatformProduct) -> str | None:
    title_quantity = normalize_quantity(product.name)
    if product.quantity:
        declared = normalize_quantity(product.quantity)
        if declared and title_quantity and declared != title_quantity:
            return None
        return declared
    return title_quantity


# --------------------------------------------------
# Strict product matching
# --------------------------------------------------

def is_product_match(
    first_cleaned: str,
    first_brand: str | None,
    first_quantity: str | None,
    second_cleaned: str,
    second_brand: str | None,
    second_quantity: str | None,
) -> bool:

    if first_brand != second_brand:
        return False

    # Missing quantity is not safe for comparison.
    if not first_quantity or not second_quantity:
        return False

    if first_quantity != second_quantity:
        return False

    first_attributes = extract_attributes(first_cleaned)
    second_attributes = extract_attributes(second_cleaned)

    if not attributes_compatible(
        first_attributes,
        second_attributes
    ):
        return False

    first_name = comparison_name(first_cleaned)
    second_name = comparison_name(second_cleaned)

    if not first_name or not second_name:
        return False

    if first_name == second_name:
        return True

    # Rice variants and Parle-G formulations require exact canonical names.
    if first_brand == "india gate" or re.search(r"\bparle g\b", first_name):
        return False

    # Unknown brands require an exact normalized name.
    if not first_brand:
        return False

    # Do not fuzzy-merge distinct shampoo formulations or bundles.
    if "shampoo" in first_attributes.get("product_type", set()):
        return False
    if "+" in first_quantity or "combo" in first_attributes.get("variant", set()):
        return False

    similarity = fuzz.token_sort_ratio(
        first_name,
        second_name
    )

    return similarity >= MATCH_THRESHOLD


def products_match(
    first: PlatformProduct,
    second: PlatformProduct
) -> bool:

    return is_product_match(
        first.name,
        extract_brand(first.name),
        product_quantity(first),
        second.name,
        extract_brand(second.name),
        product_quantity(second),
    )


# --------------------------------------------------
# Group construction
# --------------------------------------------------

def calculate_unit_pricing(product: PlatformProduct) -> UnitPricing | None:
    quantity = product_quantity(product)
    if not quantity or not isfinite(product.price) or product.price < 0:
        return None
    match = re.fullmatch(r'(?:(\d+)x)?(\d+(?:\.\d+)?)(g|ml|pcs)(?:-(\d+(?:\.\d+)?)\3)?', quantity)
    if not match:
        return None
    count, low, unit, high = match.groups()
    low_amount = Decimal(low) * int(count or 1)
    high_amount = Decimal(high or low) * int(count or 1)
    if low_amount <= 0 or high_amount < low_amount:
        return None
    scale = 1 if unit == 'pcs' else 1000
    price = Decimal(str(product.price)) * scale
    return UnitPricing(unit={'g': 'kg', 'ml': 'litre', 'pcs': 'piece'}[unit], minimum=round(float(price / high_amount), 2), maximum=round(float(price / low_amount), 2), estimated=high is not None)


def build_grouped_product(
    normalized_name: str,
    products: list[PlatformProduct]
) -> GroupedProduct:

    products = [p.model_copy(update={'unit_pricing': calculate_unit_pricing(p)}) for p in products]
    available = [
        product for product in products
        if product.in_stock
    ]

    candidates = available or products

    cheapest = min(
        candidates,
        key=lambda item: (item.price, item.platform)
    )

    return GroupedProduct(
        normalized_name=normalized_name,
        brand=extract_brand(cheapest.name),
        quantity=product_quantity(cheapest),
        cheapest_price=cheapest.price,
        cheapest_platform=cheapest.platform,
        platforms=products,
        available=bool(available),
        cheapest_available_price=cheapest.price if available else None,
        cheapest_available_platform=cheapest.platform if available else None,
    )


def group_products(
    raw_products: list[PlatformProduct]
) -> list[GroupedProduct]:

    groups: list[list[PlatformProduct]] = []

    for product in raw_products:

        matched_group = None

        for group in groups:

            # Match against every member to prevent
            # incorrect chain-based product grouping.
            if any(existing.platform == product.platform and
                   (not existing.product_url or existing.product_url != product.product_url)
                   for existing in group):
                continue
            if all(
                products_match(existing, product)
                for existing in group
            ):
                matched_group = group
                break

        if matched_group is None:
            groups.append([product])
            continue

        existing_index = next(
            (
                index
                for index, existing in enumerate(matched_group)
                if existing.platform == product.platform
            ),
            None
        )

        if existing_index is None:
            matched_group.append(product)

        else:
            existing = matched_group[existing_index]

            # Prefer available products, then lower price.
            existing_rank = (
                not existing.in_stock,
                existing.price
            )

            new_rank = (
                not product.in_stock,
                product.price
            )

            if new_rank < existing_rank:
                matched_group[existing_index] = product

    grouped_results = [
        build_grouped_product(group[0].name, group)
        for group in groups
    ]

    grouped_results.sort(
        key=lambda item: (not item.available, item.cheapest_price)
    )

    return grouped_results
