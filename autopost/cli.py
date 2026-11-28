"""Command line interface: `autopost <command>`."""

from __future__ import annotations

import argparse
import json
import sys
import textwrap
from pathlib import Path

from . import __version__, editor, pipeline, reels, scheduler
from .config import PLATFORMS, Config
from .project import VIDEO_EXTS
from .style import StyleStore


def _platform_list(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    items = [p.strip().lower() for p in raw.split(",") if p.strip()]
    bad = [p for p in items if p not in PLATFORMS]
    if bad:
        raise SystemExit(f"Unknown platform(s): {', '.join(bad)}. Choose from {', '.join(PLATFORMS)}")
    return items


def cmd_config(args, cfg: Config) -> int:
    if args.action == "show":
        print(json.dumps(cfg.public(), indent=2))
    elif args.action == "set":
        cfg.set_dotted(args.key, args.value)
        cfg.save()
        print(f"{args.key} updated")
    elif args.action == "path":
        print(cfg.path)
    return 0


def cmd_add(args, cfg: Config) -> int:
    project = pipeline.open_project(cfg)
    paths: list[Path] = []
    for raw in args.paths:
        p = Path(raw).expanduser()
        if p.is_dir():
            paths += sorted(x for x in p.iterdir() if x.suffix.lower() in VIDEO_EXTS)
        else:
            paths.append(p)
    for p in paths:
        try:
            v = project.add_file(p, move=args.move)
            print(f"added {v.id}: {v.file} ({v.orientation or '?'}, {v.duration:.0f}s)")
        except (ValueError, OSError) as exc:
            print(f"skipped {p}: {exc}", file=sys.stderr)
    project.save()
    print(f"Queue folder: {project.folder}")
    return 0


def cmd_list(args, cfg: Config) -> int:
    project = pipeline.open_project(cfg)
    if not project.videos:
        print(f"Queue is empty ({project.folder}). Add videos with: autopost add <files>")
        return 0
    if args.json:
        from dataclasses import asdict

        print(json.dumps([asdict(v) for v in project.videos], indent=2, ensure_ascii=False))
        return 0
    for i, v in enumerate(project.videos, 1):
        when = v.when.strftime("%a %Y-%m-%d %H:%M") if v.when else "not scheduled"
        flag = "*" if v.manual_time else " "
        print(f"{i:>3}. {v.id}  {when}{flag}  [{v.status}]  {v.file}")
        if v.caption:
            print(textwrap.indent(textwrap.shorten(v.caption, 110), "       "))
    print("\n* = time picked by hand")
    return 0


def cmd_captions(args, cfg: Config) -> int:
    project = pipeline.open_project(cfg)
    only = [project.get(r) for r in args.videos] if args.videos else None
    pipeline.run_captions(project, cfg, force=args.force or bool(only), only=only)
    return 0


def cmd_caption_edit(args, cfg: Config) -> int:
    project = pipeline.open_project(cfg)
    v = project.get(args.video)
    if args.caption is not None:
        v.caption, v.caption_source = args.caption, "edited"
    if args.title is not None:
        v.title = args.title
    if args.hashtags is not None:
        v.hashtags = [t.strip().lstrip("#") for t in args.hashtags.split(",") if t.strip()]
    project.save()
    print(f"{v.id} updated")
    return 0


def cmd_thumbs(args, cfg: Config) -> int:
    project = pipeline.open_project(cfg)
    if args.video:
        v = project.get(args.video)
        pipeline.set_thumbnail(project, v, at=args.at, image=Path(args.image) if args.image else None)
        project.save()
        print(f"{v.id}: cover saved as {v.thumbnail}")
    else:
        pipeline.run_thumbnails(project, force=args.force)
    return 0


def cmd_reel(args, cfg: Config) -> int:
    project = pipeline.open_project(cfg)
    only = [project.get(r) for r in args.videos] if args.videos else None
    if args.undo:
        for v in only or [v for v in project.videos if v.original_file]:
            pipeline.undo_reel(project, v)
            print(f"{v.id}: back to the original {v.file}")
        project.save()
        return 0
    overrides = {k: v for k, v in {"mode": args.mode, "position": args.position, "zoom": args.zoom}.items()
                 if v is not None}
    if args.preview:
        for v in only or [v for v in project.videos if reels.needs_reel(v.orientation, True) or v.original_file]:
            src = project.file_path(v.original_file or v.file)
            out = project.folder / f"{src.stem}.reel-preview.jpg"
            reels.preview_frame(src, out, mode=overrides.get("mode", cfg.reels["mode"]),
                                position=overrides.get("position", cfg.reels["position"]),
                                zoom=overrides.get("zoom", cfg.reels["zoom"]), size=cfg.reels["size"])
            print(f"{v.id}: preview saved to {out}")
        return 0
    if args.save:
        cfg.update({"reels": overrides})
        cfg.save()
    pipeline.run_reels(project, cfg, force=args.force or bool(only) or bool(overrides), only=only, **overrides)
    project.save()
    return 0


def _edit_overrides(args) -> dict:
    flags = {"subtitles": args.subtitles, "cut_silences": args.cut, "hook": args.hook_on,
             "normalize_audio": args.normalize, "position": args.position}
    out = {k: v for k, v in flags.items() if v is not None}
    if args.music is not None:
        out["music_file"] = str(Path(args.music).expanduser().resolve()) if args.music else ""
    if args.logo is not None:
        out["watermark_file"] = str(Path(args.logo).expanduser().resolve()) if args.logo else ""
    return out


def cmd_autoedit(args, cfg: Config) -> int:
    project = pipeline.open_project(cfg)
    only = [project.get(r) for r in args.videos] if args.videos else None
    if args.hook is not None:
        for v in only or project.videos:
            v.hook, v.edit_stale = args.hook, bool(v.pre_edit_file)
    if args.undo:
        for v in only or [v for v in project.videos if v.pre_edit_file]:
            pipeline.undo_edit(project, v)
            print(f"{v.id}: back to the unedited {v.file}")
        project.save()
        return 0
    overrides = _edit_overrides(args)
    if args.save:
        cfg.update({"edit": overrides})
        cfg.save()
        overrides = {}
    if args.preview:
        o = pipeline.edit_options(cfg, **overrides)
        for v in only or project.videos:
            src = project.file_path(v.pre_edit_file or v.file)
            out = project.folder / f"{src.stem}.edit-preview.jpg"
            editor.preview_still(src, out, pipeline.subtitle_cues(cfg, v), pipeline.hook_text(cfg, v), o)
            print(f"{v.id}: preview saved to {out}")
        project.save()
        return 0
    pipeline.run_edits(project, cfg, force=args.force or bool(overrides), only=only, **overrides)
    pipeline.run_thumbnails(project)
    project.save()
    return 0


def cmd_subtitles(args, cfg: Config) -> int:
    project = pipeline.open_project(cfg)
    v = project.get(args.video)
    cues = pipeline.subtitle_cues(cfg, v)
    if args.set is not None:
        text = sys.stdin.read() if args.set == "-" else Path(args.set).read_text(encoding="utf-8")
        lines = [ln.rstrip() for ln in text.rstrip("\n").split("\n")]
        if len(lines) != len(cues):
            print(f"Expected {len(cues)} lines (one per subtitle), got {len(lines)}.", file=sys.stderr)
            return 1
        v.cues = [editor.set_cue_text(c, ln) for c, ln in zip(cues, lines)]
        v.edit_stale = bool(v.pre_edit_file)
        project.save()
        print(f"{v.id}: subtitles updated. Run `autopost autoedit {v.id}` to burn them in.")
        return 0
    if args.reset:
        v.cues = []
        pipeline.subtitle_cues(cfg, v)
        v.edit_stale = bool(v.pre_edit_file)
        project.save()
        print(f"{v.id}: subtitles rebuilt from the transcript")
        return 0
    if not cues:
        print("No subtitles yet (needs a Groq key and speech in the video; run `autopost captions`).")
        return 0
    for c in cues:
        print(editor.cue_text(c))
    project.save()
    return 0


def cmd_schedule(args, cfg: Config) -> int:
    changes = {k: v for k, v in {
        "days": args.days, "start_date": args.start, "per_day": args.per_day, "timezone": args.tz,
        "min_gap_minutes": args.gap, "jitter_minutes": args.jitter,
    }.items() if v is not None}
    if args.custom_days:
        names = [d.strip()[:3].title() for d in args.custom_days.split(",")]
        changes["custom_days"] = [scheduler.DAY_NAMES.index(n) for n in names]
        changes["days"] = "custom"
    if args.window:
        start, end = args.window.split("-")
        changes["window_start"], changes["window_end"] = start.strip(), end.strip()
    if changes:
        cfg.update({"schedule": changes})
        scheduler.ScheduleSettings.from_config(cfg.schedule).weekdays  # validate before saving
        cfg.save()
    project = pipeline.open_project(cfg)
    pipeline.run_schedule(project, cfg, reset_manual=args.reset)
    return cmd_list(argparse.Namespace(json=False), cfg)


def cmd_set_time(args, cfg: Config) -> int:
    project = pipeline.open_project(cfg)
    v = project.get(args.video)
    if args.when.lower() in {"auto", "clear"}:
        v.manual_time, v.scheduled_at = False, ""
        print(f"{v.id}: back to automatic timing (run schedule)")
    else:
        tz = pipeline.schedule_settings(cfg).tz
        dt = scheduler.parse_user_time(args.when, tz)
        v.scheduled_at, v.manual_time = dt.isoformat(timespec="minutes"), True
        print(f"{v.id}: {dt:%a %Y-%m-%d %H:%M} ({scheduler.zone_name(tz)})")
    project.save()
    return 0


def cmd_move(args, cfg: Config) -> int:
    project = pipeline.open_project(cfg)
    delta = {"up": -1, "down": 1, "top": -10**6, "bottom": 10**6}[args.direction]
    project.move(args.video, delta)
    project.save()
    print("Order changed. Run `autopost schedule` to re-plan times.")
    return 0


def cmd_remove(args, cfg: Config) -> int:
    project = pipeline.open_project(cfg)
    v = project.remove(args.video, delete_files=args.delete)
    project.save()
    print(f"removed {v.id} ({v.file}){' and deleted its files' if args.delete else ''}")
    return 0


def cmd_affiliate(args, cfg: Config) -> int:
    project = pipeline.open_project(cfg)
    v = project.get(args.video)
    if args.tiktok_shop is not None:
        v.tiktok_shop_url = args.tiktok_shop.strip()
    if args.shopee is not None:
        v.shopee_url = args.shopee.strip()
    project.save()
    print(f"{v.id}: TikTok Shop={v.tiktok_shop_url or '-'}  Shopee={v.shopee_url or '-'}")
    return 0


def cmd_platforms(args, cfg: Config) -> int:
    project = pipeline.open_project(cfg)
    plats = _platform_list(args.platforms) or []
    if args.video:
        project.get(args.video).platforms = plats
        project.save()
    else:
        cfg.update({"platforms": plats})
        cfg.save()
    print(f"Platforms: {', '.join(plats) or '(defaults)'}")
    return 0


def cmd_style(args, cfg: Config) -> int:
    store = StyleStore()
    if args.action == "add":
        added = 0
        for f in args.files:
            added += store.add_file(Path(f))
        if args.text:
            added += store.add_text(args.text)
        if not sys.stdin.isatty() and not args.files and not args.text:
            added += store.add_text(sys.stdin.read())
        store.save()
        print(f"Added {added} example caption(s); {len(store.samples)} saved.")
    elif args.action == "notes":
        store.notes = args.text or ""
        store.save()
        print("Style notes saved.")
    elif args.action == "show":
        print(f"{len(store.samples)} example caption(s). Notes: {store.notes or '-'}")
        for s in store.samples[-5:]:
            print("---\n" + s)
    elif args.action == "clear":
        store.clear()
        store.save()
        print("Style cleared.")
    return 0


def cmd_check(args, cfg: Config) -> int:
    project = pipeline.open_project(cfg)
    issues = pipeline.run_check(project, cfg)
    return 1 if any(i.level == "error" for i in issues) else 0


def cmd_run(args, cfg: Config) -> int:
    project = pipeline.open_project(cfg)
    issues = pipeline.run_all(project, cfg)
    return 1 if any(i.level == "error" for i in issues) else 0


def cmd_handoff(args, cfg: Config) -> int:
    project = pipeline.open_project(cfg)
    try:
        result = pipeline.run_handoff(project, cfg, _platform_list(args.platforms), force=args.force)
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 1
    if args.print:
        print(result["prompt"])
    return 0


def cmd_ui(args, cfg: Config) -> int:
    from .server import serve

    serve(cfg, host=args.host, port=args.port, open_browser=not args.no_browser)
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="autopost", description="Short-form video posting assistant.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("config", help="show or change settings")
    p.add_argument("action", choices=["show", "set", "path"])
    p.add_argument("key", nargs="?")
    p.add_argument("value", nargs="?")
    p.set_defaults(func=cmd_config)

    p = sub.add_parser("add", help="copy videos (or a folder of videos) into the to-post folder")
    p.add_argument("paths", nargs="+")
    p.add_argument("--move", action="store_true", help="move instead of copy")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("list", help="show the queue")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("reel", help="turn landscape videos into vertical 9:16 reels")
    p.add_argument("videos", nargs="*", help="only these (default: every landscape video not converted yet)")
    p.add_argument("--mode", choices=reels.MODES,
                   help="blur = blurred background, crop = fill by cutting the sides, "
                        "smart = crop that follows the action, fit = plain bars")
    p.add_argument("--position", help="which part to keep: left, center, right or 0..1")
    p.add_argument("--zoom", type=float, help="blur mode: zoom the middle video in, e.g. 1.3")
    p.add_argument("--preview", action="store_true", help="save one still per video instead of converting")
    p.add_argument("--undo", action="store_true", help="go back to the original landscape video")
    p.add_argument("--force", action="store_true", help="redo videos that were already converted")
    p.add_argument("--save", action="store_true", help="make these options the default")
    p.set_defaults(func=cmd_reel)

    p = sub.add_parser("autoedit", help="subtitles, silence cuts, hook, logo, music and sound levelling")
    p.add_argument("videos", nargs="*", help="only these (default: every video not edited yet)")
    p.add_argument("--subtitles", action=argparse.BooleanOptionalAction, default=None, help="burn in subtitles")
    p.add_argument("--cut", action=argparse.BooleanOptionalAction, default=None, help="cut out silences")
    p.add_argument("--hook-on", action=argparse.BooleanOptionalAction, default=None, help="show hook text at the start")
    p.add_argument("--hook", help="hook text for these videos (blank = use the title)")
    p.add_argument("--normalize", action=argparse.BooleanOptionalAction, default=None, help="level the sound to -14 LUFS")
    p.add_argument("--music", help="background music file ('' for none)")
    p.add_argument("--logo", help="logo/watermark image ('' for none)")
    p.add_argument("--position", choices=["lower", "middle", "top"], help="where subtitles go")
    p.add_argument("--preview", action="store_true", help="save one still per video instead of rendering")
    p.add_argument("--undo", action="store_true", help="go back to the unedited video")
    p.add_argument("--force", action="store_true", help="redo videos that were already edited")
    p.add_argument("--save", action="store_true", help="make these options the default")
    p.set_defaults(func=cmd_autoedit)

    p = sub.add_parser("subtitles", help="show or fix one video's subtitle words")
    p.add_argument("video")
    p.add_argument("--set", metavar="FILE", help="file with one line per subtitle ('-' = stdin)")
    p.add_argument("--reset", action="store_true", help="rebuild from the transcript")
    p.set_defaults(func=cmd_subtitles)

    p = sub.add_parser("captions", help="transcribe videos and write SEO captions")
    p.add_argument("videos", nargs="*", help="only these (ids, numbers or file names); rewrites them")
    p.add_argument("--force", action="store_true", help="rewrite existing captions")
    p.set_defaults(func=cmd_captions)

    p = sub.add_parser("edit", help="edit a caption, title or hashtags by hand")
    p.add_argument("video")
    p.add_argument("--caption")
    p.add_argument("--title")
    p.add_argument("--hashtags", help="comma separated")
    p.set_defaults(func=cmd_caption_edit)

    p = sub.add_parser("thumbs", help="pick cover thumbnails")
    p.add_argument("video", nargs="?", help="change one video's cover")
    p.add_argument("--at", type=float, help="use the frame at this many seconds")
    p.add_argument("--image", help="use your own image")
    p.add_argument("--force", action="store_true", help="re-pick all covers")
    p.set_defaults(func=cmd_thumbs)

    p = sub.add_parser("schedule", help="plan posting times")
    p.add_argument("--days", choices=list(scheduler.DAY_PRESETS) + ["custom"])
    p.add_argument("--custom-days", help="e.g. Tue,Thu,Sat")
    p.add_argument("--start", help="first day, YYYY-MM-DD")
    p.add_argument("--window", help="daily window, e.g. 09:00-21:00")
    p.add_argument("--per-day", type=int, help="posts per day in auto-space mode (max 100)")
    p.add_argument("--gap", type=int, help="minimum minutes between posts")
    p.add_argument("--jitter", type=int, help="random +/- minutes on each time")
    p.add_argument("--tz", help="time zone, e.g. Asia/Manila (blank = this computer)")
    p.add_argument("--reset", action="store_true", help="also re-plan videos with hand-picked times")
    p.set_defaults(func=cmd_schedule)

    p = sub.add_parser("set-time", help="pick a video's time by hand ('auto' to undo)")
    p.add_argument("video")
    p.add_argument("when", help="'2026-12-01 18:30' in the schedule time zone, or 'auto'")
    p.set_defaults(func=cmd_set_time)

    p = sub.add_parser("move", help="change a video's place in the order")
    p.add_argument("video")
    p.add_argument("direction", choices=["up", "down", "top", "bottom"])
    p.set_defaults(func=cmd_move)

    p = sub.add_parser("remove", help="take a video out of the queue")
    p.add_argument("video")
    p.add_argument("--delete", action="store_true", help="also delete the files")
    p.set_defaults(func=cmd_remove)

    p = sub.add_parser("affiliate", help="attach a TikTok Shop and/or Shopee affiliate link")
    p.add_argument("video")
    p.add_argument("--tiktok-shop", help="TikTok Shop product link (TikTok post)")
    p.add_argument("--shopee", help="Shopee affiliate link (Facebook post)")
    p.set_defaults(func=cmd_affiliate)

    p = sub.add_parser("platforms", help="choose platforms (defaults, or for one video with --video)")
    p.add_argument("platforms", help="comma separated: tiktok,facebook,instagram,youtube")
    p.add_argument("--video")
    p.set_defaults(func=cmd_platforms)

    p = sub.add_parser("style", help="train the caption style on your past captions")
    p.add_argument("action", choices=["add", "notes", "show", "clear"])
    p.add_argument("files", nargs="*", help="TXT, DOCX or PDF files of past captions")
    p.add_argument("--text", help="paste captions (separate with blank lines) or style notes")
    p.set_defaults(func=cmd_style)

    p = sub.add_parser("check", help="find problems before handing off")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("run", help="run everything: reels, captions, auto edit, covers, schedule, check")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("handoff", help="write the posting plan + prompt for your browser agent")
    p.add_argument("--platforms", help="comma separated (default: your settings)")
    p.add_argument("--force", action="store_true", help="write even if the check found errors")
    p.add_argument("--print", action="store_true", help="also print the prompt")
    p.set_defaults(func=cmd_handoff)

    p = sub.add_parser("ui", help="open the drag-and-drop app in your browser")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true")
    p.set_defaults(func=cmd_ui)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = Config()
    try:
        return args.func(args, cfg) or 0
    except (KeyError, ValueError) as exc:
        print(f"Error: {exc.args[0] if exc.args else exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
