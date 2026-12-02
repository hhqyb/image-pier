from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import urlsplit

import httpx

from .registry import (
    Endpoint,
    ImagePlan,
    RegistryClient,
    RegistryError,
    normalize_repo,
    resolve_endpoint,
)

logger = logging.getLogger("uvicorn.error")
MAX_RULES = 32

PRESETS = [
    {
        "registry": "docker.io",
        "label": "DaoCloud",
        "mirror": "https://docker.m.daocloud.io",
        "note": "国内常用 Docker Hub 加速源",
    },
    {
        "registry": "docker.io",
        "label": "1ms.run",
        "mirror": "https://docker.1ms.run",
        "note": "第三方 Docker Hub 加速源",
    },
    {
        "registry": "docker.io",
        "label": "rat.dev",
        "mirror": "https://hub.rat.dev",
        "note": "第三方 Docker Hub 加速源",
    },
    {
        "registry": "docker.io",
        "label": "1Panel",
        "mirror": "https://docker.1panel.live",
        "note": "仅中国大陆网络可用",
    },
    {
        "registry": "ghcr.io",
        "label": "NJU",
        "mirror": "https://ghcr.nju.edu.cn",
        "note": "南京大学 GitHub Container Registry 镜像",
    },
    {
        "registry": "quay.io",
        "label": "NJU",
        "mirror": "https://quay.nju.edu.cn",
        "note": "南京大学 Quay 镜像",
    },
]

TEST_IMAGES = {
    "docker.io": ("library/alpine", "latest"),
    "ghcr.io": ("astral-sh/uv", "latest"),
    "quay.io": ("prometheus/busybox", "latest"),
    "gcr.io": ("distroless/base", "latest"),
    "mcr.microsoft.com": ("dotnet/runtime", "8.0"),
    "registry.k8s.io": ("pause", "3.10"),
    "public.ecr.aws": ("amazonlinux/amazonlinux", "latest"),
}


class AcceleratorConfigError(Exception):
    pass


@dataclass
class AcceleratorRule:
    registry: str
    mirror: str


@dataclass
class AcceleratorSettings:
    enabled: bool = False
    rules: list[AcceleratorRule] = field(default_factory=list)
    source: str = "none"
    error: str | None = None

    def mirror_for(self, registry_host: str) -> AcceleratorRule | None:
        if not self.enabled:
            return None
        for rule in self.rules:
            if rule.registry == registry_host:
                return rule
        return None

    def public(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "rules": [
                {"registry": rule.registry, "mirror": rule.mirror} for rule in self.rules
            ],
            "source": self.source,
            "error": self.error,
            "presets": PRESETS,
        }


def normalize_registry_host(value: str) -> str:
    raw = (value or "").strip()
    if not raw:
        raise AcceleratorConfigError("仓库地址不能为空")
    try:
        return resolve_endpoint(raw).host
    except ValueError as exc:
        raise AcceleratorConfigError(f"仓库地址不合法：{raw}") from exc


def normalize_mirror_url(value: str) -> str:
    raw = (value or "").strip()
    if not raw:
        raise AcceleratorConfigError("加速地址不能为空")
    if len(raw) > 1000:
        raise AcceleratorConfigError("加速地址太长")
    if "://" not in raw:
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError as exc:
        raise AcceleratorConfigError("加速地址格式不正确") from exc
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise AcceleratorConfigError("加速源只支持 http/https")
    if not parts.hostname:
        raise AcceleratorConfigError("加速地址缺少主机名")
    if parts.username or parts.password:
        raise AcceleratorConfigError("加速地址不要带用户名密码")
    if parts.query or parts.fragment:
        raise AcceleratorConfigError("加速地址不要带查询参数")
    path = parts.path.rstrip("/")
    if path.endswith("/v2"):
        raise AcceleratorConfigError("加速地址填根地址，不要带 /v2")
    netloc = parts.netloc.lower()
    _ = port
    return f"{scheme}://{netloc}{path}"


def _validate_rules(raw_rules: list[Any]) -> list[AcceleratorRule]:
    if not isinstance(raw_rules, list):
        raise AcceleratorConfigError("rules 必须是数组")
    if len(raw_rules) > MAX_RULES:
        raise AcceleratorConfigError(f"最多支持 {MAX_RULES} 条加速规则")
    rules: list[AcceleratorRule] = []
    seen: set[str] = set()
    for item in raw_rules:
        if isinstance(item, AcceleratorRule):
            registry_value = item.registry
            mirror_value = item.mirror
        elif isinstance(item, dict):
            registry_value = str(item.get("registry") or "")
            mirror_value = str(item.get("mirror") or "")
        else:
            raise AcceleratorConfigError("规则格式不正确")
        registry = normalize_registry_host(registry_value)
        mirror = normalize_mirror_url(mirror_value)
        if registry in seen:
            raise AcceleratorConfigError(f"{registry} 配置了多条加速规则")
        seen.add(registry)
        rules.append(AcceleratorRule(registry, mirror))
    return rules


