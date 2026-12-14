"""FastAPI application factory, lifespan hooks, and request middleware."""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response

from app.api import api_router
from app.compliance.policy import load_policy
from app.core.config import Settings, get_settings
from app.core.logging import get_logger, set_correlation_id, setup_logging
from app.core.sentry import init_sentry
from app.models.database import init_db


def create_app(settings: Settings | None = None) -> FastAPI:
    """Construct and configure the FastAPI application instance."""
    active_settings = settings or get_settings()
    setup_logging(active_settings)
    init_sentry(active_settings)
    logger = get_logger("api.server", active_settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        init_db(active_settings.DATABASE_URL)
        active_policy = load_policy(
            active_settings.COMPLIANCE_POLICY_VERSION or None,
            policies_dir=active_settings.COMPLIANCE_POLICY_DIR,
        )
        logger.info(
            f"Started {active_settings.APP_NAME} v{active_settings.APP_VERSION} "
            f"(env={active_settings.APP_ENV}, policy={active_policy.version})"
        )
        yield

    fastapi_app = FastAPI(
        title=active_settings.APP_NAME,
        version=active_settings.APP_VERSION,
        lifespan=lifespan,
    )

    @fastapi_app.middleware("http")
    async def request_logging_and_challenge_middleware(
        request: Request,
        call_next,
    ) -> Response:
        req_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:10]
        set_correlation_id(req_id)
        start_time = time.perf_counter()
        client_ip = request.client.host if request.client else "unknown"
        logger.info(f"Incoming {request.method} {request.url.path} from {client_ip}")

        # Universal Nylas webhook challenge interceptor
        challenge = request.query_params.get("challenge") or request.query_params.get("Challenge")
        if challenge:
            logger.info(f"Intercepted webhook challenge on {request.url.path}; responding 200 OK.")
            resp = Response(
                content=str(challenge).strip(),
                media_type="text/plain",
                status_code=200,
            )
            resp.headers["X-Correlation-ID"] = req_id
            return resp

        try:
            response = await call_next(request)
            duration_ms = (time.perf_counter() - start_time) * 1000
            response.headers["X-Correlation-ID"] = req_id
            logger.info(
                f"Finished {request.method} {request.url.path} -> {response.status_code} ({duration_ms:.2f}ms)"
            )
            return response
        except Exception as exc:
            duration_ms = (time.perf_counter() - start_time) * 1000
            logger.error(
                f"Unhandled error on {request.method} {request.url.path} ({duration_ms:.2f}ms): {exc}",
                exc_info=True,
            )
            raise

    fastapi_app.include_router(api_router)
    return fastapi_app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    cfg = get_settings()
    uvicorn.run(
        "app.main:app",
        host=cfg.HOST,
        port=cfg.PORT,
        reload=True,
        reload_excludes=[
            ".env",
            "downloads/*",
            "bills_log.csv",
            "*.csv",
            "*.json",
            "*.db",
            "logs/*",
        ],
    )
