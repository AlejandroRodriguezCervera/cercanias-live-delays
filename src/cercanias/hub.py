"""Publish and fetch the collected data as a Hugging Face dataset.

The scheduled GitHub Actions collector pushes each run's Parquet files to a
public dataset repo, so the history keeps growing without storing data in git
and anyone can reproduce the analysis with ``cercanias pull``.
"""

from __future__ import annotations

import logging
import os

from .config import Settings

log = logging.getLogger(__name__)

PATTERNS = ["bronze/**/*.parquet", "static/**/*.parquet"]


def _repo_id(repo_id: str | None) -> str:
    repo_id = repo_id or os.environ.get("CERCANIAS_HF_DATASET")
    if not repo_id:
        raise ValueError("set --repo or CERCANIAS_HF_DATASET, e.g. user/cercanias-gtfs-rt")
    return repo_id


def push(settings: Settings, repo_id: str | None = None, message: str | None = None) -> str:
    from huggingface_hub import HfApi

    repo_id = _repo_id(repo_id)
    api = HfApi()
    api.create_repo(repo_id, repo_type="dataset", exist_ok=True)
    commit = api.upload_folder(
        repo_id=repo_id,
        repo_type="dataset",
        folder_path=str(settings.data_dir),
        allow_patterns=PATTERNS,
        commit_message=message or "Add GTFS-RT snapshots",
    )
    log.info("pushed to %s: %s", repo_id, commit)
    return str(commit)


def pull(settings: Settings, repo_id: str | None = None, since: str | None = None) -> None:
    """Download the dataset into ``data/``. ``since`` (YYYY-MM-DD) limits bronze days."""
    from huggingface_hub import snapshot_download

    patterns = ["static/**"]
    if since:
        from datetime import date, timedelta

        start = date.fromisoformat(since)
        days = (date.today() - start).days + 1
        for i in range(max(days, 0)):
            patterns.append(f"bronze/*/date={start + timedelta(days=i)}/*")
    else:
        patterns.append("bronze/**")
    snapshot_download(
        repo_id=_repo_id(repo_id),
        repo_type="dataset",
        local_dir=str(settings.data_dir),
        allow_patterns=patterns,
    )
