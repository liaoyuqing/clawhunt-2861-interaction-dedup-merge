"""FastAPI application factory."""

from __future__ import annotations

from fastapi import FastAPI

from crm.routers import interactions


def create_app() -> FastAPI:
    app = FastAPI(
        title="CRM interactions - duplicate detection and merge",
        version="1.0.0",
        description=("Duplicate detection and merge for CRM interactions "
                     "(event check-in re-pushes, imports, manual re-entry)."),
    )
    app.include_router(interactions.router)

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
