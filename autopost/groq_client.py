"""Minimal client for Groq's OpenAI-compatible API (speech-to-text + chat)."""

from __future__ import annotations

import time
from pathlib import Path

import requests

BASE_URL = "https://api.groq.com/openai/v1"
MAX_AUDIO_BYTES = 25 * 1024 * 1024  # free-tier upload limit


# Preferred models, best first. Groq retires models now and then, so the client can fall back.
CHAT_MODELS = ["openai/gpt-oss-120b", "llama-3.3-70b-versatile", "qwen/qwen3.8-27b", "openai/gpt-oss-20b"]
TRANSCRIBE_MODELS = ["whisper-large-v3-turbo", "whisper-large-v3"]


class GroqError(RuntimeError):
    def __init__(self, message: str, status: int = 0, code: str = ""):
        super().__init__(message)
        self.status, self.code = status, code

    @property
    def model_missing(self) -> bool:
        text = str(self).lower()
        return self.status == 404 or self.code in {"model_not_found", "model_decommissioned"} or \
            ("model" in text and ("decommissioned" in text or "does not exist" in text))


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
                    err = resp.json().get("error", {}) or {}
                    msg, code = err.get("message", resp.text), str(err.get("code", ""))
                except (ValueError, AttributeError):
                    msg, code = resp.text, ""
                raise GroqError(f"Groq API error {resp.status_code}: {msg[:300]}", resp.status_code, code)
            return resp.json()
        raise GroqError("Groq API kept failing; try again later.")

    def list_models(self) -> list[str]:
        try:
            resp = self.session.get(f"{self.base_url}/models", timeout=30)
            resp.raise_for_status()
            return [m["id"] for m in resp.json().get("data", []) if m.get("active", True)]
        except (requests.RequestException, ValueError, KeyError) as exc:
            raise GroqError(f"Could not list Groq models: {exc}") from exc

    def pick_model(self, kind: str) -> str:
        """An available model for 'chat' or 'transcribe', from the preference list."""
        available = self.list_models()
        prefs = CHAT_MODELS if kind == "chat" else TRANSCRIBE_MODELS
        for name in prefs:
            if name in available:
                return name
        if kind == "transcribe":
            found = [m for m in available if "whisper" in m]
        else:
            skip = ("whisper", "guard", "tts", "embed", "compound", "orpheus")
            found = [m for m in available if not any(s in m.lower() for s in skip)]
        if not found:
            raise GroqError(f"No usable {kind} model on this Groq account")
        return found[0]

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
