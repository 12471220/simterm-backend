import os
from collections.abc import Iterator
from contextlib import asynccontextmanager
from ipaddress import ip_address
from typing import Annotated, BinaryIO
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request, Response, UploadFile, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool
from starlette.concurrency import run_in_threadpool

from . import files, sessions, users

COOKIE_NAME = "session_id"
COOKIE_PATH = "/api"
DEFAULT_ORIGINS = (
    "http://localhost:5173,http://127.0.0.1:5173,"
    "http://localhost:4173,http://127.0.0.1:4173"
)
ORIGINS = [origin.strip() for origin in os.getenv("SIMTERM_CORS_ORIGINS", DEFAULT_ORIGINS).split(",")]
if "*" in ORIGINS:
    raise ValueError("SIMTERM_CORS_ORIGINS must list explicit origins")

IP_HEADERS = {
    "X-Current-IP": {
        "description": "Client IP for this request, if known.",
        "schema": {"type": "string"},
    },
}
LOGIN_HEADERS = {
    **IP_HEADERS,
    "X-Last-Login-At": {
        "description": "Previous successful login before this session, in Unix seconds, if known.",
        "schema": {"type": "integer"},
    },
    "X-Last-Login-IP": {"description": "Previous login IP, if known.", "schema": {"type": "string"}},
}


class Credentials(BaseModel):
    username: str
    password: SecretStr


class NewUser(Credentials):
    model_config = ConfigDict(extra="forbid")


class Principal(BaseModel):
    id: str
    roles: list[str]


class UserSelector(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    username: str | None = Field(default=None, min_length=1)
    id: int | None = Field(default=None, gt=0, le=2**63 - 1)


class RoleChange(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    username: str = Field(min_length=1)
    role: str = Field(min_length=1)


class UploadBatch(BaseModel):
    files: list[UploadFile]


FileId = Annotated[int, Path(gt=0, le=2**63 - 1)]


class FileLock(BaseModel):
    is_lock: StrictBool


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.max_upload_files = int(os.getenv("SIMTERM_UPLOAD_MAX_FILES", "20"))
    app.state.max_upload_bytes = int(os.getenv("SIMTERM_UPLOAD_MAX_MIB", "100")) * 1024**2
    if app.state.max_upload_files < 1 or app.state.max_upload_bytes < 1:
        raise ValueError("SIMTERM_UPLOAD_MAX_FILES and SIMTERM_UPLOAD_MAX_MIB must be positive")

    users.initialize()
    sessions.initialize()
    files.initialize()
    yield


def check_origin(request: Request) -> None:
    # Browser writes must come from the configured UI, including login and logout.
    origin = request.headers.get("origin")
    if origin is not None and origin not in ORIGINS:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Untrusted origin")


def secure_cookie(request: Request) -> bool:
    return request.url.scheme == "https" or os.getenv("SIMTERM_COOKIE_SECURE") == "true"


def client_ip(request: Request) -> str | None:
    # Leave forwarded-header trust to the ASGI server.
    if request.client is None:
        return None
    try:
        return str(ip_address(request.client.host.partition("%")[0]))
    except ValueError:
        return None


def set_login_headers(
    response: Response, ip: str | None, previous: sessions.PreviousLogin | None = None
) -> None:
    response.headers["Cache-Control"] = "no-store"
    if ip:
        response.headers["X-Current-IP"] = ip
    if previous is not None and previous.at is not None:
        response.headers["X-Last-Login-At"] = str(previous.at)
        if previous.ip:
            response.headers["X-Last-Login-IP"] = previous.ip


def end_session(request: Request, response: Response) -> None:
    sessions.revoke(request.cookies.get(COOKIE_NAME))
    response.delete_cookie(
        COOKIE_NAME, path=COOKIE_PATH, httponly=True, secure=secure_cookie(request), samesite="lax"
    )


app = FastAPI(title="SimTerm API", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type"],
    expose_headers=["Content-Disposition", *LOGIN_HEADERS],
)


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    # FastAPI's default validation details can include the submitted password.
    return JSONResponse(status_code=422, content={"detail": "Invalid request"})


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post(
    "/api/login", dependencies=[Depends(check_origin)], responses={200: {"headers": LOGIN_HEADERS}}
)
def login(credentials: Credentials, request: Request, response: Response) -> Principal:
    username = credentials.username.strip()
    roles = users.authenticate(username, credentials.password.get_secret_value())
    if roles is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Login incorrect")

    ip = client_ip(request)
    created = sessions.create(username, request.cookies.get(COOKIE_NAME), ip)
    if created is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Login incorrect")
    token, previous = created
    set_login_headers(response, ip, previous)
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=sessions.MAX_AGE,
        path=COOKIE_PATH,
        httponly=True,
        secure=secure_cookie(request),
        samesite="lax",
    )
    return Principal(id=username, roles=roles)


@app.post(
    "/api/login/guest", dependencies=[Depends(check_origin)], responses={200: {"headers": IP_HEADERS}}
)
def guest_login(request: Request, response: Response) -> Principal:
    if COOKIE_NAME in request.cookies:
        end_session(request, response)
    set_login_headers(response, client_ip(request))
    return Principal(id="guest", roles=["guest"])


def current_session(request: Request, response: Response) -> sessions.Session:
    session = sessions.lookup(request.cookies.get(COOKIE_NAME))
    if session is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Not logged in", headers={"Cache-Control": "no-store"}
        )
    response.headers["Cache-Control"] = "no-store"
    return session


