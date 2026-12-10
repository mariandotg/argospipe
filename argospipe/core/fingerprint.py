from hashlib import sha256

from argospipe.core.normalize import normalize_company, normalize_title


def fingerprint(company: str, title: str) -> str:
    normalized = "|".join((normalize_company(company), normalize_title(title)))
    return sha256(normalized.encode("utf-8")).hexdigest()


def text_hash(text: str) -> str:
    return sha256(" ".join(text.split()).encode("utf-8")).hexdigest()
