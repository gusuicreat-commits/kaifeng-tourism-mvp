from decimal import Decimal, InvalidOperation
from functools import lru_cache
import re
import threading
import time

import httpx

from bianliang.providers.schemas import failure


class TokenBucket:
    def __init__(self, qps, *, clock=time.monotonic, sleep=time.sleep):
        self.qps, self.clock, self.sleep = qps, clock, sleep
        self.tokens, self.updated = 1.0, clock()
        self.lock = threading.Lock()

    def acquire(self):
        while True:
            with self.lock:
                now = self.clock()
                self.tokens = min(1.0, self.tokens + (now - self.updated)*self.qps)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                delay = (1 - self.tokens) / self.qps
            self.sleep(delay)


@lru_cache(maxsize=16)
def amap_limiter(qps):
    return TokenBucket(qps)


def get_json(client: httpx.Client, url, *, params=None, headers=None, timeout=8):
    try:
        response = client.get(url, params=params, headers=headers, timeout=timeout, follow_redirects=False)
        if response.status_code == 429:
            return failure("rate_limited", "http_429", True)
        if response.status_code >= 500:
            return failure("unavailable", "http_5xx", True)
        if response.status_code >= 300:
            return failure("upstream_error", f"http_{response.status_code}")
        payload = response.json()
        return payload if isinstance(payload, dict) else failure("invalid_response", "invalid_json_shape")
    except httpx.TimeoutException:
        return failure("timeout", "timeout", True)
    except httpx.HTTPError:
        return failure("unavailable", "network_error", True)
    except (ValueError, UnicodeError):
        return failure("invalid_response", "invalid_json")


def numeric_code(value):
    return str(value) if re.fullmatch(r"[0-9]{1,8}", str(value)) else "upstream_error"


def number(value):
    if value is None or isinstance(value, bool):
        raise ValueError("missing_number")
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("invalid_number") from None
    if not result.is_finite() or result < 0:
        raise ValueError("invalid_number")
    return result


def price_minor(value):
    if value in (None, "", []):
        return None
    try:
        amount = number(value) * 100
        return int(amount) if amount == amount.to_integral_value() else None
    except ValueError:
        return None
