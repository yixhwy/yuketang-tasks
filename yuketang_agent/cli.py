from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from .auth import login_flow
from .actions import ActionError, complete_discussion, complete_homework
from .client import YktClient, YktError
from .deepseek import DeepSeekClient, DeepSeekError
from .config import (
    REGION_NAMES,
    REGIONS,
    get_browser_profile_dir,
    get_deepseek_key,
    load_config,
    load_dotenv,
    resolve_data_dir,
)
from .session import clear_session, load_session, save_session
from .tasks import (
    KIND_LABELS,
    CourseLookupError,
    build_items,
    collect_course_data,
    filter_items,
    find_course,
    format_ms,
    snapshot_summary,
    summarize,
    write_snapshot,
)

log = logging.getLogger("yuketang_agent")


def setup_logging(data_dir: Path, verbose: bool = False) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.handlers.clear()
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S")
    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(formatter)
    stream.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.addHandler(stream)
    try:
        file_handler = logging.FileHandler(data_dir / "agent.log", encoding="utf-8")
        file_handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(message)s"))
        file_handler.setLevel(logging.DEBUG if verbose else logging.INFO)
        log.addHandler(file_handler)
    except Exception:
        pass
    log.propagate = False


def print_candidates(error: CourseLookupError) -> None:
    if not error.candidates:
        return
    print("候选课程：", flush=True)
    for idx, course in enumerate(error.candidates, 1):
        print("  %d. %s | classroom_id=%s | class=%s | teacher=%s" % (
            idx, course.name, course.classroom_id, course.class_name, course.teacher),
            flush=True)


def _choose_course(client: YktClient, cfg: dict[str, Any], args: argparse.Namespace):
    query = args.course or str(cfg.get("course_query") or "")
    classroom_id = args.course_id or str(cfg.get("course_id") or "") or None
    try:
        return find_course(client, query, classroom_id)
    except CourseLookupError as exc:
        print_candidates(exc)
        raise


def _require_session(data_dir: Path, cfg: dict[str, Any]) -> dict[str, Any]:
    session = load_session(data_dir, str(cfg["region"]))
    if not session:
        raise YktError("没有已保存的登录会话，请先运行: python -m yuketang_agent login",
                       next_action="login")
    return session


def _client_from_session(cfg: dict[str, Any], session: dict[str, Any]) -> YktClient:
    return YktClient(
        region=str(cfg["region"]),
        sessionid=str(session["sessionid"]),
        base_url=str(session.get("base_url") or cfg.get("base_url") or ""),
        delay=float(cfg.get("request_delay_seconds", 0.8)),
    )


def _print_user(user: dict[str, Any]) -> None:
    print("账号: %s | uid=%s | 学校: %s | 学号: %s" % (
        user.get("name") or user.get("nickname") or "",
        user.get("id") or "",
        user.get("school") or "",
        user.get("school_number") or "",
    ), flush=True)


def cmd_login(args: argparse.Namespace, cfg: dict[str, Any], data_dir: Path) -> int:
    region = args.region or str(cfg["region"])
    if region not in REGIONS:
        print("未知 region: %s" % region, file=sys.stderr)
        return 2
    if args.region:
        cfg["region"] = region
        base_url = "https://" + REGIONS[region]
    else:
        base_url = str(cfg.get("base_url") or ("https://" + REGIONS[region]))
    print("登录区域: %s (%s)" % (REGION_NAMES[region], base_url), flush=True)
    result = login_flow(
        base_url=base_url,
        region=region,
        data_dir=data_dir,
        open_image=bool((cfg.get("login") or {}).get("open_qr_image", True)),
    )
    saved = save_session(
        data_dir, region, result["sessionid"], result.get("user") or {},
        display_name=result.get("display_name") or "", base_url=base_url)
    _print_user(saved.get("user") or {})
    print("登录成功，会话已保存: %s" % (data_dir / ("session_%s.json" % region)), flush=True)
    return 0


def cmd_status(args: argparse.Namespace, cfg: dict[str, Any], data_dir: Path) -> int:
    session = _require_session(data_dir, cfg)
    client = _client_from_session(cfg, session)
    user = client.verify()
    _print_user(user)
    print("区域: %s | 域名: %s" % (cfg["region"], client.base_url), flush=True)
    return 0


