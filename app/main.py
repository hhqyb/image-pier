from __future__ import annotations

import asyncio
import logging
import platform as platform_module
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .accelerator import (
    AcceleratorConfigError,
    load_accelerator_settings,
    mirror_endpoint_for,
    save_accelerator_settings,
    test_accelerator_rule,
)
from .auth import (
    COOKIE_NAME,
    MIN_PASSWORD_LENGTH,
    AuthConfigError,
    AuthManager,
    valid_username,
)
from .jobs import JobLimitError, JobManager, JobNotFoundError
from .proxy import (
    NoProxyMatcher,
    ProxyConfigError,
    ProxySettings,
    create_http_client,
    default_state_dir,
    load_proxy_settings,
    mask_proxy_url,
    normalize_proxy_url,
    proxy_error_message,
    save_proxy_settings,
)
from .registry import (
    DIGEST_RE,
    TAG_RE,
    Auth,
    RegistryError,
    display_repo,
    list_tags,
    normalize_repo,
    parse_reference,
    presets_payload,
    resolve_endpoint,
    search_repositories,
)

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
PLATFORM_RE = re.compile(r"^[a-z0-9]+(?:/[a-z0-9._-]+){1,2}$")


class AuthIn(BaseModel):
    username: str | None = Field(default=None, max_length=200)
    password: str | None = Field(default=None, max_length=500)
    token: str | None = Field(default=None, max_length=4000)

    def to_auth(self) -> Auth | None:
        username = self.username.strip() if self.username else None
        password = self.password if self.password else None
        token = self.token.strip() if self.token else None
        if not username and not password and not token:
            return None
        return Auth(username=username or None, password=password or None, token=token or None)


class SearchIn(BaseModel):
    registry: str = Field(default="docker.io", max_length=300)
    query: str = Field(min_length=1, max_length=500)
    page: int = Field(default=1, ge=1, le=100)
    auth: AuthIn | None = None


class TagsIn(BaseModel):
    registry: str = Field(default="docker.io", max_length=300)
    repo: str = Field(min_length=1, max_length=500)
    page: int = Field(default=1, ge=1, le=100)
    auth: AuthIn | None = None


class DownloadIn(BaseModel):
    registry: str = Field(default="docker.io", max_length=300)
    repo: str = Field(min_length=1, max_length=500)
    reference: str = Field(min_length=1, max_length=200)
    tag: str | None = Field(default=None, max_length=128)
    platform: str = Field(default="linux/amd64", max_length=50)
    auth: AuthIn | None = None


class SettingsIn(BaseModel):
    proxy_url: str | None = Field(default=None, max_length=2000)
    no_proxy: str | None = Field(default=None, max_length=2000)


class AcceleratorRuleIn(BaseModel):
    registry: str = Field(min_length=1, max_length=300)
    mirror: str = Field(min_length=1, max_length=1000)


class AcceleratorIn(BaseModel):
    enabled: bool = False
    rules: list[AcceleratorRuleIn] = Field(default_factory=list, max_length=32)


class AcceleratorTestIn(BaseModel):
    registry: str = Field(min_length=1, max_length=300)
    mirror: str = Field(min_length=1, max_length=1000)


class AuthLoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class AuthSetupIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=256)


