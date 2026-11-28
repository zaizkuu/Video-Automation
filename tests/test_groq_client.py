import pytest

from autopost import groq_client
from autopost.groq_client import GroqClient, GroqError


class Resp:
    def __init__(self, status, data, headers=None):
        self.status_code, self._data, self.headers, self.text = status, data, headers or {}, str(data)

    def json(self):
        return self._data


class FakeSession:
    def __init__(self, responses):
        self.responses, self.calls, self.headers = list(responses), [], {}

    def post(self, url, timeout=None, **kw):
        files = kw.get("files")
        body = files["file"][1].read() if files else None
        self.calls.append((url, kw.get("data") or kw.get("json"), body))
        return self.responses.pop(0)


def client_with(responses, monkeypatch):
    monkeypatch.setattr(groq_client.time, "sleep", lambda s: None)
    c = GroqClient("gsk_x")
    c.session = FakeSession(responses)
    return c


def test_no_key():
    with pytest.raises(GroqError, match="console.groq.com"):
        GroqClient("")


def test_transcribe_retries_and_rewinds(tmp_path, monkeypatch):
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"AUDIO")
    c = client_with([Resp(429, {}, {"retry-after": "1"}), Resp(200, {"text": " hello "})], monkeypatch)
    assert c.transcribe(audio, "whisper-large-v3-turbo", "en") == "hello"
    (u1, d1, b1), (u2, d2, b2) = c.session.calls
    assert u2.endswith("/audio/transcriptions") and b1 == b2 == b"AUDIO" and d2["language"] == "en"


def test_chat_json_mode_and_errors(monkeypatch):
    c = client_with([Resp(200, {"choices": [{"message": {"content": "{}"}}]})], monkeypatch)
    assert c.chat([{"role": "user", "content": "hi"}], "m", json_mode=True) == "{}"
    assert c.session.calls[0][1]["response_format"] == {"type": "json_object"}
    c = client_with([Resp(401, {"error": {"message": "Invalid API Key"}})], monkeypatch)
    with pytest.raises(GroqError, match="Invalid API Key"):
        c.chat([], "m")


def test_transcribe_detailed_asks_for_word_timings(tmp_path, monkeypatch):
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"AUDIO")
    c = client_with([Resp(200, {"text": "hi", "words": [{"word": "hi", "start": 0, "end": 0.3}]})], monkeypatch)
    r = c.transcribe_detailed(audio, "whisper-large-v3-turbo")
    sent = c.session.calls[0][1]
    assert sent["response_format"] == "verbose_json" and sent["timestamp_granularities[]"] == ["word", "segment"]
    assert r["words"][0]["word"] == "hi"
