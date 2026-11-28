import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from autopost import server
from autopost.config import Config


@pytest.fixture
def app(tmp_path):
    cfg = Config()
    cfg.update({"queue_dir": str(tmp_path / "queue"), "schedule": {"timezone": "Asia/Manila"}})
    cfg.save()
    cfg.queue_dir.mkdir(parents=True)
    server.Handler.app = server.App(cfg)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield base, server.Handler.app
    httpd.shutdown()


def call(base, path, body=None, raw=None, token=True):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + path, data=data, method="POST" if data is not None else "GET")
    if token:
        req.add_header("X-AutoPost-Token", server.Handler.app.token)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def wait_job(base):
    import time

    for _ in range(200):
        _, st = call(base, "/api/state")
        if not st["job"]["running"]:
            return st
        time.sleep(0.1)
    raise AssertionError("job did not finish")


def test_token_required(app):
    base, _ = app
    assert call(base, "/api/state", token=False)[0] == 403


def test_index_has_token(app):
    base, a = app
    html = urllib.request.urlopen(base + "/").read().decode()
    assert a.token in html


def test_upload_run_edit_handoff(app, clips):
    base, a = app
    status, r = call(base, "/api/upload?name=" + clips[0].name.replace(" ", "%20"), raw=clips[0].read_bytes())
    assert status == 200 and r["id"] == "v001"
    assert call(base, "/api/job", {"step": "run"})[0] == 200
    st = wait_job(base)
    v = st["videos"][0]
    assert v["caption"] and v["thumb_url"] and v["local_time"]
    # cover image is served
    with urllib.request.urlopen(base + v["thumb_url"]) as resp:
        assert resp.headers["Content-Type"] == "image/jpeg"
    # edit fields
    assert call(base, "/api/video", {"id": "v001", "caption": "New words", "hashtags": "#one two",
                                     "local_time": "2030-05-01T19:15", "shopee_url": "https://s.shopee.ph/z"})[0] == 200
    st = call(base, "/api/state")[1]
    v = st["videos"][0]
    assert v["caption"] == "New words" and v["hashtags"] == ["one", "two"]
    assert v["manual_time"] and v["local_time"] == "2030-05-01T19:15"
    status, r = call(base, "/api/handoff", {"platforms": ["facebook"], "force": True})
    assert status == 200 and "https://s.shopee.ph/z" in r["prompt"]
    assert urllib.request.urlopen(base + "/calendar").status == 200


def test_media_path_traversal_blocked(app):
    base, _ = app
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(base + "/media/..%2F..%2Fhome%2Fconfig.json")
    assert e.value.code == 404


def test_settings_validation(app):
    base, a = app
    assert call(base, "/api/settings", {"schedule": {"timezone": "Nope/Zone"}})[0] == 400
    assert call(base, "/api/settings", {"groq_api_key": "gsk_test_1234567890", "rules": {"keywords": 7}})[0] == 200
    st = call(base, "/api/state")[1]
    assert st["config"]["groq_api_key"] == "" and st["config"]["groq_api_key_set"]
    assert st["config"]["rules"]["keywords"] == 7


def test_reel_job_preview_and_undo(app, clips):
    base, a = app
    a.cfg.update({"reels": {"size": "360x640", "preset": "ultrafast"}})
    call(base, "/api/upload?name=wide.mp4", raw=clips[1].read_bytes())
    status, r = call(base, "/api/video/reel-preview", {"id": "v001", "mode": "crop", "position": "left"})
    assert status == 200 and r["url"].endswith(".reel-preview.jpg")
    assert call(base, "/api/job", {"step": "reel", "id": "v001", "mode": "fit"})[0] == 200
    v = wait_job(base)["videos"][0]
    assert v["original_file"] == "wide.mp4" and v["reel_mode"] == "fit" and v["orientation"] == "portrait"
    assert v["thumb_url"]
    assert call(base, "/api/video/unreel", {"id": "v001"})[0] == 200
    v = call(base, "/api/state")[1]["videos"][0]
    assert v["file"] == "wide.mp4" and v["original_file"] == ""
    assert call(base, "/api/settings", {"reels": {"mode": "spin"}})[0] == 400


def test_edit_job_preview_subtitles_and_assets(app, tmp_path):
    from tests.test_editor import WORDS, talk_clip
    from autopost.project import Project

    base, a = app
    a.cfg.update({"edit": {"preset": "ultrafast"}})
    clip = talk_clip(tmp_path / "talk.mp4")
    call(base, "/api/upload?name=talk.mp4", raw=clip.read_bytes())
    p = Project(a.cfg.queue_dir)
    p.videos[0].words = list(WORDS)
    p.save()
    v = call(base, "/api/state")[1]["videos"][0]
    assert len(v["subtitle_lines"]) == 5 and "words" not in v
    assert call(base, "/api/video", {"id": "v001", "subtitles": "too few"})[0] == 400
    lines = v["subtitle_lines"]
    lines[0] = "Hi there"
    assert call(base, "/api/video", {"id": "v001", "subtitles": "\n".join(lines), "hook": "Watch this"})[0] == 200
    status, r = call(base, "/api/video/edit-preview", {"id": "v001"})
    assert status == 200 and r["url"].endswith(".edit-preview.jpg")
    status, r = call(base, "/api/asset-upload?kind=logo&name=logo.png",
                     raw=b"\x89PNG fake")
    assert status == 200 and a.cfg.edit["watermark_file"].endswith("logo.png")
    call(base, "/api/settings", {"edit": {"watermark_file": ""}})  # fake image: don't render with it
    assert call(base, "/api/job", {"step": "edit", "id": "v001"})[0] == 200
    v = wait_job(base)["videos"][0]
    assert v["pre_edit_file"] == "talk.mp4" and v["subtitle_lines"][0] == "Hi there"
    assert call(base, "/api/video/unedit", {"id": "v001"})[0] == 200
    assert call(base, "/api/state")[1]["videos"][0]["file"] == "talk.mp4"
    assert call(base, "/api/settings", {"edit": {"text_color": "white"}})[0] == 400
