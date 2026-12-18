from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from attn import importer, resolver, store

SECRET = "PRIVATE-CONVERSATION-TEXT-42"


def fake_home(tmp_path: Path, claude_json: list[str], history: list[str],
              codex_user: list[str], codex_sub: list[str] = (), codex_schema: str = "new") -> Path:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".codex").mkdir()
    (home / ".claude.json").write_text(json.dumps({
        "numStartups": 3,
        "projects": {p: {"lastSessionFirstPrompt": SECRET} for p in claude_json},
    }), encoding="utf-8")
    with open(home / ".claude" / "history.jsonl", "w", encoding="utf-8") as fh:
        for p in history:
            fh.write(json.dumps({"display": SECRET, "pastedContents": {"1": SECRET},
                                 "timestamp": 1797000000000, "project": p,
                                 "sessionId": "sid"}) + "\n")
        fh.write("not json\n")
        fh.write(json.dumps({"display": SECRET}) + "\n")
    db = sqlite3.connect(home / ".codex" / "state_5.sqlite")
    if codex_schema == "new":
        db.execute("create table threads (id text, cwd text, thread_source text, "
                   "first_user_message text, preview text)")
        rows = [(f"u{i}", c, "user", SECRET, SECRET) for i, c in enumerate(codex_user)]
        rows += [(f"s{i}", c, "subagent", SECRET, SECRET) for i, c in enumerate(codex_sub)]
        db.executemany("insert into threads values (?,?,?,?,?)", rows)
    else:
        db.execute("create table threads (id text, cwd text, first_user_message text)")
        db.executemany("insert into threads values (?,?,?)",
                       [(f"u{i}", c, SECRET) for i, c in enumerate(codex_user)])
    db.commit()
    db.close()
    return home


@pytest.fixture
def no_git(monkeypatch):
    monkeypatch.setattr(resolver, "git_repo_root", lambda path: None)


