"""SEO caption writer: listens to the video (Groq Whisper) and writes title, caption, keywords."""

from __future__ import annotations

import json
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import media
from .groq_client import GroqClient, GroqError
from .style import StyleStore

MAX_TRANSCRIBE_SECONDS = 60 * 60

STOPWORDS = set("""a an and are as at be but by for from has have how i in is it its my of on or our so that the
this to was we what when where who why with you your img vid video final edit copy mov mp4 clip""".split())


@dataclass
class CaptionResult:
    title: str
    caption: str
    keywords: list[str] = field(default_factory=list)
    hashtags: list[str] = field(default_factory=list)
    source: str = "ai"
    hook: str = ""


def transcribe_video(client: GroqClient, video: Path, model: str, language: str | None = None) -> tuple[str, list]:
    """Speech to text. Returns (transcript, words with timings for subtitles)."""
    from .editor import words_from_transcription

    info = media.probe(video)
    if not info.has_audio:
        return "", []
    with tempfile.TemporaryDirectory() as tmp:
        audio = media.extract_audio(video, Path(tmp) / "audio.mp3", max_seconds=MAX_TRANSCRIBE_SECONDS)
        result = client.transcribe_detailed(audio, model=model, language=language)
    return result["text"], words_from_transcription(result)


LANG_CODES = {"english": "en", "filipino": "tl", "tagalog": "tl", "spanish": "es", "portuguese": "pt",
              "indonesian": "id", "vietnamese": "vi", "thai": "th", "malay": "ms", "french": "fr",
              "german": "de", "japanese": "ja", "korean": "ko", "chinese": "zh", "hindi": "hi"}


def build_messages(transcript: str, filename: str, rules: dict, style: StyleStore | None) -> list[dict]:
    n_kw = int(rules.get("keywords", 10))
    want_tags = bool(rules.get("hashtags"))
    n_tags = int(rules.get("hashtag_count", 5))
    language = rules.get("language", "English")
    max_chars = int(rules.get("max_caption_chars", 600))

    system = (
        "You write captions for short-form vertical videos posted to TikTok, Instagram Reels, Facebook Reels and "
        "YouTube Shorts. Captions must read naturally for humans while working in search: weave the keyword "
        "phrases people would actually type into the caption text. Never invent facts that are not in the "
        "transcript. No emojis spam, no clickbait lies. Reply with JSON only."
    )
    lines = [
        f"Write in {language}.",
        f"Pick exactly {n_kw} short search keyword phrases (2-4 words each) based on what the video is about, "
        f"and use most of them naturally inside the caption.",
        f"Caption length: at most {max_chars} characters. Start with a hook line.",
        f"Title: at most 90 characters, for YouTube; include the main keyword.",
        "Hook: at most 6 words, shown big on screen in the first seconds to stop people scrolling "
        "(a promise or curiosity gap, in the same language).",
        "Every tip, step, number or claim in the caption must actually be said in the transcript.",
    ]
    if want_tags:
        lines.append(f"Give {n_tags} relevant hashtags (without spaces), but do NOT put them inside the caption text.")
    else:
        lines.append("Do not use any hashtags anywhere. Return an empty hashtags list.")
    if style and style.notes:
        lines.append(f"Style notes from the creator: {style.notes}")
    examples = style.examples() if style else []
    if examples:
        lines.append("Match the voice, length, structure and emoji habits of these past captions by the same creator "
                     "(copy the style, not the content):")
        lines += [f"<example>\n{e}\n</example>" for e in examples]
    lines.append(f"Video file name: {filename}")
    lines.append(f"Transcript:\n<transcript>\n{transcript[:12000] or '(no speech detected)'}\n</transcript>")
    lines.append('JSON shape: {"title": str, "hook": str, "caption": str, "keywords": [str], "hashtags": [str]}')
    return [{"role": "system", "content": system}, {"role": "user", "content": "\n\n".join(lines)}]


HASHTAG_RE = re.compile(r"(?<!\w)#[\wÀ-￿]+")


def clean_result(raw: str, rules: dict) -> CaptionResult:
    match = re.search(r"\{.*\}", raw, re.S)
    if not match:
        raise GroqError("The caption model did not return JSON")
    data = json.loads(match.group(0))
    n_kw = int(rules.get("keywords", 10))
    caption = str(data.get("caption", "")).strip()
    keywords = [str(k).strip().lstrip("#") for k in data.get("keywords", []) if str(k).strip()][:n_kw]
    hashtags: list[str] = []
    if rules.get("hashtags"):
        for tag in data.get("hashtags", []):
            tag = re.sub(r"\s+", "", str(tag)).lstrip("#")
            if tag and tag.lower() not in {h.lower() for h in hashtags}:
                hashtags.append(tag)
        hashtags = hashtags[: int(rules.get("hashtag_count", 5))]
    # hashtags live in their own list; keep the caption clean either way
    caption = re.sub(r"[ \t]{2,}", " ", HASHTAG_RE.sub("", caption)).strip()
    title = str(data.get("title", "")).strip().strip('"')[:100]
    hook = " ".join(str(data.get("hook", "")).strip().strip('"').split()[:8])
    return CaptionResult(title=title, caption=caption, keywords=keywords, hashtags=hashtags, source="ai", hook=hook)


def write_caption(client: GroqClient, model: str, transcript: str, filename: str, rules: dict,
                  style: StyleStore | None) -> CaptionResult:
    messages = build_messages(transcript, filename, rules, style)
    last_error: Exception | None = None
    for _ in range(2):
        try:
            return clean_result(client.chat(messages, model=model, json_mode=True), rules)
        except (GroqError, json.JSONDecodeError) as exc:
            if isinstance(exc, GroqError) and (exc.model_missing or exc.status in (401, 403)):
                raise  # retrying won't help; let the caller switch model or report the key
            last_error = exc
    raise GroqError(f"Could not get a caption: {last_error}")


def offline_caption(filename: str, transcript: str, rules: dict) -> CaptionResult:
    """Placeholder caption when no API key is set, so the rest of the pipeline still works."""
    words = re.findall(r"[A-Za-zÀ-￿]{3,}", f"{Path(filename).stem} {transcript}".replace("_", " "))
    seen: list[str] = []
    for w in words:
        lw = w.lower()
        if lw not in STOPWORDS and lw not in seen:
            seen.append(lw)
    keywords = seen[: int(rules.get("keywords", 10))]
    title = re.sub(r"[_\-]+", " ", Path(filename).stem).strip().title() or "New video"
    caption = transcript.strip().split(". ")[0][:200] if transcript else title
    tags = [k.replace(" ", "") for k in keywords[: int(rules.get("hashtag_count", 5))]] if rules.get("hashtags") else []
    return CaptionResult(title=title, caption=caption, keywords=keywords, hashtags=tags, source="offline")
