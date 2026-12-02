from __future__ import annotations

import ipaddress
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx

USER_AGENT = "image-pier/0.1"
SUPPORTED_PROXY_SCHEMES = {"http", "https", "socks5", "socks5h"}
DEFAULT_TIMEOUT = httpx.Timeout(connect=20.0, read=180.0, write=60.0, pool=30.0)


class ProxyConfigError(Exception):
    pass


@dataclass
class ProxySettings:
    proxy_url: str | None
    no_proxy: str = ""
    source: str = "none"
    error: str | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.proxy_url and not self.error)

    def public(self) -> dict[str, object]:
        return {
            "proxy_url": self.proxy_url or "",
            "no_proxy": self.no_proxy or "",
            "source": self.source,
            "error": self.error,
            "enabled": self.enabled,
        }


def default_state_dir() -> Path:
    override = os.environ.get("IMAGE_PIER_STATE_DIR")
    if override:
        return Path(override).expanduser().resolve()
    return Path(__file__).resolve().parent.parent / "state"


def _env_first(*names: str) -> str | None:
    for name in names:
        value = os.environ.get(name)
        if value and value.strip():
            return value.strip()
    return None


def _env_proxy() -> str | None:
    return _env_first("IMAGE_PIER_PROXY", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy")


def _env_no_proxy() -> str:
    return _env_first("IMAGE_PIER_NO_PROXY", "NO_PROXY", "no_proxy") or ""


def mask_proxy_url(value: str | None) -> str:
    if not value:
        return ""
    try:
        parts = urlsplit(value)
        if parts.username is None and parts.password is None:
            return value
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://***:***@{host}{port}"
    except ValueError:
        return "***"


def normalize_proxy_url(value: str | None) -> str | None:
    raw = (value or "").strip()
    if not raw:
        return None
    if len(raw) > 2000:
        raise ProxyConfigError("代理地址太长")
    if "://" not in raw:
        raw = "http://" + raw
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError as exc:
        raise ProxyConfigError("代理地址格式不正确") from exc
    if parts.scheme.lower() not in SUPPORTED_PROXY_SCHEMES:
        raise ProxyConfigError("代理只支持 http、https、socks5、socks5h")
    if not parts.hostname:
        raise ProxyConfigError("代理地址缺少主机名")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ProxyConfigError("代理地址只填协议、主机和端口，不要带路径")
    _ = port
    return raw


def load_proxy_settings(state_dir: Path | None = None) -> ProxySettings:
    directory = state_dir or default_state_dir()
    path = directory / "settings.json"
    env_proxy = _env_proxy()
    env_no_proxy = _env_no_proxy()

    def from_env(error: str | None = None) -> ProxySettings:
        if not env_proxy:
            return ProxySettings(None, env_no_proxy, "none", error)
        try:
            return ProxySettings(normalize_proxy_url(env_proxy), env_no_proxy, "env", error)
        except ProxyConfigError as exc:
            return ProxySettings(env_proxy, env_no_proxy, "env", str(exc))

    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("配置格式不是对象")
        except Exception as exc:
            return from_env(f"settings.json 解析失败，已回退到环境变量：{exc}")

        raw_proxy = data["proxy_url"] if "proxy_url" in data else env_proxy
        no_proxy = str(data.get("no_proxy", env_no_proxy) or "")
        try:
            proxy_url = normalize_proxy_url(str(raw_proxy) if raw_proxy is not None else None)
            error = None
        except ProxyConfigError as exc:
            proxy_url = str(raw_proxy) if raw_proxy else None
            error = str(exc)
        return ProxySettings(proxy_url, no_proxy, "file", error)

    return from_env()


def save_proxy_settings(state_dir: Path, proxy_url: str | None, no_proxy: str) -> None:
    directory = state_dir
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    path = directory / "settings.json"
    data = {"proxy_url": proxy_url or "", "no_proxy": no_proxy or ""}
    try:
        fd, temp_name = tempfile.mkstemp(prefix=".settings-", suffix=".json", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.chmod(temp_name, 0o600)
            os.replace(temp_name, path)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
        os.chmod(path, 0o600)
    except OSError as exc:
        raise ProxyConfigError(f"写入代理配置失败：{exc}") from exc


class NoProxyMatcher:
    def __init__(self, rules: str = ""):
        self.bypass_all = False
        self.networks: list[
            tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, int | None]
        ] = [
            (ipaddress.ip_network("127.0.0.0/8"), None),
            (ipaddress.ip_network("::1/128"), None),
        ]
        self.domains: list[tuple[str, int | None]] = [("localhost", None)]

        for raw in (rules or "").split(","):
            rule = raw.strip().lower()
            if not rule:
                continue
            if rule == "*":
                self.bypass_all = True
                continue
            if "://" in rule:
                rule = urlsplit(rule).netloc
            rule = rule.removeprefix("*.").lstrip(".")
            host, port = self._split_host_port(rule)
            if not host:
                continue
            if "/" in host:
                try:
                    self.networks.append((ipaddress.ip_network(host, strict=False), port))
                except ValueError:
                    continue
                continue
            try:
                self.networks.append((ipaddress.ip_network(ipaddress.ip_address(host)), port))
            except ValueError:
                self.domains.append((host.rstrip("."), port))

    @staticmethod
    def _split_host_port(rule: str) -> tuple[str, int | None]:
        if rule.startswith("["):
            end = rule.find("]")
            if end < 0:
                return "", None
            host = rule[1:end]
            rest = rule[end + 1 :]
            if rest.startswith(":") and rest[1:].isdigit():
                return host, int(rest[1:])
            return host, None
        if rule.count(":") == 1:
            host, port_text = rule.rsplit(":", 1)
            if port_text.isdigit():
                return host, int(port_text)
        return rule, None

    def should_bypass_url(self, url: httpx.URL) -> bool:
        if self.bypass_all:
            return True
        host = (url.host or "").lower().rstrip(".")
        if not host:
            return False
        port = url.port or (443 if url.scheme.lower() == "https" else 80)
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None:
            return any(
                address in network and (rule_port is None or rule_port == port)
                for network, rule_port in self.networks
            )

        for domain, rule_port in self.domains:
            if rule_port is not None and rule_port != port:
                continue
            if host == domain or host.endswith("." + domain):
                return True
        return False

    def should_bypass(self, url: str) -> bool:
        return self.should_bypass_url(httpx.URL(url))


class RoutingTransport(httpx.AsyncBaseTransport):
    def __init__(self, settings: ProxySettings):
        self._matcher = NoProxyMatcher(settings.no_proxy)
        self._direct = httpx.AsyncHTTPTransport(trust_env=False, retries=0)
        self._proxied = None
        if settings.proxy_url:
            try:
                self._proxied = httpx.AsyncHTTPTransport(
                    proxy=settings.proxy_url,
                    trust_env=False,
                    retries=0,
                )
            except Exception as exc:
                raise ProxyConfigError(f"代理配置不可用：{exc}") from exc

    def is_proxied(self, url: str) -> bool:
        return bool(self._proxied and not self._matcher.should_bypass(url))

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        transport = self._direct
        if self._proxied is not None and not self._matcher.should_bypass_url(request.url):
            transport = self._proxied
        return await transport.handle_async_request(request)

    async def aclose(self) -> None:
        await self._direct.aclose()
        if self._proxied is not None:
            await self._proxied.aclose()


def create_http_client(
    settings: ProxySettings,
    timeout: httpx.Timeout | None = None,
) -> httpx.AsyncClient:
    try:
        transport = RoutingTransport(settings)
    except ProxyConfigError:
        raise
    except Exception as exc:
        raise ProxyConfigError(f"初始化代理失败：{exc}") from exc
    return httpx.AsyncClient(
        transport=transport,
        timeout=timeout or DEFAULT_TIMEOUT,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
        trust_env=False,
    )


def proxy_error_message(exc: Exception) -> str:
    if isinstance(exc, httpx.ProxyError):
        return "代理连接失败，检查代理地址、端口和认证信息"
    if isinstance(exc, httpx.TimeoutException):
        return "连接超时，代理或目标地址没有响应"
    if isinstance(exc, httpx.ConnectError):
        return "无法连接代理或目标地址"
    if isinstance(exc, httpx.HTTPError):
        return f"网络连接失败（{exc.__class__.__name__}）"
    return f"连接失败（{exc.__class__.__name__}）"
