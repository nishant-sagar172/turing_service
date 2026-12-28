"""Request-ID middleware and the tenant/admin auth gate.

Ordering (outermost -> innermost, see app/main.py):
1. ``RequestContextMiddleware`` — assigns X-Request-ID first, so even an auth
   rejection is logged with a request id.
2. ``AuthMiddleware`` — deny-by-default: every path is authenticated unless it
   is in the open allowlist or under ``/v1/admin`` (which uses X-Admin-Key
   instead). A route added without touching this file is still protected.
   A client request also names its customer (``X-Customer-Id``, which must be
   the API key's own client) and its centre (``X-Center-Id``).
"""

from __future__ import annotations

import uuid

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.auth import ClientInactiveError, admin_key_valid, resolve_api_key
from app.errors import envelope
from app.schemas.ids import parse_id


class RequestContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        request.state.request_id = request_id

        response = await call_next(request)

        response.headers["X-Request-ID"] = request_id
        return response


# The only unauthenticated paths. Everything else is denied by default.
_OPEN_PATHS = frozenset(
    {
        "/health",
        "/health/ready",
        "/docs",
        "/redoc",
        "/openapi.json",
        "/webhooks/voice",
        # Static label list, no tenant data — the operator console reads it to
        # build its workflow dropdown without holding a tenant API key.
        "/v1/workflows",
        # Pure date arithmetic, no tenant data; Bolna tools call it without a key.
        "/v1/dates/resolve",
    }
)
_ADMIN_PREFIX = "/v1/admin"


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        path = request.url.path

        if path in _OPEN_PATHS:
            return await call_next(request)

        if path.startswith(_ADMIN_PREFIX):
            if not admin_key_valid(request):
                return self._deny(
                    request, 403, "forbidden", "Missing or invalid X-Admin-Key."
                )
            return await call_next(request)

        api_key = request.headers.get("X-API-Key")
        if not api_key:
            return self._deny(request, 401, "unauthorized", "Missing X-API-Key.")

        from app.db.session import get_session_factory

        try:
            async with get_session_factory()() as session:
                tenant = await resolve_api_key(session, api_key)
        except ClientInactiveError:
            return self._deny(request, 403, "forbidden", "Client is not active.")

        if tenant is None:
            return self._deny(request, 401, "unauthorized", "Invalid X-API-Key.")

        customer_id = request.headers.get("X-Customer-Id", "").strip().lower()
        if not customer_id:
            return self._deny(
                request, 400, "missing_customer_id", "Missing X-Customer-Id."
            )
        if customer_id != tenant.slug:
            return self._deny(
                request,
                403,
                "wrong_customer",
                "X-Customer-Id is not the customer this X-API-Key belongs to.",
            )
        center_id = parse_id(request.headers.get("X-Center-Id"))
        if center_id is None:
            return self._deny(
                request, 400, "missing_center_id", "Missing or invalid X-Center-Id."
            )

        request.state.tenant = tenant
        request.state.center_id = center_id
        return await call_next(request)

    @staticmethod
    def _deny(
        request: Request, status_code: int, error: str, message: str
    ) -> JSONResponse:
        return envelope(request, status_code, error, message)
