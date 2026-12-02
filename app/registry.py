from __future__ import annotations

import base64
import html
import json
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator
from urllib.parse import quote, unquote, urljoin, urlsplit

import httpx

USER_AGENT = "image-pier/0.1 (+https://github.com/)"
MANIFEST_ACCEPT = ", ".join(
    [
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    ]
)
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
DOCKER_HUB_ALIASES = {"docker.io", "index.docker.io", "registry-1.docker.io", "registry.docker.io"}
MAX_GENERIC_TAGS = 2000
MAX_COLLECTED_TAGS = 100000
VERSION_TAG_RE = re.compile(r"^v?\d+(?:\.\d+)*(?:[-+._][a-z0-9.-]+)?$")
NOISY_TAG_RE = re.compile(
    r"^(?:"
    r"update-available(?:-public-image)?[-_].*[0-9a-f]{8,}"
    r"|debug[-_].*[0-9a-f]{8,}"
    r"|sha256[-_][0-9a-f]{8,}"
    r"|(?:amd64|arm64|arm|s390x|ppc64le|riscv64|386|i386)[-_][0-9a-f]{8,}"
    r"|[0-9a-f]{32,}"
    r"|.*[-_][0-9a-f]{16,}$"
    r")"
)


class RegistryError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class PlatformNotFound(RegistryError):
    def __init__(self, platform: str, available: list[str]):
        detail = "、".join(available) if available else "未知"
        super().__init__(f"该镜像没有 {platform} 架构，可用架构：{detail}", 422)
        self.available = available


@dataclass(frozen=True)
class RegistryPreset:
    key: str
    label: str
    registry_url: str
    search: str | None = None
    note: str = ""


PRESETS: dict[str, RegistryPreset] = {
    "docker.io": RegistryPreset(
        "docker.io",
        "Docker Hub",
        "https://registry-1.docker.io",
        "dockerhub",
        "支持关键词搜索",
    ),
    "ghcr.io": RegistryPreset(
        "ghcr.io",
        "GitHub Container Registry",
        "https://ghcr.io",
        None,
        "输入完整仓库路径，例如 owner/repo",
    ),
    "quay.io": RegistryPreset(
        "quay.io",
        "Quay.io",
        "https://quay.io",
        "quay",
        "支持关键词搜索",
    ),
    "gcr.io": RegistryPreset(
        "gcr.io",
        "Google Container Registry",
        "https://gcr.io",
        None,
        "输入完整仓库路径，例如 distroless/base",
    ),
    "mcr.microsoft.com": RegistryPreset(
        "mcr.microsoft.com",
        "Microsoft Container Registry",
        "https://mcr.microsoft.com",
        None,
        "输入完整仓库路径，例如 dotnet/runtime",
    ),
    "registry.k8s.io": RegistryPreset(
        "registry.k8s.io",
        "Kubernetes Registry",
        "https://registry.k8s.io",
        None,
        "输入仓库路径，例如 pause",
    ),
    "public.ecr.aws": RegistryPreset(
        "public.ecr.aws",
        "Amazon ECR Public",
        "https://public.ecr.aws",
        None,
        "输入完整仓库路径，例如 eks-distro/kubernetes",
    ),
    "registry.gitlab.com": RegistryPreset(
        "registry.gitlab.com",
        "GitLab Container Registry",
        "https://registry.gitlab.com",
        None,
        "输入完整仓库路径，私有仓库请填写认证",
    ),
}

PRESET_ORDER = [
    "docker.io",
    "ghcr.io",
    "quay.io",
    "gcr.io",
    "mcr.microsoft.com",
    "registry.k8s.io",
    "public.ecr.aws",
    "registry.gitlab.com",
]


def presets_payload() -> list[dict[str, Any]]:
    return [
        {
            "key": key,
            "label": PRESETS[key].label,
            "search": PRESETS[key].search is not None,
            "note": PRESETS[key].note,
        }
        for key in PRESET_ORDER
    ]


