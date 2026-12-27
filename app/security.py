"""User input, password hashing and browser tokens. No database credentials here."""
from collections import deque
import hashlib
import hmac
import re
import secrets
from threading import Lock
from time import monotonic
import unicodedata

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError

LIFETIME = 8 * 3600
SESSION = "pj2_session"
NONCE = "pj2_form"
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
HASHER = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1,
                        hash_len=32, salt_len=16, type=Type.ID)
DUMMY_HASH = HASHER.hash(secrets.token_urlsafe(32))


def username_key(value: str) -> str:
    folded = unicodedata.normalize("NFKC", value).casefold()
    key = unicodedata.normalize("NFKC", folded).strip()
    if not 1 <= len(key) <= 64 or any(
        ch.isspace() or unicodedata.category(ch) in {"Cc", "Cf", "Cs"} for ch in key
    ):
        raise ValueError("用户名须为 1 至 64 个字符，不能包含空格或控制字符。")
    return key


def display_name(value: str) -> str:
    name = unicodedata.normalize("NFC", value).strip()
    if not 1 <= len(name) <= 80 or any(unicodedata.category(ch) in {"Cc", "Cf", "Cs"} for ch in name):
        raise ValueError("请填写 1 至 80 个字符的昵称。")
    return name


def check_password(value: str, repeat: str):
    # Never strip, case-fold or silently truncate passwords.
    if not 8 <= len(value) <= 128 or not value.strip() or "\0" in value:
        raise ValueError("密码须为 8 至 128 个字符，不能全是空白。")
    if value != repeat:
        raise ValueError("两次输入的密码不一致，请重新输入。")


def password_matches(encoded: str | None, password: str) -> bool:
    # Unknown and disabled users incur the same Argon2id work as a wrong password.
    usable = encoded is not None and encoded.startswith("$argon2id$")
    try:
        return HASHER.verify(encoded if usable else DUMMY_HASH, password) and usable
    except (InvalidHashError, VerificationError):
        return False


def new_token() -> str:
    return secrets.token_urlsafe(32)


def session_digest(token: str) -> bytes | None:
    if not TOKEN.fullmatch(token):
        return None
    return hashlib.sha256(token.encode("ascii")).digest()


def form_proof(secret: bytes, nonce: str, session: str, action: str) -> str:
    message = f"{nonce}|{session}|{action}".encode()
    return hmac.digest(secret, message, "sha256").hex()


def valid_proof(secret, nonce, session, action, proof):
    return bool(TOKEN.fullmatch(nonce) and re.fullmatch(r"[0-9a-f]{64}", proof)
                and hmac.compare_digest(form_proof(secret, nonce, session, action), proof))


class FormLimit:
    """One small request budget for this single-user, loopback-only development process."""
    def __init__(self):
        self.hits = deque()
        self.lock = Lock()

    def allow(self):
        with self.lock:
            now = monotonic()
            while self.hits and self.hits[0] <= now - 60:
                self.hits.popleft()
            if len(self.hits) >= 20:
                return False
            self.hits.append(now)
            return True
