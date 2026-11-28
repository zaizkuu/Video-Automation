"""The steps behind 'Run everything', shared by the CLI and the web UI."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Callable

from . import captions, checker, editor, handoff, media, reels, scheduler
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
    undo_edit(project, v)  # an edit made from the old shape is out of date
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
    undo_edit(project, v)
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


def with_model(cfg: Config, client: GroqClient, kind: str, call: Callable, log: Log = _print):
    """Run call(model); if Groq says the model is gone, switch to an available one and remember it."""
    key = "caption_model" if kind == "chat" else "transcribe_model"
    try:
        return call(cfg.data[key])
    except GroqError as exc:
        if not exc.model_missing:
            raise
        new = client.pick_model(kind)
        if new == cfg.data[key]:
            raise
        log(f"Groq model {cfg.data[key]} is not available; switching to {new} (saved in settings).")
        cfg.data[key] = new
        cfg.save()
        return call(new)


def run_captions(project: Project, cfg: Config, log: Log = _print, force: bool = False,
                 only: list[Video] | None = None) -> int:
    rules = cfg.rules
    style = StyleStore()
    client: GroqClient | None = None
    if cfg.groq_api_key:
        client = GroqClient(cfg.groq_api_key)
    else:
        log("No Groq API key set: writing offline placeholder captions. Add a key for real SEO captions.")
    done = 0
    for v in only or project.videos:
        if v.caption and not force:
            continue
        name = v.original_file or v.file  # the user's own file name is the better hint
        try:
            if client and (force or not v.transcript or not v.words):
                transcribe(project, cfg, v, client, log)
            if client:
                log(f"[{v.id}] writing caption …")
                result = with_model(cfg, client, "chat", lambda m: captions.write_caption(
                    client, m, v.transcript, name, rules, style), log)
            else:
                result = captions.offline_caption(name, v.transcript, rules)
        except (GroqError, media.MediaError) as exc:
            log(f"[{v.id}] caption failed: {exc}")
            continue
        old_hook = hook_text(cfg, v)
        v.title, v.caption, v.ai_hook = result.title, result.caption, result.hook
        if v.pre_edit_file and cfg.edit.get("hook") and hook_text(cfg, v) != old_hook:
            v.edit_stale = True  # the hook burned into the video came from the old caption
        v.keywords, v.hashtags, v.caption_source = result.keywords, result.hashtags, result.source
        project.save()  # keep progress if a later video fails
        done += 1
    log(f"Captions written for {done} video(s).")
    return done


def transcribe(project: Project, cfg: Config, v: Video, client: GroqClient, log: Log = _print) -> None:
    """Speech to text with word timings, always from the unedited video (timings match it)."""
    lang = captions.LANG_CODES.get(str(cfg.rules.get("language", "")).lower())
    source = v.pre_edit_file or v.file
    log(f"[{v.id}] listening to {source} …")
    v.transcript, v.words = with_model(cfg, client, "transcribe", lambda m: captions.transcribe_video(
        client, project.file_path(source), m, lang), log)
    v.cues = []  # rebuilt from the new words


def subtitle_cues(cfg: Config, v: Video) -> list[dict]:
    if not v.cues and v.words:
        e = cfg.edit
        v.cues = editor.build_cues(v.words, int(e.get("words_per_caption", 3)), int(e.get("max_chars", 18)))
    return v.cues


def hook_text(cfg: Config, v: Video) -> str:
    if v.hook.strip():
        return v.hook.strip()
    if not cfg.edit.get("hook_from_title", True):
        return ""
    return (v.ai_hook or v.title).strip()


def edit_options(cfg: Config, **overrides) -> editor.EditOptions:
    return editor.EditOptions.from_config({**cfg.edit, **overrides})


def auto_edit(project: Project, cfg: Config, v: Video, log: Log = _print, **overrides) -> bool:
    """Render the auto-edited copy of one video. Returns False when there was nothing to do."""
    o = edit_options(cfg, **overrides)
    if o.subtitles and not v.words and cfg.groq_api_key:
        transcribe(project, cfg, v, GroqClient(cfg.groq_api_key), log)
    if o.subtitles and not v.words:
        log(f"[{v.id}] no subtitles: {'no speech found' if cfg.groq_api_key else 'add a Groq key to get them'}")
    source_name = v.pre_edit_file or v.file
    source = project.file_path(source_name)
    out = source.with_name(f"{source.stem}.edit.mp4")
    log(f"[{v.id}] editing {source_name} …")
    plan = editor.render(source, out, subtitle_cues(cfg, v), hook_text(cfg, v), o,
                         srt_out=source.with_name(f"{source.stem}.edit.srt"))
    if plan is None:
        log(f"[{v.id}] nothing to edit (all edit options are off)")
        return False
    v.pre_edit_file, v.file = source_name, out.name
    v.edit_summary, v.edit_stale = plan.summary(media.probe(source).duration), False
    _refresh_media(project, v)
    log(f"[{v.id}] edited: {v.edit_summary}")
    return True


def undo_edit(project: Project, v: Video, delete: bool = True) -> None:
    if not v.pre_edit_file:
        return
    edited = v.file
    v.file, v.pre_edit_file, v.edit_summary, v.edit_stale = v.pre_edit_file, "", "", False
    if delete:
        project.file_path(edited).unlink(missing_ok=True)
        project.file_path(edited).with_suffix(".srt").unlink(missing_ok=True)
    _refresh_media(project, v)


def run_edits(project: Project, cfg: Config, log: Log = _print, force: bool = False,
              only: list[Video] | None = None, **overrides) -> int:
    """Auto-edit every video that is not edited yet (or out of date, or all with force)."""
    done = 0
    for v in only or project.videos:
        if only is None and (v.edit_skip or (v.pre_edit_file and not v.edit_stale and not force)):
            continue
        try:
            if auto_edit(project, cfg, v, log, **overrides):
                done += 1
        except (media.MediaError, GroqError, ValueError) as exc:
            log(f"[{v.id}] edit failed: {exc}")
            continue
        project.save()
    log(f"Edited {done} video(s).")
    return done


def _cover_source(project: Project, v: Video) -> Path:
    """Covers come from the unedited video so they don't show half a subtitle."""
    return project.file_path(v.pre_edit_file or v.file)


def run_thumbnails(project: Project, log: Log = _print, force: bool = False) -> int:
    done = 0
    for v in project.videos:
        if v.thumbnail and project.file_path(v.thumbnail).exists() and not force:
            continue
        try:
            out = media.auto_cover(_cover_source(project, v))
        except media.MediaError as exc:
            log(f"[{v.id}] thumbnail failed: {exc}")
            continue
        v.thumbnail, v.thumbnail_source = out.name, "auto"
        done += 1
    project.save()
    log(f"Cover thumbnails picked for {done} video(s).")
    return done


def set_thumbnail(project: Project, v: Video, at: float | None = None, image: Path | None = None) -> None:
    video_path = _cover_source(project, v)
    if image:
        out = media.custom_cover(video_path, Path(image))
        v.thumbnail_source = "custom"
    elif at is not None:
        out = media.frame_cover(video_path, at)
        v.thumbnail_source = f"frame@{at:g}"
    else:
        out = media.auto_cover(video_path)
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
    if cfg.edit.get("auto", True):
        run_edits(project, cfg, log)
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