def cmd_logout(args: argparse.Namespace, cfg: dict[str, Any], data_dir: Path) -> int:
    region = str(cfg["region"])
    cleared = clear_session(data_dir, region)
    data_dir.mkdir(parents=True, exist_ok=True)
    for pattern in ("login_qr*.png", "session_%s.json" % region):
        for path in data_dir.glob(pattern):
            try:
                path.unlink()
            except OSError:
                pass
    profile = get_browser_profile_dir(cfg, Path(cfg.get("_config_path") or "."), data_dir)
    if profile.exists():
        shutil.rmtree(profile, ignore_errors=True)
    print("本地会话已清除。" if cleared else "本地没有保存的会话。", flush=True)
    print("说明：雨课堂没有提供可调用的远程 logout 接口；如需其他设备同步退出，请在浏览器中手动退出。",
          flush=True)
    return 0


def cmd_llm_test(args: argparse.Namespace, cfg: dict[str, Any], data_dir: Path) -> int:
    client = DeepSeekClient(cfg)
    if not client.available():
        print("未配置 API key。请在项目根目录 .env 中设置 DEEPSEEK_API_KEY，或设置同名环境变量。",
              file=sys.stderr)
        return 1
    try:
        reply = client.test_connection(model=args.model)
    except DeepSeekError as exc:
        print("模型连接失败: %s" % exc, file=sys.stderr)
        return 1
    print("模型连接成功: %s" % reply, flush=True)
    return 0


def cmd_courses(args: argparse.Namespace, cfg: dict[str, Any], data_dir: Path) -> int:
    session = _require_session(data_dir, cfg)
    client = _client_from_session(cfg, session)
    client.verify()
    rows = client.list_courses()
    if not rows:
        print("没有课程")
        return 0
    for idx, row in enumerate(rows, 1):
        print("%d\t%s\t%s\t%s\t%s" % (
            idx, row.get("classroom_id"), row.get("name"),
            row.get("class_name"), row.get("teacher")), flush=True)
    return 0


def _fetch_snapshot(args: argparse.Namespace, cfg: dict[str, Any],
                    data_dir: Path):
    session = _require_session(data_dir, cfg)
    client = _client_from_session(cfg, session)
    client.verify()
    course = _choose_course(client, cfg, args)
    snapshot = collect_course_data(client, course)
    return course, client, snapshot


