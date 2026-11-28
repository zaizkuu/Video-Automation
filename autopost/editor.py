"""Auto edit: cut silences, burn in word-timed subtitles and a hook title, add a logo,
level the sound (and optionally mix in background music that ducks under the voice).

Everything is rendered in a single ffmpeg pass. Subtitles are written as an ASS file and
ffmpeg runs inside a temporary folder so the subtitle path never needs escaping (Windows).
"""

from __future__ import annotations

import functools
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import media

SENTENCE_END = re.compile(r"[.!?…]$")


# --------------------------------------------------------------------------- silences
def detect_silences(video: Path, noise_db: float = -35, min_len: float = 0.6) -> list[tuple[float, float]]:
    proc = subprocess.run(
        [media._tool("ffmpeg"), "-hide_banner", "-nostats", "-i", str(video), "-vn",
         "-af", f"silencedetect=noise={noise_db}dB:d={min_len}", "-f", "null", "-"],
        capture_output=True, text=True)
    out, start = [], None
    for line in proc.stderr.splitlines():
        if "silence_start:" in line:
            start = float(line.split("silence_start:")[1].split()[0])
        elif "silence_end:" in line and start is not None:
            end = float(line.split("silence_end:")[1].split()[0])
            out.append((max(0.0, start), end))
            start = None
    if start is not None:  # silence runs to the end of the file
        out.append((max(0.0, start), float("inf")))
    return out


def keep_segments(duration: float, silences: list[tuple[float, float]], pad: float = 0.15,
                  min_cut: float = 0.3) -> list[tuple[float, float]]:
    """Parts of the video to keep. A little of each pause (`pad`) is kept so speech doesn't sound clipped."""
    cuts = []
    for s, e in silences:
        e = min(e, duration)
        a = 0.0 if s <= 0.05 else s + pad          # leading silence: cut right up to the speech
        b = duration if e >= duration - 0.05 else e - pad  # trailing silence: cut to the end
        if b - a >= min_cut:
            cuts.append((a, b))
    keep, pos = [], 0.0
    for a, b in sorted(cuts):
        if a > pos + 0.05:
            keep.append((round(pos, 3), round(a, 3)))
        pos = max(pos, b)
    if duration - pos > 0.05:
        keep.append((round(pos, 3), round(duration, 3)))
    return keep or [(0.0, round(duration, 3))]


def remap(t: float, segments: list[tuple[float, float]]) -> float:
    """Source time -> time in the cut video (times inside a removed part snap to the next kept part)."""
    offset = 0.0
    for a, b in segments:
        if t < a:
            return offset
        if t <= b:
            return offset + (t - a)
        offset += b - a
    return offset


# --------------------------------------------------------------------------- subtitles
def words_from_transcription(result: dict) -> list[dict]:
    """Normalise Groq/Whisper verbose_json into [{"w", "s", "e"}]."""
    words = []
    for item in result.get("words") or []:
        text = str(item.get("word", "")).strip()
        if text:
            words.append({"w": text, "s": float(item["start"]), "e": float(item["end"])})
    if words:
        return words
    for seg in result.get("segments") or []:  # no word timings: spread each segment's words evenly
        parts = str(seg.get("text", "")).split()
        if not parts:
            continue
        s, e = float(seg["start"]), float(seg["end"])
        step = (e - s) / len(parts)
        words += [{"w": p, "s": s + i * step, "e": s + (i + 1) * step} for i, p in enumerate(parts)]
    return words


def build_cues(words: list[dict], max_words: int = 3, max_chars: int = 18, max_gap: float = 0.5) -> list[dict]:
    cues: list[dict] = []
    cur: list[dict] = []

    def flush():
        if cur:
            cues.append({"start": cur[0]["s"], "end": cur[-1]["e"], "words": list(cur)})
            cur.clear()

    for w in words:
        if cur:
            chars = sum(len(x["w"]) + 1 for x in cur) + len(w["w"])
            if (len(cur) >= max_words or chars > max_chars or w["s"] - cur[-1]["e"] > max_gap
                    or SENTENCE_END.search(cur[-1]["w"])):
                flush()
        cur.append(dict(w))
    flush()
    return cues


