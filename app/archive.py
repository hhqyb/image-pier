from __future__ import annotations

import hashlib
import json
import re
import shutil
import tarfile
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Callable

import httpx

from .registry import Endpoint, ImagePlan, RegistryClient, RegistryError

CHUNK_SIZE = 256 * 1024
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


class PackageError(Exception):
    pass


@dataclass
class PackageResult:
    tar_path: Path
    filename: str
    size: int


ProgressCallback = Callable[[int, int], None]
PhaseCallback = Callable[[str], None]


def _digest_hex(digest: str) -> str:
    return digest.split(":", 1)[1].lower() if ":" in digest else digest.lower()


def _human_http_error(exc: Exception) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return "下载超时，仓库或网络没有响应"
    if isinstance(exc, httpx.ConnectError):
        return "无法连接仓库，请检查地址、网络或代理"
    if isinstance(exc, httpx.HTTPError):
        return f"网络请求失败：{exc.__class__.__name__}"
    return str(exc)


class _ZstdStream:
    def __init__(self):
        try:
            from compression import zstd as zstd_module

            self._impl = zstd_module.ZstdDecompressor()
            self._builtin = True
        except ImportError:
            try:
                import zstandard
            except ImportError as exc:  # pragma: no cover - depends on environment
                raise PackageError(
                    "该镜像使用 zstd 层，需要 Python 3.14+ 或安装 zstandard"
                ) from exc
            self._impl = zstandard.ZstdDecompressor().decompressobj()
            self._builtin = False

    def feed(self, chunk: bytes) -> bytes:
        return self._impl.decompress(chunk)

    def finish(self) -> bytes:
        if self._builtin:
            out = self._impl.decompress(b"")
            if not self._impl.eof:
                raise PackageError("zstd 层数据不完整")
            return out
        out = self._impl.flush()
        if hasattr(self._impl, "eof") and not self._impl.eof:
            raise PackageError("zstd 层数据不完整")
        return out


class _StreamDecoder:
    def __init__(self, kind: str):
        self.kind = kind
        self._gzip: Any = None
        self._zstd: Any = None
        if kind == "gzip":
            self._gzip = zlib.decompressobj(16 + zlib.MAX_WBITS)
        elif kind == "zstd":
            self._zstd = _ZstdStream()

    def feed(self, chunk: bytes) -> bytes:
        if self.kind == "gzip":
            return self._gzip.decompress(chunk)
        if self.kind == "zstd":
            return self._zstd.feed(chunk)
        return chunk

    def finish(self) -> bytes:
        if self.kind == "gzip":
            out = self._gzip.flush()
            if not self._gzip.eof:
                raise PackageError("gzip 层数据不完整")
            return out
        if self.kind == "zstd":
            return self._zstd.finish()
        return b""


def _sniff_kind(first_chunk: bytes, media_type: str) -> str:
    lowered = (media_type or "").lower()
    if first_chunk.startswith(b"\x1f\x8b"):
        return "gzip"
    if first_chunk.startswith(ZSTD_MAGIC):
        return "zstd"
    if "gzip" in lowered:
        return "gzip"
    if "zstd" in lowered:
        return "zstd"
    return "tar"


async def _decompress_layer(
    media_type: str,
    first_chunk: bytes,
    chunks: AsyncIterator[bytes],
    output_path: Path,
    on_bytes: Callable[[int], None],
) -> str:
    decoder = _StreamDecoder(_sniff_kind(first_chunk, media_type))
    diff_hasher = hashlib.sha256()

    with output_path.open("wb") as output:
        data = decoder.feed(first_chunk)
        if data:
            output.write(data)
            diff_hasher.update(data)
        async for chunk in chunks:
            if not chunk:
                continue
            on_bytes(len(chunk))
            data = decoder.feed(chunk)
            if data:
                output.write(data)
                diff_hasher.update(data)
        tail = decoder.finish()
        if tail:
            output.write(tail)
            diff_hasher.update(tail)
    return diff_hasher.hexdigest()


async def _download_config(
    client: RegistryClient,
    descriptor: dict[str, Any],
    progress: ProgressCallback,
    total: int,
    downloaded: int,
) -> tuple[dict[str, Any], str, bytes, int]:
    digest = descriptor["digest"]
    expected = _digest_hex(digest)
    hasher = hashlib.sha256()
    chunks: list[bytes] = []
    received = 0
    try:
        async with client.open_blob(digest) as resp:
            async for chunk in resp.aiter_bytes(CHUNK_SIZE):
                received += len(chunk)
                downloaded += len(chunk)
                if received > 32 * 1024 * 1024:
                    raise PackageError("镜像配置 JSON 过大")
                hasher.update(chunk)
                chunks.append(chunk)
                progress(downloaded, total)
    except RegistryError:
        raise
    except PackageError:
        raise
    except Exception as exc:
        raise PackageError(f"下载镜像配置失败：{_human_http_error(exc)}") from exc

    if hasher.hexdigest() != expected:
        raise PackageError("镜像配置校验失败（digest 不匹配）")
    raw = b"".join(chunks)
    try:
        config = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise PackageError("镜像配置不是合法 JSON") from exc
    if not isinstance(config, dict):
        raise PackageError("镜像配置格式不正确")
    return config, expected, raw, downloaded


