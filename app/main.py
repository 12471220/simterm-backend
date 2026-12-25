import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, SecretStr

from . import sessions, users

COOKIE_NAME = "session_id"
COOKIE_PATH = "/api"
DEFAULT_ORIGINS = (
    "http://localhost:5173,http://127.0.0.1:5173,"
    "http://localhost:4173,http://127.0.0.1:4173"
)
ORIGINS = [origin.strip() for origin in os.getenv("SIMTERM_CORS_ORIGINS", DEFAULT_ORIGINS).split(",")]
if "*" in ORIGINS:
    raise ValueError("SIMTERM_CORS_ORIGINS must list explicit origins")


class Credentials(BaseModel):
    username: str
    password: SecretStr


class Principal(BaseModel):
    id: str
    roles: list[str]


@asynccontextmanager
async def lifespan(app: FastAPI):
    users.initialize()
    sessions.initialize()
    yield


def check_origin(request: Request) -> None:
    # Browser POSTs must come from the configured UI, including login and logout.
    origin = request.headers.get("origin")
    if origin is not None and origin not in ORIGINS:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Untrusted origin")


def secure_cookie(request: Request) -> bool:
    return request.url.scheme == "https" or os.getenv("SIMTERM_COOKIE_SECURE") == "true"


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
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    # FastAPI's default validation details can include the submitted password.
    return JSONResponse(status_code=422, content={"detail": "Invalid request"})


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/login", dependencies=[Depends(check_origin)])
def login(credentials: Credentials, request: Request, response: Response) -> Principal:
    username = credentials.username.strip()
    role = users.authenticate(username, credentials.password.get_secret_value())
    if role is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Login incorrect")

    token = sessions.create(username, request.cookies.get(COOKIE_NAME))
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=sessions.MAX_AGE,
        path=COOKIE_PATH,
        httponly=True,
        secure=secure_cookie(request),
        samesite="lax",
    )
    return Principal(id=username, roles=[role])


@app.post("/api/login/guest", dependencies=[Depends(check_origin)])
def guest_login(request: Request, response: Response) -> Principal:
    if COOKIE_NAME in request.cookies:
        end_session(request, response)
    return Principal(id="guest", roles=["guest"])


# use cookie to inspect user info
@app.get("/api/me")
def current_user(request: Request, response: Response) -> Principal:
    user = sessions.lookup(request.cookies.get(COOKIE_NAME))
    if user is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Not logged in", headers={"Cache-Control": "no-store"}
        )
    response.headers["Cache-Control"] = "no-store"
    username, role = user
    return Principal(id=username, roles=[role])


@app.post("/api/logout", status_code=204, dependencies=[Depends(check_origin)])
def logout(request: Request, response: Response) -> None:
    end_session(request, response)
