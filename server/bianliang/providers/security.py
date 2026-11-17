import logging
import threading
from urllib.parse import quote, quote_plus


class SecretRedactor(logging.Filter):
    def __init__(self):
        super().__init__()
        self._secrets: set[str] = set()
        self._lock = threading.Lock()

    def register(self, *secrets: str):
        with self._lock:
            for secret in secrets:
                if secret:
                    self._secrets.update((secret, quote(secret, safe=""), quote_plus(secret)))

    def clean(self, value):
        if isinstance(value, str):
            with self._lock:
                secrets = sorted(self._secrets, key=len, reverse=True)
            for secret in secrets:
                value = value.replace(secret, "[REDACTED]")
            return value
        if isinstance(value, dict):
            return {self.clean(key): self.clean(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.clean(item) for item in value]
        return value

    def filter(self, record):
        record.msg, record.args = self.clean(record.getMessage()), ()
        return True


redactor = SecretRedactor()


def protect_http_logs(*secrets: str):
    redactor.register(*secrets)
    # httpx logs full URLs at INFO, including Amap's query-string credential.
    for name in ("httpx", "httpcore", "httpcore.connection", "httpcore.connection_pool", "httpcore.http11",
                 "httpcore.http2", "httpcore.proxy", "httpcore.socks"):
        logger = logging.getLogger(name)
        if redactor not in logger.filters:
            logger.addFilter(redactor)
