import httpx

from bianliang.config import Settings
from bianliang.providers.amap import AmapProvider
from bianliang.providers.flyai import FlyAIProvider
from bianliang.providers.qweather import QWeatherProvider
from bianliang.providers.security import protect_http_logs
from bianliang.providers.snapshots import SnapshotStore


class ProviderService:
    def __init__(self, store: SnapshotStore, *, settings: Settings | None = None, client: httpx.Client | None = None):
        self.settings = settings if settings is not None else Settings()
        self.client = client if client is not None else httpx.Client(timeout=self.settings.provider_timeout_seconds)
        self.owns_client = client is None
        protect_http_logs(*(getattr(self.settings, field).get_secret_value() for field in
                            ("amap_web_service_key", "qweather_api_key", "flyai_api_key")))
        self.amap = AmapProvider(store, self.client, self.settings)
        self.qweather = QWeatherProvider(store, self.client, self.settings)
        self.flyai = FlyAIProvider(store, self.settings)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        if self.owns_client:
            self.client.close()
