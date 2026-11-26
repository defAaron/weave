"""FastAPI application factory.

The orchestration server is a thin layer over the execution core (see docs/ARCHITECTURE.md).
Only a health endpoint exists until Stage 10.
"""

from fastapi import FastAPI

from weave_api import __version__


def create_app() -> FastAPI:
    app = FastAPI(title="Weave orchestration server", version=__version__)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    return app


app = create_app()
