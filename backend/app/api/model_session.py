"""Single API process only. Secrets never leave memory except for the provider request."""

import asyncio
from dataclasses import dataclass, field
import hashlib
import hmac
import ipaddress
import secrets
from time import monotonic
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import select, func
import httpx

from app.infrastructure.postgres.models import Run, ModelCall, DecisionJob
from app.infrastructure.providers.model import OpenAICompatibleProviderAdapter
from app.infrastructure.providers.personal import PRESETS
from app.ports.model_gateway import ModelRequest, ModelUnavailable, InvalidModelOutput
from app.application.runs import check_request_limit

router = APIRouter()
COOKIE = "campus_personal"
IDLE, ABSOLUTE = 7200, 86400


@dataclass
class Credential:
    preset: str
    key: str = field(repr=False)
    version: str = field(default_factory=lambda: secrets.token_hex(16))
    born: float = field(default_factory=monotonic)
    used: float = field(default_factory=monotonic)
    error: str = ""

    def metadata(self, owner):
        return dict(owner=owner, preset=self.preset, version=self.version)


def _trusted_loopback_peer(
    client_host: str | None, trusted_proxy_ips: str
) -> tuple[bool, bool]:
    """Return (allowed, via_trusted_proxy) for loopback HTTP BYOK access."""
    if client_host in {"127.0.0.1", "::1", "testclient"}:
        return True, False
    if not client_host or not trusted_proxy_ips.strip():
        return False, False
    try:
        peer = ipaddress.ip_address(client_host)
    except ValueError:
        return False, False
    for raw in trusted_proxy_ips.split(","):
        entry = raw.strip()
        if not entry:
            continue
        try:
            net = ipaddress.ip_network(entry, strict=False)
        except ValueError:
            continue
        if (net.is_private or net.is_loopback) and net.prefixlen > 0 and peer in net:
            return True, True
    return False, False


