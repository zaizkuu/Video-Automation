"""The steps behind 'Run everything', shared by the CLI and the web UI."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Callable

from . import captions, checker, handoff, media, reels, scheduler
from .config import Config
from .groq_client import GroqClient, GroqError
from .project import Project, Video
from .style import StyleStore

Log = Callable[[str], None]


def _print(msg: str) -> None:
    print(msg, flush=True)


def open_project(cfg: Config, scan: bool = True) -> Project:
    project = Project(cfg.queue_dir)
    if scan and project.scan():
        project.save()
    return project


def _drop_old_cover(project: Project, v: Video) -> None:
    """After the video changes shape, an auto-picked cover no longer fits; a custom one is kept."""
    if v.thumbnail and v.thumbnail_source != "custom":
        project.file_path(v.thumbnail).unlink(missing_ok=True)
        v.thumbnail, v.thumbnail_source = "", ""


def _refresh_media(project: Project, v: Video) -> None:
    try:
        info = media.probe(project.file_path(v.file))
        v.duration, v.width, v.height, v.orientation = info.duration, info.width, info.height, info.orientation
    except media.MediaError:
        pass


def make_reel(project: Project, cfg: Config, v: Video, mode: str | None = None, position=None,
              zoom: float | None = None, log: Log = _print) -> None:
    """Create (or re-create) the vertical copy of one video."""
    opts = cfg.reels
    mode = mode or opts.get("mode", "blur")
    position = opts.get("position", "center") if position in (None, "") else position
    zoom = float(opts.get("zoom", 1.0) if zoom in (None, "") else zoom)
    source_name = v.original_file or v.file
    source = project.file_path(source_name)
    if not source.exists():
        raise media.MediaError(f"Original video is missing: {source_name}")
    log(f"[{v.id}] making a vertical {mode} version of {source_name} …")
    out, pos = reels.convert(source, reels.reel_path(source), mode=mode, position=position, zoom=zoom,
                             size=opts.get("size", "1080x1920"), crf=opts.get("crf", 20),
                             preset=opts.get("preset", "fast"), bar_color=opts.get("bar_color", "black"))
    v.original_file, v.file = source_name, out.name
    v.reel_mode, v.reel_position = mode, pos
    _drop_old_cover(project, v)
    _refresh_media(project, v)
    log(f"[{v.id}] reel ready: {out.name} ({reels.describe(mode, pos)})")


def undo_reel(project: Project, v: Video, delete: bool = True) -> None:
    if not v.original_file:
        return
    reel_file = v.file
    v.file, v.original_file, v.reel_mode, v.reel_position = v.original_file, "", "", 0.5
    if delete:
        project.file_path(reel_file).unlink(missing_ok=True)
    _drop_old_cover(project, v)
    _refresh_media(project, v)


def run_reels(project: Project, cfg: Config, log: Log = _print, force: bool = False,
              only: list[Video] | None = None, **overrides) -> int:
    """Convert every landscape video (and square ones if enabled) that is not vertical yet."""
    include_square = bool(cfg.reels.get("include_square"))
    done = 0
    for v in only or project.videos:
        if only is None:  # named videos are always (re)made; otherwise only what still needs it
            already = bool(v.original_file)
            if (already and not force) or (not already and not reels.needs_reel(v.orientation, include_square)):
                continue
        try:
            make_reel(project, cfg, v, log=log, **overrides)
        except (media.MediaError, ValueError) as exc:
            log(f"[{v.id}] could not make a reel: {exc}")
            continue
        project.save()
        done += 1
    log(f"Made {done} vertical reel(s)." if done else "No landscape videos to convert.")
    return done


def run_captions(project: Project, cfg: Config, log: Log = _print, force: bool = False,
                 only: list[Video] | None = None) -> int:
    rules = cfg.rules
    style = StyleStore()
    client: GroqClient | None = None
    if cfg.groq_api_key:
        client = GroqClient(cfg.groq_api_key)
    else:
        log("No Groq API key set: writing offline placeholder captions. Add a key for real SEO captions.")
    lang = captions.LANG_CODES.get(str(rules.get("language", "")).lower())
    done = 0
    for v in only or project.videos:
        if v.caption and not force:
            continue
        path = project.file_path(v.file)
        name = v.original_file or v.file  # the user's own file name is the better hint
        try:
            if client and (force or not v.transcript):
                log(f"[{v.id}] listening to {v.file} …")
                v.transcript = captions.transcribe_video(client, path, cfg.data["transcribe_model"], lang)
            if client:
                log(f"[{v.id}] writing caption …")
                result = captions.write_caption(client, cfg.data["caption_model"], v.transcript, name, rules, style)
            else:
                result = captions.offline_caption(name, v.transcript, rules)
        except (GroqError, media.MediaError) as exc:
            log(f"[{v.id}] caption failed: {exc}")
            continue
        v.title, v.caption = result.title, result.caption
        v.keywords, v.hashtags, v.caption_source = result.keywords, result.hashtags, result.source
        project.save()  # keep progress if a later video fails
        done += 1
    log(f"Captions written for {done} video(s).")
    return done


def run_thumbnails(project: Project, log: Log = _print, force: bool = False) -> int:
    done = 0
    for v in project.videos:
        if v.thumbnail and project.file_path(v.thumbnail).exists() and not force:
            continue
        try:
            out = media.auto_cover(project.file_path(v.file), duration=v.duration or None)
        except media.MediaError as exc:
            log(f"[{v.id}] thumbnail failed: {exc}")
            continue
        v.thumbnail, v.thumbnail_source = out.name, "auto"
        done += 1
    project.save()
    log(f"Cover thumbnails picked for {done} video(s).")
    return done


def set_thumbnail(project: Project, v: Video, at: float | None = None, image: Path | None = None) -> None:
    video_path = project.file_path(v.file)
    if image:
        out = media.custom_cover(video_path, Path(image))
        v.thumbnail_source = "custom"
    elif at is not None:
        out = media.frame_cover(video_path, at)
        v.thumbnail_source = f"frame@{at:g}"
    else:
        out = media.auto_cover(video_path, duration=v.duration or None)
        v.thumbnail_source = "auto"
    v.thumbnail = out.name


def schedule_settings(cfg: Config) -> scheduler.ScheduleSettings:
    return scheduler.ScheduleSettings.from_config(cfg.schedule)


def run_schedule(project: Project, cfg: Config, log: Log = _print, reset_manual: bool = False,
                 now: datetime | None = None) -> int:
    s = schedule_settings(cfg)
    n = scheduler.apply_schedule(project.videos, s, now=now, reset_manual=reset_manual)
    project.save()
    mode = "one day" if n < s.one_day_threshold else f"auto-space, up to {min(s.per_day, 100)}/day"
    log(f"Scheduled {n} video(s) ({mode}) in {scheduler.zone_name(s.tz)}.")
    return n


def run_check(project: Project, cfg: Config, log: Log = _print) -> list[checker.Issue]:
    issues = checker.check(project, cfg.platforms, cfg.schedule, rules=cfg.rules)
    for i in issues:
        log(f"  {'✗' if i.level == 'error' else '!'} {i.video_id or '-'}: {i.message}")
    log(f"Check: {checker.summarize(issues)}")
    statuses = {i.video_id for i in issues if i.level == "error"}
    for v in project.videos:
        if v.status != "handed_off":
            v.status = "new" if v.id in statuses else "ready"
    project.save()
    return issues


def run_all(project: Project, cfg: Config, log: Log = _print) -> list[checker.Issue]:
    if cfg.reels.get("auto", True):
        run_reels(project, cfg, log)
    run_captions(project, cfg, log)
    run_thumbnails(project, log)
    run_schedule(project, cfg, log)
    return run_check(project, cfg, log)


def run_handoff(project: Project, cfg: Config, platforms: list[str] | None = None, log: Log = _print,
                force: bool = False) -> dict:
    platforms = platforms or cfg.platforms
    issues = checker.check(project, platforms, cfg.schedule, rules=cfg.rules)
    errors = [i for i in issues if i.level == "error"]
    if errors and not force:
        raise RuntimeError(f"Fix {len(errors)} error(s) first (run check), or use --force.")
    tz_name = scheduler.zone_name(schedule_settings(cfg).tz)
    result = handoff.write_handoff(project, platforms, cfg.rules, tz_name)
    for v in project.videos:
        v.status = "handed_off"
    project.history.append({"at": datetime.now().isoformat(timespec="seconds"), "event": "handoff",
                            "posts": len(project.videos), "platforms": platforms})
    project.save()
    log("Hand-off files written:\n  " + "\n  ".join(result["files"]))
    return result
