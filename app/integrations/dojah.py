import httpx

from app.core.config import settings


DOJAH_BASE_URL = "https://sandbox.dojah.io"


class DojahClient:
    def __init__(self):
        if not settings.DOJAH_APP_ID or not settings.DOJAH_PRIVATE_KEY:
            raise ValueError("Dojah sandbox credentials are missing")

        self.client = httpx.AsyncClient(
            base_url=DOJAH_BASE_URL,
            headers={
                "AppId": settings.DOJAH_APP_ID,
                "Authorization": settings.DOJAH_PRIVATE_KEY,
            },
            timeout=20.0,
        )

    async def get(self, endpoint: str, params: dict | None = None):
        response = await self.client.get(
            endpoint,
            params=params,
        )

        response.raise_for_status()
        return response.json()

    async def close(self):
        await self.client.aclose()

        async def post(self, endpoint: str, data: dict):
            response = await self.client.post(
                endpoint,
                json=data,
            )

            response.raise_for_status()
            return response.json()
