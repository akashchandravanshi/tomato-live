"""Focused tests for Argon2id password hashing utilities."""

from argon2 import PasswordHasher

from app.core.security import (
    check_needs_rehash,
    hash_password,
    verify_password,
)


TEST_PASSWORD = "test-only-passphrase-not-a-real-credential"


def test_hash_password_returns_argon2id_encoded_hash() -> None:
    hashed_password = hash_password(TEST_PASSWORD)

    assert hashed_password.startswith("$argon2id$")
    assert hashed_password != TEST_PASSWORD


def test_same_password_receives_different_salted_hashes() -> None:
    first_hash = hash_password(TEST_PASSWORD)
    second_hash = hash_password(TEST_PASSWORD)

    assert first_hash != second_hash


def test_verify_password_accepts_correct_password() -> None:
    hashed_password = hash_password(TEST_PASSWORD)

    assert verify_password(TEST_PASSWORD, hashed_password) is True


def test_verify_password_rejects_incorrect_password() -> None:
    hashed_password = hash_password(TEST_PASSWORD)

    assert verify_password("incorrect-test-only-password", hashed_password) is False


def test_malformed_hash_is_handled_safely() -> None:
    malformed_hash = "not-a-valid-argon2-hash"

    assert verify_password(TEST_PASSWORD, malformed_hash) is False
    assert check_needs_rehash(malformed_hash) is False


def test_rehash_check_matches_current_and_older_parameters() -> None:
    current_hash = hash_password(TEST_PASSWORD)
    older_hasher = PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1)
    older_hash = older_hasher.hash(TEST_PASSWORD)

    assert check_needs_rehash(current_hash) is False
    assert check_needs_rehash(older_hash) is True
