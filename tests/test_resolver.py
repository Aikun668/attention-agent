from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from attn import resolver, store
from tests.conftest import requires_git


class TestNormalize:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("\\\\?\\C:\\Users\\Me\\Proj", "c:\\users\\me\\proj"),
            ("\\\\?\\UNC\\server\\share\\x", "\\\\server\\share\\x"),
            ("D:/Work/Repo/", "d:\\work\\repo"),
            ("D:\\Work\\.\\Repo\\sub\\..", "d:\\work\\repo"),
            ("C:\\", "c:\\"),
            ("\\\\?\\C:\\", "c:\\"),
            ("//?/C:/x", "c:\\x"),
            ("\\\\.\\C:\\x", "c:\\x"),
            ("\\\\server\\share\\", "\\\\server\\share"),
            ("\\\\server\\share", "\\\\server\\share"),
        ],
    )
    def test_normalize(self, raw: str, expected: str):
        assert resolver.normalize_path(raw) == expected

    @pytest.mark.parametrize("raw", ["", "   ", ".", "relative\\dir", "\\no-drive", "C:relative"])
    def test_rejects_relative_paths(self, raw: str):
        assert resolver.normalize_path(raw) == ""

    def test_is_within(self):
        assert resolver.is_within("c:\\a\\b", "c:\\a")
        assert resolver.is_within("c:\\a", "c:\\a")
        assert not resolver.is_within("c:\\ab", "c:\\a")
        assert resolver.is_within("c:\\x", "c:\\")


@requires_git
class TestGit:
    def test_repo_root_and_subdir(self, conn, make_repo):
        repo = make_repo("alpha")
        (repo / "src" / "pkg").mkdir(parents=True)
        r = resolver.Resolver(conn)
        top = r.resolve(str(repo))
        sub = r.resolve(str(repo / "src" / "pkg"))
        assert top.method == "git" and sub.method == "git"
        assert top.project_id == sub.project_id
        assert top.root == resolver.normalize_path(str(repo))
        assert store.get_project(conn, top.project_id).name == "alpha"

    def test_a2_worktree_maps_to_main_repo(self, conn, make_repo, add_worktree, tmp_path: Path):
        """验收 A2：主目录和 worktree 归为同一项目。"""
        repo = make_repo("beta")
        wt = add_worktree(repo, tmp_path / "worktrees" / "beta-feature")
        r = resolver.Resolver(conn)
        main = r.resolve(str(repo))
        linked = r.resolve(str(wt))
        assert linked.method == "git"
        assert linked.project_id == main.project_id
        assert len(store.list_projects(conn)) == 1

    def test_worktree_with_extended_prefix(self, conn, make_repo, add_worktree, tmp_path: Path):
        repo = make_repo("gamma")
        wt = add_worktree(repo, tmp_path / "wt-gamma")
        r = resolver.Resolver(conn)
        res = r.resolve("\\\\?\\" + str(wt))
        assert res.project_id == r.resolve(str(repo)).project_id

    def test_different_repos_are_different_projects(self, conn, make_repo):
        r = resolver.Resolver(conn)
        a = r.resolve(str(make_repo("one")))
        b = r.resolve(str(make_repo("two")))
        assert a.project_id != b.project_id

    def test_git_result_is_cached(self, conn, make_repo, monkeypatch):
        repo = make_repo("cached")
        calls: list[list[str]] = []
        real_run = subprocess.run

        def counting_run(cmd, *a, **kw):
            calls.append(cmd)
            return real_run(cmd, *a, **kw)

        monkeypatch.setattr(resolver.subprocess, "run", counting_run)
        r = resolver.Resolver(conn)
        r.resolve(str(repo))
        r.resolve(str(repo))
        r.resolve(str(repo).upper())
        assert len(calls) == 1

    def test_persisted_mapping_used_by_new_resolver(self, conn, make_repo, monkeypatch):
        repo = make_repo("persist")
        first = resolver.Resolver(conn).resolve(str(repo))

        def fail(*a, **kw):
            raise AssertionError("git should not be called")

        monkeypatch.setattr(resolver.subprocess, "run", fail)
        again = resolver.Resolver(conn).resolve(str(repo))
        assert again == first


