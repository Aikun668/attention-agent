"""Map a working directory to a project (技术方案第 4 节 resolver.py, 6.7).

Order of precedence for a cwd:
  1. manual mapping on the path or any parent (longest prefix wins)
  2. cached path_map entry (git / dir / scratch), so git runs once per path
  3. directory missing -> scratch if under ~/Documents/Codex, else unresolved
  4. git repo -> main repository root (linked worktrees map back to it)
  5. not a repo: under ~/Documents/Codex -> the shared scratch project,
     otherwise the directory itself is the project (method=dir)

When git itself fails (missing, timeout, refused) nothing is cached and the path
is skipped for GIT_FAILURE_TTL_S; callers may instead ask for a dir fallback.
"""
from __future__ import annotations

import logging
import ntpath
import os
import sqlite3
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Literal

from attn import store

log = logging.getLogger(__name__)

GIT_TIMEOUT_S = 10
GIT_FAILURE_TTL_S = 600
_UNC_PREFIXES = ("\\\\?\\UNC\\", "\\\\.\\UNC\\")
_DEVICE_PREFIXES = ("\\\\?\\", "\\\\.\\")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# git prints these (in English, see _git_env) when the path is simply not a work tree
_NOT_A_REPO = ("not a git repository", "must be run in a work tree")

GitFailurePolicy = Literal["skip", "dir"]


class GitError(RuntimeError):
    """git could not answer (missing, timed out, refused); the result must not be cached."""


@dataclass(frozen=True)
class Resolution:
    project_id: int | None
    method: str | None  # git | dir | manual | scratch
    root: str | None  # normalized project root, manual mapping path, or scratch root
    git_failed: bool = False  # dir fallback used because git could not answer

    @property
    def unresolved(self) -> bool:
        return self.project_id is None


UNRESOLVED = Resolution(None, None, None)


# ---------------------------------------------------------------- paths

def _strip_prefix(p: str) -> str:
    for prefix in _UNC_PREFIXES:
        if p[:len(prefix)].upper() == prefix:
            return "\\\\" + p[len(prefix):]
    for prefix in _DEVICE_PREFIXES:
        if p.startswith(prefix):
            return p[len(prefix):]
    return p


def clean_path(raw: str) -> str:
    """Absolute Windows path with \\\\?\\ / \\\\.\\ prefixes stripped, backslashes,
    . and .. collapsed, no trailing separator (except a drive root). Case preserved.
    Relative or drive-relative input returns "".
    """
    p = _strip_prefix((raw or "").strip().replace("/", "\\"))
    drive, rest = ntpath.splitdrive(p)
    is_letter_drive = len(drive) == 2 and drive[1] == ":"
    if not drive or (is_letter_drive and not rest.startswith("\\")):
        return ""
    p = ntpath.normpath(p)
    return p if is_letter_drive and p == drive + "\\" else p.rstrip("\\")


def normalize_path(raw: str) -> str:
    """Canonical key for a Windows path: clean_path + lower case."""
    return clean_path(raw).lower()


def is_within(path: str, parent: str) -> bool:
    """True if normalized `path` equals `parent` or lies below it."""
    return path == parent or path.startswith(parent.rstrip("\\") + "\\")


def scratch_root() -> str:
    """Normalized ~/Documents/Codex, where Codex Desktop puts no-project chats."""
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    return normalize_path(ntpath.join(home, "Documents", "Codex"))


def _is_scratch_path(norm: str) -> bool:
    root = scratch_root()
    return bool(root) and norm != root and is_within(norm, root)


# ---------------------------------------------------------------- git