@dataclass(frozen=True)
class Endpoint:
    host: str
    registry_url: str
    search: str | None
    label: str
    preset: bool = False


def resolve_endpoint(value: str | None) -> Endpoint:
    raw = (value or "docker.io").strip()
    lower = raw.lower().rstrip("/")
    if lower in DOCKER_HUB_ALIASES:
        preset = PRESETS["docker.io"]
        return Endpoint(preset.key, preset.registry_url, preset.search, preset.label, True)
    if lower in PRESETS:
        preset = PRESETS[lower]
        return Endpoint(preset.key, preset.registry_url, preset.search, preset.label, True)

    if "://" in raw:
        parts = urlsplit(raw)
        if parts.scheme not in ("http", "https"):
            raise ValueError("只支持 http/https 仓库地址")
    else:
        parts = urlsplit("https://" + raw)

    host = (parts.netloc or "").strip().lower()
    if not host or any(ch.isspace() for ch in host):
        raise ValueError("仓库地址不合法")
    if parts.username or parts.password:
        raise ValueError("请勿把账号密码写在仓库地址里")
    if host in DOCKER_HUB_ALIASES:
        preset = PRESETS["docker.io"]
        return Endpoint(preset.key, preset.registry_url, preset.search, preset.label, True)

    scheme = parts.scheme if parts.scheme in ("http", "https") else "https"
    return Endpoint(host, f"{scheme}://{host}", None, host, False)


@dataclass(repr=False)
class Auth:
    username: str | None = None
    password: str | None = None
    token: str | None = None

    @property
    def has_basic(self) -> bool:
        return bool(self.username and self.password)

    def basic_header(self) -> str | None:
        if not self.has_basic:
            return None
        raw = f"{self.username}:{self.password}".encode("utf-8")
        return "Basic " + base64.b64encode(raw).decode("ascii")


@dataclass
class ParsedReference:
    endpoint: Endpoint
    repo: str
    reference: str | None
    tag: str | None
    digest: str | None
    explicit_registry: bool

    @property
    def display_repo(self) -> str:
        if self.endpoint.host == "docker.io":
            return self.repo.removeprefix("library/")
        return f"{self.endpoint.host}/{self.repo}"

    @property
    def display_ref(self) -> str:
        value = self.display_repo
        if self.digest:
            return f"{value}@{self.digest}"
        if self.tag:
            return f"{value}:{self.tag}"
        return value


REPO_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
DIGEST_RE = re.compile(r"^[a-z0-9]+:[0-9a-fA-F]{32,}$")


def normalize_repo(endpoint: Endpoint, repo: str) -> str:
    repo = repo.strip().strip("/")
    if endpoint.host == "docker.io" and "/" not in repo:
        repo = f"library/{repo}"
    segments = repo.split("/")
    if not repo or any(
        segment in ("", ".", "..") or not REPO_SEGMENT_RE.match(segment) for segment in segments
    ):
        raise ValueError("仓库路径不合法")
    return repo