class TestReaders:
    def test_claude_json_projects(self, tmp_path: Path):
        home = fake_home(tmp_path, ["D:/a", "D:/b"], [], [])
        assert importer.read_claude_json_projects(home / ".claude.json") == ["D:/a", "D:/b"]

    def test_history_reads_project_field_only(self, tmp_path: Path):
        home = fake_home(tmp_path, [], ["D:/a", "D:/a", "D:/c"], [])
        assert importer.read_claude_history_projects(home / ".claude" / "history.jsonl") == ["D:/a", "D:/c"]

    def test_codex_reads_user_threads_only(self, tmp_path: Path):
        home = fake_home(tmp_path, [], [], ["\\\\?\\D:\\x"], codex_sub=["D:\\tmp\\sub"])
        assert importer.read_codex_thread_cwds(home / ".codex") == ["\\\\?\\D:\\x"]

    def test_codex_old_schema_without_thread_source(self, tmp_path: Path):
        home = fake_home(tmp_path, [], [], ["D:\\x"], codex_schema="old")
        assert importer.read_codex_thread_cwds(home / ".codex") == ["D:\\x"]

    def test_codex_picks_highest_state_db(self, tmp_path: Path):
        home = fake_home(tmp_path, [], [], ["D:\\old"])
        newer = sqlite3.connect(home / ".codex" / "state_12.sqlite")
        newer.execute("create table threads (id text, cwd text, thread_source text)")
        newer.execute("insert into threads values ('a', 'D:\\new', 'user')")
        newer.commit()
        newer.close()
        assert importer.read_codex_thread_cwds(home / ".codex") == ["D:\\new"]

    def test_codex_db_read_from_copy_leaves_codex_dir_untouched(self, tmp_path: Path):
        """state_5.sqlite 在 WAL 模式下：从临时副本读，~/.codex 不多出任何文件，WAL 中的新数据也能读到。"""
        home = fake_home(tmp_path, [], [], ["D:\\x"])
        db = home / ".codex" / "state_5.sqlite"
        writer = sqlite3.connect(db)
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("insert into threads (id, cwd, thread_source) values ('w', 'D:\\in_wal', 'user')")
        writer.commit()  # row lives only in -wal while writer stays open
        try:
            before = sorted(p.name for p in (home / ".codex").iterdir())
            main_bytes = db.read_bytes()
            assert importer.read_codex_thread_cwds(home / ".codex") == ["D:\\x", "D:\\in_wal"]
            assert sorted(p.name for p in (home / ".codex").iterdir()) == before
            assert db.read_bytes() == main_bytes
        finally:
            writer.close()

    def test_codex_snapshot_temp_dir_is_removed(self, tmp_path: Path, monkeypatch):
        home = fake_home(tmp_path, [], [], ["D:\\x"])
        created: list[Path] = []
        real = importer.codex_state.tempfile.mkdtemp

        def spy(*a, **kw):
            d = real(*a, **kw)
            created.append(Path(d))
            return d

        monkeypatch.setattr(importer.codex_state.tempfile, "mkdtemp", spy)
        importer.read_codex_thread_cwds(home / ".codex")
        assert created and not created[0].exists()

    def test_codex_torn_copy_is_retried(self, tmp_path: Path, monkeypatch):
        """复制过程中源文件变化（checkpoint / 写入）：丢弃这份副本，重新复制。"""
        home = fake_home(tmp_path, [], [], ["D:\\x"])
        db = home / ".codex" / "state_5.sqlite"
        real = importer.codex_state._fingerprint
        calls = [0]

        def changing(path):
            calls[0] += 1
            fp = real(path)
            return fp + (calls[0],) if calls[0] == 2 else fp  # mismatch on the first attempt only

        monkeypatch.setattr(importer.codex_state, "_fingerprint", changing)
        assert importer.read_codex_thread_cwds(home / ".codex") == ["D:\\x"]
        assert calls[0] >= 4

    def test_codex_corrupt_copy_gives_up_cleanly(self, tmp_path: Path, monkeypatch):
        home = fake_home(tmp_path, [], [], ["D:\\x"])
        monkeypatch.setattr(importer.codex_state, "_copy_is_sane", lambda conn: False)
        assert importer.read_codex_thread_cwds(home / ".codex") == []

    def test_codex_dir_with_uri_special_chars(self, tmp_path: Path):
        home = fake_home(tmp_path / "a#b%c d", [], [], ["D:\\x"])
        assert importer.read_codex_thread_cwds(home / ".codex") == ["D:\\x"]

    def test_unreadable_history_returns_empty(self, tmp_path: Path, monkeypatch):
        home = fake_home(tmp_path, [], ["D:\\a"], [])

        def denied(*a, **kw):
            raise PermissionError("locked")

        monkeypatch.setattr("builtins.open", denied)
        assert importer.read_claude_history_projects(home / ".claude" / "history.jsonl") == []

    def test_missing_sources_return_empty(self, tmp_path: Path):
        assert importer.read_claude_json_projects(tmp_path / "nope.json") == []
        assert importer.read_claude_history_projects(tmp_path / "nope.jsonl") == []
        assert importer.read_codex_thread_cwds(tmp_path / "nocodex") == []

    def test_corrupt_claude_json_returns_empty(self, tmp_path: Path):
        p = tmp_path / ".claude.json"
        p.write_text("{broken", encoding="utf-8")
        assert importer.read_claude_json_projects(p) == []

    def test_corrupt_codex_db_returns_empty(self, tmp_path: Path):
        (tmp_path / "state_5.sqlite").write_bytes(b"not a database")
        assert importer.read_codex_thread_cwds(tmp_path) == []