def _git_env() -> dict[str, str]:
    """Process env without GIT_* (a stray GIT_DIR would answer for the wrong repo)."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(LC_ALL="C", LANGUAGE="C")
    return env


def _repo_root_from(common_dir: str, toplevel: str | None) -> str | None:
    """Pick the project root from git's --git-common-dir and --show-toplevel output.

    - <repo>/.git                -> <repo>        (normal repo, linked worktrees)
    - <x>/.git/modules/<name>    -> toplevel      (submodule: its own work tree)
    - anything else (bare repo)  -> common dir    (all worktrees of a bare repo)
    """
    common = clean_path(common_dir)
    if not common:
        return None
    if ntpath.basename(common).lower() == ".git":
        return ntpath.dirname(common)
    parts = common.lower().split("\\")
    if ".git" in parts and "modules" in parts[parts.index(".git"):]:
        return clean_path(toplevel) if toplevel else None
    return common


def git_repo_root(path: str) -> str | None:
    """Main repository root for `path`, or None if not inside a git work tree.

    Raises GitError when git itself fails, so the caller can retry later.
    """
    cmd = ["git", "-C", path, "rev-parse", "--path-format=absolute",
           "--git-common-dir", "--show-toplevel"]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=GIT_TIMEOUT_S,
                                creationflags=_NO_WINDOW, env=_git_env())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitError(type(exc).__name__) from exc
    if result.returncode != 0:
        if any(msg in result.stderr.lower() for msg in _NOT_A_REPO):
            return None
        raise GitError(f"git exited {result.returncode}")
    lines = [ln.strip() for ln in result.stdout.splitlines() if ln.strip()]
    if not lines:
        return None
    return _repo_root_from(lines[0], lines[1] if len(lines) > 1 else None)


# ---------------------------------------------------------------- negative cache

def _monotonic() -> float:
    return time.monotonic()


_failed_at: dict[str, float] = {}
_failed_lock = threading.Lock()


def _recently_failed(norm: str) -> bool:
    with _failed_lock:
        ts = _failed_at.get(norm)
        if ts is None:
            return False
        if _monotonic() - ts < GIT_FAILURE_TTL_S:
            return True
        del _failed_at[norm]
        return False


def _remember_failure(norm: str) -> None:
    with _failed_lock:
        _failed_at[norm] = _monotonic()


def clear_negative_cache() -> None:
    with _failed_lock:
        _failed_at.clear()


# ---------------------------------------------------------------- resolver

class Resolver:
    """Holds only the connection: manual mappings are re-read from the database on
    each call, so assignments made by another process apply at once."""

    def __init__(self, conn: sqlite3.Connection, default_source: str = "discovered") -> None:
        self._conn = conn
        self._default_source = default_source

    def resolve(self, cwd: str, source: str | None = None,
                git_failure: GitFailurePolicy = "skip") -> Resolution:
        """Project for `cwd`.

        git_failure="skip": if git cannot answer, return unresolved (retry after TTL).
        git_failure="dir":  fall back to a dir project without caching the mapping
                            (used by the importer, so the project exists as imported).
        """
        norm = normalize_path(cwd)
        if not norm:
            return UNRESOLVED
        src = source or self._default_source
        manual = self._manual_match(norm)
        if manual is not None:
            return Resolution(manual.project_id, "manual", manual.path)
        cached = self._cached(norm)
        if cached is not None:
            return cached
        if not os.path.isdir(norm):
            return self._scratch(norm, src) if _is_scratch_path(norm) else UNRESOLVED
        return self._discover(cwd, norm, src, git_failure)

    def assign(self, path: str, project_id: int) -> None:
        """Manually map a path (and everything below it) to a project."""
        if store.get_project(self._conn, project_id) is None:
            raise ValueError(f"project {project_id} does not exist")
        norm = normalize_path(path)
        if not norm:
            raise ValueError("manual mapping needs an absolute path")
        store.set_path_map(self._conn, norm, project_id, "manual")

    def _manual_match(self, norm: str) -> store.PathMapping | None:
        hits = [m for m in store.manual_mappings(self._conn) if is_within(norm, m.path)]
        return max(hits, key=lambda m: len(m.path)) if hits else None

    def _cached(self, norm: str) -> Resolution | None:
        mapping = store.get_path_map(self._conn, norm)
        if mapping is None or mapping.method == "manual":
            return None  # manual rows are handled by _manual_match
        if mapping.method == "scratch":
            return Resolution(mapping.project_id, "scratch", scratch_root())
        project = store.get_project(self._conn, mapping.project_id)
        return Resolution(mapping.project_id, mapping.method, project.root_path)

    def _scratch(self, norm: str, source: str) -> Resolution:
        project = store.scratch_project(self._conn, source)
        store.set_path_map(self._conn, norm, project.id, "scratch")
        return Resolution(project.id, "scratch", scratch_root())

    def _dir_project(self, cwd: str, source: str) -> store.Project:
        display = clean_path(cwd)
        name = ntpath.basename(display) or display
        return store.get_or_create_project(self._conn, normalize_path(display), name, source)

    def _discover(self, cwd: str, norm: str, source: str,
                  git_failure: GitFailurePolicy) -> Resolution:
        repo: str | None = None
        if not _recently_failed(norm):
            try:
                repo = git_repo_root(norm)
            except GitError as exc:
                _remember_failure(norm)
                log.warning("git unavailable for a path, will retry later: %s", exc)
                return self._git_failed(cwd, norm, source, git_failure)
        else:
            return self._git_failed(cwd, norm, source, git_failure)

        if repo:
            root = normalize_path(repo)
            name = ntpath.basename(repo) or repo
            if name.lower().endswith(".git") and len(name) > 4:
                name = name[:-4]
            project = self._repo_project(norm, root, name, source)
            store.set_path_map(self._conn, norm, project.id, "git")
            return Resolution(project.id, "git", root)
        if _is_scratch_path(norm):
            return self._scratch(norm, source)
        project = self._dir_project(cwd, source)
        store.set_path_map(self._conn, norm, project.id, "dir")
        return Resolution(project.id, "dir", project.root_path)

    def _repo_project(self, norm: str, root: str, name: str, source: str) -> store.Project:
        """Repository project for `root`, absorbing an import-time fallback project.

        When git failed during import, `norm` became its own dir project with no
        path_map row. Now that git answered, that orphan is re-rooted to the
        repository (or merged into it) instead of being left behind as a second
        project.
        """
        orphan = None
        if norm != root:
            candidate = store.find_project_by_root(self._conn, norm)
            if candidate and candidate.kind == "normal" \
                    and store.mapping_count(self._conn, candidate.id) == 0:
                orphan = candidate
        existing = store.find_project_by_root(self._conn, root)
        if orphan is None:
            return existing or store.get_or_create_project(self._conn, root, name, source)
        if existing is None:
            return store.reroot_project(self._conn, orphan.id, root, name)
        store.merge_project(self._conn, orphan.id, existing.id)
        return store.get_project(self._conn, existing.id)

    def _git_failed(self, cwd: str, norm: str, source: str,
                    git_failure: GitFailurePolicy) -> Resolution:
        if git_failure != "dir":
            return UNRESOLVED
        if _is_scratch_path(norm):
            project = store.scratch_project(self._conn, source)
            return Resolution(project.id, "scratch", scratch_root(), git_failed=True)
        project = self._dir_project(cwd, source)
        return Resolution(project.id, "dir", project.root_path, git_failed=True)
