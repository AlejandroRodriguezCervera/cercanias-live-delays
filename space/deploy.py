"""Assemble the Space folder and upload it (run by GitHub Actions).

Needs HF_TOKEN with write access. Usage: python space/deploy.py <owner/space>
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

from huggingface_hub import HfApi

ROOT = Path(__file__).resolve().parent.parent


def main(space_id: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        for name in ("Dockerfile", "start.sh", "README.md", ".streamlit"):
            src = ROOT / "space" / name
            if src.is_dir():
                shutil.copytree(src, out / name)
            else:
                shutil.copy(src, out / name)
        shutil.copy(ROOT / "pyproject.toml", out / "pyproject.toml")
        for folder in ("src", "dashboard"):
            shutil.copytree(
                ROOT / folder, out / folder, ignore=shutil.ignore_patterns("__pycache__")
            )
        api = HfApi()
        api.create_repo(space_id, repo_type="space", space_sdk="docker", exist_ok=True)
        api.upload_folder(
            repo_id=space_id,
            repo_type="space",
            folder_path=str(out),
            delete_patterns=["*"],
            commit_message="Deploy from GitHub",
        )
        print(f"deployed https://huggingface.co/spaces/{space_id}")


if __name__ == "__main__":
    main(sys.argv[1])