def parse_reference(raw: str, default_registry: str = "docker.io") -> ParsedReference:
    value = (raw or "").strip()
    if not value:
        raise ValueError("请输入镜像地址")
    if len(value) > 500:
        raise ValueError("镜像地址太长")

    value = re.sub(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", "", value)
    digest: str | None = None
    if "@" in value:
        value, digest = value.rsplit("@", 1)
        if not DIGEST_RE.match(digest):
            raise ValueError("digest 格式不正确")

    first, sep, rest = value.partition("/")
    explicit_registry = bool(
        sep and ("." in first or ":" in first or first == "localhost" or first.startswith("["))
    )
    if explicit_registry:
        host = first
        repo_part = rest
    else:
        host = default_registry or "docker.io"
        repo_part = value

    tag: str | None = None
    last_slash = repo_part.rfind("/")
    last_colon = repo_part.rfind(":")
    if last_colon > last_slash:
        tag = repo_part[last_colon + 1 :]
        repo_part = repo_part[:last_colon]
        if not tag or not TAG_RE.match(tag):
            raise ValueError("tag 格式不正确")

    endpoint = resolve_endpoint(host)
    repo = normalize_repo(endpoint, repo_part)
    reference = digest or tag
    return ParsedReference(endpoint, repo, reference, tag, digest, explicit_registry)


def display_repo(endpoint: Endpoint, repo: str) -> str:
    if endpoint.host == "docker.io":
        return repo.removeprefix("library/")
    return f"{endpoint.host}/{repo}"


def strip_html(value: str) -> str:
    value = re.sub(r"<[^>]+>", " ", value or "")
    value = html.unescape(value)
    return re.sub(r"\s+", " ", value).strip()


def _origin(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    return parts.scheme, parts.netloc


def _parse_challenge(value: str | None) -> tuple[str | None, dict[str, str]]:
    if not value:
        return None, {}
    match = re.match(r"\s*([A-Za-z]+)\s+(.*)", value)
    if not match:
        return value.strip().lower(), {}
    scheme = match.group(1).lower()
    params = {
        m.group(1).lower(): m.group(2)
        for m in re.finditer(r'([A-Za-z]+)\s*=\s*"([^"]*)"', match.group(2))
    }
    return scheme, params


def _extract_error_body(resp: httpx.Response, body: str | None = None) -> str:
    if body is None:
        try:
            body = resp.text
        except Exception:
            body = ""
    body = (body or "").strip()
    if not body:
        return ""
    try:
        data = json.loads(body)
        errors = data.get("errors")
        if isinstance(errors, list) and errors:
            messages = [str(item.get("message") or item.get("code") or "") for item in errors]
            detail = "; ".join(item for item in messages if item)
            if detail:
                return f"：{detail[:300]}"
    except Exception:
        pass
    if body.startswith("<"):
        return ""
    return f"：{body[:200]}"


def raise_for_status(resp: httpx.Response, repo: str, body: str | None = None) -> None:
    status = resp.status_code
    detail = _extract_error_body(resp, body)
    if status == 401:
        raise RegistryError(f"认证失败或无权限{detail or '，请检查用户名、密码或访问令牌'}", 401)
    if status == 403:
        raise RegistryError(f"没有访问权限{detail or ''}", 403)
    if status == 404:
        raise RegistryError(f"仓库或标签不存在：{repo}{detail}", 404)
    if status == 429:
        raise RegistryError("触发了仓库的访问频率限制，稍后再试", 429)
    if status >= 500:
        raise RegistryError(f"仓库服务返回 HTTP {status}{detail}", 502)
    raise RegistryError(f"仓库返回 HTTP {status}{detail}", 502)


@dataclass
class ImagePlan:
    config: dict[str, Any]
    layers: list[dict[str, Any]]
    total_size: int
    platforms: list[str]
    manifest_digest: str | None
    manifest_media_type: str


def _manifest_is_index(data: dict[str, Any], media_type: str) -> bool:
    return (
        "manifests" in data
        or "image.index" in media_type
        or "manifest.list" in media_type
    )


def _index_platforms(entries: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
    result: list[tuple[str, dict[str, Any]]] = []
    for entry in entries:
        platform = entry.get("platform") or {}
        os_name = platform.get("os")
        arch = platform.get("architecture")
        if not os_name or not arch or os_name == "unknown" or arch == "unknown":
            continue
        label = f"{os_name}/{arch}"
        variant = platform.get("variant")
        if variant:
            label += f"/{variant}"
        result.append((label, entry))
    return result


def _choose_manifest(entries: list[dict[str, Any]], platform: str) -> dict[str, Any]:
    platforms = _index_platforms(entries)
    available = sorted({label for label, _ in platforms})
    wanted = platform.strip().lower()
    for label, entry in platforms:
        if label.lower() == wanted:
            return entry

    parts = wanted.split("/")
    if len(parts) < 2:
        raise PlatformNotFound(platform, available)
    want_os, want_arch = parts[0], parts[1]
    want_variant = parts[2] if len(parts) > 2 else None

    candidates: list[tuple[str, dict[str, Any]]] = []
    for label, entry in platforms:
        label_parts = label.split("/")
        if label_parts[0].lower() != want_os or label_parts[1].lower() != want_arch:
            continue
        variant = label_parts[2].lower() if len(label_parts) > 2 else None
        if want_variant and variant and variant != want_variant:
            continue
        candidates.append((label, entry))

    if not candidates:
        raise PlatformNotFound(platform, available)

    if want_variant:
        for label, entry in candidates:
            if label.lower() == f"{want_os}/{want_arch}/{want_variant}":
                return entry
        return candidates[0][1]

    preferred = {"arm64": "v8", "arm": "v7"}.get(want_arch)
    if preferred:
        for label, entry in candidates:
            if label.lower() == f"{want_os}/{want_arch}/{preferred}":
                return entry
    for label, entry in candidates:
        if label.count("/") == 2:
            continue
        return entry
    return candidates[0][1]


def _valid_descriptor(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RegistryError(f"manifest 缺少 {name}", 502)
    digest = value.get("digest")
    if not isinstance(digest, str) or not DIGEST_RE.match(digest):
        raise RegistryError(f"manifest 的 {name} digest 不合法", 502)
    return value


class RegistryClient:
    def __init__(
        self,
        endpoint: Endpoint,
        repo: str,
        auth: Auth | None,
        client: httpx.AsyncClient,
    ):
        self.endpoint = endpoint
        self.repo = repo
        self.auth = auth
        self.client = client
        self._base = endpoint.registry_url.rstrip("/")
        self._auth_header: str | None = None
        self._auth_expiry = 0.0
        self._auth_origin: tuple[str, str] | None = None
        self._direct_token_sent = False

    @property
    def base(self) -> str:
        return self._base

    def _repo_path(self) -> str:
        return quote(self.repo, safe="/")

    def _auth_headers(self, url: str) -> dict[str, str]:
        origin = _origin(url)
        if self._auth_header and time.time() < self._auth_expiry:
            if self._auth_origin is None or origin == self._auth_origin:
                return {"Authorization": self._auth_header}
            return {}
        if self._auth_header:
            self._auth_header = None
            self._auth_origin = None
        if self.auth and self.auth.token and origin == _origin(self.endpoint.registry_url):
            self._direct_token_sent = True
            return {"Authorization": f"Bearer {self.auth.token}"}
        return {}

    def _apply_registry_redirect(self, url: str) -> None:
        parts = urlsplit(url)
        match = re.match(r"^/v2/(.+?)/(manifests|tags/list|blobs)/", parts.path)
        if not match:
            return
        new_base = f"{parts.scheme}://{parts.netloc}"
        new_repo = unquote(match.group(1))
        if new_base != self._base or new_repo != self.repo:
            self._base = new_base
            self.repo = new_repo
            self._auth_header = None
            self._auth_expiry = 0.0
            self._auth_origin = None

    async def _authenticate(self, challenge: str | None) -> bool:
        scheme, params = _parse_challenge(challenge)
        if scheme is None:
            if self.auth and self.auth.has_basic:
                self._auth_header = self.auth.basic_header()
                self._auth_expiry = float("inf")
                return True
            raise RegistryError("仓库需要认证，请填写用户名和密码", 401)

        if scheme == "basic":
            if self.auth and self.auth.has_basic:
                self._auth_header = self.auth.basic_header()
                self._auth_expiry = float("inf")
                return True
            raise RegistryError("仓库要求 Basic 认证，请填写用户名和密码", 401)

        if scheme != "bearer":
            raise RegistryError(f"仓库要求不支持的认证方式：{scheme}", 401)

        if self._direct_token_sent and not (self.auth and self.auth.has_basic):
            raise RegistryError("访问令牌无效或没有该仓库权限", 401)

        realm = params.get("realm")
        if not realm:
            raise RegistryError("仓库认证响应缺少 realm", 502)
        service = params.get("service", "")
        scope = params.get("scope") or f"repository:{self.repo}:pull"
        query: dict[str, str] = {"scope": scope}
        if service:
            query["service"] = service
        basic = None
        if self.auth and self.auth.has_basic:
            basic = (self.auth.username, self.auth.password)
            query["account"] = self.auth.username

        try:
            token_resp = await self.client.get(
                realm,
                params=query,
                auth=basic,
                headers={"User-Agent": USER_AGENT},
                timeout=25,
            )
            if token_resp.status_code == 405:
                token_resp = await self.client.post(
                    realm,
                    data=query,
                    auth=basic,
                    headers={"User-Agent": USER_AGENT},
                    timeout=25,
                )
        except httpx.HTTPError as exc:
            raise RegistryError(f"获取仓库令牌失败：{exc.__class__.__name__}", 502) from exc

        if token_resp.status_code != 200:
            raise_for_status(token_resp, self.repo)
        try:
            data = token_resp.json()
        except ValueError as exc:
            raise RegistryError("仓库令牌接口返回了非 JSON 数据", 502) from exc
        token = data.get("token") or data.get("access_token")
        if not token:
            raise RegistryError("仓库令牌接口没有返回 token", 502)
        expires_in = data.get("expires_in")
        try:
            lifetime = int(expires_in) if expires_in else 300
        except (TypeError, ValueError):
            lifetime = 300
        self._auth_header = f"Bearer {token}"
        self._auth_expiry = time.time() + max(30, lifetime - 15)
        self._auth_origin = _origin(self._base)
        self._direct_token_sent = False
        return True

    async def _request(
        self,
        method: str,
        url_or_path: str,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        url = (
            url_or_path
            if url_or_path.startswith(("http://", "https://"))
            else self._base + url_or_path
        )
        retried_auth = False
        for _ in range(8):
            request_headers = dict(headers or {})
            request_headers.setdefault("User-Agent", USER_AGENT)
            request_headers.update(self._auth_headers(url))
            resp = await self.client.request(
                method,
                url,
                headers=request_headers,
                params=params,
                follow_redirects=False,
            )
            if resp.status_code in REDIRECT_STATUSES:
                location = resp.headers.get("location")
                if not location:
                    return resp
                await resp.aclose()
                new_url = urljoin(url, location)
                self._apply_registry_redirect(new_url)
                url = new_url
                params = None
                continue

            if resp.status_code == 401 and not retried_auth:
                if await self._authenticate(resp.headers.get("www-authenticate")):
                    retried_auth = True
                    url = str(resp.url)
                    params = None
                    continue
            return resp
        raise RegistryError("仓库重定向次数过多", 502)

    async def fetch_manifest(self, reference: str) -> tuple[dict[str, Any], str, str | None]:
        path = f"/v2/{self._repo_path()}/manifests/{quote(reference, safe=':')}"
        resp = await self._request("GET", path, headers={"Accept": MANIFEST_ACCEPT})
        if resp.status_code != 200:
            raise_for_status(resp, f"{self.repo}:{reference}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise RegistryError("仓库返回的 manifest 不是合法 JSON", 502) from exc
        media_type = (
            data.get("mediaType")
            or resp.headers.get("content-type", "").split(";")[0].strip()
            or ""
        )
        digest = resp.headers.get("docker-content-digest")
        return data, media_type, digest

    async def resolve(self, reference: str, platform: str = "linux/amd64") -> ImagePlan:
        data, media_type, digest = await self.fetch_manifest(reference)
        platforms: list[str] = []
        depth = 0
        while _manifest_is_index(data, media_type):
            if depth >= 2:
                raise RegistryError("manifest 嵌套层级过深", 502)
            entries = data.get("manifests")
            if not isinstance(entries, list) or not entries:
                raise RegistryError("manifest 索引为空", 502)
            platforms = sorted(
                {label for label, _ in _index_platforms(entries)} | set(platforms)
            )
            chosen = _choose_manifest(entries, platform)
            chosen_digest = chosen.get("digest")
            if not chosen_digest:
                raise RegistryError("manifest 索引缺少 digest", 502)
            data, media_type, digest = await self.fetch_manifest(chosen_digest)
            depth += 1

        if data.get("schemaVersion") == 1 or "fsLayers" in data:
            raise RegistryError("该仓库仍在使用 Docker schema 1，暂不支持", 422)
        if data.get("schemaVersion") != 2:
            raise RegistryError("不支持的 manifest 版本", 422)

        config = _valid_descriptor(data.get("config"), "config")
        layers_raw = data.get("layers")
        if not isinstance(layers_raw, list):
            raise RegistryError("manifest 缺少 layers", 502)
        layers = [_valid_descriptor(layer, "layer") for layer in layers_raw]
        total = int(config.get("size") or 0)
        for layer in layers:
            try:
                total += int(layer.get("size") or 0)
            except (TypeError, ValueError):
                pass

        return ImagePlan(
            config=config,
            layers=layers,
            total_size=total,
            platforms=platforms,
            manifest_digest=digest,
            manifest_media_type=media_type,
        )

    @asynccontextmanager
    async def open_blob(self, digest: str) -> AsyncIterator[httpx.Response]:
        url = f"{self._base}/v2/{self._repo_path()}/blobs/{quote(digest, safe=':')}"
        headers = {"User-Agent": USER_AGENT, **self._auth_headers(url)}
        authenticated_retry = False

        for _ in range(10):
            request = self.client.build_request("GET", url, headers=headers)
            resp = await self.client.send(request, stream=True, follow_redirects=False)
            if resp.status_code in REDIRECT_STATUSES:
                location = resp.headers.get("location")
                await resp.aclose()
                if not location:
                    raise RegistryError("下载重定向缺少 Location", 502)
                new_url = urljoin(url, location)
                if _origin(new_url) != _origin(url):
                    headers = {
                        key: value
                        for key, value in headers.items()
                        if key.lower() != "authorization"
                    }
                url = new_url
                continue

            if resp.status_code == 401 and not authenticated_retry:
                await resp.aclose()
                challenge = resp.headers.get("www-authenticate")
                if await self._authenticate(challenge):
                    authenticated_retry = True
                    headers = {"User-Agent": USER_AGENT}
                    if self._auth_header:
                        headers["Authorization"] = self._auth_header
                    continue

            if resp.status_code != 200:
                body = (await resp.aread()).decode("utf-8", "replace")
                await resp.aclose()
                raise_for_status(resp, self.repo, body)

            try:
                yield resp
            finally:
                await resp.aclose()
            return

        raise RegistryError("下载重定向次数过多", 502)

    @asynccontextmanager
    async def open_external(self, url: str) -> AsyncIterator[httpx.Response]:
        current = url
        for _ in range(8):
            request = self.client.build_request(
                "GET", current, headers={"User-Agent": USER_AGENT}
            )
            resp = await self.client.send(request, stream=True, follow_redirects=False)
            if resp.status_code in REDIRECT_STATUSES:
                location = resp.headers.get("location")
                await resp.aclose()
                if not location:
                    raise RegistryError("外部层下载重定向缺少 Location", 502)
                current = urljoin(current, location)
                continue
            if resp.status_code != 200:
                body = (await resp.aread()).decode("utf-8", "replace")
                await resp.aclose()
                raise RegistryError(f"外部层下载失败（HTTP {resp.status_code}）{_extract_error_body(resp, body)}", 502)
            try:
                yield resp
            finally:
                await resp.aclose()
            return
        raise RegistryError("外部层下载重定向次数过多", 502)


async def _search_dockerhub(
    endpoint: Endpoint, query: str, page: int, client: httpx.AsyncClient
) -> dict[str, Any]:
    url = "https://hub.docker.com/v2/search/repositories/"
    params = {"query": query, "page": max(1, page), "page_size": 24}
    try:
        resp = await client.get(url, params=params, timeout=20)
    except httpx.HTTPError as exc:
        raise RegistryError(f"Docker Hub 搜索请求失败：{exc.__class__.__name__}", 502) from exc
    if resp.status_code != 200:
        raise_for_status(resp, "docker.io")
    data = resp.json()
    results: list[dict[str, Any]] = []
    for item in data.get("results") or []:
        name = str(item.get("repo_name") or "").strip()
        if not name:
            continue
        full_repo = name if "/" in name else f"library/{name}"
        results.append(
            {
                "name": name,
                "repo": full_repo,
                "display": name,
                "description": item.get("short_description") or "",
                "stars": item.get("star_count"),
                "pulls": item.get("pull_count"),
                "official": bool(item.get("is_official")),
                "registry": endpoint.host,
            }
        )
    return {
        "results": results,
        "page": max(1, page),
        "has_more": bool(data.get("next")),
        "total": data.get("count"),
        "mode": "search",
    }


async def _search_quay(
    endpoint: Endpoint, query: str, page: int, client: httpx.AsyncClient
) -> dict[str, Any]:
    url = "https://quay.io/api/v1/find/repositories"
    params = {"query": query, "page": max(1, page)}
    try:
        resp = await client.get(url, params=params, timeout=20)
    except httpx.HTTPError as exc:
        raise RegistryError(f"Quay 搜索请求失败：{exc.__class__.__name__}", 502) from exc
    if resp.status_code != 200:
        raise_for_status(resp, "quay.io")
    data = resp.json()
    results: list[dict[str, Any]] = []
    for item in data.get("results") or []:
        namespace = item.get("namespace") or {}
        namespace_name = str(namespace.get("name") or "").strip()
        repo_name = str(item.get("name") or "").strip()
        repo = "/".join(part for part in (namespace_name, repo_name) if part)
        if not repo:
            continue
        description = strip_html(str(item.get("description") or ""))[:220]
        results.append(
            {
                "name": repo,
                "repo": repo,
                "display": repo,
                "description": description,
                "stars": None,
                "pulls": None,
                "official": False,
                "registry": endpoint.host,
            }
        )
    current_page = int(data.get("page") or page)
    return {
        "results": results,
        "page": current_page,
        "has_more": bool(data.get("has_additional")),
        "total": None,
        "mode": "search",
    }


async def search_repositories(
    endpoint: Endpoint, query: str, page: int, client: httpx.AsyncClient
) -> dict[str, Any]:
    if endpoint.search == "dockerhub":
        return await _search_dockerhub(endpoint, query, page, client)
    if endpoint.search == "quay":
        return await _search_quay(endpoint, query, page, client)
    raise RegistryError("该仓库不支持关键词搜索，请输入完整仓库路径", 400)


async def _dockerhub_tags(
    endpoint: Endpoint, repo: str, page: int, client: httpx.AsyncClient
) -> dict[str, Any]:
    url = f"https://hub.docker.com/v2/repositories/{quote(repo, safe='/')}/tags/"
    params = {"page": max(1, page), "page_size": 100, "ordering": "last_updated"}
    try:
        resp = await client.get(url, params=params, timeout=25)
    except httpx.HTTPError as exc:
        raise RegistryError(f"Docker Hub 标签请求失败：{exc.__class__.__name__}", 502) from exc
    if resp.status_code != 200:
        raise_for_status(resp, repo)
    data = resp.json()
    tags: list[dict[str, Any]] = []
    for item in data.get("results") or []:
        name = item.get("name")
        if not name:
            continue
        images = item.get("images") or []
        platforms: set[str] = set()
        sizes: list[int] = []
        for image in images:
            os_name = image.get("os")
            arch = image.get("architecture")
            if os_name and arch:
                label = f"{os_name}/{arch}"
                if image.get("variant"):
                    label += f"/{image['variant']}"
                platforms.add(label)
            size = image.get("size")
            if isinstance(size, int) and size > 0:
                sizes.append(size)
        tags.append(
            {
                "name": name,
                "updated": item.get("last_updated"),
                "size": max(sizes) if sizes else None,
                "platforms": sorted(platforms),
            }
        )
    return {
        "tags": tags,
        "page": max(1, page),
        "has_more": bool(data.get("next")),
        "total": data.get("count"),
        "source": "dockerhub",
    }


def _extract_tags(data: Any) -> list[str]:
    if not isinstance(data, dict):
        return []
    tags = data.get("tags")
    if isinstance(tags, list):
        return [str(tag) for tag in tags if tag]
    manifest = data.get("manifest")
    if isinstance(manifest, dict):
        result: list[str] = []
        for value in manifest.values():
            if not isinstance(value, dict):
                continue
            value_tags = value.get("tag")
            if isinstance(value_tags, list):
                result.extend(str(tag) for tag in value_tags if tag)
        return result
    return []


def _natural_key(tag: str) -> tuple[Any, ...]:
    parts = re.split(r"(\d+)", tag.lower())
    return tuple(int(part) if part.isdigit() else part for part in parts)


def _tag_group(tag: str, special: set[str]) -> int:
    lowered = tag.lower()
    if lowered in special:
        return 0
    if VERSION_TAG_RE.match(lowered):
        return 1
    if NOISY_TAG_RE.match(lowered):
        return 3
    return 2


def _sort_tags(tags: list[str]) -> list[str]:
    special = {"latest", "stable", "edge", "main", "master"}
    unique = list(dict.fromkeys(tags))
    groups: dict[int, list[str]] = {0: [], 1: [], 2: [], 3: []}
    for tag in unique:
        groups[_tag_group(tag, special)].append(tag)
    for group in groups.values():
        group.sort(key=_natural_key, reverse=True)
    return groups[0] + groups[1] + groups[2] + groups[3]


async def _generic_tags(
    endpoint: Endpoint, repo: str, auth: Auth | None, client: httpx.AsyncClient
) -> dict[str, Any]:
    registry = RegistryClient(endpoint, repo, auth, client)
    url = f"/v2/{quote(repo, safe='/')}/tags/list?n=500"
    collected: list[str] = []
    pages = 0
    truncated = False
    while url and pages < 12:
        pages += 1
        resp = await registry._request("GET", url)
        if resp.status_code != 200:
            raise_for_status(resp, repo)
        try:
            data = resp.json()
        except ValueError as exc:
            raise RegistryError("仓库 tags 接口返回了非 JSON 数据", 502) from exc
        collected.extend(_extract_tags(data))
        if len(collected) >= MAX_COLLECTED_TAGS:
            collected = collected[:MAX_COLLECTED_TAGS]
            truncated = True
            break
        link = resp.headers.get("link")
        next_url = None
        if link:
            match = re.search(r'<([^>]+)>\s*;\s*rel="?next"?', link)
            if match:
                next_url = urljoin(str(resp.url), match.group(1))
        url = next_url

    ordered = _sort_tags(collected)
    if len(ordered) > MAX_GENERIC_TAGS:
        ordered = ordered[:MAX_GENERIC_TAGS]
        truncated = True
    return {
        "tags": [{"name": tag} for tag in ordered],
        "page": 1,
        "has_more": False,
        "total": len(ordered),
        "source": "registry",
        "truncated": truncated,
    }


async def list_tags(
    endpoint: Endpoint,
    repo: str,
    auth: Auth | None,
    page: int,
    client: httpx.AsyncClient,
) -> dict[str, Any]:
    if endpoint.search == "dockerhub":
        try:
            result = await _dockerhub_tags(endpoint, repo, page, client)
            if result["tags"] or page > 1:
                return result
        except RegistryError as exc:
            if exc.status_code in (401, 403):
                raise
        except Exception:
            pass
    return await _generic_tags(endpoint, repo, auth, client)
