"""ffmpeg / ffprobe helpers: probing, audio extraction and cover frames."""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


class MediaError(RuntimeError):
    pass


def _tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise MediaError(f"{name} was not found. Install ffmpeg and make sure it is on your PATH.")
    return path


def _run(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    proc = subprocess.run(args, capture_output=True, text=True, cwd=cwd)
    if proc.returncode != 0:
        tail = (proc.stderr or "").strip().splitlines()[-3:]
        raise MediaError(f"{Path(args[0]).name} failed: {' '.join(tail)}")
    return proc


@dataclass
class MediaInfo:
    duration: float
    width: int
    height: int
    has_audio: bool

    @property
    def orientation(self) -> str:
        if not self.width or not self.height:
            return ""
        if abs(self.width - self.height) <= 0.02 * max(self.width, self.height):
            return "square"
        return "portrait" if self.height > self.width else "landscape"


def probe(path: Path) -> MediaInfo:
    proc = _run([_tool("ffprobe"), "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)])
    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise MediaError(f"No video stream in {Path(path).name}")
    width, height = int(video.get("width", 0)), int(video.get("height", 0))
    rotation = 0
    for side in video.get("side_data_list", []) or []:
        if "rotation" in side:
            rotation = int(float(side["rotation"]))
    rotation = rotation or int(float(video.get("tags", {}).get("rotate", 0) or 0))
    if abs(rotation) % 180 == 90:  # phone footage stored sideways
        width, height = height, width
    duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0)
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    return MediaInfo(duration=duration, width=width, height=height, has_audio=has_audio)


def extract_audio(video: Path, out: Path, max_seconds: float | None = None) -> Path:
    """Small mono MP3 for speech-to-text (about 0.35 MB per minute)."""
    args = [_tool("ffmpeg"), "-y", "-v", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k"]
    if max_seconds:
        args += ["-t", f"{max_seconds:.0f}"]
    _run(args + [str(out)])
    return out


def cover_path(video: Path) -> Path:
    return video.with_name(f"{video.stem}.cover.jpg")


def auto_cover(video: Path, out: Path | None = None, duration: float | None = None) -> Path:
    """Pick a representative, non-black frame from ~40 samples spread across the video.

    ffmpeg auto-rotates, so the cover is portrait or landscape to match the video.
    """
    out = out or cover_path(video)
    if duration is None:
        duration = probe(video).duration
    duration = max(duration, 0.1)
    start = min(1.0, duration * 0.1)  # skip fade-in / black first frame
    span = max(duration - start, 0.1)
    samples = 40
    vf = f"fps={samples / span:.5f},thumbnail={samples}"
    _run([_tool("ffmpeg"), "-y", "-v", "error", "-ss", f"{start:.2f}", "-i", str(video),
          "-vf", vf, "-frames:v", "1", "-q:v", "2", str(out)])
    if not out.exists():  # extremely short clip: fall back to the first frame
        frame_cover(video, 0.0, out)
    return out


def frame_cover(video: Path, at: float, out: Path | None = None) -> Path:
    out = out or cover_path(video)
    _run([_tool("ffmpeg"), "-y", "-v", "error", "-ss", f"{max(at, 0):.3f}", "-i", str(video),
          "-frames:v", "1", "-q:v", "2", str(out)])
    if not out.exists():
        raise MediaError(f"No frame at {at}s in {video.name}")
    return out


def custom_cover(video: Path, image: Path, out: Path | None = None) -> Path:
    """Use the user's own image (converted to JPEG so every platform accepts it)."""
    out = out or cover_path(video)
    try:
        _run([_tool("ffmpeg"), "-y", "-v", "error", "-i", str(image), "-frames:v", "1", "-q:v", "2", str(out)])
    except MediaError:
        shutil.copy2(image, out)
    return out