class Vault:
    def __init__(self, settings):
        self.settings = settings
        self.token = settings.byok_service_token.get_secret_value().encode()
        self.sessions: dict[str, Credential] = {}
        self.bindings: dict[str, tuple[str, Credential]] = {}
        self.calls: set[str] = set()

        async def remove_cookies(request: httpx.Request):
            # The shared connection pool must not transfer provider cookies across users.
            request.headers.pop("cookie", None)

        self.client = httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            event_hooks={"request": [remove_cookies]},
        )

    def sweep(self):
        now = monotonic()
        self.sessions = {
            k: v
            for k, v in self.sessions.items()
            if now - v.born < ABSOLUTE and now - v.used < IDLE
        }

    async def cleanup(self, resources):
        while True:
            await asyncio.sleep(30)
            self.sweep()
            bound = dict(self.bindings)
            # Forget used IDs only once the reservation has actually settled.
            recorded = tuple(self.calls)[:1000]
            if not bound and not recorded:
                continue
            try:
                async with resources.sessions() as db:
                    if recorded:
                        active = await db.scalars(
                            select(ModelCall.call_id).where(
                                ModelCall.call_id.in_(recorded),
                                ModelCall.request_status == "running",
                            )
                        )
                        self.calls.difference_update(set(recorded) - set(active))
                    rows = (
                        await db.execute(
                            select(Run.run_id, Run.status).where(Run.run_id.in_(bound))
                        )
                    ).all()
            except Exception:
                continue  # Never discard a running binding on a transient DB error.
            states = dict(rows)
            for rid, item in bound.items():
                if self.bindings.get(rid) is not item:
                    continue
                status = states.get(rid)
                if status in (None, "FINISHED", "FAILED") or (
                    status != "RUNNING" and item[0] not in self.sessions
                ):
                    self.bindings.pop(rid, None)

    def sign(self, value):
        return hmac.new(self.token, value.encode(), hashlib.sha256).hexdigest()

    def owner(self, request, response=None):
        if not self.settings.byok_enabled:
            raise HTTPException(403, "个人模型未开放")
        if request.headers.get("x-campus-gateway", "").strip().lower() == "readonly":
            raise HTTPException(403, "只读入口禁止个人模型会话")
        origin = self.settings.byok_origin
        secure = origin.startswith("https://")
        parsed_origin = urlsplit(origin)
        # Deployment origin is configured explicitly, never inferred from forwarded headers.
        if secure and request.url.scheme != "https":
            raise HTTPException(403, "个人模型需要 HTTPS")
        if not secure:
            peer_ok, via_proxy = _trusted_loopback_peer(
                request.client.host if request.client is not None else None,
                self.settings.byok_trusted_proxy_ips,
            )
            if (
                not origin.startswith("http://")
                or parsed_origin.hostname not in {"localhost", "127.0.0.1", "::1"}
                or not peer_ok
            ):
                raise HTTPException(403, "个人模型需要 HTTPS 或本机连接")
            if via_proxy and request.headers.get("host") != parsed_origin.netloc:
                raise HTTPException(403, "请求主机与本机安全入口不匹配")
        if request.method != "GET" and (
            request.headers.get("origin") != origin
            or request.headers.get("x-campus-action") != "model"
        ):
            raise HTTPException(403, "请求来源无效")
        if request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
            raise HTTPException(403)
        cookie = "__Host-" + COOKIE if secure else COOKIE
        value = request.cookies.get(cookie, "")
        nonce, _, signature = value.partition(".")
        if len(nonce) != 43 or not hmac.compare_digest(
            self.sign("cookie:" + nonce).encode(), signature.encode()
        ):
            if response is None:
                raise HTTPException(403, "请在原浏览器会话重新配置")
            nonce = secrets.token_urlsafe(32)
            response.set_cookie(
                cookie,
                nonce + "." + self.sign("cookie:" + nonce),
                httponly=True,
                secure=secure,
                samesite="strict",
                path="/",
            )
        self.sweep()
        return self.sign("owner:" + nonce)

    def credential(self, owner, preset, version):
        item = self.sessions.get(owner)
        if not item or not item.key or item.preset != preset or item.version != version:
            raise HTTPException(409, "个人密钥已失效或发生变更，请重新确认")
        item.used = monotonic()
        return item

    def revoke(self, owner):
        self.sessions.pop(owner, None)
        self.bindings = {k: v for k, v in self.bindings.items() if v[0] != owner}

    def lookup(self, run):
        access = run.config_snapshot.get("model_access")
        pair = self.bindings.get(run.run_id)
        if (
            pair
            and access
            and pair[0] == access["owner"]
            and pair[1].preset == access["preset"]
        ):
            return pair[1]
        return None


def status(cred):
    return dict(
        configured=bool(cred and cred.key),
        preset=cred.preset if cred else None,
        version=cred.version if cred else None,
        error=cred.error if cred else "",
    )


async def body(request):
    try:
        value = await request.json()
        if isinstance(value, dict):
            return value
    except ValueError:
        pass
    raise HTTPException(400, "无效请求")


@router.get("/model-presets")
async def presets(request: Request):
    vault = request.app.state.vault
    return dict(
        enabled=vault.settings.byok_enabled,
        items=[dict(id=k, model=v[1]) for k, v in PRESETS.items()],
    )


@router.api_route("/model-session", methods=["GET", "PUT", "DELETE"])
async def session_status(request: Request, response: Response):
    vault = request.app.state.vault
    response.headers["Cache-Control"] = "no-store"
    owner = vault.owner(request, response)
    if request.method == "DELETE":
        vault.revoke(owner)
    elif request.method == "PUT":
        data = await body(request)
        key, preset = data.get("key"), data.get("preset")
        if (
            not isinstance(key, str)
            or not 1 <= len(key) <= 1024
            or not key.isascii()
            or not key.isprintable()
            or " " in key
            or not isinstance(preset, str)
            or preset not in PRESETS
        ):
            raise HTTPException(422, "请检查供应商与密钥格式")
        vault.sessions[owner] = Credential(preset, key)
    return status(vault.sessions.get(owner))


async def run_access(request, run_id):
    async with request.app.state.resources.sessions() as db:
        run = await db.get(Run, run_id)
        if not run:
            raise HTTPException(404)
        return run


