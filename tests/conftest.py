from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from attn import store

GIT = shutil.which("git")
requires_git = pytest.mark.skipif(GIT is None, reason="git not installed")


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[store.sqlite3.Connection]:
    c = store.connect(tmp_path / "test.db")
    yield c
    c.close()


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd, check=True, capture_output=True,
    )


@pytest.fixture
def make_repo(tmp_path: Path) -> Callable[[str], Path]:
    """Create a git repo with one commit under tmp_path/<name>."""

    def factory(name: str) -> Path:
        repo = tmp_path / name
        repo.mkdir(parents=True)
        _git("init", "-q", cwd=repo)
        _git("commit", "-q", "--allow-empty", "-m", "init", cwd=repo)
        return repo

    return factory


@pytest.fixture
def add_worktree() -> Callable[[Path, Path], Path]:
    def factory(repo: Path, target: Path) -> Path:
        _git("worktree", "add", "-q", "-b", target.name, str(target), cwd=repo)
        return target

    return factory


@pytest.fixture
def make_bare_repo(tmp_path: Path) -> Callable[[str], Path]:
    """Bare repo (<name>.git) seeded with one commit on main."""

    def factory(name: str) -> Path:
        seed = tmp_path / f"{name}-seed"
        seed.mkdir()
        _git("init", "-q", "-b", "main", cwd=seed)
        _git("commit", "-q", "--allow-empty", "-m", "init", cwd=seed)
        bare = tmp_path / f"{name}.git"
        _git("clone", "-q", "--bare", str(seed), str(bare), cwd=tmp_path)
        return bare

    return factory


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch, tmp_path: Path):
    """Never touch the real data dir or the real ~/Documents/Codex during tests."""
    monkeypatch.setenv("ATTN_HOME", str(tmp_path / "attn_home"))
    monkeypatch.setenv("ATTN_PORT", "0")  # never take the real attnd port
    monkeypatch.delenv("ATTN_DB", raising=False)
    from attn import resolver
    scratch = tmp_path / "codex_scratch_root"
    monkeypatch.setattr(resolver, "scratch_root", lambda: resolver.normalize_path(str(scratch)))
    resolver.clear_negative_cache()
