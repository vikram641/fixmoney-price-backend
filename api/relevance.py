import re
import logging
import unicodedata

from api.models import PlatformProduct
from api.matching import extract_brand, normalize_quantity

logger = logging.getLogger(__name__)

STOP_WORDS = {
    "the", "a", "an", "of", "for",
    "with", "and", "in", "buy"
}

WORD_ALIASES = {
    "shampoos": "shampoo",
    "conditioners": "conditioner",
    "biscuits": "biscuit",
    "cookies": "cookie",
    "apples": "apple",
    "bananas": "banana",
    "potatoes": "potato",
    "tomatoes": "tomato",
    "eggs": "egg",
    "chocolates": "chocolate",
    "curd": "yogurt",
    "yoghurt": "yogurt",
}

CATEGORY_PATTERNS = {
    "shampoo": r"\bshampoo\b",
    "conditioner": r"\bconditioner\b",
    "body_wash": r"\bbody\s+wash\b",
    "face_wash": r"\bface\s+wash\b",
    "toothpaste": r"\btoothpaste\b",
    "toothbrush": r"\btoothbrush\b",
    "milk": r"\bmilk\b",
    "milkshake": r"\bmilk\s*shake\b",
    "milk_powder": r"\bmilk\s*powder\b",
    "biscuit": r"\bbiscuit\b",
    "cookie": r"\bcookie\b",
    "coffee": r"\bcoffee\b",
    "yogurt": r"\byogurt\b",
    "butter": r"\bbutter\b",
    "cheese": r"\bcheese\b",
    "paneer": r"\bpaneer\b",
    "ghee": r"\bghee\b",
    "rice": r"\brice\b",
    "flour": r"\bflour\b",
    "oil": r"\boil\b",
    "soap": r"\bsoap\b",
    "potato": r"\bpotato\b",
    "onion": r"\bonion\b",
    "processed_vegetable": r"\b(?:chips?|crisps?|powder|paratha|rings|bites|fries|mashed|flakes|snacks?)\b",
    "condensed_milk": r"\bcondensed milk\b",
    "flavoured_milk": r"\b(?:flavou?red milk|milk drink|flavou?red beverage)\b",
}

CATEGORY_CONFLICTS = {
    "potato": {"processed_vegetable"},
    "onion": {"processed_vegetable"},
    "shampoo": {
        "conditioner", "body_wash",
        "face_wash", "soap"
    },
    "milk": {
        "milkshake", "milk_powder", "condensed_milk", "flavoured_milk",
        "biscuit", "cookie", "coffee",
        "yogurt", "butter", "cheese",
        "paneer", "shampoo", "body_wash"
    },
    "conditioner": {
        "shampoo", "body_wash"
    },
}


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())

    text = "".join(
        char for char in text
        if not unicodedata.combining(char)
    )

    text = re.sub(r"['’]", "", text)
    text = re.sub(r"[^\w\s]", " ", text)

    words = [
        WORD_ALIASES.get(word, word)
        for word in text.split()
    ]

    return " ".join(words)


def get_tokens(text: str) -> set[str]:
    return {
        word
        for word in normalize_text(text).split()
        if word not in STOP_WORDS
    }


def detect_categories(text: str) -> set[str]:
    normalized = normalize_text(text)

    return {
        category
        for category, pattern in CATEGORY_PATTERNS.items()
        if re.search(pattern, normalized)
    }



# Narrow intent rule: named spice blends normally refer to seasoning.
SPICE_BLEND = re.compile(r"\b(?:rajma|chole|chana|garam|sambhar|sambar|pav bhaji|biryani|chaat|kitchen king)\s+masala\b")
PREPARED_MEAL = re.compile(r"\b(?:ready to eat|ready to cook|ready meal|instant meal|with (?:jeera )?rice)\b")
MEAL_REQUEST = re.compile(r"\b(?:ready to eat|ready to cook|ready meal|instant meal|meal|curry|rice)\b")


def matches_product_intent(query: str, name: str) -> bool:
    query_text = normalize_text(query)
    product_text = normalize_text(name)
    if SPICE_BLEND.search(query_text) and not MEAL_REQUEST.search(query_text):
        # Ready-to-cook seasoning mixes are legitimate; only reject those
        # marked as meals or ready-to-eat, or paired with rice.
        if PREPARED_MEAL.search(product_text):
            if re.search(r"\b(?:ready to eat|ready meal|instant meal|with (?:jeera )?rice)\b", product_text):
                return False
            if not re.search(r"\b(?:spice|seasoning|powder|mix)\b", product_text):
                return False
    return True


def is_relevant(
    query: str,
    product: PlatformProduct
) -> bool:

    query_text = normalize_text(query)
    product_text = normalize_text(product.name)

    if not matches_product_intent(query, product.name):
        return False

    query_brand = extract_brand(query_text)
    product_brand = extract_brand(product_text)

    # 1. Brand validation
    if query_brand:
        if product_brand != query_brand:
            return False

    # 2. Quantity validation
    query_quantity = normalize_quantity(query)

    product_quantity = (
        normalize_quantity(product.quantity)
        or normalize_quantity(product.name)
    )

    if query_quantity:
        if query_quantity != product_quantity:
            return False

    # 3. Category validation
    query_categories = detect_categories(query)
    product_categories = detect_categories(product.name)

    if not query_categories.issubset(product_categories):
        return False

    # 4. Reject conflicting product categories
    for category in query_categories:

        conflicts = (
            CATEGORY_CONFLICTS.get(category, set())
            - query_categories
        )

        if conflicts & product_categories:
            return False

    # 5. Remove quantity from query before token matching
    query_without_quantity = re.sub(
        r"\d+(?:\.\d+)?\s*"
        r"(?:kg|gms?|grams?|ml|ltr|litres?|l|pcs?)\b",
        " ",
        query,
        flags=re.IGNORECASE
    )

    query_tokens = get_tokens(query_without_quantity)
    product_tokens = get_tokens(product.name)

    if not query_tokens:
        return True

    # 6. Required query words must be present
    return query_tokens.issubset(product_tokens)


def filter_relevant_products(
    query: str,
    products: list[PlatformProduct]
) -> list[PlatformProduct]:

    if not query.strip():
        return []

    filtered_products = [
        product
        for product in products
        if is_relevant(query, product)
    ]

    logger.info(
        "Relevance filter | query=%s | raw=%d | relevant=%d | removed=%d",
        query,
        len(products),
        len(filtered_products),
        len(products) - len(filtered_products)
    )

    return filtered_products