def _validate_layers(
    config: dict[str, Any], layers: list[dict[str, Any]]
) -> list[str]:
    rootfs = config.get("rootfs")
    if not isinstance(rootfs, dict):
        raise PackageError("镜像配置缺少 rootfs")
    diff_ids = rootfs.get("diff_ids")
    if not isinstance(diff_ids, list):
        raise PackageError("镜像配置缺少 rootfs.diff_ids")
    if len(diff_ids) != len(layers):
        raise PackageError(
            f"镜像配置与实际层数不一致（配置 {len(diff_ids)} 层，manifest {len(layers)} 层）"
        )
    result: list[str] = []
    for value in diff_ids:
        if not isinstance(value, str) or ":" not in value:
            raise PackageError("镜像配置中的 diffID 不合法")
        result.append(value.split(":", 1)[1].lower())
    return result


def repo_tags_for_load(endpoint: Endpoint, repo: str, tag: str | None) -> list[str]:
    if not tag:
        return []
    if endpoint.host == "docker.io":
        name = repo.removeprefix("library/")
    else:
        name = f"{endpoint.host}/{repo}"
    return [f"{name}:{tag}"]


def archive_filename(endpoint: Endpoint, repo: str, reference: str) -> str:
    if endpoint.host == "docker.io":
        base = f"{repo}_{reference}"
    else:
        base = f"{endpoint.host}_{repo}_{reference}"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._-")
    if not safe:
        safe = "image"
    return safe[:150] + ".tar"


async def build_archive(
    client: RegistryClient,
    plan: ImagePlan,
    workdir: Path,
    endpoint: Endpoint,
    repo: str,
    reference: str,
    tag: str | None,
    progress: ProgressCallback,
    phase: PhaseCallback,
    cancelled: Callable[[], bool] | None = None,
) -> PackageResult:
    workdir.mkdir(parents=True, exist_ok=True)
    total = plan.total_size
    downloaded = 0
    layer_count = len(plan.layers)
    last_emit = 0.0

    def check_cancelled() -> None:
        if cancelled and cancelled():
            raise PackageError("下载已取消")

    def emit(done: int, force: bool = False) -> None:
        nonlocal last_emit
        now = time.monotonic()
        if force or now - last_emit >= 0.2:
            progress(done, total)
            last_emit = now

    check_cancelled()
    phase("downloading")
    config, config_hex, config_raw, downloaded = await _download_config(
        client, plan.config, progress, total, downloaded
    )
    diff_ids = _validate_layers(config, plan.layers)
    emit(downloaded, True)

    config_name = f"{config_hex}.json"
    config_path = workdir / config_name
    config_path.write_bytes(config_raw)

    layer_entries: list[str] = []
    for index, (layer, expected_diff) in enumerate(zip(plan.layers, diff_ids)):
        check_cancelled()
        media_type = str(layer.get("mediaType") or "")
        digest = layer["digest"]
        expected_blob = _digest_hex(digest)
        layer_dir = workdir / f"layer-{index:03d}"
        layer_dir.mkdir(parents=True, exist_ok=True)
        layer_path = layer_dir / "layer.tar"
        blob_hasher = hashlib.sha256()

        async def rest_chunks(iterator: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
            async for chunk in iterator:
                if chunk:
                    blob_hasher.update(chunk)
                yield chunk

        async def consume(resp: httpx.Response) -> str:
            nonlocal downloaded
            iterator = resp.aiter_bytes(CHUNK_SIZE)
            first = b""
            while not first:
                try:
                    first = await anext(iterator)
                except StopAsyncIteration as exc:
                    raise PackageError("下载到空的镜像层") from exc

            blob_hasher.update(first)
            downloaded += len(first)
            emit(downloaded, True)

            def count(size: int) -> None:
                nonlocal downloaded
                downloaded += size
                emit(downloaded)

            return await _decompress_layer(
                media_type, first, rest_chunks(iterator), layer_path, count
            )

        try:
            urls = layer.get("urls")
            if isinstance(urls, list) and urls:
                async with client.open_external(str(urls[0])) as resp:
                    diff_hex = await consume(resp)
            else:
                async with client.open_blob(digest) as resp:
                    diff_hex = await consume(resp)
        except RegistryError:
            raise
        except PackageError:
            raise
        except Exception as exc:
            raise PackageError(f"下载第 {index + 1} 层失败：{_human_http_error(exc)}") from exc

        got_blob = blob_hasher.hexdigest()
        if got_blob != expected_blob:
            raise PackageError(f"第 {index + 1} 层校验失败（digest 不匹配）")
        if diff_hex != expected_diff:
            raise PackageError(f"第 {index + 1} 层校验失败（diffID 与镜像配置不一致）")

        layer_entries.append(f"layer-{index:03d}/layer.tar")
        emit(downloaded, True)

    check_cancelled()
    phase("packaging")
    manifest = [
        {
            "Config": config_name,
            "RepoTags": repo_tags_for_load(endpoint, repo, tag),
            "Layers": layer_entries,
        }
    ]
    manifest_path = workdir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    filename = archive_filename(endpoint, repo, reference)
    tar_path = workdir / filename
    try:
        with tarfile.open(tar_path, "w", format=tarfile.GNU_FORMAT) as tar:
            tar.add(config_path, arcname=config_name)
            for index in range(layer_count):
                arcname = f"layer-{index:03d}/layer.tar"
                tar.add(workdir / f"layer-{index:03d}" / "layer.tar", arcname=arcname)
            tar.add(manifest_path, arcname="manifest.json")
    except OSError as exc:
        raise PackageError(f"打包 tar 失败：{exc}") from exc

    for index in range(layer_count):
        shutil.rmtree(workdir / f"layer-{index:03d}", ignore_errors=True)
    config_path.unlink(missing_ok=True)
    manifest_path.unlink(missing_ok=True)
    phase("ready")
    return PackageResult(tar_path=tar_path, filename=filename, size=tar_path.stat().st_size)
