from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

COOKIE_NAME = "image_pier_session"
DEFAULT_ITERATIONS = 260_000
DEFAULT_SESSION_TTL = 7 * 24 * 60 * 60
MIN_SESSION_TTL = 5 * 60
MAX_SESSION_TTL = 30 * 24 * 60 * 60
MAX_LOGIN_FAILURES = 8
LOGIN_WINDOW_SECONDS = 60.0
MAX_USERNAME_LENGTH = 64
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 256

logger = logging.getLogger("uvicorn.error")


class AuthConfigError(Exception):
    pass


def _pbkdf2(password: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def valid_username(value: str) -> bool:
    if not value or len(value) > MAX_USERNAME_LENGTH:
        return False
    return not any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _atomic_write(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass

    fd, temp_name = tempfile.mkstemp(prefix=".auth-", suffix=".tmp", dir=path.parent)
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


@dataclass
class Credential:
    username: str
    salt: bytes
    digest: bytes
    iterations: int
    source: str


class LoginRateLimiter:
    def __init__(
        self,
        max_failures: int = MAX_LOGIN_FAILURES,
        window: float = LOGIN_WINDOW_SECONDS,
    ):
        self.max_failures = max_failures
        self.window = window
        self.failures: dict[str, list[float]] = {}

    def _prune(self, key: str, now: float) -> list[float]:
        cutoff = now - self.window
        recent = [stamp for stamp in self.failures.get(key, []) if stamp > cutoff]
        if recent:
            self.failures[key] = recent
        else:
            self.failures.pop(key, None)
        return recent

    def retry_after(self, key: str) -> int:
        now = time.monotonic()
        recent = self._prune(key, now)
        if len(recent) < self.max_failures:
            return 0
        return max(1, int(recent[0] + self.window - now) + 1)

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        recent = self._prune(key, now)
        recent.append(now)
        self.failures[key] = recent

    def reset(self, key: str) -> None:
        self.failures.pop(key, None)


class AuthManager:
    def __init__(self, state_dir: Path):
        self.state_dir = state_dir
        self._credential: Credential | None = None
        self._error: str | None = None
        self._source = "none"
        self.session_ttl = _env_int(
            "IMAGE_PIER_SESSION_TTL",
            DEFAULT_SESSION_TTL,
            MIN_SESSION_TTL,
            MAX_SESSION_TTL,
        )
        self.cookie_secure = _env_bool("IMAGE_PIER_COOKIE_SECURE", False)
        self.rate_limiter = LoginRateLimiter()
        self.setup_lock = asyncio.Lock()
        self._secret = self._load_or_create_secret()
        self._load_credential()
        self._log_state()

    @property
    def setup_required(self) -> bool:
        return self._credential is None and self._error is None

    @property
    def error(self) -> str | None:
        return self._error

    @property
    def source(self) -> str:
        return self._source

    @property
    def username(self) -> str | None:
        return self._credential.username if self._credential else None

    def _log_state(self) -> None:
        if self._error:
            logger.error("认证配置错误：%s", self._error)
        elif self._source == "env":
            logger.info("认证：已从环境变量加载管理员账号 %s", self.username)
        elif self._source == "file":
            logger.info("认证：已从 state/auth.json 加载管理员账号 %s", self.username)
        else:
            logger.info("认证：尚未初始化，首次访问需要设置管理员账号")

    def _load_or_create_secret(self) -> bytes:
        env_secret = os.environ.get("IMAGE_PIER_SESSION_SECRET")
        if env_secret:
            return hashlib.sha256(env_secret.encode("utf-8")).digest()

        path = self.state_dir / "session-secret"
        try:
            if path.exists():
                value = path.read_text(encoding="utf-8").strip()
                if len(value) == 64:
                    return bytes.fromhex(value)
                logger.warning("session-secret 格式不正确，正在重新生成")

            self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            value = secrets.token_hex(32)
            _atomic_write(path, value + "\n", mode=0o600)
            return bytes.fromhex(value)
        except OSError as exc:
            logger.warning("无法持久化 session secret，改用进程内临时密钥：%s", exc)
            return secrets.token_bytes(32)

    def _load_credential(self) -> None:
        env_password = os.environ.get("IMAGE_PIER_PASSWORD")
        env_username = (os.environ.get("IMAGE_PIER_USERNAME") or "admin").strip() or "admin"

        if env_password:
            if len(env_password) < MIN_PASSWORD_LENGTH:
                self._error = f"IMAGE_PIER_PASSWORD 至少需要 {MIN_PASSWORD_LENGTH} 位"
                self._source = "error"
                return
            if not valid_username(env_username):
                self._error = "IMAGE_PIER_USERNAME 不合法"
                self._source = "error"
                return
            salt = hashlib.sha256(
                b"image-pier-env-salt:" + self._secret + b":" + env_username.encode("utf-8")
            ).digest()[:16]
            self._credential = Credential(
                username=env_username,
                salt=salt,
                digest=_pbkdf2(env_password, salt, DEFAULT_ITERATIONS),
                iterations=DEFAULT_ITERATIONS,
                source="env",
            )
            self._source = "env"
            return

        path = self.state_dir / "auth.json"
        if not path.exists():
            self._source = "none"
            return

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("配置格式不是对象")
            username = str(data.get("username") or "").strip()
            if not valid_username(username):
                raise ValueError("用户名不合法")
            salt = bytes.fromhex(str(data.get("salt") or ""))
            digest = bytes.fromhex(str(data.get("hash") or ""))
            iterations = int(data.get("iterations") or 0)
            if len(salt) < 8:
                raise ValueError("salt 太短")
            if len(digest) != 32:
                raise ValueError("密码哈希长度不正确")
            if iterations < 10_000 or iterations > 5_000_000:
                raise ValueError("PBKDF2 迭代次数不正确")
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            self._credential = Credential(
                username=username,
                salt=salt,
                digest=digest,
                iterations=iterations,
                source="file",
            )
            self._source = "file"
        except Exception as exc:
            self._error = f"state/auth.json 损坏：{exc}。请修复或删除后重启。"
            self._source = "error"

    def _session_version(self) -> str:
        assert self._credential is not None
        material = (
            b"image-pier-session-version:"
            + self._credential.username.encode("utf-8")
            + b":"
            + self._credential.digest
        )
        return hashlib.sha256(material).hexdigest()[:20]

    def verify_credentials(self, username: str, password: str) -> bool:
        credential = self._credential
        if credential is None or self._error:
            return False
        computed = _pbkdf2(password, credential.salt, credential.iterations)
        user_ok = hmac.compare_digest(
            username.encode("utf-8"), credential.username.encode("utf-8")
        )
        password_ok = hmac.compare_digest(computed, credential.digest)
        return bool(user_ok & password_ok)

    def setup(self, username: str, password: str) -> str:
        username = username.strip()
        if self._error:
            raise AuthConfigError(self._error)
        if self._credential is not None:
            raise AuthConfigError("管理员账号已经设置")
        if not valid_username(username):
            raise AuthConfigError(
                f"用户名必须为 1-{MAX_USERNAME_LENGTH} 个字符，且不能包含控制字符"
            )
        if len(password) < MIN_PASSWORD_LENGTH:
            raise AuthConfigError(f"密码至少需要 {MIN_PASSWORD_LENGTH} 位")
        if len(password) > MAX_PASSWORD_LENGTH:
            raise AuthConfigError(f"密码不能超过 {MAX_PASSWORD_LENGTH} 位")

        salt = secrets.token_bytes(16)
        iterations = DEFAULT_ITERATIONS
        digest = _pbkdf2(password, salt, iterations)
        data = {
            "version": 1,
            "username": username,
            "salt": salt.hex(),
            "hash": digest.hex(),
            "iterations": iterations,
            "created_at": int(time.time()),
        }
        try:
            _atomic_write(
                self.state_dir / "auth.json",
                json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                mode=0o600,
            )
        except OSError as exc:
            raise AuthConfigError(f"写入认证配置失败：{exc}") from exc
        self._credential = Credential(
            username=username,
            salt=salt,
            digest=digest,
            iterations=iterations,
            source="file",
        )
        self._error = None
        self._source = "file"
        logger.info("认证：管理员账号 %s 已创建", username)
        return self.create_session(username)

    def create_session(self, username: str) -> str:
        credential = self._credential
        if credential is None or self._error:
            raise AuthConfigError("认证尚未初始化")
        if not hmac.compare_digest(
            username.encode("utf-8"), credential.username.encode("utf-8")
        ):
            raise AuthConfigError("用户名不匹配")

        payload = {
            "u": credential.username,
            "v": self._session_version(),
            "exp": int(time.time()) + self.session_ttl,
        }
        encoded = _b64encode(
            json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        )
        signature = _b64encode(
            hmac.new(self._secret, encoded.encode("ascii"), hashlib.sha256).digest()
        )
        return f"{encoded}.{signature}"

    def verify_session(self, token: str | None) -> str | None:
        credential = self._credential
        if not token or credential is None or self._error:
            return None
        if len(token) > 4096:
            return None
        try:
            encoded, signature = token.split(".", 1)
            expected = _b64encode(
                hmac.new(self._secret, encoded.encode("ascii"), hashlib.sha256).digest()
            )
            if not hmac.compare_digest(signature, expected):
                return None
            payload: Any = json.loads(_b64decode(encoded))
            if not isinstance(payload, dict):
                return None
            if payload.get("u") != credential.username:
                return None
            if payload.get("v") != self._session_version():
                return None
            expires = payload.get("exp")
            if not isinstance(expires, int) or expires < int(time.time()):
                return None
            return credential.username
        except Exception:
            return None

    def set_cookie(self, response: Any, token: str) -> None:
        response.set_cookie(
            COOKIE_NAME,
            token,
            max_age=self.session_ttl,
            httponly=True,
            samesite="lax",
            secure=self.cookie_secure,
            path="/",
        )

    def clear_cookie(self, response: Any) -> None:
        response.delete_cookie(COOKIE_NAME, path="/")
