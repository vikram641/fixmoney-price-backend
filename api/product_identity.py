"""Candidate identity only: no automatic master-product merges."""
import re
from api.matching import extract_brand, extract_attributes, normalize_text, normalize_quantity

EXTRA_BRANDS = ("organic tattva", "true elements", "paper boat", "bettergreens",
                "bevzilla", "bold care", "manforce", "fabelle", "cherry blossom",
                "paragon", "disano", "myfitness", "pro.fitness", "avolt", "om",
                "jimmy's")
PULSES = {
    "moong": r"\b(?:moong|mung)\b",
    "masoor": r"\bmasoor\b",
    "urad": r"\b(?:urad|udad)\b",
    "toor": r"\b(?:toor|arhar|tur)\b",
    "chana_dal": r"\bchana\s+dal\b",
    "kabuli_chana": r"\bkabuli\s+chana\b",
    "mixed_dal": r"\b(?:mix|mixed)\s+dal\b",
}
FORM = {
    "black": r"\b(?:kali|kala|black)\b",
    "red": r"\bred\b",
    "yellow": r"\byellow\b",
    "whole": r"\b(?:whole|sabut)\b",
    "split": r"\b(?:split|dhuli)\b",
    "thick": r"\bthick\b",
    "thin": r"\bthin\b",
}
NUTRIENT = re.compile(r"\b\d+(?:\.\d+)?\s*(?:g|gm|gms|grams?)\s*(?:of\s+)?(?:high\s+)?(?:protein|fibre|fiber)\b")
SIZE = r"(?:[1-9]\d*x)?(?:\d+(?:\.\d+)?)(?:ml|g|pcs)"


def quantity_value(value):
    if not isinstance(value, str):
        return None
    value = re.sub(r"\bpc\b", "pcs", value.lower())
    # Require complete size syntax, not a partial parse of arbitrary text.
    unit = r"(?:kg|g|gm|gms|grams?|kilograms?|ml|l|ltr|litres?|liters?|millilitres?|milliliters?|pcs?|pieces?|units?|nos?)"
    amount = r"\d+(?:\.\d+)?"
    single = amount + r"\s*" + unit
    if not re.fullmatch(rf"(?:\d+\s*[x×*]\s*)?{single}(?:\s*[x×*]\s*\d+)?", value.strip()):
        return None
    if len(re.findall(r"[x×*]", value)) > 1:
        return None
    q = normalize_quantity(value)
    if not q or not re.fullmatch(SIZE, q):
        return None
    if float(re.search(r"(\d+(?:\.\d+)?)(?:ml|g|pcs)$", q).group(1)) <= 0:
        return None
    return q


def brand_value(row, title):
    raw = row.get("brand")
    if isinstance(raw, str) and raw.strip() and raw.strip().lower() not in {"unknown","unbranded","generic","na","n/a"}:
        return normalize_text(raw).strip(), "source"
    extra = [b for b in EXTRA_BRANDS if re.match(re.escape(b)+r"\b", title) or re.search(r"\bby\s+"+re.escape(b)+r"\b", title)]
    if extra:
        return max(extra,key=len), "dictionary"
    brand = extract_brand(title)
    return (brand,"dictionary") if brand else (None,"unknown")


def identity(row):
    name = row.get("name")
    if not isinstance(name,str) or not name.strip():
        return None, "missing_name"
    title = " ".join(normalize_text(name).split())
    brand, source = brand_value(row,title)
    q = quantity_value(row.get("quantity"))
    if not q:
        return None, "unsafe_declared_quantity"
    # Explicit nutrient claims are not package size; retain them in identity title.
    size_title = NUTRIENT.sub(" ",title)
    embedded = normalize_quantity(size_title)
    if embedded and embedded != q:
        return None, "quantity_conflict"
    if re.search(r"\b(?:combo|bundle|assorted|pack of|approx)\b|\bfree\s+(?:pack|item|gift)\b",title):
        return None,"pack_review"
    attrs = extract_attributes(title)
    for key, patterns in (("pulse",PULSES),("form",FORM)):
        attrs[key] = {v for v,p in patterns.items() if re.search(p,title)}
    # Keep all words and numbers; only punctuation and whitespace are normalized.
    canonical = " ".join(re.sub(r"[^\w\s%]", " ", title).split())
    return {"brand":brand,"brand_source":source,"quantity":q,"title":title,
            "canonical":canonical,"attributes":tuple(sorted((k,tuple(sorted(v))) for k,v in attrs.items()))},None


def compatible(a,b):
    return (a["quantity"]==b["quantity"] and a["brand"]==b["brand"]
            and a["attributes"]==b["attributes"])


def candidate_tier(a,b):
    if not compatible(a,b):
        return None
    if a["title"]==b["title"]:
        return "known_brand_exact_review" if a["brand"] else "unknown_brand_exact_review"
    if a["canonical"]==b["canonical"]:
        return "punctuation_review"
    return None
