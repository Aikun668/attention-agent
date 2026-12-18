"""`attn` command line."""
from __future__ import annotations

import argparse
import sqlite3
import sys
from collections import Counter
from datetime import date
from pathlib import Path

from attn import autostart, config, control, importer, install, report, status, store
from attn import setup as setup_mod

METHOD_ORDER = ("git", "dir", "scratch", "manual")


def _fmt_counts(counts: dict[str, int], order: tuple[str, ...]) -> str:
    keys = [k for k in order if k in counts] + sorted(k for k in counts if k not in order)
    return "，".join(f"{k} {counts[k]}" for k in keys) or "无"


def cmd_import(conn: sqlite3.Connection, args: argparse.Namespace) -> int:
    sources = importer.default_sources(Path(args.home) if args.home else None)
    rep = importer.run_import(conn, sources)
    print(f"导入完成：项目总数 {rep.projects_total}（本次新增 {rep.projects_created}）")
    src = rep.cwds_by_source
    print(f"历史目录：claude.json {src['claude_json']}，history.jsonl {src['claude_history']}，"
          f"codex {src['codex']}，去重后 {rep.distinct_cwds}")
    print(f"目录归类方式：{_fmt_counts(rep.by_method, METHOD_ORDER)}")
    print(f"未归类 {rep.unresolved}（目录已不存在）")
    if rep.git_failed:
        print(f"git 无法判断 {rep.git_failed}（已先按目录导入，常驻进程之后会重试）")
    return 0


def _primary_method(methods: dict[str, int]) -> str:
    return next((m for m in METHOD_ORDER if m in methods), "none")


def cmd_projects(conn: sqlite3.Connection, args: argparse.Namespace) -> int:
    projects = store.list_projects(conn)
    methods = store.project_method_counts(conn)
    if not args.summary:
        for p in projects:
            m = methods.get(p.id, {})
            print(f"{p.id:>4}  {p.name:<32} {p.kind:<8} {p.source:<10} "
                  f"{_fmt_counts(m, METHOD_ORDER):<20} {p.root_path or '-'}")
    by_method = Counter(_primary_method(methods.get(p.id, {})) for p in projects)
    by_source = Counter(p.source for p in projects)
    scratch = sum(p.kind == "scratch" for p in projects)
    paths = Counter()
    for m in methods.values():
        paths.update(m)
    print(f"项目总数 {len(projects)}；按归类方式：{_fmt_counts(dict(by_method), METHOD_ORDER)}；"
          f"按来源：{_fmt_counts(dict(by_source), ('imported', 'discovered', 'manual'))}；"
          f"目录映射：{_fmt_counts(dict(paths), METHOD_ORDER)}；临时对话项目 {scratch}")
    return 0


def _parse_day(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"日期格式应为 YYYY-MM-DD：{value}") from None


