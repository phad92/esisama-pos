import hashlib
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote

import httpx
from app.core.config import Settings, get_settings
from app.core.time import to_utc_iso, utc_now

MockScenario = Literal["accepted", "rejected", "timeout", "unavailable", "uncertain"]


@dataclass(frozen=True, slots=True)
class GraFiscalResponse:
    sdc_id: str
    qr_payload: str
    signed_at_utc: str
    is_simulation: bool
    http_status: int = 200
    raw_response: dict[str, Any] | None = None


class GraAdapterError(Exception):
    def __init__(
        self, message: str, *, http_status: int | None = None, is_client_reject: bool = False
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.is_client_reject = is_client_reject


class BaseGraEvatAdapter:
    mode: str = "mock"

    async def submit_invoice(
        self, *, submission_ref: str, payload: dict[str, Any]
    ) -> GraFiscalResponse:
        raise NotImplementedError

    async def submit_credit_note(
        self, *, submission_ref: str, payload: dict[str, Any]
    ) -> GraFiscalResponse:
        raise NotImplementedError

    async def reconcile(
        self, *, submission_ref: str, document_type: str
    ) -> GraFiscalResponse | None:
        return None


class MockGraEvatAdapter(BaseGraEvatAdapter):
    """Deterministic simulation adapter for mock/dev/test modes (explicitly non-fiscal)."""

    mode = "mock"

    def __init__(self, scenario: MockScenario = "accepted") -> None:
        self.scenario = scenario
        self._accepted: dict[str, GraFiscalResponse] = {}

    async def submit_invoice(
        self, *, submission_ref: str, payload: dict[str, Any]
    ) -> GraFiscalResponse:
        if self.scenario == "rejected":
            raise GraAdapterError(
                "GRA E-VAT HTTP 400: Invalid invoice payload (mock)",
                http_status=400,
                is_client_reject=True,
            )
        if self.scenario == "unavailable":
            raise GraAdapterError("GRA E-VAT HTTP 503: Service unavailable (mock)", http_status=503)
        if self.scenario == "timeout":
            raise GraAdapterError("GRA E-VAT request timed out (mock)", http_status=504)

        digest = hashlib.sha256(submission_ref.encode("utf-8")).hexdigest()[:10].upper()
        receipt = quote(str(payload.get("receipt_number", submission_ref)))
        res = GraFiscalResponse(
            sdc_id=f"SDC-SIM-{digest}",
            qr_payload=(
                f"https://evat.gra.gov.gh/verify?sdc=SDC-SIM-{digest}"
                f"&rcpt={receipt}&mode=SIMULATION"
            ),
            signed_at_utc=to_utc_iso(utc_now()),
            is_simulation=True,
            http_status=200,
            raw_response={"mode": "mock", "is_simulation": True, "sdc_id": f"SDC-SIM-{digest}"},
        )
        self._accepted[submission_ref] = res
        if self.scenario == "uncertain":
            raise GraAdapterError(
                "GRA E-VAT connection reset after remote accept (mock)", http_status=502
            )
        return res

    async def submit_credit_note(
        self, *, submission_ref: str, payload: dict[str, Any]
    ) -> GraFiscalResponse:
        if self.scenario == "rejected":
            raise GraAdapterError(
                "GRA E-VAT HTTP 400: Invalid credit note (mock)",
                http_status=400,
                is_client_reject=True,
            )
        if self.scenario in ("unavailable", "timeout"):
            raise GraAdapterError(f"GRA E-VAT {self.scenario} (mock)", http_status=503)

        digest = hashlib.sha256(submission_ref.encode("utf-8")).hexdigest()[:10].upper()
        cn = quote(str(payload.get("credit_note_number", submission_ref)))
        res = GraFiscalResponse(
            sdc_id=f"SDC-SIM-CN-{digest}",
            qr_payload=(
                f"https://evat.gra.gov.gh/verify?cn={cn}&sdc=SDC-SIM-CN-{digest}&mode=SIMULATION"
            ),
            signed_at_utc=to_utc_iso(utc_now()),
            is_simulation=True,
            http_status=200,
            raw_response={"mode": "mock", "is_simulation": True, "sdc_id": f"SDC-SIM-CN-{digest}"},
        )
        self._accepted[submission_ref] = res
        return res

    async def reconcile(
        self, *, submission_ref: str, document_type: str
    ) -> GraFiscalResponse | None:
        return self._accepted.get(submission_ref)


class HttpGraEvatAdapter(BaseGraEvatAdapter):
    """HTTP adapter for GRA E-VAT sandbox or production when official credentials are configured."""

    def __init__(self, *, mode: str, base_url: str, api_key: str) -> None:
        self.mode = mode
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key

    async def submit_invoice(
        self, *, submission_ref: str, payload: dict[str, Any]
    ) -> GraFiscalResponse:
        return await self._post("/invoices", submission_ref, payload)

    async def submit_credit_note(
        self, *, submission_ref: str, payload: dict[str, Any]
    ) -> GraFiscalResponse:
        return await self._post("/credit-notes", submission_ref, payload)

    async def _post(
        self, path: str, submission_ref: str, payload: dict[str, Any]
    ) -> GraFiscalResponse:
        if not self.base_url or not self.api_key:
            raise GraAdapterError(
                "GRA E-VAT endpoint URL and API key are not configured.",
                http_status=503,
            )
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(
                f"{self.base_url}{path}",
                json={"submissionRef": submission_ref, **payload},
                headers={
                    "X-GRA-Security-Key": self.api_key,
                    "X-Idempotency-Key": submission_ref,
                },
            )
        if resp.status_code >= 400:
            raise GraAdapterError(
                f"GRA E-VAT HTTP {resp.status_code}",
                http_status=resp.status_code,
                is_client_reject=400 <= resp.status_code < 500,
            )
        data = resp.json()
        return GraFiscalResponse(
            sdc_id=str(data["sdcId"]),
            qr_payload=str(data["qrPayload"]),
            signed_at_utc=str(data.get("signedAt") or to_utc_iso(utc_now())),
            is_simulation=(self.mode != "production"),
            http_status=resp.status_code,
            raw_response=data,
        )


def build_gra_adapter(settings: Settings | None = None) -> BaseGraEvatAdapter:
    cfg = settings or get_settings()
    if cfg.gra_evat_mode == "mock":
        return MockGraEvatAdapter()
    if cfg.gra_evat_mode == "sandbox" and not cfg.gra_evat_base_url.strip():
        adapter = MockGraEvatAdapter()
        adapter.mode = "sandbox"
        return adapter
    return HttpGraEvatAdapter(
        mode=cfg.gra_evat_mode,
        base_url=cfg.gra_evat_base_url,
        api_key=cfg.gra_evat_api_key,
    )