class TestRunImport:
    def test_a9_imported_projects_have_source_imported(self, conn, tmp_path: Path, no_git):
        """验收 A9：首次启用导入的项目不算新项目，source=imported。"""
        dirs = [tmp_path / n for n in ("p1", "p2", "p3")]
        for d in dirs:
            d.mkdir()
        home = fake_home(tmp_path, [str(dirs[0])], [str(dirs[1])], ["\\\\?\\" + str(dirs[2])])
        report = importer.run_import(conn, importer.default_sources(home))
        projects = store.list_projects(conn)
        assert len(projects) == 3
        assert {p.source for p in projects} == {"imported"}
        assert report.projects_total == 3
        assert report.by_method == {"dir": 3}

    def test_same_dir_from_several_sources_counted_once(self, conn, tmp_path: Path, no_git):
        d = tmp_path / "shared"
        d.mkdir()
        home = fake_home(tmp_path, [str(d)], [str(d).replace("\\", "/")], ["\\\\?\\" + str(d).upper()])
        report = importer.run_import(conn, importer.default_sources(home))
        assert report.distinct_cwds == 1
        assert len(store.list_projects(conn)) == 1
        assert report.cwds_by_source == {"claude_json": 1, "claude_history": 1, "codex": 1}

    def test_missing_dirs_are_counted_unresolved(self, conn, tmp_path: Path, no_git):
        home = fake_home(tmp_path, [str(tmp_path / "deleted")], [], [])
        report = importer.run_import(conn, importer.default_sources(home))
        assert report.unresolved == 1
        assert store.list_projects(conn) == []

    def test_rerun_is_idempotent(self, conn, tmp_path: Path, no_git):
        d = tmp_path / "again"
        d.mkdir()
        home = fake_home(tmp_path, [str(d)], [], [])
        importer.run_import(conn, importer.default_sources(home))
        report = importer.run_import(conn, importer.default_sources(home))
        assert len(store.list_projects(conn)) == 1
        assert report.projects_created == 0

    def test_existing_discovered_project_keeps_source(self, conn, tmp_path: Path, no_git):
        d = tmp_path / "seen"
        d.mkdir()
        resolver.Resolver(conn).resolve(str(d))
        home = fake_home(tmp_path, [str(d)], [], [])
        importer.run_import(conn, importer.default_sources(home))
        assert [p.source for p in store.list_projects(conn)] == ["discovered"]

    def test_git_failure_counted_separately_and_imported_as_dir(self, conn, tmp_path: Path, monkeypatch):
        d = tmp_path / "flaky"
        d.mkdir()

        def broken(path):
            raise resolver.GitError("timeout")

        monkeypatch.setattr(resolver, "git_repo_root", broken)
        home = fake_home(tmp_path, [str(d), str(tmp_path / "deleted")], [], [])
        report = importer.run_import(conn, importer.default_sources(home))
        assert report.git_failed == 1
        assert report.unresolved == 1  # only the deleted directory
        assert report.by_method == {"dir": 1}
        [p] = store.list_projects(conn)
        assert p.source == "imported"

    def test_codex_scratch_folders_become_one_scratch_project(self, conn, tmp_path: Path, no_git):
        root = Path(resolver.scratch_root())
        a, b = root / "2026-12-01" / "q1", root / "2026-12-02" / "q2"
        a.mkdir(parents=True)
        b.mkdir(parents=True)
        home = fake_home(tmp_path, [], [], ["\\\\?\\" + str(a), "\\\\?\\" + str(b),
                                            str(root / "2026-11-30" / "deleted")])
        report = importer.run_import(conn, importer.default_sources(home))
        assert report.by_method == {"scratch": 3}
        assert report.unresolved == 0
        [p] = store.list_projects(conn)
        assert p.kind == "scratch"

    def test_conversation_text_never_stored(self, tmp_path: Path, no_git):
        d = tmp_path / "priv"
        d.mkdir()
        home = fake_home(tmp_path, [str(d)], [str(d)], [str(d)])
        db = tmp_path / "priv.db"
        c = store.connect(db)
        importer.run_import(c, importer.default_sources(home))
        c.close()
        assert SECRET.encode() not in db.read_bytes()