def current_user(session: sessions.Session = Depends(current_session)) -> Principal:
    return Principal(id=session.username, roles=session.roles)


@app.get("/api/me", responses={200: {"headers": LOGIN_HEADERS}})
def me(
    request: Request, response: Response, session: sessions.Session = Depends(current_session)
) -> Principal:
    set_login_headers(response, client_ip(request), session.previous_login)
    return current_user(session)


@app.post("/api/logout", status_code=204, dependencies=[Depends(check_origin)])
def logout(request: Request, response: Response) -> None:
    end_session(request, response)


def file_manager(principal: Principal = Depends(current_user)) -> Principal:
    if not {"uploader", "admin"}.intersection(principal.roles):
        raise HTTPException(403, "File management permission required")
    return principal


def admin_user(principal: Principal = Depends(current_user)) -> Principal:
    if "admin" not in principal.roles:
        raise HTTPException(403, "Admin permission required")
    return principal


@app.post(
    "/api/users",
    status_code=201,
    dependencies=[Depends(check_origin)],
    responses={409: {"description": "Username already exists"}},
)
def add_user(account: NewUser) -> Principal:
    username = account.username.strip()
    try:
        users.create_user(username, account.password.get_secret_value())
    except users.UsernameTaken as exc:
        raise HTTPException(409, "Username already exists.") from exc
    except ValueError as exc:
        raise HTTPException(422, "Invalid username or password.") from exc
    return Principal(id=username, roles=[])


@app.get("/api/users", dependencies=[Depends(admin_user)])
def list_users(details: bool = False) -> list[users.UserInfo] | list[Principal]:
    """Set details=true to include numeric account IDs and usernames."""
    if details:
        return users.list_accounts()
    return [Principal(id=name, roles=roles) for name, roles in users.list_users().items()]