def set_cue_text(cue: dict, text: str) -> dict:
    """Replace a cue's words (after a manual fix), spreading them over the cue's time."""
    parts = text.split()
    s, e = cue["start"], cue["end"]
    if not parts:
        return {"start": s, "end": e, "words": []}
    step = (e - s) / len(parts)
    return {"start": s, "end": e, "words": [{"w": p, "s": s + i * step, "e": s + (i + 1) * step}
                                            for i, p in enumerate(parts)]}


def cue_text(cue: dict) -> str:
    return " ".join(w["w"] for w in cue["words"])


def ass_color(hex_color: str, alpha: int = 0) -> str:
    h = hex_color.lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", h):
        raise ValueError(f"Bad colour '{hex_color}' (use #RRGGBB)")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def _ts(t: float) -> str:
    t = max(0.0, t)
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _esc(text: str) -> str:
    return text.replace("\\", "⧵").replace("{", "(").replace("}", ")").replace("\n", " ")


def _srt_ts(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def remap_cues(cues: list[dict], segments: list[tuple[float, float]] | None) -> list[dict]:
    out = []
    for cue in cues:
        if not cue["words"]:
            continue
        if segments:
            words = [{"w": w["w"], "s": remap(w["s"], segments), "e": remap(w["e"], segments)} for w in cue["words"]]
        else:
            words = [dict(w) for w in cue["words"]]
        start, end = words[0]["s"], max(w["e"] for w in words)
        if end - start >= 0.05:
            out.append({"start": start, "end": end, "words": words})
    # close small gaps so captions don't flicker between phrases
    for a, b in zip(out, out[1:]):
        if 0 < b["start"] - a["end"] < 0.3:
            a["end"] = b["start"]
    return out


def write_srt(cues: list[dict], path: Path, uppercase: bool = False) -> Path:
    lines = []
    for i, cue in enumerate(cues, 1):
        text = cue_text(cue)
        lines += [str(i), f"{_srt_ts(cue['start'])} --> {_srt_ts(cue['end'])}", text.upper() if uppercase else text, ""]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


@dataclass
class EditOptions:
    subtitles: bool = True
    words_per_caption: int = 3
    max_chars: int = 18
    uppercase: bool = True
    font: str = "Arial"
    font_size: float = 0.045          # fraction of video height
    text_color: str = "#FFFFFF"
    highlight: bool = True
    highlight_color: str = "#FFE135"
    outline_color: str = "#000000"
    position: str = "lower"           # lower | middle | top
    cut_silences: bool = True
    silence_db: float = -35
    min_silence: float = 0.6
    silence_padding: float = 0.15
    hook: bool = False
    hook_from_title: bool = True
    hook_seconds: float = 3.0
    hook_text_color: str = "#000000"
    hook_box_color: str = "#FFFFFF"
    normalize_audio: bool = True
    loudness: float = -14.0
    music_file: str = ""
    music_volume: float = 0.15
    duck_music: bool = True
    watermark_file: str = ""
    watermark_position: str = "top-right"  # top-left | top-right | bottom-left | bottom-right
    watermark_size: float = 0.16           # fraction of video width
    watermark_opacity: float = 0.85
    crf: int = 20
    preset: str = "fast"

    @classmethod
    def from_config(cls, data: dict) -> "EditOptions":
        known = cls.__dataclass_fields__
        return cls(**{k: v for k, v in data.items() if k in known})


def build_ass(cues: list[dict], width: int, height: int, o: EditOptions, hook_text: str = "",
              hook_end: float = 0.0) -> str:
    size = max(12, int(height * o.font_size))
    outline = max(2, round(size * 0.08))
    margin_lr = int(width * 0.07)
    align, margin_v = {"lower": (2, int(height * 0.22)), "middle": (5, 0), "top": (8, int(height * 0.16))}.get(
        o.position, (2, int(height * 0.22)))
    hook_size = max(12, int(height * o.font_size * 0.85))
    styles = [
        f"Style: Sub,{o.font},{size},{ass_color(o.text_color)},{ass_color(o.text_color)},"
        f"{ass_color(o.outline_color)},{ass_color(o.outline_color, 0x60)},-1,0,0,0,100,100,0,0,1,{outline},"
        f"{max(1, outline // 2)},{align},{margin_lr},{margin_lr},{margin_v},1",
        f"Style: Hook,{o.font},{hook_size},{ass_color(o.hook_text_color)},{ass_color(o.hook_text_color)},"
        f"{ass_color(o.hook_box_color)},{ass_color('#000000', 0xFF)},-1,0,0,0,100,100,0,0,3,"
        f"{max(4, hook_size // 4)},0,8,{margin_lr},{margin_lr},{int(height * 0.09)},1",
    ]
    events = []
    hi = ass_color(o.highlight_color)
    for cue in cues:
        words = [(w["w"].upper() if o.uppercase else w["w"]) for w in cue["words"]]
        if o.highlight and len(words) > 1:
            for i, w in enumerate(cue["words"]):
                start = w["s"] if i else cue["start"]
                end = cue["words"][i + 1]["s"] if i + 1 < len(words) else cue["end"]
                if end - start < 0.02:
                    continue
                text = " ".join(f"{{\\c{hi}}}{_esc(x)}{{\\r}}" if j == i else _esc(x) for j, x in enumerate(words))
                events.append(f"Dialogue: 0,{_ts(start)},{_ts(end)},Sub,,0,0,0,,{text}")
        else:
            events.append(f"Dialogue: 0,{_ts(cue['start'])},{_ts(cue['end'])},Sub,,0,0,0,,{_esc(' '.join(words))}")
    if hook_text and hook_end > 0:
        events.append(f"Dialogue: 1,{_ts(0)},{_ts(hook_end)},Hook,,0,0,0,,{{\\fad(150,300)}}{_esc(hook_text)}")
    return "\n".join([
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}", "WrapStyle: 0",
        "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
        "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding",
        *styles, "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *events, ""])


# --------------------------------------------------------------------------- render
@functools.lru_cache(maxsize=1)
def has_libass() -> bool:
    try:
        out = subprocess.run([media._tool("ffmpeg"), "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    except media.MediaError:
        return False
    return bool(re.search(r"^\s*\S+\s+ass\s", out, re.M))


@dataclass
class EditPlan:
    segments: list[tuple[float, float]]
    duration: float
    cues: list[dict]
    hook_text: str
    music: Path | None
    watermark: Path | None
    normalize: bool

    def summary(self, source_duration: float) -> str:
        bits = []
        removed = source_duration - self.duration
        if removed > 0.05:
            bits.append(f"cut {removed:.1f}s of silence")
        if self.cues:
            bits.append(f"{len(self.cues)} subtitles")
        if self.hook_text:
            bits.append("hook")
        if self.watermark:
            bits.append("logo")
        if self.music:
            bits.append("music")
        if self.normalize:
            bits.append("sound levelled")
        return ", ".join(bits)

    @property
    def does_anything(self) -> bool:
        return bool(len(self.segments) > 1 or self.cues or self.hook_text or self.music or self.watermark
                    or self.normalize)


def plan_edit(src: Path, info: media.MediaInfo, cues: list[dict], hook_text: str, o: EditOptions) -> EditPlan:
    duration = info.duration
    segments = [(0.0, duration)]
    if o.cut_silences and info.has_audio:
        segments = keep_segments(duration, detect_silences(src, o.silence_db, o.min_silence), o.silence_padding)
    out_duration = sum(b - a for a, b in segments)
    cut = segments if len(segments) > 1 or segments[0] != (0.0, duration) else None
    final_cues = remap_cues(cues, cut) if (o.subtitles and cues) else []
    music = Path(o.music_file).expanduser() if o.music_file else None
    logo = Path(o.watermark_file).expanduser() if o.watermark_file else None
    for label, p in (("Music", music), ("Logo", logo)):
        if p and not p.is_file():
            raise media.MediaError(f"{label} file not found: {p}")
    return EditPlan(segments=segments, duration=out_duration, cues=final_cues,
                    hook_text=hook_text.strip() if o.hook else "", music=music, watermark=logo,
                    normalize=o.normalize_audio and (info.has_audio or bool(music)))


def _graph(plan: EditPlan, info: media.MediaInfo, o: EditOptions, music_idx: int | None,
           logo_idx: int | None, use_ass: bool) -> tuple[str, str, str | None]:
    parts: list[str] = []
    segs = plan.segments
    trimmed = not (len(segs) == 1 and segs[0][0] <= 0.001 and abs(segs[0][1] - info.duration) < 0.01)
    v, a = "0:v", ("0:a:0" if info.has_audio else None)
    if trimmed:
        k = len(segs)
        parts.append(f"[0:v]split={k}" + "".join(f"[vs{i}]" for i in range(k)) if k > 1 else "[0:v]null[vs0]")
        if a:
            parts.append(f"[0:a:0]asplit={k}" + "".join(f"[as{i}]" for i in range(k)) if k > 1 else "[0:a:0]anull[as0]")
        concat_in = ""
        for i, (s, e) in enumerate(segs):
            parts.append(f"[vs{i}]trim=start={s:.3f}:end={e:.3f},setpts=PTS-STARTPTS[v{i}]")
            concat_in += f"[v{i}]"
            if a:
                parts.append(f"[as{i}]atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS[a{i}]")
                concat_in += f"[a{i}]"
        parts.append(f"{concat_in}concat=n={len(segs)}:v=1:a={1 if a else 0}[vc]" + ("[ac]" if a else ""))
        v, a = "vc", ("ac" if a else None)
    if use_ass:
        parts.append(f"[{v}]ass=subs.ass[vsub]")
        v = "vsub"
    if logo_idx is not None:
        lw = max(2, int(info.width * o.watermark_size) // 2 * 2)
        m = int(info.width * 0.04)
        x = f"{m}" if "left" in o.watermark_position else f"W-w-{m}"
        y = f"{m}" if "top" in o.watermark_position else f"H-h-{m}"
        parts.append(f"[{logo_idx}:v]scale={lw}:-2,format=rgba,"
                     f"colorchannelmixer=aa={max(0.0, min(1.0, o.watermark_opacity)):.2f}[logo]")
        parts.append(f"[{v}][logo]overlay={x}:{y}:format=auto[vwm]")
        v = "vwm"
    parts.append(f"[{v}]format=yuv420p[vout]")

    audio_out = None
    if a or music_idx is not None:
        if music_idx is not None:
            parts.append(f"[{music_idx}:a]volume={o.music_volume:.3f},atrim=end={plan.duration:.3f}[mus]")
            if a and o.duck_music:
                parts.append(f"[{a}]asplit=2[voice][key]")
                parts.append("[mus][key]sidechaincompress=threshold=0.03:ratio=10:attack=15:release=400[duck]")
                parts.append("[voice][duck]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[mix]")
            elif a:
                parts.append(f"[{a}][mus]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[mix]")
            else:
                parts.append("[mus]anull[mix]")
            a = "mix"
        if plan.normalize:
            parts.append(f"[{a}]loudnorm=I={o.loudness}:TP=-1.5:LRA=11,aresample=48000[aout]")
        else:
            parts.append(f"[{a}]anull[aout]")
        audio_out = "aout"
    return ";".join(parts), "vout", audio_out


def render(src: Path, out: Path, cues: list[dict], hook_text: str, o: EditOptions,
           srt_out: Path | None = None) -> EditPlan | None:
    """Render the edited video. Returns the plan used, or None if there was nothing to do."""
    info = media.probe(src)
    plan = plan_edit(src, info, cues, hook_text, o)
    if not plan.does_anything:
        return None
    hook_end = min(o.hook_seconds, plan.duration) if plan.hook_text else 0
    use_ass = bool(plan.cues or plan.hook_text)
    if use_ass and not has_libass():
        raise media.MediaError("This ffmpeg was built without libass, so it cannot draw subtitles. "
                               "Install a full ffmpeg build (Homebrew, gyan.dev or apt).")
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        args = [media._tool("ffmpeg"), "-y", "-v", "error", "-i", str(src)]
        music_idx = logo_idx = None
        n = 1
        if plan.music:
            args += ["-stream_loop", "-1", "-i", str(plan.music)]
            music_idx, n = n, n + 1
        if plan.watermark:
            args += ["-i", str(plan.watermark)]
            logo_idx, n = n, n + 1
        if use_ass:
            (tmpdir / "subs.ass").write_text(
                build_ass(plan.cues, info.width, info.height, o, plan.hook_text, hook_end), encoding="utf-8")
        graph, vlabel, alabel = _graph(plan, info, o, music_idx, logo_idx, use_ass)
        args += ["-filter_complex", graph, "-map", f"[{vlabel}]"]
        if alabel:
            args += ["-map", f"[{alabel}]", "-c:a", "aac", "-b:a", "192k"]
        tmp_out = out.with_name(out.name + ".part")
        args += ["-c:v", "libx264", "-preset", o.preset, "-crf", str(int(o.crf)), "-movflags", "+faststart",
                 "-t", f"{plan.duration:.3f}", "-f", "mp4", str(tmp_out)]
        try:
            media._run(args, cwd=tmpdir)
            tmp_out.replace(out)
        finally:
            tmp_out.unlink(missing_ok=True)
    if srt_out and plan.cues:
        write_srt(plan.cues, srt_out, o.uppercase)
    return plan


def preview_still(src: Path, out: Path, cues: list[dict], hook_text: str, o: EditOptions,
                  at: float | None = None) -> Path:
    """One frame with the subtitle/hook/logo look, without cutting or encoding the video."""
    info = media.probe(src)
    if at is None:
        at = (cues[0]["start"] + cues[0]["end"]) / 2 if cues else min(1.0, info.duration / 2)
        if o.hook and hook_text:
            at = min(at, max(0.0, o.hook_seconds - 0.8))
    show_cues = cues if o.subtitles else []
    if o.subtitles and not show_cues:  # no transcript yet: show sample words so the style can be judged
        show_cues = [{"start": 0, "end": info.duration + 1,
                      "words": [{"w": w, "s": 0, "e": info.duration + 1} for w in "your subtitles here".split()]}]
    hook = hook_text.strip() if o.hook else ""
    logo = Path(o.watermark_file).expanduser() if o.watermark_file else None
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        (tmpdir / "subs.ass").write_text(build_ass(show_cues, info.width, info.height, o, hook,
                                                    o.hook_seconds if hook else 0), encoding="utf-8")
        args = [media._tool("ffmpeg"), "-y", "-v", "error", "-i", str(src)]
        chain = "[0:v]ass=subs.ass[v]" if has_libass() else "[0:v]null[v]"
        if logo and logo.is_file():
            args += ["-i", str(logo)]
            lw = max(2, int(info.width * o.watermark_size) // 2 * 2)
            m = int(info.width * 0.04)
            x = f"{m}" if "left" in o.watermark_position else f"W-w-{m}"
            y = f"{m}" if "top" in o.watermark_position else f"H-h-{m}"
            chain += (f";[1:v]scale={lw}:-2,format=rgba,colorchannelmixer=aa={o.watermark_opacity:.2f}[lg];"
                      f"[v][lg]overlay={x}:{y}[v2]")
            label = "v2"
        else:
            label = "v"
        args += ["-ss", f"{max(0.0, at):.2f}", "-filter_complex", chain, "-map", f"[{label}]",
                 "-frames:v", "1", "-q:v", "3", str(out.resolve())]
        media._run(args, cwd=tmpdir)
    return out


def copy_asset(src: Path, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / src.name
    if src.resolve() != dest.resolve():
        shutil.copy2(src, dest)
    return dest
