from __future__ import annotations

import asyncio
import hmac
import json
import os
import secrets
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from starlette.concurrency import run_in_threadpool
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import importers, store
from .schema import validate_plan, PlanEnvelope, PlanSummary, RevisionSummary, SitePlan

COOKIE = "siteplan_session"
SESSION_DAYS = 30
bearer = HTTPBearer(auto_error=False)

@asynccontextmanager
async def lifespan(_: FastAPI):
    if not (_admin_token() or _read_token() or _development() or os.getenv("SITEPLAN_PUBLIC_READ") == "1"):
        raise RuntimeError("Configure a Siteplan token or explicitly enable local development")
    with store.connect():
        pass
    yield


app = FastAPI(lifespan=lifespan, title="Siteplan", version="1.0.0", docs_url="/api/v1/docs", openapi_url="/api/v1/openapi.json")


class LoginInput(BaseModel):
    token: str


class SessionInfo(BaseModel):
    role: str


class ImportResponse(BaseModel):
    plan: SitePlan
    warnings: list[str]
    stats: dict[str, int]


def _admin_token() -> str:
    return os.environ.get("SITEPLAN_ADMIN_TOKEN", "").strip()


def _read_token() -> str:
    return os.environ.get("SITEPLAN_READ_TOKEN", "").strip()


def _development() -> bool:
    return os.getenv("SITEPLAN_DEVELOPMENT") == "1" and not (_admin_token() or _read_token())


def _check_secret(provided: str, expected: str) -> bool:
    return bool(expected) and hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def _write_origin_check(request: Request, auth: HTTPAuthorizationCredentials | None) -> None:
    # Bearer token requests don't use ambient browser cookies; enforce CSRF header/origin on cookie writes.
    if auth:
        return
    if request.headers.get("X-Siteplan-Write") != "1" or request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Same-origin write required")
    origin = request.headers.get("origin")
    public_origin = os.environ.get("SITEPLAN_ORIGIN", str(request.base_url).rstrip("/"))
    if origin and origin != public_origin:
        raise HTTPException(403, "Same-origin write required")


def _session_valid(cookie_val: str | None) -> bool:
    if not cookie_val:
        return False
    with store.connect() as db:
        row = db.execute(
            "SELECT 1 FROM sessions WHERE digest=? AND expires_at>?",
            (store.digest(cookie_val), store.now_iso()),
        ).fetchone()
        return row is not None


def require_reader(request: Request, auth: HTTPAuthorizationCredentials | None = Depends(bearer)) -> str:
    admin_tok = _admin_token()
    read_tok = _read_token()
    if auth:
        if _check_secret(auth.credentials, admin_tok):
            return "admin"
        if _check_secret(auth.credentials, read_tok):
            return "reader"
        raise HTTPException(401, "Invalid bearer token")
    if admin_tok and _session_valid(request.cookies.get(COOKIE)):
        return "admin"
    if os.environ.get("SITEPLAN_PUBLIC_READ") == "1" or _development():
        return "reader"
    raise HTTPException(401, "Authentication required", headers={"WWW-Authenticate": "Bearer"})


def require_admin(request: Request, auth: HTTPAuthorizationCredentials | None = Depends(bearer)) -> str:
    admin_tok = _admin_token()
    _write_origin_check(request, auth)
    if auth:
        if _check_secret(auth.credentials, admin_tok):
            return "admin"
        raise HTTPException(403, "Admin token required")
    if admin_tok and _session_valid(request.cookies.get(COOKIE)):
        return "admin"
    if _development():
        return "admin"
    raise HTTPException(401, "Admin authentication required")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


@app.get("/health/live")
def live():
    return {"status": "ok"}


@app.get("/health/ready")
def ready():
    if not (_admin_token() or _read_token() or _development() or os.getenv("SITEPLAN_PUBLIC_READ") == "1"):
        raise HTTPException(503, "Configure Siteplan authentication")
    try:
        with store.connect() as db:
            db.execute("SELECT 1 FROM plans LIMIT 1")
    except Exception as exc:
        raise HTTPException(503, f"Database unavailable: {exc}") from exc
    return {"status": "ok"}


