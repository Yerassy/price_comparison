import re
from typing import Any, Dict, List

from app.services.query_utils import query_variants, split_query_tokens, transliterate_ru_to_lat

ACCESSORY_TOKENS = {
    "чехол", "чехлы", "стекло", "пленка", "плёнка", "защитное", "кейс", "бампер",
    "накладка", "кабель", "кабели", "зарядка", "зарядное", "адаптер", "переходник",
    "держатель", "подставка", "ремешок", "провод", "гарнитура", "наушники", "наушник",
    "earbuds", "headphones", "headset", "case", "cover", "glass", "tempered",
    "screen", "protector", "cable", "charger", "adapter", "holder", "stand", "strap",
    "airpods", "powerbank", "power", "bank",
}

PHONE_INTENT_TOKENS = {
    "iphone", "айфон", "смартфон", "смартфоны", "телефон", "телефоны",
    "smartphone", "smartphones", "cellphone", "mobile",
    "oneplus", "oppo", "vivo", "pixel",
}

PHONE_POSITIVE_TOKENS = {
    "iphone", "apple", "samsung", "xiaomi", "huawei", "honor", "realme",
    "oneplus", "oppo", "vivo", "pixel", "смартфон", "телефон", "smartfon",
}

TV_INTENT_TOKENS = {
    "телевизор", "тв", "tv", "smarttv", "smart-tv", "qled", "oled", "uhd", "4k", "8k",
}

TV_POSITIVE_TOKENS = {
    "телевизор", "tv", "qled", "oled", "smart", "android", "diag", "дюйм",
}

TV_NEGATIVE_TOKENS = {
    "наушник", "наушники", "earbuds", "headphones", "гарнитура", "чехол", "стекло",
    "пленка", "плёнка", "кабель", "зарядка", "adapter", "charger",
}

MODEL_LIKE_RE = re.compile(r"^(?=.*\d)[a-zа-яё0-9]{2,}$", flags=re.IGNORECASE)


def normalize_query(query: str) -> str:
    return re.sub(r"\s+", " ", (query or "").strip().lower())


def token_present(haystack: str, token: str) -> bool:
    token = token.lower()
    if token.isdigit():
        return re.search(rf"(?<!\d){re.escape(token)}(?!\d)", haystack) is not None
    if MODEL_LIKE_RE.match(token):
        return re.search(rf"(?<![a-z0-9а-яё]){re.escape(token)}", haystack) is not None
    return re.search(rf"\b{re.escape(token)}\b", haystack) is not None


def normalize_offer_text(offer: Dict[str, Any]) -> str:
    text = f"{offer.get('name', '')} {offer.get('brand', '')} {offer.get('link', '')}".lower()
    return re.sub(r"[^a-z0-9а-яё]+", " ", text)


def _matches_all_numeric_tokens(text: str, numeric_tokens: List[str]) -> bool:
    if not numeric_tokens:
        return True
    for token in numeric_tokens:
        if token_present(text, token):
            continue
        # Capacity and diagonal values are often rendered as 256GB/55" without a space.
        if re.search(rf"(?<!\d){re.escape(token)}\s*(?:gb|гб|tb|тб|mah|мач|w|вт|hz|гц|inch|дюйм)", text):
            continue
        return False
    return True


def score_offer(offer: Dict[str, Any], tokens: List[str]) -> int:
    text = normalize_offer_text(offer)
    return sum(1 for token in tokens if token_present(text, token))


def dedupe_and_sort_offers(items: List[Dict[str, Any]], limit: int = 250) -> List[Dict[str, Any]]:
    uniq: Dict[str, Dict[str, Any]] = {}
    for item in items:
        key = str(item.get("external_id") or item.get("link") or item.get("name"))
        if key not in uniq:
            uniq[key] = item
    result = list(uniq.values())
    result.sort(
        key=lambda x: float(x.get("price")) if isinstance(x.get("price"), (int, float)) else float("inf")
    )
    return result[:limit]


def filter_marketplace_items(items: List[Dict[str, Any]], query: str, limit: int = 250) -> List[Dict[str, Any]]:
    tokens = split_query_tokens(query)
    if not tokens:
        return dedupe_and_sort_offers(items, limit=limit)

    query_has_accessory_intent = any(token in ACCESSORY_TOKENS for token in tokens)
    phone_intent = any(token in PHONE_INTENT_TOKENS for token in tokens) and not query_has_accessory_intent
    tv_intent = any(token in TV_INTENT_TOKENS for token in tokens)
    numeric_tokens = [token for token in tokens if token.isdigit()]
    non_numeric_tokens = [token for token in tokens if not token.isdigit()]
    model_tokens = [token for token in non_numeric_tokens if MODEL_LIKE_RE.match(token)]
    brand_or_word_tokens = [token for token in non_numeric_tokens if token not in model_tokens]
    min_required = min(2, len(tokens))

    strict: List[Dict[str, Any]] = []
    soft: List[Dict[str, Any]] = []

    for item in items:
        text = normalize_offer_text(item)
        score = sum(1 for token in tokens if token_present(text, token))

        if query_has_accessory_intent and not any(token_present(text, token) for token in ACCESSORY_TOKENS):
            continue

        if phone_intent:
            if any(token_present(text, token) for token in ACCESSORY_TOKENS):
                continue
            if not any(token_present(text, token) for token in PHONE_POSITIVE_TOKENS):
                continue

        if tv_intent:
            if any(token_present(text, token) for token in TV_NEGATIVE_TOKENS):
                continue
            if not any(token_present(text, token) for token in TV_POSITIVE_TOKENS):
                continue

        if numeric_tokens and not _matches_all_numeric_tokens(text, numeric_tokens):
            continue

        if score >= min_required:
            strict.append(item)
            continue

        if model_tokens and all(token_present(text, token) for token in model_tokens):
            soft.append(item)
            continue

        if brand_or_word_tokens and any(token_present(text, token) for token in brand_or_word_tokens):
            soft.append(item)
            continue

        if non_numeric_tokens and sum(1 for token in non_numeric_tokens if token_present(text, token)) >= 1:
            soft.append(item)

    selected = strict if strict else soft
    return dedupe_and_sort_offers(selected, limit=limit)