@app.delete(
    "/api/users",
    status_code=204,
    dependencies=[Depends(check_origin)],
    responses={
        401: {"description": "Not logged in"},
        403: {"description": "Untrusted origin, missing admin role, or own account"},
        404: {"description": "User not found"},
    },
)
def delete_user(
    request: Request, target: Annotated[UserSelector, Query()], admin: Principal = Depends(admin_user)
) -> None:
    """Supply exactly one of username or id. Revoke the account's sessions and roles."""
    selector = target.username if target.username is not None else target.id
    if selector is None or len(request.query_params.multi_items()) != 1:
        raise HTTPException(422, "Specify either username or id")
    try:
        users.delete_user(selector, actor=admin.id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc


def apply_role_change(change: RoleChange, admin: Principal, *, grant: bool) -> Principal:
    try:
        roles = users.change_role(change.username, change.role, actor=admin.id, grant=grant)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    return Principal(id=change.username, roles=roles)


@app.get("/api/roles", dependencies=[Depends(admin_user)])
def list_roles() -> list[users.RoleInfo]:
    """List all roles by ID, including roles with no members."""
    return users.list_roles()


@app.post("/api/roles/grant", dependencies=[Depends(check_origin)])
def grant_role(change: RoleChange, admin: Principal = Depends(admin_user)) -> Principal:
    return apply_role_change(change, admin, grant=True)


@app.post("/api/roles/revoke", dependencies=[Depends(check_origin)])
def revoke_role(change: RoleChange, admin: Principal = Depends(admin_user)) -> Principal:
    return apply_role_change(change, admin, grant=False)


@app.get("/api/files")
def list_files(response: Response) -> list[files.FileInfo]:
    response.headers["Cache-Control"] = "no-store"
    return files.list_files()


@app.post(
    "/api/files",
    status_code=201,
    dependencies=[Depends(check_origin)],
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"multipart/form-data": {"schema": UploadBatch.model_json_schema()}},
        }
    },
)
async def upload_files(
    request: Request, principal: Principal = Depends(file_manager)
) -> list[files.FileInfo]:
    # Authorize and bound the body before Starlette spools any multipart data.
    limit = request.app.state.max_upload_bytes
    max_files = request.app.state.max_upload_files
    length = request.headers.get("content-length", "")
    if not length.isdecimal():
        raise HTTPException(411, "Content-Length required")
    # Leave room for multipart headers, then check the exact payload size after parsing.
    if int(length) > limit + 1024**2:
        raise HTTPException(413, "Upload batch too large")
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "multipart/form-data":
        raise HTTPException(415, "Expected multipart form data")

    async with request.form(max_files=max_files, max_fields=0) as form:
        # max_fields=0 rejects text fields, so only uploaded files can reach this point.
        if set(form) != {"files"}:
            raise HTTPException(422, "Expected one or more files in the files field")
        batch = UploadBatch.model_validate({"files": form.getlist("files")})
        if sum(item.size or 0 for item in batch.files) > limit:
            raise HTTPException(413, "Upload batch too large")
        try:
            return await run_in_threadpool(files.store, batch.files, principal.id)
        except OSError as exc:
            raise HTTPException(500, "Could not store files") from exc


@app.put(
    "/api/files/{file_id}/lock",
    status_code=204,
    dependencies=[Depends(check_origin), Depends(admin_user)],
)
def set_file_lock(file_id: FileId, lock: FileLock) -> None:
    files.set_lock(file_id, lock.is_lock)


def download_source(
    file_id: FileId, principal: Principal = Depends(current_user)
) -> Iterator[tuple[str, BinaryIO]]:
    if not {"downloader", "admin"}.intersection(principal.roles):
        raise HTTPException(403, "Download permission required")
    try:
        name, stream = files.open_download(file_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "file not found") from exc
    except OSError as exc:
        raise HTTPException(500, "Could not open file from storage") from exc
    # FastAPI closes the request-scoped dependency even if the client disconnects.
    with stream:
        yield name, stream


@app.get(
    "/api/files/{file_id}/download",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            }
        }
    },
)
def download_file(source: tuple[str, BinaryIO] = Depends(download_source)) -> StreamingResponse:
    name, stream = source
    return StreamingResponse(
        iter(lambda: stream.read(256 * 1024), b""),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}",
            "Content-Length": str(os.fstat(stream.fileno()).st_size),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.delete("/api/files/{file_id}", status_code=204, dependencies=[Depends(check_origin)])
def remove_file(
    file_id: FileId,
    principal: Principal = Depends(admin_user),
) -> None:
    try:
        files.remove(file_id, principal.id)
    except OSError as exc:
        raise HTTPException(500, "Could not delete file from storage") from exc