class TestNonGit:
    def test_plain_directory_is_its_own_project(self, conn, tmp_path: Path, monkeypatch):
        d = tmp_path / "notes"
        d.mkdir()
        monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)
        res = resolver.Resolver(conn).resolve(str(d))
        assert res.method == "dir"
        assert res.root == resolver.normalize_path(str(d))
        assert store.get_project(conn, res.project_id).name == "notes"

    def test_missing_directory_is_unresolved(self, conn, tmp_path: Path):
        res = resolver.Resolver(conn).resolve(str(tmp_path / "gone"))
        assert res.unresolved
        assert res.project_id is None and res.method is None
        assert store.list_projects(conn) == []

    def test_empty_cwd_is_unresolved(self, conn):
        assert resolver.Resolver(conn).resolve("").unresolved

    @pytest.mark.parametrize("error", [FileNotFoundError("git"),
                                       subprocess.TimeoutExpired("git", 10)])
    def test_git_failure_is_not_cached(self, conn, tmp_path: Path, monkeypatch, error):
        """git 缺失或超时：本次未归类，不写入 path_map；负缓存过期后重试。"""
        d = tmp_path / "flaky"
        d.mkdir()
        calls = []

        def broken(*a, **kw):
            calls.append(1)
            raise error

        clock = [1000.0]
        monkeypatch.setattr(resolver, "_monotonic", lambda: clock[0])
        monkeypatch.setattr(resolver.subprocess, "run", broken)
        r = resolver.Resolver(conn)
        assert r.resolve(str(d)).unresolved
        assert store.get_path_map(conn, resolver.normalize_path(str(d))) is None
        assert store.list_projects(conn) == []

        # within the TTL git is not called again
        assert r.resolve(str(d)).unresolved
        assert len(calls) == 1

        # after the TTL git is retried
        clock[0] += resolver.GIT_FAILURE_TTL_S + 1
        monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)
        assert r.resolve(str(d)).method == "dir"

    def test_git_failure_fallback_for_import(self, conn, tmp_path: Path, monkeypatch):
        """导入时 git 失败：退回目录项目（source=imported），单独标记，不写 path_map。"""
        d = tmp_path / "flaky"
        d.mkdir()

        def broken(path):
            raise resolver.GitError("timeout")

        monkeypatch.setattr(resolver, "git_repo_root", broken)
        r = resolver.Resolver(conn, default_source="imported")
        res = r.resolve(str(d), git_failure="dir")
        assert res.method == "dir" and res.git_failed
        assert store.get_project(conn, res.project_id).source == "imported"
        assert store.get_path_map(conn, resolver.normalize_path(str(d))) is None

        # later the daemon succeeds: same project, still imported, now cached
        resolver.clear_negative_cache()
        monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)
        later = resolver.Resolver(conn).resolve(str(d))
        assert later.project_id == res.project_id and not later.git_failed
        assert store.get_project(conn, later.project_id).source == "imported"
        assert store.get_path_map(conn, resolver.normalize_path(str(d))).method == "dir"

    @requires_git
    def test_import_fallback_does_not_orphan_when_git_recovers(self, conn, make_repo, add_worktree,
                                                                tmp_path: Path, monkeypatch):
        """导入时 git 失败的 worktree / 子目录：git 恢复后归到主仓库，回退项目不留孤儿。"""
        repo = make_repo("main-repo")
        (repo / "pkg").mkdir()
        wt = add_worktree(repo, tmp_path / "wt-feature")
        real = resolver.git_repo_root

        def broken(path):
            raise resolver.GitError("timeout")

        monkeypatch.setattr(resolver, "git_repo_root", broken)
        r = resolver.Resolver(conn, default_source="imported")
        r.resolve(str(wt), git_failure="dir")
        r.resolve(str(repo / "pkg"), git_failure="dir")

        resolver.clear_negative_cache()
        monkeypatch.setattr(resolver, "git_repo_root", real)
        daemon = resolver.Resolver(conn)
        a = daemon.resolve(str(wt))
        b = daemon.resolve(str(repo / "pkg"))
        assert a.method == b.method == "git" and a.project_id == b.project_id
        projects = store.list_projects(conn)
        assert [p.name for p in projects] == ["main-repo"]
        assert projects[0].source == "imported"

    def test_git_env_strips_git_variables(self, tmp_path: Path, monkeypatch):
        seen = {}

        def capture(cmd, *a, **kw):
            seen.update(kw["env"])
            return subprocess.CompletedProcess(cmd, 128, "", "fatal: not a git repository")

        monkeypatch.setenv("GIT_DIR", "c:\\elsewhere\\.git")
        monkeypatch.setenv("GIT_WORK_TREE", "c:\\elsewhere")
        monkeypatch.setattr(resolver.subprocess, "run", capture)
        resolver.git_repo_root(str(tmp_path))
        assert not [k for k in seen if k.upper().startswith("GIT_")]
        assert seen.get("LC_ALL") == "C"

    def test_git_error_other_than_not_a_repo_is_a_failure(self, tmp_path: Path, monkeypatch):
        def dubious(cmd, *a, **kw):
            return subprocess.CompletedProcess(cmd, 128, "", "fatal: detected dubious ownership")

        monkeypatch.setattr(resolver.subprocess, "run", dubious)
        with pytest.raises(resolver.GitError):
            resolver.git_repo_root(str(tmp_path))

    def test_not_a_repo_returns_none(self, tmp_path: Path, monkeypatch):
        def not_repo(cmd, *a, **kw):
            return subprocess.CompletedProcess(
                cmd, 128, "", "fatal: not a git repository (or any of the parent directories): .git")

        monkeypatch.setattr(resolver.subprocess, "run", not_repo)
        assert resolver.git_repo_root(str(tmp_path)) is None

    def test_source_is_passed_to_new_project(self, conn, tmp_path: Path, monkeypatch):
        monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)
        res = resolver.Resolver(conn).resolve(str(tmp_path), source="imported")
        assert store.get_project(conn, res.project_id).source == "imported"


