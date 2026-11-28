"""Local web app (http://127.0.0.1:8765). Standard library only; binds to localhost."""

from __future__ import annotations

import json
import mimetypes
import secrets
import threading
import traceback
import webbrowser
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from . import checker, editor, pipeline, reels, scheduler
from .config import app_dir
from .config import PLATFORMS, Config
from .project import VIDEO_EXTS, Project, safe_name
from .style import StyleStore

WEB_DIR = Path(__file__).parent / "web"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
STYLE_EXTS = {".txt", ".md", ".docx", ".pdf"}
MUSIC_EXTS = {".mp3", ".m4a", ".wav", ".aac", ".ogg", ".flac"}
LOGO_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class App:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.RLock()
        self.job = {"running": False, "step": "", "log": [], "error": ""}
        self.last_issues: list[dict] = []

    # --- helpers -------------------------------------------------------
    def project(self) -> Project:
        # never pick up files from the folder while a step is writing to it
        return pipeline.open_project(self.cfg, scan=not self.job["running"])

    def tz(self):
        return pipeline.schedule_settings(self.cfg).tz

    def log(self, msg: str) -> None:
        with self.lock:
            self.job["log"] = (self.job["log"] + [msg])[-200:]

    def ensure_idle(self) -> None:
        if self.job["running"]:
            raise ApiError(409, "Busy: wait for the current step to finish")

    def state(self) -> dict:
        project = self.project()
        tz = self.tz()
        videos = []
        for i, v in enumerate(project.videos, 1):
            d = asdict(v)
            d.pop("words", None)  # big; the UI only needs the subtitle lines
            d.pop("cues", None)
            d["subtitle_lines"] = [editor.cue_text(c) for c in pipeline.subtitle_cues(self.cfg, v)]
            when = v.when.astimezone(tz) if v.when else None
            d["index"] = i
            d["local_time"] = when.strftime("%Y-%m-%dT%H:%M") if when else ""
            d["local_label"] = when.strftime("%a %d %b, %H:%M") if when else ""
            d["thumb_url"] = f"/media/{quote(v.thumbnail)}" if v.thumbnail else ""
            videos.append(d)
        style = StyleStore()
        return {
            "config": self.cfg.public(),
            "timezone": scheduler.zone_name(tz),
            "local_timezone": scheduler.zone_name(scheduler.local_zone()),
            "queue_dir": str(project.folder),
            "platforms_all": PLATFORMS,
            "style": {"count": len(style.samples), "notes": style.notes},
            "videos": videos,
            "issues": self.last_issues,
            "job": dict(self.job),
        }

    # --- background steps ---------------------------------------------
    def start_job(self, step: str, force: bool = False, opts: dict | None = None) -> None:
        opts = opts or {}
        with self.lock:
            self.ensure_idle()
            self.job = {"running": True, "step": step, "log": [], "error": ""}

        def work():
            try:
                project = pipeline.open_project(self.cfg)
                if step == "run":
                    issues = pipeline.run_all(project, self.cfg, self.log)
                elif step in ("reels", "reel"):
                    only = [project.get(opts["id"])] if step == "reel" else None
                    overrides = {k: opts[k] for k in ("mode", "position", "zoom") if opts.get(k) not in (None, "")}
                    pipeline.run_reels(project, self.cfg, self.log, force=force or step == "reel", only=only,
                                       **overrides)
                    pipeline.run_thumbnails(project, self.log)  # new covers for the new shape
                    issues = None
                elif step in ("edits", "edit"):
                    only = [project.get(opts["id"])] if step == "edit" else None
                    pipeline.run_edits(project, self.cfg, self.log, force=force, only=only)
                    pipeline.run_thumbnails(project, self.log)
                    issues = None
                elif step == "captions":
                    pipeline.run_captions(project, self.cfg, self.log, force=force)
                    issues = None
                elif step == "thumbs":
                    pipeline.run_thumbnails(project, self.log, force=force)
                    issues = None
                elif step == "schedule":
                    pipeline.run_schedule(project, self.cfg, self.log, reset_manual=force)
                    issues = pipeline.run_check(project, self.cfg, self.log)
                elif step == "check":
                    issues = pipeline.run_check(project, self.cfg, self.log)
                else:
                    raise ValueError(f"Unknown step {step}")
                if issues is not None:
                    self.last_issues = [i.to_dict() for i in issues]
            except Exception as exc:  # surface any failure in the UI
                self.log(f"Error: {exc}")
                self.job["error"] = str(exc)
                traceback.print_exc()
            finally:
                self.job["running"] = False

        threading.Thread(target=work, daemon=True).start()

    # --- mutations ----------------------------------------------------
    def update_video(self, body: dict) -> None:
        with self.lock:
            self.ensure_idle()
            project = self.project()
            v = project.get(body["id"])
            if "title" in body:
                v.title = str(body["title"])[:100]
            if "caption" in body and body["caption"] != v.caption:
                v.caption, v.caption_source = str(body["caption"]), "edited"
            if "hashtags" in body:
                raw = body["hashtags"]
                items = raw if isinstance(raw, list) else str(raw).replace(",", " ").split()
                v.hashtags = [t.strip().lstrip("#") for t in items if t.strip().lstrip("#")]
            if "local_time" in body:
                value = str(body["local_time"]).strip()
                if value:
                    dt = scheduler.parse_user_time(value, self.tz())
                    v.scheduled_at, v.manual_time = dt.isoformat(timespec="minutes"), True
                else:
                    v.scheduled_at, v.manual_time = "", False
            if "hook" in body and str(body["hook"]) != v.hook:
                v.hook, v.edit_stale = str(body["hook"])[:150], bool(v.pre_edit_file)
            if "subtitles" in body:
                cues = pipeline.subtitle_cues(self.cfg, v)
                lines = [ln.strip() for ln in str(body["subtitles"]).rstrip("\n").split("\n")]
                if len(lines) != len(cues):
                    raise ApiError(400, f"Keep one line per subtitle: expected {len(cues)} lines, got {len(lines)}")
                if lines != [editor.cue_text(c) for c in cues]:
                    v.cues = [editor.set_cue_text(c, ln) for c, ln in zip(cues, lines)]
                    v.edit_stale = bool(v.pre_edit_file)
            if "edit_skip" in body:
                v.edit_skip = bool(body["edit_skip"])
            if "manual_time" in body and not body["manual_time"]:
                v.manual_time = False
            for key in ("tiktok_shop_url", "shopee_url"):
                if key in body:
                    setattr(v, key, str(body[key]).strip())
            if "platforms" in body:
                v.platforms = [p for p in body["platforms"] if p in PLATFORMS]
            project.save()

    def update_settings(self, body: dict) -> None:
        with self.lock:
            self.ensure_idle()
            body = dict(body)
            key = str(body.pop("groq_api_key", "") or "").strip()
            for k in ("groq_api_key_set", "groq_api_key_hint"):
                body.pop(k, None)
            allowed = {"rules", "schedule", "reels", "edit", "platforms", "queue_dir", "caption_model", "transcribe_model"}
            changes = {k: v for k, v in body.items() if k in allowed}
            if key:
                changes["groq_api_key"] = key
            if "platforms" in changes:
                changes["platforms"] = [p for p in changes["platforms"] if p in PLATFORMS]
            old = json.loads(json.dumps(self.cfg.data))
            self.cfg.update(changes)
            try:
                s = pipeline.schedule_settings(self.cfg)
                s.weekdays, s.tz  # noqa: B018 - validate
                scheduler.parse_hhmm(s.window_start), scheduler.parse_hhmm(s.window_end)
                r = self.cfg.reels
                if r.get("mode") not in reels.MODES:
                    raise ValueError(f"Unknown reel mode {r.get('mode')}")
                reels.parse_size(r.get("size", "1080x1920")), reels.parse_position(r.get("position"))
                e = self.cfg.edit
                for key in ("text_color", "highlight_color", "outline_color", "hook_text_color", "hook_box_color"):
                    editor.ass_color(e.get(key, "#FFFFFF"))
                if e.get("position") not in ("lower", "middle", "top"):
                    raise ValueError("Subtitle position must be lower, middle or top")
            except (ValueError, TypeError) as exc:
                self.cfg.data = old
                raise ApiError(400, str(exc)) from exc
            self.cfg.save()

    def save_upload(self, handler: "Handler", folder: Path, name: str, exts: set[str]) -> Path:
        name = safe_name(Path(unquote(name)).name)
        if Path(name).suffix.lower() not in exts:
            raise ApiError(400, f"Unsupported file type: {name}")
        length = int(handler.headers.get("Content-Length") or 0)
        if length <= 0:
            raise ApiError(400, "Empty upload")
        folder.mkdir(parents=True, exist_ok=True)
        out, n = folder / name, 2
        while out.exists():
            out = folder / f"{Path(name).stem}-{n}{Path(name).suffix}"
            n += 1
        remaining = length
        with open(out, "wb") as fh:
            while remaining > 0:
                chunk = handler.rfile.read(min(1 << 20, remaining))
                if not chunk:
                    break
                fh.write(chunk)
                remaining -= len(chunk)
        if remaining:
            out.unlink(missing_ok=True)
            raise ApiError(400, "Upload was cut off")
        return out