def _strip_tag(value: str) -> str:
    term = value.strip()
    term = re.sub(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", "", term)
    if "@" in term:
        term = term.rsplit("@", 1)[0]
    slash = term.rfind("/")
    colon = term.rfind(":")
    if colon > slash:
        term = term[:colon]
    return term


def _direct_result(
    parsed, probe: dict | None = None
) -> dict:
    item = {
        "name": parsed.display_repo,
        "repo": parsed.repo,
        "display": parsed.display_repo,
        "description": "直接查询该仓库",
        "stars": None,
        "pulls": None,
        "official": parsed.endpoint.host == "docker.io"
        and parsed.repo.startswith("library/"),
        "registry": parsed.endpoint.host,
    }
    payload = {
        "results": [item],
        "page": 1,
        "has_more": False,
        "total": 1,
        "mode": "direct",
        "preselect_tag": parsed.tag,
    }
    if probe is not None:
        payload["tags_preview"] = {
            **probe,
            "registry": parsed.endpoint.host,
            "repo": parsed.repo,
            "display": parsed.display_repo,
        }
    return payload


@asynccontextmanager
async def lifespan(app: FastAPI):
    state_dir = default_state_dir()
    settings = load_proxy_settings(state_dir)
    proxy_error = settings.error
    try:
        http = create_http_client(settings)
    except Exception as exc:
        proxy_error = str(exc)
        settings.error = proxy_error
        http = create_http_client(ProxySettings(None, settings.no_proxy, settings.source, proxy_error))

    app.state.state_dir = state_dir
    app.state.auth = AuthManager(state_dir)
    app.state.accelerator = load_accelerator_settings(state_dir)
    app.state.proxy_settings = settings
    app.state.proxy_error = proxy_error
    app.state.proxy_pending = False
    app.state.http = http
    app.state.jobs = JobManager(http)

    logger = logging.getLogger("uvicorn.error")
    if settings.proxy_url and not proxy_error:
        logger.info(
            "出站代理：%s；不走代理：%s",
            mask_proxy_url(settings.proxy_url),
            settings.no_proxy or "(仅默认 localhost/127.0.0.1)",
        )
    else:
        logger.info("出站代理：未启用（直连）")
    if proxy_error:
        logger.warning("代理配置问题：%s", proxy_error)
    accelerator = app.state.accelerator
    if accelerator.error:
        logger.warning("镜像加速配置问题：%s", accelerator.error)
    elif accelerator.enabled and accelerator.rules:
        logger.info("镜像加速：已启用 %d 条规则", len(accelerator.rules))

    try:
        yield
    finally:
        await app.state.jobs.shutdown()
        await app.state.http.aclose()


async def _close_client_later(client: httpx.AsyncClient, delay: float = 30.0) -> None:
    await asyncio.sleep(delay)
    try:
        await client.aclose()
    except Exception:
        pass


def _settings_payload(request: Request) -> dict:
    settings = request.app.state.proxy_settings
    data = settings.public()
    data["error"] = request.app.state.proxy_error or settings.error
    data["restart_required"] = bool(request.app.state.proxy_pending)
    return data


app = FastAPI(title="镜像码头", docs_url=None, redoc_url=None, lifespan=lifespan)

PUBLIC_PATHS = {
    "/api/health",
    "/api/auth/status",
    "/api/auth/login",
    "/api/auth/setup",
    "/api/auth/logout",
    "/login",
    "/favicon.ico",
    "/static/styles.css",
    "/static/login.js",
    "/static/login.html",
}
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "img-src 'self' data:; "
    "style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)


def _apply_security_headers(response: Response, path: str) -> None:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
    )
    response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
    if path.startswith("/api/") or path in ("/", "/login"):
        response.headers.setdefault("Cache-Control", "no-store")


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    if path in PUBLIC_PATHS:
        response = await call_next(request)
    else:
        auth = request.app.state.auth
        user = auth.verify_session(request.cookies.get(COOKIE_NAME))
        if user:
            request.state.user = user
            response = await call_next(request)
        elif path.startswith("/api/"):
            response = JSONResponse(status_code=401, content={"detail": "请先登录"})
        else:
            response = RedirectResponse("/login", status_code=303)
    _apply_security_headers(response, path)
    return response


@app.exception_handler(RegistryError)
async def registry_error_handler(request: Request, exc: RegistryError):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})


@app.exception_handler(JobLimitError)
async def job_limit_handler(request: Request, exc: JobLimitError):
    return JSONResponse(status_code=429, content={"detail": str(exc)})


@app.exception_handler(JobNotFoundError)
async def job_not_found_handler(request: Request, exc: JobNotFoundError):
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(httpx.HTTPError)
async def http_error_handler(request: Request, exc: httpx.HTTPError):
    return JSONResponse(status_code=502, content={"detail": proxy_error_message(exc)})


@app.get("/api/health")
async def health():
    machine = platform_module.machine().lower()
    default_platform = "linux/arm64" if machine in ("arm64", "aarch64") else "linux/amd64"
    return {"ok": True, "version": __version__, "default_platform": default_platform}


@app.get("/api/auth/status")
async def auth_status(request: Request):
    auth = request.app.state.auth
    user = auth.verify_session(request.cookies.get(COOKIE_NAME))
    return {
        "authenticated": bool(user),
        "username": user,
        "setup_required": auth.setup_required,
        "error": None if user else auth.error,
    }


@app.post("/api/auth/login")
async def auth_login(payload: AuthLoginIn, request: Request):
    auth = request.app.state.auth
    if auth.error:
        raise HTTPException(status_code=503, detail=auth.error)
    if auth.setup_required:
        raise HTTPException(status_code=409, detail="请先完成管理员账号设置")

    key = request.client.host if request.client and request.client.host else "unknown"
    retry_after = auth.rate_limiter.retry_after(key)
    if retry_after > 0:
        raise HTTPException(
            status_code=429,
            detail=f"登录尝试过多，{retry_after} 秒后再试",
            headers={"Retry-After": str(retry_after)},
        )

    username = payload.username.strip()
    valid = await asyncio.to_thread(
        auth.verify_credentials, username, payload.password
    )
    if not valid:
        auth.rate_limiter.record_failure(key)
        raise HTTPException(status_code=401, detail="用户名或密码错误")

    auth.rate_limiter.reset(key)
    token = auth.create_session(username)
    response = JSONResponse({"ok": True, "username": auth.username})
    auth.set_cookie(response, token)
    return response


