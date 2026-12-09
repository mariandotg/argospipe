from hashlib import sha256

from argospipe.core.fingerprint import fingerprint, text_hash


def test_same_offer_across_sources_has_same_fingerprint() -> None:
    linkedin = fingerprint("Acme S.A.", "Sr. Backend Engineer (Remoto)")
    getonboard = fingerprint("ACME", "Senior Backend Engineer")

    assert linkedin == getonboard
    assert len(linkedin) == 64


def test_different_titles_have_different_fingerprints() -> None:
    engineer = fingerprint("Acme", "Backend Engineer")
    developer = fingerprint("Acme", "Backend Developer")

    assert engineer != developer


def test_fingerprint_hashes_normalized_fields_of_company_and_title_only() -> None:
    expected = sha256(b"acme|tech lead").hexdigest()

    assert fingerprint("Acme LLC", "Technical Lead - Remote") == expected


def test_text_hash_ignores_whitespace_differences() -> None:
    expected = sha256(b"Build Python services.").hexdigest()

    assert text_hash("  Build\n Python\tservices.  ") == expected
    assert text_hash("Build Python services.") == expected