class TestManual:
    def test_a11_manual_assignment_applies_to_later_sessions(self, conn, tmp_path: Path):
        """验收 A11：手动归类后，该目录下的后续会话自动归到该项目。"""
        gone = tmp_path / "old-checkout"
        r = resolver.Resolver(conn)
        assert r.resolve(str(gone)).unresolved

        target = store.create_project(conn, "Main line")
        r.assign(str(gone), target.id)

        again = resolver.Resolver(conn).resolve(str(gone))
        assert again == resolver.Resolution(target.id, "manual", resolver.normalize_path(str(gone)))
        child = resolver.Resolver(conn).resolve(str(gone / "pkg" / "deep"))
        assert child.project_id == target.id and child.method == "manual"

    @requires_git
    def test_manual_overrides_git(self, conn, make_repo):
        repo = make_repo("override")
        (repo / "docs").mkdir()
        r = resolver.Resolver(conn)
        r.resolve(str(repo / "docs"))  # cached as git first
        other = store.create_project(conn, "Docs project")
        r.assign(str(repo / "docs"), other.id)
        assert r.resolve(str(repo / "docs")).project_id == other.id
        assert r.resolve(str(repo)).method == "git"

    def test_longest_manual_prefix_wins(self, conn, tmp_path: Path):
        outer = store.create_project(conn, "outer")
        inner = store.create_project(conn, "inner")
        r = resolver.Resolver(conn)
        r.assign(str(tmp_path / "a"), outer.id)
        r.assign(str(tmp_path / "a" / "b"), inner.id)
        assert r.resolve(str(tmp_path / "a" / "b" / "c")).project_id == inner.id
        assert r.resolve(str(tmp_path / "a" / "x")).project_id == outer.id

    def test_manual_assigned_by_another_resolver_is_respected(self, conn, tmp_path: Path, monkeypatch):
        """常驻进程的 Resolver 先建好，CLI 再手动归类：常驻进程不能覆盖手动结果。"""
        monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)
        d = tmp_path / "shared"
        d.mkdir()
        daemon = resolver.Resolver(conn)
        target = store.create_project(conn, "Chosen")
        resolver.Resolver(conn).assign(str(d), target.id)
        assert daemon.resolve(str(d)) == resolver.Resolution(target.id, "manual", resolver.normalize_path(str(d)))
        assert daemon.resolve(str(d / "child")).project_id == target.id
        assert store.get_path_map(conn, resolver.normalize_path(str(d))).method == "manual"

    def test_assign_unknown_project_raises(self, conn, tmp_path: Path):
        with pytest.raises(ValueError):
            resolver.Resolver(conn).assign(str(tmp_path), 12345)