@app.post("/api/auth/setup")
async def auth_setup(payload: AuthSetupIn, request: Request):
    auth = request.app.state.auth
    if auth.error:
        raise HTTPException(status_code=503, detail=auth.error)
    if not auth.setup_required:
        raise HTTPException(status_code=409, detail="管理员账号已经设置")

    username = payload.username.strip()
    if not valid_username(username):
        raise HTTPException(status_code=422, detail="用户名不合法")
    if len(payload.password) < MIN_PASSWORD_LENGTH:
        raise HTTPException(
            status_code=422, detail=f"密码至少需要 {MIN_PASSWORD_LENGTH} 位"
        )

    async with auth.setup_lock:
        if not auth.setup_required:
            raise HTTPException(status_code=409, detail="管理员账号已经设置")
        try:
            token = await asyncio.to_thread(auth.setup, username, payload.password)
        except AuthConfigError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    response = JSONResponse({"ok": True, "username": username})
    auth.set_cookie(response, token)
    return response


@app.post("/api/auth/logout")
async def auth_logout(request: Request):
    response = JSONResponse({"ok": True})
    request.app.state.auth.clear_cookie(response)
    return response


@app.get("/api/registries")
async def registries():
    return {"registries": presets_payload()}


@app.get("/api/accelerator")
async def get_accelerator(request: Request):
    return request.app.state.accelerator.public()


@app.put("/api/accelerator")
async def update_accelerator(payload: AcceleratorIn, request: Request):
    try:
        settings = save_accelerator_settings(
            request.app.state.state_dir,
            payload.enabled,
            [
                {"registry": rule.registry, "mirror": rule.mirror}
                for rule in payload.rules
            ],
        )
    except AcceleratorConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    request.app.state.accelerator = settings
    return settings.public()


@app.post("/api/accelerator/test")
async def test_accelerator(payload: AcceleratorTestIn, request: Request):
    try:
        return await test_accelerator_rule(
            request.app.state.http, payload.registry, payload.mirror
        )
    except AcceleratorConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RegistryError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=proxy_error_message(exc)) from exc


@app.get("/api/settings")
async def get_settings(request: Request):
    return _settings_payload(request)


@app.put("/api/settings")
async def update_settings(payload: SettingsIn, request: Request):
    try:
        proxy_url = normalize_proxy_url(payload.proxy_url)
        no_proxy = (payload.no_proxy or "").strip()
        new_settings = ProxySettings(proxy_url, no_proxy, "file")
        new_client = create_http_client(new_settings)
    except ProxyConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"代理配置无效：{exc}") from exc

    try:
        save_proxy_settings(request.app.state.state_dir, proxy_url, no_proxy)
    except ProxyConfigError as exc:
        await new_client.aclose()
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    jobs = request.app.state.jobs
    if jobs.active_count() > 0:
        await new_client.aclose()
        request.app.state.proxy_settings = new_settings
        request.app.state.proxy_error = None
        request.app.state.proxy_pending = True
        return _settings_payload(request)

    old_client = request.app.state.http
    request.app.state.http = new_client
    jobs.http = new_client
    request.app.state.proxy_settings = new_settings
    request.app.state.proxy_error = None
    request.app.state.proxy_pending = False
    asyncio.create_task(_close_client_later(old_client))
    return _settings_payload(request)


@app.post("/api/settings/test")
async def test_settings(payload: SettingsIn):
    try:
        proxy_url = normalize_proxy_url(payload.proxy_url)
        no_proxy = (payload.no_proxy or "").strip()
        settings = ProxySettings(proxy_url, no_proxy, "test")
        client = create_http_client(
            settings,
            timeout=httpx.Timeout(connect=10.0, read=15.0, write=15.0, pool=10.0),
        )
    except ProxyConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"代理配置无效：{exc}") from exc

    test_url = "https://hub.docker.com/v2/search/repositories/?query=alpine&page_size=1"
    matcher = NoProxyMatcher(no_proxy)
    via = "proxy" if proxy_url and not matcher.should_bypass(test_url) else "direct"
    started = time.monotonic()
    try:
        response = await client.get(test_url)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if response.status_code == 407:
            raise HTTPException(status_code=502, detail="代理要求认证，检查代理用户名和密码")
        if response.status_code >= 400:
            raise HTTPException(
                status_code=502,
                detail=f"网络已连通，但 Docker Hub 返回 HTTP {response.status_code}",
            )
        return {
            "ok": True,
            "status": response.status_code,
            "elapsed_ms": elapsed_ms,
            "via": via,
        }
    except HTTPException:
        raise
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=proxy_error_message(exc)) from exc
    finally:
        await client.aclose()


