from __future__ import annotations

import asyncio
import secrets
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .accelerator import AcceleratedRegistryClient
from .archive import PackageError, build_archive
from .proxy import proxy_error_message
from .registry import Auth, Endpoint, RegistryClient, RegistryError

ACTIVE_STATUSES = {"queued", "resolving", "downloading", "packaging"}


class JobLimitError(Exception):
    pass


class JobNotFoundError(Exception):
    pass


@dataclass
class Job:
    id: str
    endpoint: Endpoint
    repo: str
    reference: str
    tag: str | None
    platform: str
    display: str
    mirror: Endpoint | None = None
    auth: Auth | None = None
    mirror_used: bool = False
    fallback_used: bool = False
    status: str = "queued"
    downloaded: int = 0
    total: int = 0
    layers_total: int = 0
    error: str | None = None
    filename: str | None = None
    size: int | None = None
    tar_path: Path | None = None
    workdir: Path | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    cancelled: bool = False
    task: asyncio.Task[Any] | None = field(default=None, repr=False)

    def percent(self) -> int | None:
        if self.status == "ready":
            return 100
        if self.total <= 0:
            return None
        if self.status not in ("downloading", "packaging"):
            return None
        return max(0, min(100, int(self.downloaded * 100 / self.total)))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status,
            "display": self.display,
            "platform": self.platform,
            "accelerator": self.mirror.label if self.mirror else None,
            "accelerator_used": self.mirror_used,
            "accelerator_fallback": self.fallback_used,
            "downloaded": self.downloaded,
            "total": self.total,
            "percent": self.percent(),
            "layers_total": self.layers_total,
            "filename": self.filename,
            "size": self.size,
            "error": self.error,
            "download_url": (
                f"/api/downloads/{self.id}/file" if self.status == "ready" else None
            ),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class JobManager:
    def __init__(
        self,
        http: httpx.AsyncClient,
        max_active: int = 4,
        retention_seconds: int = 2 * 60 * 60,
    ):
        self.http = http
        self.max_active = max_active
        self.retention_seconds = retention_seconds
        self.jobs: dict[str, Job] = {}

    def _cleanup_files(self, job: Job) -> None:
        if job.workdir:
            shutil.rmtree(job.workdir, ignore_errors=True)
        job.workdir = None
        job.tar_path = None
        if job.status == "ready":
            job.status = "expired"

    def _prune(self) -> None:
        now = time.time()
        for job in list(self.jobs.values()):
            if job.status in ACTIVE_STATUSES:
                continue
            if now - job.updated_at <= self.retention_seconds:
                continue
            self._cleanup_files(job)
            self.jobs.pop(job.id, None)

    def _active_count(self) -> int:
        return sum(1 for job in self.jobs.values() if job.status in ACTIVE_STATUSES)

    def active_count(self) -> int:
        return self._active_count()

    async def create(
        self,
        endpoint: Endpoint,
        repo: str,
        reference: str,
        tag: str | None,
        platform: str,
        display: str,
        auth: Auth | None,
        mirror: Endpoint | None = None,
    ) -> Job:
        self._prune()
        if self._active_count() >= self.max_active:
            raise JobLimitError("同时进行的下载任务太多，等前面的完成再试")
        job = Job(
            id=secrets.token_urlsafe(16),
            endpoint=endpoint,
            repo=repo,
            reference=reference,
            tag=tag,
            platform=platform,
            display=display,
            mirror=mirror,
            auth=auth,
        )
        self.jobs[job.id] = job
        job.task = asyncio.create_task(self._run(job))
        return job

    async def _run(self, job: Job) -> None:
        clients: list[RegistryClient] = []
        if job.mirror:
            clients.append(RegistryClient(job.mirror, job.repo, None, self.http))
        clients.append(RegistryClient(job.endpoint, job.repo, job.auth, self.http))
        accelerated = len(clients) > 1
        client: Any = AcceleratedRegistryClient(clients) if accelerated else clients[0]

        try:
            job.status = "resolving"
            job.updated_at = time.time()
            plan = await client.resolve(job.reference, job.platform)
            if accelerated:
                job.mirror_used = client.used_mirror
                job.fallback_used = client.fallback_used
            job.total = plan.total_size
            job.layers_total = len(plan.layers)
            job.status = "downloading"
            job.updated_at = time.time()

            workdir = Path(tempfile.mkdtemp(prefix="image-pier-"))
            job.workdir = workdir

            def progress(downloaded: int, total: int) -> None:
                job.downloaded = downloaded
                if total > 0:
                    job.total = total
                job.updated_at = time.time()

            def phase(value: str) -> None:
                if value in ("downloading", "packaging"):
                    job.status = value
                job.updated_at = time.time()

            result = await build_archive(
                client=client,
                plan=plan,
                workdir=workdir,
                endpoint=job.endpoint,
                repo=job.repo,
                reference=job.reference,
                tag=job.tag,
                progress=progress,
                phase=phase,
                cancelled=lambda: job.cancelled,
            )
            if accelerated:
                job.mirror_used = client.used_mirror
                job.fallback_used = client.fallback_used
            job.tar_path = result.tar_path
            job.filename = result.filename
            job.size = result.size
            job.downloaded = max(job.downloaded, job.total)
            job.status = "ready"
        except RegistryError as exc:
            job.error = exc.message
            job.status = "error"
        except PackageError as exc:
            job.error = str(exc)
            job.status = "error"
        except asyncio.CancelledError:
            job.status = "cancelled"
            raise
        except httpx.HTTPError as exc:
            job.error = proxy_error_message(exc)
            job.status = "error"
        except Exception as exc:
            job.error = f"下载失败：{exc}"
            job.status = "error"
        finally:
            job.auth = None
            job.updated_at = time.time()
            if job.status in ("error", "cancelled"):
                self._cleanup_files(job)

    def get(self, job_id: str) -> Job:
        job = self.jobs.get(job_id)
        if not job:
            raise JobNotFoundError("下载任务不存在或已过期")
        return job

    def get_file(self, job_id: str) -> Job:
        job = self.get(job_id)
        if job.status != "ready" or not job.tar_path or not job.tar_path.exists():
            raise JobNotFoundError("文件还没准备好或已经过期")
        return job

    async def cancel(self, job_id: str) -> Job:
        job = self.get(job_id)
        if job.status in ACTIVE_STATUSES:
            job.cancelled = True
            if job.task:
                job.task.cancel()
        return job

    async def shutdown(self) -> None:
        tasks = [job.task for job in self.jobs.values() if job.task and not job.task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for job in self.jobs.values():
            self._cleanup_files(job)