@app.get("/api/v1/session")
def get_session(request: Request, auth: HTTPAuthorizationCredentials | None = Depends(bearer)) -> SessionInfo:
    admin_tok = _admin_token()
    if _development():
        return SessionInfo(role="admin")
    if auth and _check_secret(auth.credentials, admin_tok):
        return SessionInfo(role="admin")
    if admin_tok and _session_valid(request.cookies.get(COOKIE)):
        return SessionInfo(role="admin")
    raise HTTPException(401, "Authentication required")


@app.post("/api/v1/session")
def login(payload: LoginInput, request: Request, response: Response) -> SessionInfo:
    _write_origin_check(request, None)
    admin_tok = _admin_token()
    if not _development() and not _check_secret(payload.token.strip(), admin_tok):
        raise HTTPException(401, "Invalid admin token")
    raw = secrets.token_urlsafe(32)
    expires = (datetime.now(UTC) + timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds")
    with store.connect(write=True) as db:
        db.execute("DELETE FROM sessions WHERE expires_at<=?", (store.now_iso(),))
        db.execute("INSERT INTO sessions (digest, expires_at) VALUES (?, ?)", (store.digest(raw), expires))
    secure = os.environ.get("SITEPLAN_INSECURE_COOKIE") != "1"
    response.set_cookie(
        COOKIE,
        raw,
        httponly=True,
        secure=secure,
        samesite="lax",
        max_age=SESSION_DAYS * 86400,
        path="/",
    )
    return SessionInfo(role="admin")


@app.delete("/api/v1/session")
def logout(request: Request, response: Response):
    _write_origin_check(request, None)
    if cookie := request.cookies.get(COOKIE):
        with store.connect(write=True) as db:
            db.execute("DELETE FROM sessions WHERE digest=?", (store.digest(cookie),))
    response.delete_cookie(COOKIE, path="/")
    return {"status": "ok"}


@app.get("/api/v1/plans", dependencies=[Depends(require_reader)])
def list_plans() -> list[PlanSummary]:
    with store.connect() as db:
        return store.list_plans(db)


def _envelope_response(envelope: PlanEnvelope | None, request: Request, response: Response) -> PlanEnvelope | Response:
    if envelope is None:
        raise HTTPException(404, "No floor plan found")
    if_none = request.headers.get("if-none-match")
    client = request.headers.get("X-Siteplan-Consumer")
    if client in {"chains-automation", "cq_homenet", "cq_storage"} and request.headers.get("authorization"):
        with store.connect(write=True) as db:
            db.execute("INSERT OR REPLACE INTO consumers VALUES (?,?,?,?,?)",
                       (client, envelope.id, envelope.revision, store.now_iso(), if_none == envelope.etag))
    response.headers["ETag"] = envelope.etag
    response.headers["Cache-Control"] = "no-cache"
    if if_none and if_none.strip() == envelope.etag:
        return Response(status_code=304, headers={"ETag": envelope.etag, "Cache-Control": "no-cache"})
    return envelope


@app.get("/api/v1/consumers")
def consumers(role: str = Depends(require_reader)):
    if role != "admin" and not _development():
        raise HTTPException(403, "Admin required")
    with store.connect() as db:
        return [dict(row) for row in db.execute("SELECT * FROM consumers ORDER BY name")]


@app.get("/api/v1/events", dependencies=[Depends(require_reader)])
async def events():
    def versions():
        with store.connect() as db:
            return [(row.id, row.revision, row.etag) for row in store.list_plans(db)]

    async def stream():
        last = None
        # Reconnect periodically so permission changes take effect.
        for i in range(150):
            current = await run_in_threadpool(versions)
            if current != last:
                yield "data: " + json.dumps(current) + "\n\n"
                last = current
            elif i % 7 == 0:
                yield ": keepalive\n\n"
            await asyncio.sleep(2)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.get("/api/v1/plan", dependencies=[Depends(require_reader)])
def get_default_plan(request: Request, response: Response):
    with store.connect() as db:
        envelope = store.get_default_plan(db)
    return _envelope_response(envelope, request, response)


@app.get("/api/v1/plans/{plan_id}", dependencies=[Depends(require_reader)])
def get_plan(plan_id: str, request: Request, response: Response):
    with store.connect() as db:
        envelope = store.get_plan(db, plan_id)
    return _envelope_response(envelope, request, response)


def check_version(request: Request, etag: str | None):
    match = request.headers.get("if-match")
    if match and (etag is None or match not in ("*", etag)):
        raise HTTPException(412, "Plan changed. Keep your edits and compare with the latest revision.")
    if request.headers.get("if-none-match") == "*" and etag:
        raise HTTPException(412, "This ID already exists. Choose a different ID.")


@app.put("/api/v1/plans/{plan_id}")
def put_plan(
    plan_id: str,
    request: Request,
    payload: SitePlan,
    response: Response,
    set_default: bool = Query(False),
    actor: str = Depends(require_admin),
) -> PlanEnvelope:
    try:
        with store.connect(write=True) as db:
            check_version(request, getattr(store.get_plan(db, plan_id), "etag", None))
            saved = store.save_plan(db, plan_id, payload, actor, set_default=set_default)
            response.headers["ETag"] = saved.etag
            return saved
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/v1/plans/{plan_id}/default")
def make_default(request: Request, plan_id: str, _: str = Depends(require_admin)) -> PlanEnvelope:
    with store.connect(write=True) as db:
        check_version(request, getattr(store.get_plan(db, plan_id), "etag", None))
        updated = store.set_default_plan(db, plan_id)
    if not updated:
        raise HTTPException(404, f"Plan {plan_id!r} not found")
    return updated


@app.delete("/api/v1/plans/{plan_id}")
def remove_plan(request: Request, plan_id: str, _: str = Depends(require_admin)):
    with store.connect(write=True) as db:
        check_version(request, getattr(store.get_plan(db, plan_id), "etag", None))
        deleted = store.delete_plan(db, plan_id)
    if not deleted:
        raise HTTPException(404, f"Plan {plan_id!r} not found")
    return {"status": "ok"}


@app.get("/api/v1/plans/{plan_id}/history", dependencies=[Depends(require_reader)])
def plan_history(plan_id: str) -> list[RevisionSummary]:
    with store.connect() as db:
        if not store.get_plan(db, plan_id):
            raise HTTPException(404, f"Plan {plan_id!r} not found")
        return store.list_history(db, plan_id)


@app.post("/api/v1/plans/{plan_id}/restore/{revision}")
def restore_plan(request: Request, plan_id: str, revision: int, actor: str = Depends(require_admin)) -> PlanEnvelope:
    with store.connect(write=True) as db:
        check_version(request, getattr(store.get_plan(db, plan_id), "etag", None))
        try:
            restored = store.restore_revision(db, plan_id, revision, actor)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    if not restored:
        raise HTTPException(404, f"Revision {revision} not found for plan {plan_id!r}")
    return restored


@app.post("/api/v1/validate")
def validate_document(payload: SitePlan, _: str = Depends(require_admin)) -> SitePlan:
    try:
        return validate_plan(payload)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/v1/import")
async def import_floor_plan(
    request: Request,
    filename: str = Query(..., min_length=1, max_length=255),
    unit: str = Query("m"),
    px_per_meter: float = Query(100.0, gt=0, le=10000),
    name: str | None = Query(None, max_length=160),
    _: str = Depends(require_admin),
) -> ImportResponse:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > importers.MAX_IMPORT_BYTES:
            raise HTTPException(413, "Import exceeds 20 MiB")
        body.extend(chunk)
    try:
        result = await run_in_threadpool(
            importers.import_plan_bytes, bytes(body),
            filename=filename,
            unit=unit,
            px_per_meter=px_per_meter,
            name=name,
        )
        return ImportResponse(plan=result.plan, warnings=result.warnings, stats=result.stats)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/v1/plans/{plan_id}/history/{revision}", dependencies=[Depends(require_reader)])
def revision_plan(plan_id: str, revision: int) -> SitePlan:
    with store.connect() as db:
        row = db.execute("SELECT payload FROM plan_history WHERE plan_id=? AND revision=?", (plan_id, revision)).fetchone()
        if not row:
            raise HTTPException(404, "Revision unavailable")
        return SitePlan.model_validate_json(row[0])


class Draft(BaseModel):
    plan: SitePlan
    etag: str
    base_etag: str


@app.get("/api/v1/plans/{plan_id}/draft")
def get_draft(plan_id: str, role: str = Depends(require_reader)) -> Draft | None:
    if role != "admin" and not _development():
        raise HTTPException(403, "Admin required")
    with store.connect() as db:
        row = db.execute("SELECT * FROM drafts WHERE plan_id=?", (plan_id,)).fetchone()
        if row:
            return Draft(plan=SitePlan.model_validate_json(row["payload"]), etag=row["etag"], base_etag=row["base_etag"])
        return None


@app.put("/api/v1/plans/{plan_id}/draft")
def save_draft(plan_id: str, payload: SitePlan, request: Request, _: str = Depends(require_admin)) -> Draft:
    try:
        validate_plan(payload)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    with store.connect(write=True) as db:
        current = store.get_plan(db, plan_id)
        if not current:
            raise HTTPException(404, "Unknown plan")
        row = db.execute("SELECT * FROM drafts WHERE plan_id=?", (plan_id,)).fetchone()
        if not request.headers.get("if-match"):
            raise HTTPException(428, "If-Match required")
        if request.headers.get("if-match") != (row["etag"] if row else current.etag):
            raise HTTPException(412, "Changed in another tab. Export your work before reloading.")
        draft = Draft(plan=payload, base_etag=row["base_etag"] if row else current.etag,
                      etag='"' + secrets.token_hex(16) + '"')
        db.execute("INSERT OR REPLACE INTO drafts VALUES (?,?,?,?)",
                   (plan_id, draft.base_etag, draft.etag, payload.model_dump_json()))
        return draft


@app.delete("/api/v1/plans/{plan_id}/draft")
def discard_draft(plan_id: str, request: Request, _: str = Depends(require_admin)):
    with store.connect(write=True) as db:
        if not db.execute("DELETE FROM drafts WHERE plan_id=? AND etag=?",
                          (plan_id, request.headers.get("if-match"))).rowcount:
            raise HTTPException(412, "Draft changed. Reload before discarding.")
        return {"status": "ok"}


@app.post("/api/v1/plans/{plan_id}/publish")
def publish(plan_id: str, request: Request, actor: str = Depends(require_admin)) -> PlanEnvelope:
    with store.connect(write=True) as db:
        row = db.execute("SELECT * FROM drafts WHERE plan_id=?", (plan_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Draft unavailable")
        if request.headers.get("if-match") != row["etag"] or store.get_plan(db, plan_id).etag != row["base_etag"]:
            raise HTTPException(412, "Draft or published plan changed. Review before publishing.")
        result = store.save_plan(db, plan_id, SitePlan.model_validate_json(row["payload"]), actor)
        db.execute("DELETE FROM drafts WHERE plan_id=?", (plan_id,))
        return result


def _mount_web() -> None:
    dist = Path(os.environ.get("SITEPLAN_WEB_DIST", Path(__file__).resolve().parent.parent / "web" / "dist"))
    assets = dist / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.get("/{full_path:path}")
    def spa(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(404, "Not found")
        index = dist / "index.html"
        if index.is_file():
            return FileResponse(index)
        return {"service": "cq-siteplan", "api": "/api/v1/docs"}


_mount_web()