@router.api_route("/runs/{run_id}/model-access", methods=["GET", "PUT"])
async def access(run_id: str, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    run = await run_access(request, run_id)
    meta = run.config_snapshot.get("model_access")
    if not meta and request.method == "GET":
        return dict(personal=False)
    vault = request.app.state.vault
    owner = vault.owner(request)
    if not meta or owner != meta["owner"]:
        raise HTTPException(403, "需要原会话")
    if request.method == "PUT":
        data = await body(request)
        if run.status in ("FINISHED", "FAILED"):
            raise HTTPException(409)
        cred = vault.credential(owner, meta["preset"], data.get("version"))
        vault.bindings[run_id] = owner, cred
    return dict(status(vault.lookup(run)), personal=True, required=meta["preset"])


async def guard(request, run_id, starting=False):
    run = await run_access(request, run_id)
    limit = getattr(request.state, "teacher_limit", None)
    if limit is not None:
        if run.config_snapshot.get("model_access"):
            raise HTTPException(403, "助教账号不能操作个人模型会话。")
        if request.method != "DELETE":
            check_request_limit(run.config_snapshot, limit)
    meta = run.config_snapshot.get("model_access")
    if not meta:
        return
    vault = request.app.state.vault
    if meta["owner"] != vault.owner(request):
        raise HTTPException(403, "需要原会话")
    cred = vault.lookup(run)
    if starting and (not cred or not cred.key):
        raise HTTPException(409, "请重新绑定个人密钥")


def internal(request):
    vault = request.app.state.vault
    if not vault.settings.byok_enabled or not hmac.compare_digest(
        request.headers.get("x-campus-service", "").encode(), vault.token
    ):
        raise HTTPException(403)
    return vault


@router.post("/_internal/available", include_in_schema=False)
async def available(request: Request):
    vault = internal(request)
    run = await run_access(request, (await body(request))["run"])
    cred = vault.lookup(run)
    return Response(status_code=204 if cred and cred.key else 409)


@router.post("/_internal/generate", include_in_schema=False)
async def generate(request: Request):
    vault = internal(request)
    data = await body(request)
    call_id = data["call"]
    try:
        prompt = ModelRequest.model_validate(data["request"]).model_copy(
            update={"single_attempt": True}
        )
    except ValueError:
        raise HTTPException(422, "无效模型请求") from None
    # End the read transaction before any external I/O.
    async with request.app.state.resources.sessions() as db:
        row = (
            await db.execute(
                select(ModelCall, Run)
                .join(Run, Run.run_id == ModelCall.run_id)
                .join(
                    DecisionJob,
                    (ModelCall.job_id == DecisionJob.job_id)
                    & (DecisionJob.run_id == Run.run_id),
                )
                .where(
                    ModelCall.call_id == call_id,
                    ModelCall.request_status == "running",
                    Run.status == "RUNNING",
                    Run.model_requests_reserved > 0,
                    DecisionJob.status == "running",
                    DecisionJob.run_epoch == Run.run_epoch,
                    DecisionJob.lease_expires_at > func.now(),
                )
            )
        ).first()
    if not row:
        raise HTTPException(409)
    call, run = row
    cred = vault.lookup(run)
    if (
        not cred
        or not cred.key
        or call_id in vault.calls
        or prompt.max_output_tokens > run.max_output_tokens_per_call
    ):
        raise HTTPException(409)
    url, model = PRESETS[cred.preset]
    if call.provider != cred.preset or call.model_name != model:
        raise HTTPException(409)
    vault.calls.add(call_id)
    adapter = OpenAICompatibleProviderAdapter(
        base_url=url,
        model=model,
        provider_name=cred.preset,
        api_key=cred.key,
        client=vault.client,
        timeout_seconds=vault.settings.llm_timeout_seconds,
    )
    try:
        response = await adapter.generate(prompt)
        # Do not propagate reflected credentials from upstream text or metadata to a Worker.
        if (
            not cred.key
            or cred.key in response.model_dump_json()
            or vault.lookup(run) is not cred
        ):
            raise InvalidModelOutput()
        return response
    except ModelUnavailable as exc:
        if exc.error_code in {"http_401", "http_402", "http_403", "insufficient_quota"}:
            cred.error = exc.error_code
            cred.key = ""
        raise HTTPException(503 if exc.retryable else 409, "模型暂不可用") from None
    except (ValueError, InvalidModelOutput):
        raise HTTPException(409, "模型响应无效") from None
