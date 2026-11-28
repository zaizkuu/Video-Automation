"""The to-post queue: a folder holding the videos plus queue.json with their state."""

from __future__ import annotations

import json
import os
import re
import threading
import shutil
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}


@dataclass
class Video:
    id: str
    file: str                       # file name inside the queue folder
    added: str = ""
    duration: float = 0.0
    width: int = 0
    height: int = 0
    orientation: str = ""           # portrait | landscape | square
    original_file: str = ""         # set when `file` is a vertical copy made from this one
    reel_mode: str = ""             # blur | crop | smart | fit (how the vertical copy was made)
    reel_position: float = 0.5      # crop position used, 0 = left, 1 = right
    pre_edit_file: str = ""         # set when `file` is an auto-edited copy made from this one
    edit_summary: str = ""          # what the auto edit did
    edit_skip: bool = False         # never auto-edit this video
    edit_stale: bool = False        # subtitles/hook changed since the edit was rendered
    words: list[dict] = field(default_factory=list)  # [{"w", "s", "e"}] spoken words with timings
    cues: list[dict] = field(default_factory=list)   # subtitle groups built from `words` (editable)
    hook: str = ""                  # on-screen hook text typed by the user
    ai_hook: str = ""               # short hook written with the caption (used when `hook` is blank)
    transcript: str = ""
    title: str = ""
    caption: str = ""
    keywords: list[str] = field(default_factory=list)
    hashtags: list[str] = field(default_factory=list)
    caption_source: str = ""        # ai | offline | edited
    thumbnail: str = ""             # file name inside the queue folder
    thumbnail_source: str = ""      # auto | frame@<sec> | custom
    scheduled_at: str = ""          # ISO 8601 with offset
    manual_time: bool = False       # user picked this time; auto-schedule keeps it
    platforms: list[str] = field(default_factory=list)  # empty = use defaults
    tiktok_shop_url: str = ""
    shopee_url: str = ""
    status: str = "new"             # new | ready | handed_off

    @classmethod
    def from_dict(cls, data: dict) -> "Video":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})

    @property
    def when(self) -> datetime | None:
        return datetime.fromisoformat(self.scheduled_at) if self.scheduled_at else None


def safe_name(name: str) -> str:
    stem, ext = Path(name).stem, Path(name).suffix.lower()
    stem = re.sub(r"[^\w\-. ]+", "_", stem).strip(" .") or "video"
    return f"{stem[:80]}{ext}"


class Project:
    FILE = "queue.json"

    def __init__(self, folder: Path):
        self.folder = Path(folder).expanduser().resolve()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.videos: list[Video] = []
        self.history: list[dict] = []
        self.load()

    @property
    def path(self) -> Path:
        return self.folder / self.FILE

    def load(self) -> None:
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.videos = [Video.from_dict(v) for v in data.get("videos", [])]
            self.history = data.get("history", [])

    def save(self) -> None:
        data = {"videos": [asdict(v) for v in self.videos], "history": self.history[-50:]}
        tmp = self.path.with_name(f".queue.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def file_path(self, name: str) -> Path:
        return self.folder / name

    # --- adding / finding -------------------------------------------
    def _next_id(self) -> str:
        nums = [int(v.id[1:]) for v in self.videos if v.id[1:].isdigit()]
        return f"v{(max(nums) + 1) if nums else 1:03d}"

    def _unique_name(self, name: str) -> str:
        name = safe_name(name)
        taken = {v.file for v in self.videos}
        candidate, n = name, 2
        while candidate in taken or (self.folder / candidate).exists():
            candidate = f"{Path(name).stem}-{n}{Path(name).suffix}"
            n += 1
        return candidate

    def add_file(self, source: Path, move: bool = False) -> Video:
        source = Path(source).expanduser().resolve()
        if source.suffix.lower() not in VIDEO_EXTS:
            raise ValueError(f"Not a supported video file: {source.name}")
        if source.parent == self.folder and not any(v.file == source.name for v in self.videos):
            name = source.name  # already in the queue folder
        else:
            name = self._unique_name(source.name)
            (shutil.move if move else shutil.copy2)(str(source), str(self.folder / name))
        return self.register(name)

    def register(self, name: str) -> Video:
        from . import media  # local import keeps project.py light

        video = Video(id=self._next_id(), file=name, added=datetime.now().isoformat(timespec="seconds"))
        try:
            info = media.probe(self.folder / name)
            video.duration, video.width, video.height = info.duration, info.width, info.height
            video.orientation = info.orientation
        except media.MediaError:
            pass
        self.videos.append(video)
        return video

    def scan(self) -> list[Video]:
        """Register videos that were dropped into the folder by hand."""
        known = {v.file for v in self.videos}
        known |= {name for v in self.videos for name in (v.original_file, v.pre_edit_file) if name}
        added = []
        for path in sorted(self.folder.iterdir()):
            if path.suffix.lower() in VIDEO_EXTS and path.name not in known:
                added.append(self.register(path.name))
        return added

    def get(self, ref: str) -> Video:
        ref = str(ref).strip()
        for v in self.videos:
            if v.id == ref or v.file == ref:
                return v
        if ref.isdigit() and 1 <= int(ref) <= len(self.videos):
            return self.videos[int(ref) - 1]
        raise KeyError(f"No video '{ref}' in the queue")

    def move(self, ref: str, delta: int) -> None:
        v = self.get(ref)
        i = self.videos.index(v)
        j = max(0, min(len(self.videos) - 1, i + delta))
        self.videos.insert(j, self.videos.pop(i))

    def remove(self, ref: str, delete_files: bool = False) -> Video:
        v = self.get(ref)
        self.videos.remove(v)
        if delete_files:
            for name in (v.file, v.thumbnail, v.original_file, v.pre_edit_file):
                if name and (self.folder / name).exists():
                    (self.folder / name).unlink()
        return v
