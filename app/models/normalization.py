import unicodedata


def normalize_asset_code(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().upper()


def normalize_inventory_text(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().casefold()