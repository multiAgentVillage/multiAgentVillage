"""Standard-library password format shared by provisioning and the API."""
import hashlib
import hmac
import re
import secrets


def valid_hash(value: str) -> bool:
    return bool(re.fullmatch(r"scrypt-v1:[a-f0-9]{32}:[a-f0-9]{64}", value))


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(
        password.encode(), salt=bytes.fromhex(salt), n=2**17, r=8, p=1,
        maxmem=192 * 1024**2, dklen=32,
    )
    return f"scrypt-v1:{salt}:{digest.hex()}"


def matches(password: str, encoded: str) -> bool:
    return hmac.compare_digest(hash_password(password, encoded.split(":")[1]), encoded)