def _parse_since(value: str) -> int:
    try:
        return report.parse_span(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def cmd_report(conn: sqlite3.Connection, args: argparse.Namespace) -> int:
    if args.since:
        print(report.recent_report(conn, store.now_ms(), args.since), end="")
        return 0
    day = args.day or store.day_of(store.now_ms())
    print(report.day_report(conn, day), end="")
    return 0


def _settings_path(args: argparse.Namespace) -> Path:
    return Path(args.settings) if args.settings else install.default_settings_path()


def cmd_install_hooks(conn: None, args: argparse.Namespace) -> int:
    path = _settings_path(args)
    if not args.yes:
        print(f"将修改 {path}：先备份，再追加 {len(install.EVENTS)} 个 hook（不改动已有条目）。"
              "确认后加 --yes 重新运行。")
        return 1
    try:
        res = install.install(path)
    except install.SettingsError as exc:
        print(f"未修改：{exc}")
        return 1
    print(f"已添加 {len(res.added)}，已存在 {len(res.already)}"
          + (f"；备份：{res.backup}" if res.backup else ""))
    return 0


def cmd_uninstall_hooks(conn: None, args: argparse.Namespace) -> int:
    try:
        res = install.uninstall(_settings_path(args))
    except install.SettingsError as exc:
        print(f"未修改：{exc}")
        return 1
    print(f"移除 {res.removed} 条" + (f"；备份：{res.backup}" if res.backup else ""))
    return 0


def cmd_pause(conn: None, args: argparse.Namespace) -> int:
    print("已暂停监测" if control.pause() else "已经是暂停状态")
    return 0


def cmd_resume(conn: None, args: argparse.Namespace) -> int:
    print("已恢复监测" if control.resume() else "没有暂停，无需恢复")
    return 0


def cmd_purge(conn: sqlite3.Connection, args: argparse.Namespace) -> int:
    if not args.yes:
        print("将清除全部记录（项目、会话、前台片段、主线声明）和 hook 收件箱，不可恢复。"
              "确认后加 --yes 重新运行。")
        return 1
    res = control.purge(conn)
    print(f"已清除 {res.rows} 条记录" + ("，收件箱已删除" if res.inbox_removed else ""))
    return 0


def cmd_autostart(conn: None, args: argparse.Namespace) -> int:
    startup = Path(args.startup) if args.startup else None
    if args.action == "on":
        try:
            lnk = autostart.enable(startup)
        except autostart.AutostartError as exc:
            print(f"未开启：{exc}")
            return 1
        print(f"已开启开机自启：{lnk}")
        return 0
    if args.action == "off":
        print("已关闭开机自启" if autostart.disable(startup) else "开机自启本来就没有开启")
        return 0
    lnk = autostart.shortcut_path(startup)
    print(f"开机自启：已开启（{lnk}）" if lnk.exists() else "开机自启：未开启")
    return 0


def cmd_status(conn: sqlite3.Connection, args: argparse.Namespace) -> int:
    print(status.current_text(conn), end="")
    return 0


def cmd_idle(conn: None, args: argparse.Namespace) -> int:
    value = args.seconds
    if value is not None:
        try:
            config.set_idle_threshold(None if value == "reset" else int(value))
        except ValueError:
            print(f"闲置阈值应为 {config.MIN_IDLE_S}–{config.MAX_IDLE_S} 之间的整数秒，或 reset：{value}")
            return 1
    source = {"env": f"环境变量 {config.ENV_IDLE}", "file": f"配置文件 {config.config_path()}",
              "default": "默认值"}[config.idle_source()]
    print(f"闲置阈值：{config.idle_threshold_s()} 秒（来自{source}）"
          + ("；运行中的 attnd 几秒内生效" if value is not None else ""))
    return 0


def _setup_options(args: argparse.Namespace) -> setup_mod.Options:
    return setup_mod.Options(
        settings=_settings_path(args),
        startup=Path(args.startup) if args.startup else None,
        home=Path(args.home) if getattr(args, "home", None) else None)


def cmd_setup(conn: sqlite3.Connection, args: argparse.Namespace) -> int:
    if not args.yes:
        print(f"将依次：安装 Claude Code hook（修改 {_settings_path(args)}，先备份）、导入历史项目、"
              "开启开机自启、在后台启动常驻进程。确认后加 --yes 重新运行。")
        return 1
    try:
        lines = setup_mod.setup(conn, _setup_options(args))
    except install.SettingsError as exc:
        print(f"未安装，什么都没改：{exc}")
        return 1
    print("\n".join(lines))
    return 0


def cmd_teardown(conn: None, args: argparse.Namespace) -> int:
    print("\n".join(setup_mod.teardown(_setup_options(args))))
    return 0


def cmd_view(conn: None, args: argparse.Namespace) -> int:
    from attn import view  # lazily: pulls in the API server module
    ok, message = view.open_view()
    print(message)
    return 0 if ok else 1


def cmd_run(conn: None, args: argparse.Namespace) -> int:
    from attn import daemon  # imported lazily: the other commands do not need it
    return daemon.main()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="attn", description="Attention Agent 开发者工具（用户不需要敲命令）")
    parser.add_argument("--db", help="数据库路径，默认 %%LOCALAPPDATA%%/AttentionAgent/attn.db"
                                     "（环境变量 ATTN_HOME / ATTN_DB 可覆盖）")
    sub = parser.add_subparsers(dest="command")

    p_import = sub.add_parser("import", help="从 Claude Code 和 Codex 历史导入已有项目")
    p_import.add_argument("--home", help="读取历史记录的用户目录，默认当前用户")
    p_import.set_defaults(handler=cmd_import)

    p_projects = sub.add_parser("projects", help="列出项目和归类方式")
    p_projects.add_argument("--summary", action="store_true", help="只输出统计数字")
    p_projects.set_defaults(handler=cmd_projects, read_only=True)

    p_report = sub.add_parser("report", help="查看复盘（默认今天，按凌晨 5 点分日）")
    when = p_report.add_mutually_exclusive_group()
    when.add_argument("--day", type=_parse_day, help="日期 YYYY-MM-DD")
    when.add_argument("--since", type=_parse_since, help="只复盘最近一段时间，如 30m、2h、1h30m")
    p_report.set_defaults(handler=cmd_report, read_only=True)

    settings_help = "Claude Code settings.json 路径，默认 ~/.claude/settings.json"
    p_inst = sub.add_parser("install-hooks", help="安装 Claude Code hook（会改全局配置，需 --yes）")
    p_inst.add_argument("--settings", help=settings_help)
    p_inst.add_argument("--yes", action="store_true", help="确认修改")
    p_inst.set_defaults(handler=cmd_install_hooks, needs_db=False)

    p_uninst = sub.add_parser("uninstall-hooks", help="移除本工具安装的 Claude Code hook")
    p_uninst.add_argument("--settings", help=settings_help)
    p_uninst.set_defaults(handler=cmd_uninstall_hooks, needs_db=False)

    p_auto = sub.add_parser("autostart", help="开机自启：on 开启 / off 关闭 / status 查看")
    p_auto.add_argument("action", choices=("on", "off", "status"))
    p_auto.add_argument("--startup", help="启动文件夹路径，默认当前用户的「启动」文件夹")
    p_auto.set_defaults(handler=cmd_autostart, needs_db=False)

    sub.add_parser("pause", help="暂停监测").set_defaults(handler=cmd_pause, needs_db=False)
    sub.add_parser("resume", help="恢复监测").set_defaults(handler=cmd_resume, needs_db=False)

    p_purge = sub.add_parser("purge", help="清除全部数据（需 --yes）")
    p_purge.add_argument("--yes", action="store_true", help="确认清除")
    p_purge.set_defaults(handler=cmd_purge)

    sub.add_parser("status", help="实时状态：当前识别、最近片段、今日切换和等待期、采集器") \
        .set_defaults(handler=cmd_status, read_only=True)

    p_idle = sub.add_parser("idle", help="查看或设置闲置阈值（秒），reset 恢复默认 300")
    p_idle.add_argument("seconds", nargs="?", help="如 30；reset 恢复默认")
    p_idle.set_defaults(handler=cmd_idle, needs_db=False)

    startup_help = "启动文件夹路径，默认当前用户的「启动」文件夹"
    p_setup = sub.add_parser("setup", help="一键安装：hook、导入、开机自启、后台启动（需 --yes）")
    p_setup.add_argument("--yes", action="store_true", help="确认修改")
    p_setup.add_argument("--settings", help=settings_help)
    p_setup.add_argument("--startup", help=startup_help)
    p_setup.add_argument("--home", help="读取历史记录的用户目录，默认当前用户")
    p_setup.set_defaults(handler=cmd_setup)

    p_down = sub.add_parser("teardown", help="一键卸载：停止常驻进程、关闭自启、移除 hook（保留数据）")
    p_down.add_argument("--settings", help=settings_help)
    p_down.add_argument("--startup", help=startup_help)
    p_down.set_defaults(handler=cmd_teardown, needs_db=False)

    sub.add_parser("view", help="在浏览器打开实时状态视图（attnd 没运行就先在后台启动）")         .set_defaults(handler=cmd_view, needs_db=False)
    sub.add_parser("run", help="在前台启动常驻进程 attnd（采集、规则引擎、本地 API）") \
        .set_defaults(handler=cmd_run, needs_db=False)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "handler", None):
        parser.print_help(sys.stdout)
        return 2
    if not getattr(args, "needs_db", True):
        return args.handler(None, args)
    conn = store.connect(args.db, read_only=getattr(args, "read_only", False))
    try:
        return args.handler(conn, args)
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