@app.post("/api/search")
async def api_search(payload: SearchIn, request: Request):
    query = payload.query.strip()
    if not query:
        raise HTTPException(status_code=422, detail="请输入搜索关键词或仓库路径")
    try:
        endpoint = resolve_endpoint(payload.registry)
        parsed = parse_reference(query, payload.registry)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    auth = payload.auth.to_auth() if payload.auth else None
    http = request.app.state.http

    if parsed.explicit_registry or endpoint.search is None:
        return _direct_result(parsed)

    search_term = _strip_tag(query)
    if not search_term:
        raise HTTPException(status_code=422, detail="请输入搜索关键词或仓库路径")

    result = await search_repositories(endpoint, search_term, payload.page, http)
    result["preselect_tag"] = parsed.tag
    if not result.get("results") and "/" in search_term:
        try:
            probe = await list_tags(parsed.endpoint, parsed.repo, auth, 1, http)
            if probe.get("tags"):
                return _direct_result(parsed, probe)
        except RegistryError as exc:
            if exc.status_code not in (401, 403, 404):
                raise
        except Exception:
            pass
    return result


@app.post("/api/tags")
async def api_tags(payload: TagsIn, request: Request):
    try:
        endpoint = resolve_endpoint(payload.registry)
        parsed = parse_reference(payload.repo, payload.registry)
        repo = parsed.repo
        endpoint = parsed.endpoint
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    auth = payload.auth.to_auth() if payload.auth else None
    result = await list_tags(endpoint, repo, auth, payload.page, request.app.state.http)
    return {
        **result,
        "registry": endpoint.host,
        "repo": repo,
        "display": display_repo(endpoint, repo),
    }


@app.post("/api/downloads", status_code=202)
async def create_download(payload: DownloadIn, request: Request):
    try:
        endpoint = resolve_endpoint(payload.registry)
        repo = normalize_repo(endpoint, payload.repo)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    reference = payload.reference.strip()
    tag = payload.tag.strip() if payload.tag else None
    if not reference:
        raise HTTPException(status_code=422, detail="请选择镜像标签")
    if reference.startswith("sha256:"):
        if not DIGEST_RE.match(reference):
            raise HTTPException(status_code=422, detail="digest 格式不正确")
        if tag and not TAG_RE.match(tag):
            raise HTTPException(status_code=422, detail="tag 格式不正确")
    elif not TAG_RE.match(reference):
        raise HTTPException(status_code=422, detail="tag 格式不正确")
    else:
        tag = tag or reference

    platform = payload.platform.strip().lower()
    if not PLATFORM_RE.match(platform):
        raise HTTPException(status_code=422, detail="平台格式不正确，例如 linux/amd64")

    name = display_repo(endpoint, repo)
    display = f"{name}@{reference}" if reference.startswith("sha256:") else f"{name}:{reference}"
    auth = payload.auth.to_auth() if payload.auth else None
    mirror = mirror_endpoint_for(endpoint, request.app.state.accelerator)

    job = await request.app.state.jobs.create(
        endpoint=endpoint,
        repo=repo,
        reference=reference,
        tag=tag,
        platform=platform,
        display=display,
        auth=auth,
        mirror=mirror,
    )
    return job.to_dict()


@app.get("/api/downloads/{job_id}")
async def get_download(job_id: str, request: Request):
    return request.app.state.jobs.get(job_id).to_dict()


@app.delete("/api/downloads/{job_id}")
async def cancel_download(job_id: str, request: Request):
    job = await request.app.state.jobs.cancel(job_id)
    return job.to_dict()


@app.get("/api/downloads/{job_id}/file")
async def download_file(job_id: str, request: Request):
    job = request.app.state.jobs.get_file(job_id)
    job.updated_at = time.time()
    headers = {"X-Content-Type-Options": "nosniff"}
    return FileResponse(
        path=job.tar_path,
        media_type="application/x-tar",
        filename=job.filename or "image.tar",
        headers=headers,
    )


@app.get("/login", include_in_schema=False)
async def login_page(request: Request):
    if request.app.state.auth.verify_session(request.cookies.get(COOKIE_NAME)):
        return RedirectResponse("/", status_code=303)
    return FileResponse(STATIC_DIR / "login.html")


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(status_code=204)


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
