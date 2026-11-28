"""Minimal client for Groq's OpenAI-compatible API (speech-to-text + chat)."""

from __future__ import annotations

import time
from pathlib import Path

import requests

BASE_URL = "https://api.groq.com/openai/v1"
MAX_AUDIO_BYTES = 25 * 1024 * 1024  # free-tier upload limit


class GroqError(RuntimeError):
    pass


class GroqClient:
    def __init__(self, api_key: str, base_url: str = BASE_URL, timeout: float = 120, retries: int = 4):
        if not api_key:
            raise GroqError("No Groq API key. Get a free key at console.groq.com and run: autopost config set groq_api_key <key>")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.retries = retries
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {api_key}"

    def _post(self, path: str, **kwargs) -> dict:
        url = f"{self.base_url}{path}"
        delay = 2.0
        for attempt in range(self.retries + 1):
            try:
                resp = self.session.post(url, timeout=self.timeout, **kwargs)
            except requests.RequestException as exc:
                if attempt == self.retries:
                    raise GroqError(f"Network error talking to Groq: {exc}") from exc
                time.sleep(delay)
                delay *= 2
                continue
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < self.retries:
                wait = resp.headers.get("retry-after")
                try:
                    time.sleep(min(float(wait), 60) if wait else delay)
                except ValueError:
                    time.sleep(delay)
                delay *= 2
                # rewind file uploads before retrying
                for f in (kwargs.get("files") or {}).values():
                    if hasattr(f[1], "seek"):
                        f[1].seek(0)
                continue
            if resp.status_code >= 400:
                try:
                    msg = resp.json().get("error", {}).get("message", resp.text)
                except ValueError:
                    msg = resp.text
                raise GroqError(f"Groq API error {resp.status_code}: {msg[:300]}")
            return resp.json()
        raise GroqError("Groq API kept failing; try again later.")

    def transcribe(self, audio: Path, model: str, language: str | None = None) -> str:
        return self.transcribe_detailed(audio, model, language, words=False)["text"]

    def transcribe_detailed(self, audio: Path, model: str, language: str | None = None,
                            words: bool = True) -> dict:
        """Returns {"text", "words": [{word,start,end}], "segments": [...]} (timings in seconds)."""
        if audio.stat().st_size > MAX_AUDIO_BYTES:
            raise GroqError(f"Audio for {audio.name} is over 25 MB")
        data: dict = {"model": model, "response_format": "verbose_json" if words else "json", "temperature": "0"}
        if words:
            data["timestamp_granularities[]"] = ["word", "segment"]
        if language:
            data["language"] = language
        with open(audio, "rb") as fh:
            result = self._post("/audio/transcriptions", data=data, files={"file": (audio.name, fh, "audio/mpeg")})
        return {"text": (result.get("text") or "").strip(), "words": result.get("words") or [],
                "segments": result.get("segments") or []}

    def chat(self, messages: list[dict], model: str, temperature: float = 0.7, json_mode: bool = False) -> str:
        body: dict = {"model": model, "messages": messages, "temperature": temperature}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        result = self._post("/chat/completions", json=body)
        try:
            return result["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError) as exc:
            raise GroqError("Unexpected response from Groq") from exc
