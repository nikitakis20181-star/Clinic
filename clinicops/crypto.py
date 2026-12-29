"""Псевдонимизация и шифрование."""
import hashlib
import hmac
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def pseudonym(key: bytes, domain: str, value: str) -> str:
    """Необратимый псевдоним. domain разделяет разные виды идентификаторов."""
    return hmac.new(key, f"{domain}\x00{value}".encode(), hashlib.sha256).hexdigest()


def encrypt(key: bytes, context: str, value: str) -> bytes:
    """AES-256-GCM. context привязывает шифртекст к строке: его нельзя переставить."""
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, value.encode(), context.encode())


def decrypt(key: bytes, context: str, blob: bytes) -> str:
    return AESGCM(key).decrypt(blob[:12], blob[12:], context.encode()).decode()


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
