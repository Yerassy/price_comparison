import re
import unicodedata
from typing import List


# Keep only non-obvious human aliases here. Normal brand/model spelling should be
# covered by transliteration and original-query variants.
QUERY_ALIASES = {
    "айфон": "iphone",
    "айфоны": "iphone",
    "айпад": "ipad",
    "айпады": "ipad",
    "макбук": "macbook",
    "макбуки": "macbook",
    "эйр": "air",
    "аир": "air",
    "про": "pro",
    "эпл": "apple",
    "эппл": "apple",
    "сяоми": "xiaomi",
    "ксиоми": "xiaomi",
    "хуавей": "huawei",
    "элджи": "lg",
    "элжи": "lg",
    "плейстейшн": "playstation",
    "плейстейшен": "playstation",
    "ноут": "ноутбук",
    "ноуты": "ноутбук",
    "телек": "телевизор",
    "телеки": "телевизор",
}

RU_TO_LAT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "i", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "",
    "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}

STOP_WORDS = {
    "для", "and", "the", "with", "без", "или", "на", "в", "с", "со", "по", "от",
    "до", "из", "за", "при", "под", "над", "к", "у",
}


def normalize_query_text(value: str) -> str:
    txt = unicodedata.normalize("NFKC", value or "").lower().strip()
    return re.sub(r"\s+", " ", txt)


def transliterate_ru_to_lat(value: str) -> str:
    out: List[str] = []
    for ch in normalize_query_text(value):
        out.append(RU_TO_LAT.get(ch, ch))
    translit = "".join(out)
    translit = re.sub(r"[^a-z0-9\s-]+", " ", translit)
    return re.sub(r"\s+", " ", translit).strip()


def alias_query(value: str) -> str:
    base = normalize_query_text(value)
    return " ".join(QUERY_ALIASES.get(word, word) for word in base.split()).strip()


def query_variants(query: str, keep_original: bool = False) -> List[str]:
    original = re.sub(r"\s+", " ", (query or "").strip())
    base = normalize_query_text(query)
    variants: List[str] = []

    for candidate in (original if keep_original else "", base):
        if candidate and candidate not in variants:
            variants.append(candidate)

    alias_variant = alias_query(base)
    for candidate in (
        alias_variant,
        transliterate_ru_to_lat(base),
        transliterate_ru_to_lat(alias_variant),
    ):
        if candidate and candidate not in variants:
            variants.append(candidate)

    compact = re.sub(r"[^a-z0-9а-яё\s]+", " ", base)
    compact = re.sub(r"\s+", " ", compact).strip()
    if compact and compact not in variants:
        variants.append(compact)

    joined = compact.replace(" ", "")
    if len(joined) >= 3 and joined not in variants:
        variants.append(joined)

    return variants


def split_query_tokens(query: str) -> List[str]:
    tokens: List[str] = []
    for variant in query_variants(query):
        for token in re.split(r"[^a-zA-Z0-9а-яА-ЯёЁ]+", variant):
            token = token.lower()
            if len(token) >= 2 and token not in STOP_WORDS and token not in tokens:
                tokens.append(token)
    return tokens
