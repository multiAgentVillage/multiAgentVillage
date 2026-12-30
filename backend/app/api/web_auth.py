"""Single-process web sessions. Approval is checked for every HTTP mutation."""
import asyncio
from collections import deque
import secrets
from time import monotonic
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError
from redis.exceptions import RedisError
from starlette.requests import HTTPConnection

from app.config import Settings
from app.api.model_session import COOKIE as PERSONAL_COOKIE
from app.web_password import matches

router = APIRouter(prefix="/auth", tags=["web-auth"])
TTL = 8 * 3600
POLICY_KEY = "campus:web-auth:teacher-policy:v1"
TEACHER_POSTS = {"/experiments", "/runs", "/runs/{run_id}/commands", "/runs/{run_id}/player-actions"}


class TeacherPolicy(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    max_requests: int = Field(ge=0, le=100000)
    can_delete: bool


async def policy(request: HTTPConnection, update: TeacherPolicy | None = None) -> TeacherPolicy:
    redis = request.app.state.resources.redis
    try:
        if update is not None:
            await redis.set(POLICY_KEY, update.model_dump_json())
            return update
        data = await redis.get(POLICY_KEY)
        if data is None:
            return TeacherPolicy(max_requests=0, can_delete=False)
        return TeacherPolicy.model_validate_json(data)
    except (RedisError, ValidationError):
        raise HTTPException(503, "暂时无法读取或保存助教权限，请稍后重试。") from None


class WebAuth:
    def __init__(self, settings: Settings):
        self.enabled = settings.web_auth_enabled
        self.origin = settings.web_auth_origin
        self.secure = self.origin.startswith("https://")
        self.cookie = "__Host-campus_web" if self.secure else "campus_web_local"
        self.hashes = {"admin": settings.web_admin_hash, "teacher": settings.web_teacher_hash}
        self.active: dict[str, tuple[str, float]] = {}
        self.attempts: dict[str, deque[float]] = {name: deque() for name in (*self.hashes, "other")}
        self.work = asyncio.Semaphore(1)

    def same_host(self, request: HTTPConnection) -> bool:
        return (request.headers.get("host") == urlsplit(self.origin).netloc
                and request.headers.get("x-campus-gateway") != "readonly")

    def role(self, request: HTTPConnection) -> str | None:
        if not self.same_host(request):
            return None
        token = request.cookies.get(self.cookie, "")
        session = self.active.get(token)
        if session and session[1] > monotonic():
            return session[0]
        self.active.pop(token, None)
        return None

    def revoke(self, request: HTTPConnection, response: Response) -> None:
        self.active.pop(request.cookies.get(self.cookie, ""), None)
        # Do not transfer the previous operator's personal model cookie to another login.
        for name in (PERSONAL_COOKIE, "__Host-" + PERSONAL_COOKIE):
            if name in request.cookies:
                response.delete_cookie(name, path="/", secure=name.startswith("__Host-"),
                                       httponly=True, samesite="strict")

    async def verify(self, username: str, password: str):
        # Fixed buckets limit both memory and scrypt concurrency.
        failures = self.attempts[username if username in self.hashes else "other"]
        now = monotonic()
        while failures and now - failures[0] >= 60:
            failures.popleft()
        if len(failures) >= 6:
            raise HTTPException(429, "登录尝试过多，请一分钟后再试。", headers={"Retry-After": "60"})
        failures.append(now)
        encoded = self.hashes.get(username, self.hashes["admin"]).get_secret_value()
        async with self.work:
            ok = await asyncio.to_thread(matches, password, encoded)
        if not ok or username not in self.hashes:
            raise HTTPException(401, "账号或密码不正确。")
        failures.clear()


async def authorize(request: HTTPConnection):
    # WebSockets only carry read-only notifications and keepalives.
    if request.scope["type"] != "http":
        return
    auth: WebAuth = request.app.state.web_auth
    method = request.scope["method"]
    path = request.scope["route"].path
    if path in {"/_internal/available", "/_internal/generate"}:
        return  # Existing worker service-token check, never a browser identity.
    write = method not in {"GET", "HEAD", "OPTIONS"}
    if request.headers.get("x-campus-gateway") == "readonly" and write:
        raise HTTPException(403, "只读入口不允许写入。")
    if not auth.enabled:
        if path.startswith("/auth/") and path != "/auth/me":
            raise HTTPException(404, "未启用网页登录。")
        return
    if write and (not auth.same_host(request) or request.headers.get("origin") != auth.origin
                  or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
                  or request.headers.get("x-campus-web") != "1"):
        raise HTTPException(403, "请从配置的工作台地址操作。")
    if path in {"/auth/login", "/auth/logout", "/auth/me"}:
        return
    sensitive = path in {"/model-session", "/runs/{run_id}/model-access"}
    if not write and not sensitive:
        return
    role = auth.role(request)
    if not role:
        raise HTTPException(401, "请返回主菜单登录。")
    if role == "admin":
        return
    if not ((method == "POST" and path in TEACHER_POSTS)
            or (method == "DELETE" and path == "/runs/{run_id}")):
        raise HTTPException(403, "此操作仅限管理员。")
    limits = await policy(request)
    if method == "DELETE" and not limits.can_delete:
        raise HTTPException(403, "管理员未授权助教删除存档。")
    request.state.teacher_limit = limits.max_requests


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=64)
    password: SecretStr = Field(min_length=1, max_length=256)


@router.get("/me")
async def me(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    auth = request.app.state.web_auth
    if request.headers.get("x-campus-gateway") == "readonly":
        return {"read_only": True}
    if not auth.enabled:
        return {"read_only": False}
    if not auth.same_host(request):
        return {"read_only": True, "wrong_origin": True}
    role = auth.role(request)
    return {"read_only": not role, "auth_enabled": True, "role": role,
            "teacher_policy": await policy(request) if role else None}


@router.post("/login")
async def login(body: Login, request: Request, response: Response):
    auth = request.app.state.web_auth
    await auth.verify(body.username, body.password.get_secret_value())
    limits = await policy(request)
    auth.revoke(request, response)
    now = monotonic()
    auth.active = {k: v for k, v in auth.active.items() if v[1] > now}
    if len(auth.active) >= 256:
        auth.active.pop(next(iter(auth.active)))
    token = secrets.token_urlsafe(32)
    auth.active[token] = (body.username, now + TTL)
    response.set_cookie(auth.cookie, token, max_age=TTL, path="/", httponly=True,
                        secure=auth.secure, samesite="strict")
    response.headers["Cache-Control"] = "no-store"
    return {"read_only": False, "auth_enabled": True, "role": body.username, "teacher_policy": limits}


@router.post("/logout")
async def logout(request: Request, response: Response):
    auth = request.app.state.web_auth
    auth.revoke(request, response)
    response.delete_cookie(auth.cookie, path="/", httponly=True, secure=auth.secure, samesite="strict")
    response.headers["Cache-Control"] = "no-store"
    return {"read_only": True, "auth_enabled": True, "role": None}


@router.put("/teacher-policy")
async def save_teacher_policy(body: TeacherPolicy, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return await policy(request, body)
