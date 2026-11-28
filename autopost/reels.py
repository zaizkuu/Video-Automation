"""Turn landscape (or square) videos into vertical 9:16 reels.

Modes:
  blur   - whole video in the middle, blurred copy of itself filling the background (nothing is cut off)
  crop   - fill the screen by cropping the sides; `position` picks which part is kept
  smart  - like crop, but finds where the action / detail is and keeps that part
  fit    - whole video in the middle with plain bars above and below
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from . import media

MODES = ["blur", "crop", "smart", "fit"]
POSITIONS = {"left": 0.0, "center": 0.5, "right": 1.0}


def parse_size(size: str) -> tuple[int, int]:
    w, h = (int(x) for x in str(size).lower().split("x"))
    if w <= 0 or h <= 0 or w % 2 or h % 2:
        raise ValueError(f"Bad reel size '{size}' (use even numbers like 1080x1920)")
    return w, h


def parse_position(value) -> float:
    if value in (None, ""):
        return 0.5
    if isinstance(value, str) and value.lower() in POSITIONS:
        return POSITIONS[value.lower()]
    pos = float(value)
    if not 0 <= pos <= 1:
        raise ValueError("Position must be left, center, right or a number from 0 to 1")
    return pos


def needs_reel(orientation: str, include_square: bool = False) -> bool:
    return orientation == "landscape" or (include_square and orientation == "square")


def reel_path(original: Path) -> Path:
    return original.with_name(f"{original.stem}.reel.mp4")


def build_filter(mode: str, w: int, h: int, position: float = 0.5, zoom: float = 1.0,
                 blur: int = 20, bar_color: str = "black") -> str:
    """ffmpeg -filter_complex graph from [0:v] to [v]."""
    p = f"{position:.4f}"
    if mode in ("crop", "smart"):
        return (f"[0:v]scale=w=-2:h={h},"
                f"scale=w='max(iw,{w})':h=-2,crop={w}:{h}:(iw-ow)*{p}:(ih-oh)/2,setsar=1[v]")
    if mode == "fit":
        return (f"[0:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color={bar_color},setsar=1[v]")
    if mode == "blur":
        zoom = max(1.0, min(float(zoom), 3.0))
        sw, sh = max(2, w // 4 // 2 * 2), max(2, h // 4 // 2 * 2)  # blur a small copy: much faster
        fg_w = int(round(w * zoom / 2)) * 2
        return (f"[0:v]split=2[bg][fg];"
                f"[bg]scale={sw}:{sh}:force_original_aspect_ratio=increase,crop={sw}:{sh},"
                f"boxblur={max(1, blur // 4)}:2,scale={w}:{h},eq=brightness=-0.06[bgb];"
                f"[fg]scale=w={fg_w}:h=-2,scale=w=-2:h='min(ih,{h})',crop='min(iw,{w})':ih:(iw-ow)*{p}:0[fgs];"
                f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2,setsar=1[v]")
    raise ValueError(f"Unknown reel mode '{mode}' (choose {', '.join(MODES)})")


def find_focus(video: Path, duration: float | None = None, samples: int = 24, width: int = 160) -> float:
    """Where along the width is the action? Returns a crop position 0 (left) .. 1 (right).

    Samples frames as small grayscale images and scores each column by edge detail plus
    motion between frames, then slides a 9:16 window to find the busiest part. A mild pull
    toward the centre stops it from choosing an edge for no good reason.
    """
    info = media.probe(video)
    duration = duration or info.duration or 1
    if not info.width or not info.height or info.width <= info.height:
        return 0.5
    height = max(2, int(round(width * info.height / info.width / 2)) * 2)
    rate = samples / max(duration, 0.5)
    proc = subprocess.run(
        [media._tool("ffmpeg"), "-v", "error", "-i", str(video), "-vf",
         f"fps={rate:.5f},scale={width}:{height},format=gray", "-f", "rawvideo", "-"],
        capture_output=True)
    frame_size = width * height
    data = proc.stdout
    n = len(data) // frame_size
    if proc.returncode != 0 or n == 0:
        return 0.5
    scores = [0.0] * width
    prev = None
    for f in range(n):
        frame = data[f * frame_size:(f + 1) * frame_size]
        for y in range(0, height, 2):
            row = frame[y * width:(y + 1) * width]
            for x in range(1, width):
                scores[x] += abs(row[x] - row[x - 1])  # detail
            if prev is not None:
                prow = prev[y * width:(y + 1) * width]
                for x in range(width):
                    scores[x] += 2 * abs(row[x] - prow[x])  # motion counts more
        prev = frame
    win = max(1, min(width, int(round(height * 9 / 16))))
    if win >= width:
        return 0.5
    best, best_start = -1.0, (width - win) // 2
    running = sum(scores[:win])
    span = width - win
    for start in range(span + 1):
        if start:
            running += scores[start + win - 1] - scores[start - 1]
        centre_bias = 1 - 0.25 * ((start / span - 0.5) * 2) ** 2  # 1.0 centre, 0.75 at the edges
        value = running * centre_bias
        if value > best:
            best, best_start = value, start
    return round(best_start / span, 3)


def convert(src: Path, out: Path | None = None, mode: str = "blur", position="center", zoom: float = 1.0,
            size: str = "1080x1920", crf: int = 20, preset: str = "fast", blur: int = 20,
            bar_color: str = "black") -> tuple[Path, float]:
    """Encode a vertical copy. Returns (output path, crop position used)."""
    w, h = parse_size(size)
    out = out or reel_path(src)
    pos = find_focus(src) if mode == "smart" else parse_position(position)
    graph = build_filter(mode, w, h, pos, zoom, blur, bar_color)
    info = media.probe(src)
    args = [media._tool("ffmpeg"), "-y", "-v", "error", "-i", str(src), "-filter_complex", graph,
            "-map", "[v]"]
    if info.has_audio:
        args += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "192k"]
    args += ["-c:v", "libx264", "-preset", preset, "-crf", str(int(crf)), "-pix_fmt", "yuv420p",
             "-movflags", "+faststart", "-f", "mp4"]
    tmp = out.with_name(out.name + ".part")  # not a video extension, so folder scans ignore it
    args.append(str(tmp))
    try:
        media._run(args)
        tmp.replace(out)
    finally:
        tmp.unlink(missing_ok=True)
    return out, pos


def preview_frame(src: Path, out: Path, mode: str = "blur", position="center", zoom: float = 1.0,
                  size: str = "1080x1920", at: float | None = None) -> Path:
    """One still showing what the reel will look like, without encoding the whole video."""
    w, h = parse_size(size)
    pos = find_focus(src) if mode == "smart" else parse_position(position)
    if at is None:
        at = min(1.0, media.probe(src).duration / 2)
    graph = build_filter(mode, w, h, pos, zoom)
    media._run([media._tool("ffmpeg"), "-y", "-v", "error", "-ss", f"{max(at, 0):.2f}", "-i", str(src),
                "-filter_complex", graph, "-map", "[v]", "-frames:v", "1", "-q:v", "3", str(out)])
    return out


def describe(mode: str, position: float) -> str:
    if mode in ("crop", "smart"):
        where = "left" if position < 0.34 else "right" if position > 0.66 else "centre"
        return f"{mode} (keeps the {where}{', found automatically' if mode == 'smart' else ''})"
    return mode

