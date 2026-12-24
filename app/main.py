import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, SecretStr

from . import users


class Credentials(BaseModel):
    username: str
    password: SecretStr


class Principal(BaseModel):
    id: str
    roles: list[str]


@asynccontextmanager
async def lifespan(app: FastAPI):
    users.initialize()
    yield


app = FastAPI(title="SimTerm API", lifespan=lifespan)
origins = os.getenv("SIMTERM_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in origins.split(",")],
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


@app.post("/api/login")
def login(credentials: Credentials) -> Principal:
    username = credentials.username.strip()
    role = users.authenticate(username, credentials.password.get_secret_value())
    if role is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Login incorrect")
    return Principal(id=username, roles=[role])


@app.post("/api/login/guest")
def guest_login() -> Principal:
    return Principal(id="guest", roles=["guest"])