@requires_git
class TestBareRepo:
    def test_worktrees_of_bare_repo_are_one_project(self, conn, make_bare_repo, tmp_path: Path):
        bare = make_bare_repo("hub")
        from tests.conftest import _git
        wt1, wt2 = tmp_path / "hub-main", tmp_path / "hub-feature"
        _git("worktree", "add", "-q", str(wt1), "main", cwd=bare)
        _git("worktree", "add", "-q", "-b", "feature", str(wt2), cwd=bare)
        r = resolver.Resolver(conn)
        a, b = r.resolve(str(wt1)), r.resolve(str(wt2))
        assert a.method == b.method == "git"
        assert a.project_id == b.project_id
        assert a.root == resolver.normalize_path(str(bare))
        assert store.get_project(conn, a.project_id).name == "hub"


class TestRootFromGitOutput:
    @pytest.mark.parametrize(
        ("common", "top", "expected"),
        [
            ("C:/r/.git", "C:/r", "C:\\r"),
            ("C:/hub.git", "C:/wt", "C:\\hub.git"),
            ("C:/super/.git/modules/lib", "C:/super/lib", "C:\\super\\lib"),
        ],
    )
    def test_root_choice(self, common: str, top: str, expected: str):
        assert resolver._repo_root_from(common, top) == expected


class TestScratch:
    """技术方案 6.7：~/Documents/Codex 下的非 git 目录归入"Codex 临时对话"。"""

    def scratch_dir(self, name: str) -> Path:
        d = Path(resolver.scratch_root()) / "2026-12-14" / name
        d.mkdir(parents=True)
        return d

    def test_scratch_folders_share_one_project(self, conn, monkeypatch):
        monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)
        r = resolver.Resolver(conn)
        a = r.resolve(str(self.scratch_dir("ask-a")))
        b = r.resolve(str(self.scratch_dir("ask-b")))
        assert a.method == b.method == "scratch"
        assert a.project_id == b.project_id
        p = store.get_project(conn, a.project_id)
        assert p.kind == "scratch" and p.name == store.SCRATCH_NAME

    def test_scratch_mapping_is_cached(self, conn, monkeypatch):
        monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)
        d = self.scratch_dir("cached")
        resolver.Resolver(conn).resolve(str(d))
        assert store.get_path_map(conn, resolver.normalize_path(str(d))).method == "scratch"

    def test_deleted_scratch_folder_still_scratch(self, conn):
        gone = Path(resolver.scratch_root()) / "2026-11-01" / "deleted"
        res = resolver.Resolver(conn).resolve(str(gone))
        assert res.method == "scratch"

    @requires_git
    def test_git_repo_under_scratch_root_is_normal(self, conn, tmp_path: Path):
        from tests.conftest import _git
        d = self.scratch_dir("real-repo")
        _git("init", "-q", cwd=d)
        res = resolver.Resolver(conn).resolve(str(d))
        assert res.method == "git"
        assert store.get_project(conn, res.project_id).kind == "normal"

    def test_manual_beats_scratch(self, conn, monkeypatch):
        monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)
        d = self.scratch_dir("about-alpha")
        r = resolver.Resolver(conn)
        r.resolve(str(d))
        alpha = store.create_project(conn, "alpha")
        r.assign(str(d), alpha.id)
        assert r.resolve(str(d)).project_id == alpha.id

    def test_scratch_root_default(self, monkeypatch, tmp_path: Path):
        monkeypatch.undo()  # drop the autouse override for this one check
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        assert resolver.scratch_root() == resolver.normalize_path(str(tmp_path / "Documents" / "Codex"))
