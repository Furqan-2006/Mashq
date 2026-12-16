import hmac
import sys

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .api.routes import router
from .config import APP, Settings, load_settings
from .feedback import classify, friendly
from .models.db import Database
from .providers import ProviderError, make_provider

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def create_app(settings: Settings | None = None, provider=None) -> FastAPI:
    settings = settings or load_settings()
    app = FastAPI(title="Mashq", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.db = Database(settings.data_dir / "mashq.db")
    app.state.provider = provider or make_provider(settings)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        token = settings.token
        if token:
            given = request.headers.get("x-mashq-token") or request.cookies.get("mashq_token") or ""
            query = request.query_params.get("token", "")
            if query and hmac.compare_digest(query.encode(), token.encode()):
                response = RedirectResponse(request.url.path)
                response.set_cookie("mashq_token", token, httponly=True, samesite="strict")
                return response
            if not hmac.compare_digest(given.encode(), token.encode()):
                return JSONResponse({"detail": "Open the app with ?token=YOUR_TOKEN"}, 401)
        else:
            # Without a token, accept only local host names (blocks DNS rebinding).
            host = request.headers.get("host", "").rsplit(":", 1)[0].strip("[]")
            if host not in LOCAL_HOSTS:
                return JSONResponse({"detail": "This server only answers on localhost."}, 403)
        # A custom header forces a preflight, so other websites cannot post here.
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-mashq") != "1":
            return JSONResponse({"detail": "Missing X-Mashq header."}, 403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(ProviderError)
    async def provider_failed(request: Request, exc: ProviderError):
        doing = {"/extract": "Reading the page", "/verify": "Checking the answers", "/variant": "Writing the questions",
                 "/regenerate": "Writing a replacement"}
        action = next((v for k, v in doing.items() if k in request.url.path), "")
        if request.url.path.endswith("/worksheets"):
            action = "Writing the questions"
        return JSONResponse({"detail": friendly(str(exc), action), **classify(str(exc))}, 502)

    app.include_router(router)
    app.mount("/", StaticFiles(directory=APP / "static", html=True), name="static")
    return app


def main() -> None:
    import uvicorn

    settings = load_settings()
    if settings.host not in LOCAL_HOSTS and not settings.token:
        sys.exit("Set MASHQ_TOKEN before listening on a non-local address.")
    print(f"Mashq on http://{settings.host}:{settings.port}  (provider: {settings.provider})")
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
