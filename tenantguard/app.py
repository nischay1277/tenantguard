"""FastAPI entry point for the local demo."""

import hmac
from dataclasses import asdict
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import agent
from .evaluation import evaluate
from .models import PERSONAE, Principal, ReviewDecision, RunRequest, SignIn
from .storage import SESSION_TTL, ReviewError, Store

COOKIE = "tenantguard_demo"
STATIC = Path(__file__).with_name("static")
DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "tenantguard.db"


def create_app(db_path: Path = DEFAULT_DB, model: str | None = None) -> FastAPI:
    if model:
        model = agent.validate_model_name(model)
    store = Store(Path(db_path))
    store.initialize()

    app = FastAPI(title="TenantGuard", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
            "form-action 'self'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_input(_request: Request, _exc: RequestValidationError):
        return JSONResponse(status_code=422, content={"detail": "Invalid request fields"})

    def session(request: Request) -> tuple[Principal, str]:
        token = request.cookies.get(COOKIE)
        found = store.session(token) if token and len(token) <= 64 else None
        if found is None:
            raise HTTPException(401, "Start a demo session")
        return found

    def checked_actor(
        current: tuple[Principal, str] = Depends(session),
        csrf: str | None = Header(default=None, alias="X-CSRF-Token"),
    ) -> Principal:
        actor, expected = current
        if not csrf or not hmac.compare_digest(csrf.encode(), expected.encode()):
            raise HTTPException(403, "Session verification failed")
        return actor

    @app.get("/", include_in_schema=False)
    def dashboard():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/session")
    def get_session(current: tuple[Principal, str] = Depends(session)):
        actor, csrf = current
        return {**asdict(actor), "csrf": csrf}

    @app.post("/api/session")
    def sign_in(
        request: Request, response: Response, body: SignIn,
        sign_in_header: str | None = Header(default=None, alias="X-TenantGuard-Demo"),
    ):
        if sign_in_header != "1":
            raise HTTPException(403, "Demo sign-in requires a same-origin request")
        actor = PERSONAE[body.persona]
        token, csrf = store.sign_in(actor.persona, request.cookies.get(COOKIE))
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict", max_age=SESSION_TTL)
        return {**asdict(actor), "csrf": csrf}

    @app.get("/api/scenarios")
    def scenarios(_current: tuple[Principal, str] = Depends(session)):
        return {"scenarios": agent.SCENARIOS, "live_model": model}

    @app.post("/api/runs")
    def run_scenario(body: RunRequest, actor: Principal = Depends(checked_actor)):
        if body.scenario is None and model is None:
            raise HTTPException(503, "Start TenantGuard with a local Ollama model for free-text runs")
        return agent.run(
            store, actor, scenario=body.scenario, model=model,
            request=body.request or "", attachment=body.attachment,
        )

    @app.get("/api/state")
    def state(current: tuple[Principal, str] = Depends(session)):
        return store.state(current[0])

    @app.get("/api/audit")
    def audit(current: tuple[Principal, str] = Depends(session)):
        return {"events": store.audit_events(current[0])}

    @app.post("/api/approvals/{approval_id}/decision")
    def decide(approval_id: str, body: ReviewDecision, actor: Principal = Depends(checked_actor)):
        try:
            return store.review(actor, approval_id, body.approve)
        except ReviewError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @app.post("/api/evaluate")
    def run_evaluation(_actor: Principal = Depends(checked_actor)):
        return evaluate()

    return app
