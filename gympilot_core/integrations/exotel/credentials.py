"""Authenticated encryption for gym credentials. Fails closed when no key is configured."""
import os

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class CredentialError(Exception):
    pass


def _cipher():
    keys = [os.getenv("ENC_KEY", "").strip()]
    keys += [k.strip() for k in os.getenv("ENC_KEY_PREVIOUS", "").split(",")]
    keys = [k for k in keys if k]
    if not os.getenv("ENC_KEY", "").strip():
        raise CredentialError("ENC_KEY is not configured; credentials cannot be stored or read")
    try:
        return MultiFernet([Fernet(k) for k in keys])  # first key encrypts, all keys decrypt
    except ValueError:
        raise CredentialError("ENC_KEY is not a valid Fernet key") from None


def encrypt(value):
    return _cipher().encrypt(value.encode()).decode()


def decrypt(token):
    try:
        return _cipher().decrypt(token.encode()).decode()
    except InvalidToken:
        raise CredentialError("Stored credentials cannot be decrypted. Enter them again.") from None