def cmd_probe(args: argparse.Namespace, cfg: dict[str, Any], data_dir: Path) -> int:
    course, client, snapshot = _fetch_snapshot(args, cfg, data_dir)
    raw_path = write_snapshot(data_dir, "probe", snapshot)
    print("课程: %s | classroom_id=%s | course_id=%s" % (
        course.name, course.classroom_id, snapshot.get("course_id")), flush=True)
    summary = snapshot_summary(snapshot)
    print("原始快照: %s" % raw_path, flush=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    progress = snapshot.get("progress") or {}
    print("progress 顶层 keys:", sorted(str(k) for k in progress.keys())
          if isinstance(progress, dict) else type(progress).__name__, flush=True)
    leaves = snapshot.get("progress")
    # Show a small sample of leaf keys from the normalized items.
    items = build_items(snapshot)
    by_kind: dict[str, list[Any]] = {}
    for item in items:
        by_kind.setdefault(item.kind, []).append(item)
    for kind in ("exam", "discussion", "homework", "unknown"):
        sample = by_kind.get(kind) or []
        if sample:
            print("\n[%s] %d 个；前 5 个:" % (
                KIND_LABELS.get(kind, kind), len(sample)), flush=True)
            for item in sample[:5]:
                print("  leaf_type=%s id=%s title=%s is_score=%s deadline=%s "
                      "unfinished=%s scored=%s sources=%s" % (
                          item.leaf_type, item.leaf_id or item.activity_id,
                          item.title, item.scored, format_ms(item.deadline_ms),
                          item.unfinished, item.scored, ",".join(item.sources)),
                      flush=True)
    # Activity field diagnostics.
    activities = snapshot.get("activities") or []
    if activities:
        first = activities[0]
        content = first.get("content")
        print("\nactivity[0] keys:", sorted(str(k) for k in first.keys()), flush=True)
        if isinstance(content, dict):
            print("activity[0].content keys:", sorted(str(k) for k in content.keys()),
                  flush=True)
        print("activity types:", snapshot_summary(snapshot).get("activity_types"),
              flush=True)
    return 0


def cmd_scan(args: argparse.Namespace, cfg: dict[str, Any], data_dir: Path) -> int:
    course, client, snapshot = _fetch_snapshot(args, cfg, data_dir)
    raw_path = write_snapshot(data_dir, "raw", snapshot)
    items = build_items(snapshot)
    include_unknown = bool(getattr(args, "include_unknown_score", False))
    targets = filter_items(items, cfg, include_unknown_score=include_unknown)
    summary = snapshot_summary(snapshot)
    print("课程: %s | classroom_id=%s" % (course.name, course.classroom_id), flush=True)
    print("原始快照: %s" % raw_path, flush=True)
    print("原始统计: " + json.dumps({
        "leaf_count": summary.get("leaf_count"),
        "leaf_types": summary.get("leaf_types"),
        "activity_count": summary.get("activity_count"),
        "activity_types": summary.get("activity_types"),
    }, ensure_ascii=False), flush=True)
    print("归一化统计: " + json.dumps(summary.get("items"), ensure_ascii=False), flush=True)
    print("筛选结果: %d 条（未完成 + 仅计分 + 考试/讨论/作业）" % len(targets), flush=True)
    print("按题型: " + json.dumps(summarize(targets).get("by_kind"), ensure_ascii=False),
          flush=True)
    print("\n序号\t题型\t标题\t截止\t未完成\t计分\tID", flush=True)
    for idx, item in enumerate(targets, 1):
        print("%d\t%s\t%s\t%s\t%s\t%s\t%s" % (
            idx, KIND_LABELS.get(item.kind, item.kind), item.title,
            format_ms(item.deadline_ms) or "-", item.unfinished, item.scored,
            item.leaf_id or item.activity_id or item.id), flush=True)
    out_path = data_dir / "snapshots" / ("scan_%s.json" % time.strftime("%Y%m%d_%H%M%S"))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({
        "course": course.to_dict(),
        "raw_snapshot": str(raw_path),
        "counts": summary,
        "target_count": len(targets),
        "targets": [item.to_dict() for item in targets],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n识别结果: %s" % out_path, flush=True)
    print("API key 状态: %s" % ("已配置" if get_deepseek_key(cfg) else "未配置"), flush=True)
    return 0


def cmd_browser_probe(args: argparse.Namespace, cfg: dict[str, Any], data_dir: Path) -> int:
    from .browser import probe_course_page
    session = _require_session(data_dir, cfg)
    client = _client_from_session(cfg, session)
    client.verify()
    course = _choose_course(client, cfg, args)
    return probe_course_page(args, cfg, data_dir, course, session, client)


def cmd_discussion(args: argparse.Namespace, cfg: dict[str, Any], data_dir: Path) -> int:
    session = _require_session(data_dir, cfg)
    client = _client_from_session(cfg, session)
    client.verify()
    course = _choose_course(client, cfg, args)
    classroom = client.get_classroom(course.classroom_id)
    result = complete_discussion(
        cfg=cfg,
        data_dir=data_dir,
        course=course,
        classroom=classroom,
        sessionid=str(session["sessionid"]),
        base_url=str(session.get("base_url") or cfg.get("base_url") or ""),
        leaf_id=str(args.leaf_id),
        do_submit=bool(args.submit),
        model=args.model,
        yes=bool(args.yes),
    )
    print("结果状态: %s" % result.get("status", "submitted" if result.get("submitted") else "dry-run"),
          flush=True)
    return 0


def cmd_homework(args: argparse.Namespace, cfg: dict[str, Any], data_dir: Path) -> int:
    session = _require_session(data_dir, cfg)
    client = _client_from_session(cfg, session)
    client.verify()
    course = _choose_course(client, cfg, args)
    classroom = client.get_classroom(course.classroom_id)
    result = complete_homework(
        cfg=cfg,
        data_dir=data_dir,
        course=course,
        classroom=classroom,
        sessionid=str(session["sessionid"]),
        base_url=str(session.get("base_url") or cfg.get("base_url") or ""),
        leaf_id=str(args.leaf_id),
        do_submit=bool(args.submit),
        model=args.model,
        yes=bool(args.yes),
    )
    print("结果状态: %s" % result.get("status", "submitted"), flush=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="yuketang_agent",
        description="雨课堂任务识别与辅助完成工具（课程无关）")
    parser.add_argument("--config", help="配置文件路径（默认项目根目录 config.json）")
    parser.add_argument("--data-dir", help="数据目录（默认 config 中的 data_dir）")
    parser.add_argument("--verbose", action="store_true", help="输出调试日志")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("login", help="二维码登录雨课堂").add_argument(
        "--region", choices=list(REGIONS.keys()), help="覆盖配置中的区域")
    sub.add_parser("status", help="检查登录会话和账号")
    sub.add_parser("courses", help="列出课程")
    sub.add_parser("logout", help="清除本地登录会话和二维码")
    sp = sub.add_parser("llm-test", help="使用已配置的 API key 测试模型连接")
    sp.add_argument("--model", help="覆盖配置中的模型名")

    for name, help_text in (("probe", "读取原始接口数据并打印字段诊断"),
                            ("scan", "识别未完成且仅计分的考试/讨论/作业"),
                            ("browser-probe", "用 Playwright 打开课程页面并抓取请求/截图")):
        sp = sub.add_parser(name, help=help_text)
        sp.add_argument("--course", help="课程名关键词（覆盖配置）")
        sp.add_argument("--course-id", help="classroom_id（优先于课程名）")
        if name == "scan":
            sp.add_argument("--include-unknown-score", action="store_true",
                            help="把计分状态未知的未完成任务也列出")
        if name == "browser-probe":
            sp.add_argument("--url", help="要打开的课程页面 URL")
            sp.add_argument("--wait", type=float, default=20.0,
                            help="打开页面后等待秒数")
            sp.add_argument("--no-open", action="store_true", help="不显示浏览器窗口")
    sp = sub.add_parser("discussion", help="生成并提交一条讨论回答（默认只生成不提交）")
    sp.add_argument("--course", help="课程名关键词（覆盖配置）")
    sp.add_argument("--course-id", help="classroom_id（优先于课程名）")
    sp.add_argument("--leaf-id", required=True, help="讨论任务的 leaf id")
    sp.add_argument("--model", help="DeepSeek 模型（默认使用配置）")
    sp.add_argument("--submit", action="store_true", help="提交到雨课堂")
    sp.add_argument("--yes", action="store_true", help="提交前不再交互确认")
    sp = sub.add_parser("homework", help="生成并提交一份作业（默认只展示题目和生成的答案）")
    sp.add_argument("--course", help="课程名关键词（覆盖配置）")
    sp.add_argument("--course-id", help="classroom_id（优先于课程名）")
    sp.add_argument("--leaf-id", required=True, help="作业任务的 leaf id")
    sp.add_argument("--model", help="覆盖配置中的模型名")
    sp.add_argument("--submit", action="store_true", help="提交到雨课堂")
    sp.add_argument("--yes", action="store_true", help="提交前不再交互确认")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    try:
        cfg, config_path = load_config(args.config)
        cfg["_config_path"] = str(config_path)
        data_dir = resolve_data_dir(cfg, config_path, args.data_dir)
        setup_logging(data_dir, args.verbose)
    except Exception as exc:
        print("读取配置失败: %s" % exc, file=sys.stderr)
        return 1
    try:
        if args.command == "login":
            return cmd_login(args, cfg, data_dir)
        if args.command == "status":
            return cmd_status(args, cfg, data_dir)
        if args.command == "courses":
            return cmd_courses(args, cfg, data_dir)
        if args.command == "logout":
            return cmd_logout(args, cfg, data_dir)
        if args.command == "llm-test":
            return cmd_llm_test(args, cfg, data_dir)
        if args.command == "probe":
            return cmd_probe(args, cfg, data_dir)
        if args.command == "scan":
            return cmd_scan(args, cfg, data_dir)
        if args.command == "browser-probe":
            return cmd_browser_probe(args, cfg, data_dir)
        if args.command == "discussion":
            return cmd_discussion(args, cfg, data_dir)
        if args.command == "homework":
            return cmd_homework(args, cfg, data_dir)
    except CourseLookupError as exc:
        print("课程选择失败: %s" % exc, file=sys.stderr)
        print_candidates(exc)
        return 2
    except YktError as exc:
        print("操作失败: %s" % exc, file=sys.stderr)
        if exc.next_action:
            print("下一步: %s" % exc.next_action, file=sys.stderr)
        return 1
    except ActionError as exc:
        print("操作失败: %s" % exc, file=sys.stderr)
        return 1
    except DeepSeekError as exc:
        print("模型调用失败: %s" % exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130
    except Exception as exc:
        if args.verbose:
            import traceback
            traceback.print_exc()
        else:
            print("未预期错误: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1
    parser.print_help()
    return 2
