from hashlib import sha256
from math import ceil
import secrets
from threading import Lock
from time import monotonic

from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from fastapi import HTTPException


def digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def password_hash(password: str) -> str:
    kdf = Argon2id(salt=secrets.token_bytes(16), length=32, iterations=3, lanes=1, memory_cost=65536)
    return kdf.derive_phc_encoded(password.encode())


def matches_password(encoded: str, password: str) -> bool:
    try:
        Argon2id.verify_phc_encoded(password.encode(), encoded)
        return True
    except InvalidKey:
        return False


class RateLimiter:
    window = 900

    def __init__(self):
        self.buckets = {}
        self.lock = Lock()
        self.next_cleanup = 0.0

    def forget_email(self, email):
        suffix = ('email', digest(email))
        with self.lock:
            self.buckets = {key: bucket for key, bucket in self.buckets.items() if key[1:] != suffix}

    def check(self, action: str, scope: str, value: str, limit: int):
        now = monotonic()
        key = (action, scope, digest(value))
        with self.lock:
            if now >= self.next_cleanup:
                self.buckets = {key: bucket for key, bucket in self.buckets.items() if bucket[0] > now}
                self.next_cleanup = now + 60
            end, count = self.buckets.get(key, (now + self.window, 0))
            if end <= now:
                end, count = now + self.window, 0
            if count >= limit:
                raise HTTPException(429, "auth_rate_limited", headers={"Retry-After": str(ceil(end - now))})
            self.buckets[key] = end, count + 1