class Handler(BaseHTTPRequestHandler):
    app: App  # set by serve()
    server_version = "AutoPost"

    def log_message(self, fmt, *args):  # quieter console
        if "/api/state" not in (args[0] if args else ""):
            super().log_message(fmt, *args)

    # --- plumbing -------------------------------------------------------
    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        return host in {"127.0.0.1", "localhost", "::1"}

    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, status: int = 200) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        return json.loads(self.rfile.read(length) or b"{}")

    def _guard(self) -> None:
        if not self._host_ok():
            raise ApiError(403, "Bad host")
        if self.path.startswith("/api/") and self.headers.get("X-AutoPost-Token") != self.app.token:
            raise ApiError(403, "Bad token (reload the page)")

    def _handle(self, fn) -> None:
        try:
            self._guard()
            fn()
        except ApiError as exc:
            self._json({"error": str(exc)}, exc.status)
        except (KeyError, ValueError) as exc:
            self._json({"error": str(exc.args[0] if exc.args else exc)}, 400)
        except Exception as exc:  # pragma: no cover - last resort
            traceback.print_exc()
            self._json({"error": f"Internal error: {exc}"}, 500)

    # --- GET --------------------------------------------------------------
    def do_GET(self):
        self._handle(self._get)

    def _get(self):
        url = urlparse(self.path)
        app = self.app
        if url.path in ("/", "/index.html"):
            page = (WEB_DIR / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", app.token)
            self._send(200, page.encode(), "text/html; charset=utf-8",
                       {"Content-Security-Policy": "default-src 'self'; img-src 'self' data:; "
                                                   "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'"})
        elif url.path == "/api/state":
            self._json(app.state())
        elif url.path.startswith("/media/"):
            folder = app.cfg.queue_dir.resolve()
            target = (folder / unquote(url.path[len("/media/"):])).resolve()
            if target.parent != folder or target.suffix.lower() not in IMAGE_EXTS or not target.is_file():
                raise ApiError(404, "Not found")
            self._send(200, target.read_bytes(), mimetypes.guess_type(target.name)[0] or "image/jpeg")
        elif url.path == "/calendar":
            cal = app.cfg.queue_dir / "calendar.html"
            if not cal.exists():
                raise ApiError(404, "No calendar yet: hand off first")
            self._send(200, cal.read_bytes(), "text/html; charset=utf-8")
        else:
            raise ApiError(404, "Not found")

    # --- POST -------------------------------------------------------------
    def do_POST(self):
        self._handle(self._post)

    def _post(self):
        url = urlparse(self.path)
        qs = {k: v[0] for k, v in parse_qs(url.query).items()}
        app = self.app
        path = url.path

        if path == "/api/upload":
            with app.lock:
                app.ensure_idle()
                saved = app.save_upload(self, app.cfg.queue_dir, qs.get("name", "video.mp4"), VIDEO_EXTS)
                project = app.project()  # scan() registers the new file
                v = next((x for x in project.videos if x.file == saved.name), None)
                if v is None:
                    v = project.register(saved.name)
                    project.save()
            return self._json({"ok": True, "id": v.id})
        if path == "/api/thumb-upload":
            with app.lock:
                app.ensure_idle()
                project = app.project()
                v = project.get(qs["id"])
                tmp = app.save_upload(self, project.folder / ".uploads", qs.get("name", "cover.jpg"), IMAGE_EXTS)
                try:
                    pipeline.set_thumbnail(project, v, image=tmp)
                finally:
                    tmp.unlink(missing_ok=True)
                project.save()
            return self._json({"ok": True})
        if path == "/api/asset-upload":
            kind = qs.get("kind")
            if kind not in ("music", "logo"):
                raise ApiError(400, "kind must be music or logo")
            with app.lock:
                app.ensure_idle()
                saved = app.save_upload(self, app_dir() / "assets", qs.get("name", kind),
                                        MUSIC_EXTS if kind == "music" else LOGO_EXTS)
                key = "music_file" if kind == "music" else "watermark_file"
                old = app.cfg.edit.get(key)
                app.cfg.update({"edit": {key: str(saved)}})
                app.cfg.save()
                if old and Path(old).parent == saved.parent and Path(old) != saved:
                    Path(old).unlink(missing_ok=True)
            return self._json({"ok": True, "file": saved.name})
        if path == "/api/style-upload":
            from .style import read_document

            tmp = app.save_upload(self, app.cfg.path.parent / "uploads", qs.get("name", "style.txt"), STYLE_EXTS)
            try:
                store = StyleStore()
                added = store.add_text(read_document(tmp))
                store.save()
            finally:
                tmp.unlink(missing_ok=True)
            return self._json({"ok": True, "added": added})

        body = self._body()
        if path == "/api/job":
            app.start_job(body.get("step", "run"), force=bool(body.get("force")), opts=body)
        elif path == "/api/video":
            app.update_video(body)
        elif path == "/api/video/move":
            with app.lock:
                app.ensure_idle()
                project = app.project()
                project.move(body["id"], int(body.get("delta", 0)))
                project.save()
        elif path == "/api/video/remove":
            with app.lock:
                app.ensure_idle()
                project = app.project()
                project.remove(body["id"], delete_files=bool(body.get("delete")))
                project.save()
        elif path == "/api/video/unreel":
            with app.lock:
                app.ensure_idle()
                project = app.project()
                v = project.get(body["id"])
                pipeline.undo_reel(project, v)
                pipeline.set_thumbnail(project, v)
                project.save()
        elif path == "/api/video/unedit":
            with app.lock:
                app.ensure_idle()
                project = app.project()
                pipeline.undo_edit(project, project.get(body["id"]))
                project.save()
        elif path == "/api/video/edit-preview":
            with app.lock:
                app.ensure_idle()
                project = app.project()
                v = project.get(body["id"])
                src = project.file_path(v.pre_edit_file or v.file)
                out = project.folder / f"{src.stem}.edit-preview.jpg"
                editor.preview_still(src, out, pipeline.subtitle_cues(app.cfg, v), pipeline.hook_text(app.cfg, v),
                                     pipeline.edit_options(app.cfg))
            return self._json({"ok": True, "url": f"/media/{quote(out.name)}"})
        elif path == "/api/video/reel-preview":
            with app.lock:
                app.ensure_idle()
                project = app.project()
                v = project.get(body["id"])
                src = project.file_path(v.original_file or v.file)
                out = project.folder / f"{src.stem}.reel-preview.jpg"
                r = app.cfg.reels
                pick = lambda k: body.get(k) if body.get(k) not in (None, "") else r.get(k)  # noqa: E731
                reels.preview_frame(src, out, mode=pick("mode"), position=pick("position"),
                                    zoom=float(pick("zoom")), size=r.get("size", "1080x1920"))
            return self._json({"ok": True, "url": f"/media/{quote(out.name)}"})
        elif path == "/api/video/thumb":
            with app.lock:
                app.ensure_idle()
                project = app.project()
                v = project.get(body["id"])
                at = body.get("at")
                pipeline.set_thumbnail(project, v, at=float(at) if at not in (None, "") else None)
                project.save()
        elif path == "/api/settings":
            app.update_settings(body)
        elif path == "/api/style":
            store = StyleStore()
            if body.get("clear"):
                store.clear()
            if "notes" in body:
                store.notes = str(body["notes"])
            added = store.add_text(body["text"]) if body.get("text") else 0
            store.save()
            return self._json({"ok": True, "added": added})
        elif path == "/api/handoff":
            with app.lock:
                app.ensure_idle()
                project = app.project()
                plats = [p for p in body.get("platforms", []) if p in PLATFORMS] or None
                try:
                    result = pipeline.run_handoff(project, app.cfg, plats, log=lambda m: None,
                                                  force=bool(body.get("force")))
                except RuntimeError as exc:
                    issues = checker.check(project, plats or app.cfg.platforms, app.cfg.schedule, rules=app.cfg.rules)
                    app.last_issues = [i.to_dict() for i in issues]
                    raise ApiError(400, str(exc)) from exc
            return self._json({"ok": True, "prompt": result["prompt"], "files": result["files"]})
        else:
            raise ApiError(404, "Not found")
        self._json({"ok": True})


def serve(cfg: Config, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> None:
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise SystemExit("For safety the app only listens on this computer (127.0.0.1).")
    cfg.queue_dir.mkdir(parents=True, exist_ok=True)
    Handler.app = App(cfg)
    httpd = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{httpd.server_address[1]}/"
    print(f"AutoPost is running at {url}  (Ctrl+C to stop)\nTo-post folder: {cfg.queue_dir}")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()