def _atomic_write(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    fd, temp_name = tempfile.mkstemp(prefix=".accelerator-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_name, mode)
        os.replace(temp_name, path)
        os.chmod(path, mode)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def load_accelerator_settings(state_dir: Path) -> AcceleratorSettings:
    path = state_dir / "accelerator.json"
    if not path.exists():
        return AcceleratorSettings()

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("配置格式不是对象")
        enabled = bool(data.get("enabled"))
        rules = _validate_rules(data.get("rules") or [])
    except Exception as exc:
        logger.warning("镜像加速配置损坏，已禁用：%s", exc)
        return AcceleratorSettings(
            enabled=False,
            rules=[],
            source="error",
            error=f"state/accelerator.json 损坏：{exc}",
        )

    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return AcceleratorSettings(enabled, rules, "file")


def save_accelerator_settings(
    state_dir: Path, enabled: bool, raw_rules: list[Any]
) -> AcceleratorSettings:
    rules = _validate_rules(raw_rules)
    data = {
        "version": 1,
        "enabled": bool(enabled),
        "rules": [{"registry": rule.registry, "mirror": rule.mirror} for rule in rules],
    }
    try:
        _atomic_write(
            state_dir / "accelerator.json",
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            mode=0o600,
        )
    except OSError as exc:
        raise AcceleratorConfigError(f"写入加速配置失败：{exc}") from exc
    return AcceleratorSettings(bool(enabled), rules, "file")


def mirror_endpoint_for(
    origin: Endpoint, settings: AcceleratorSettings
) -> Endpoint | None:
    rule = settings.mirror_for(origin.host)
    if rule is None:
        return None
    netloc = urlsplit(rule.mirror).netloc or rule.mirror
    return Endpoint(
        host=origin.host,
        registry_url=rule.mirror,
        search=None,
        label=netloc,
        preset=False,
    )


async def test_accelerator_rule(
    http: httpx.AsyncClient, registry: str, mirror: str
) -> dict[str, Any]:
    registry_host = normalize_registry_host(registry)
    mirror_url = normalize_mirror_url(mirror)
    mirror_endpoint = Endpoint(registry_host, mirror_url, None, registry_host, False)
    started = time.monotonic()
    sample = TEST_IMAGES.get(registry_host)

    if sample is None:
        url = mirror_url.rstrip("/") + "/v2/"
        response = await http.get(url, timeout=20)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if response.status_code not in (200, 401):
            raise RegistryError(
                f"加速源返回 HTTP {response.status_code}，不像是可用的 Registry",
                502,
            )
        return {
            "ok": True,
            "elapsed_ms": elapsed_ms,
            "message": f"加速源可达（HTTP {response.status_code}）",
        }

    repo, tag = sample
    origin = resolve_endpoint(registry_host)
    repo = normalize_repo(origin, repo)
    client = RegistryClient(mirror_endpoint, repo, None, http)
    plan = await client.resolve(tag, "linux/amd64")
    elapsed_ms = int((time.monotonic() - started) * 1000)
    return {
        "ok": True,
        "elapsed_ms": elapsed_ms,
        "message": f"解析成功：{repo}:{tag}（{len(plan.layers)} 层）",
        "platforms": plan.platforms,
    }


class AcceleratedRegistryClient:
    def __init__(self, clients: list[RegistryClient]):
        if not clients:
            raise ValueError("至少需要一个 Registry 客户端")
        self.clients = clients
        self.active_index = 0
        self.used_mirror = False
        self.fallback_used = False

    async def resolve(self, reference: str, platform: str = "linux/amd64") -> ImagePlan:
        errors: list[Exception] = []
        for index, client in enumerate(self.clients):
            try:
                plan = await client.resolve(reference, platform)
                self.active_index = index
                self.used_mirror = index == 0
                self.fallback_used = index > 0
                if index > 0:
                    logger.info("加速源解析失败，已回源到原仓库")
                return plan
            except (RegistryError, httpx.HTTPError) as exc:
                errors.append(exc)
                logger.debug("加速源节点 %s 解析失败：%s", index, exc)
        last = errors[-1]
        if isinstance(last, RegistryError):
            raise last
        raise RegistryError("加速源和原仓库都连接失败", 502)

    @asynccontextmanager
    async def open_blob(self, digest: str) -> AsyncIterator[httpx.Response]:
        order = [self.active_index] + [
            index for index in range(len(self.clients)) if index != self.active_index
        ]
        last_error: Exception | None = None
        for index in order:
            context = self.clients[index].open_blob(digest)
            try:
                response = await context.__aenter__()
            except (RegistryError, httpx.HTTPError) as exc:
                last_error = exc
                continue
            try:
                if index != self.active_index:
                    self.fallback_used = True
                if index == 0:
                    self.used_mirror = True
                yield response
            finally:
                await context.__aexit__(None, None, None)
            return

        if isinstance(last_error, RegistryError):
            raise last_error
        raise RegistryError("所有下载源都连接失败", 502)

    @asynccontextmanager
    async def open_external(self, url: str) -> AsyncIterator[httpx.Response]:
        async with self.clients[self.active_index].open_external(url) as response:
            yield response
