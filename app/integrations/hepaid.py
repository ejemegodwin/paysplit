import httpx

from app.core.config import settings


class HePaidError(Exception):
    def __init__(self, message: str, *, code: str | None = None, retriable: bool = True):
        super().__init__(message)
        self.code = code
        self.retriable = retriable


class HePaidClient:
    def __init__(self):
        if not settings.HEPAID_SECRET_KEY:
            raise HePaidError("HePaid sandbox secret is not configured")
        self.base_url = settings.HEPAID_BASE_URL.rstrip("/")

    def request(self, method: str, path: str, *, params=None, body=None, idempotency_key=None):
        headers = {"Authorization": f"Bearer {settings.HEPAID_SECRET_KEY}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        try:
            response = httpx.request(
                method,
                f"{self.base_url}/{path.lstrip('/')}",
                params=params,
                json=body,
                headers=headers,
                timeout=20.0,
            )
            response.raise_for_status()
            envelope = response.json()
        except httpx.HTTPStatusError as exc:
            code = None
            try:
                error = exc.response.json().get("error")
                if isinstance(error, dict):
                    code = error.get("code")
            except (ValueError, AttributeError):
                pass
            status = exc.response.status_code
            raise HePaidError(
                "HePaid sandbox request failed",
                code=code,
                retriable=status == 429 or status >= 500,
            ) from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise HePaidError("HePaid sandbox request failed", retriable=True) from exc
        if not isinstance(envelope, dict) or envelope.get("success") is not True:
            error = envelope.get("error") if isinstance(envelope, dict) else None
            code = error.get("code") if isinstance(error, dict) else "provider_error"
            raise HePaidError(f"HePaid rejected the request ({code})")
        data = envelope.get("data")
        if not isinstance(data, dict):
            raise HePaidError("HePaid returned an invalid response")
        return data

    def create_virtual_account(self, payload: dict, idempotency_key: str):
        return self.request("POST", "/virtual-accounts", body=payload, idempotency_key=idempotency_key)

    def resolve_bank_account(self, bank_code: str, account_number: str):
        return self.request("GET", "/banks/resolve", params={
            "currency": "NGN", "bankCode": bank_code, "accountNumber": account_number,
        })

    def create_transfer(self, payload: dict, idempotency_key: str):
        return self.request("POST", "/transfers", body=payload, idempotency_key=idempotency_key)

    def list_virtual_account_transactions(self, reference: str, page: int = 1, page_size: int = 100):
        from urllib.parse import quote

        return self.request(
            "GET",
            f"/virtual-accounts/{quote(reference, safe='')}/transactions",
            params={"page": page, "pageSize": page_size},
        )

    def get_transfer(self, reference: str):
        from urllib.parse import quote

        return self.request("GET", f"/transfers/{quote(reference, safe='')}")
