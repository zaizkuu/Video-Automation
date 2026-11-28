import json
from datetime import datetime, timedelta, timezone

from autopost import captions, checker, handoff, media, pipeline
from autopost.config import Config
from autopost.project import Project
from autopost.style import StyleStore, split_samples


def make_cfg(tmp_path) -> Config:
    cfg = Config()
    cfg.update({"queue_dir": str(tmp_path / "queue"), "schedule": {"timezone": "Asia/Manila"}})
    cfg.save()
    return cfg


def test_probe_and_covers(clips, tmp_path):
    portrait, wide = clips
    info = media.probe(portrait)
    assert info.orientation == "portrait" and info.has_audio and 2.5 < info.duration < 3.5
    assert media.probe(wide).orientation == "landscape" and not media.probe(wide).has_audio
    cover = media.auto_cover(portrait)
    assert cover.name == "my_cooking tip.cover.jpg" and cover.stat().st_size > 0
    assert media.frame_cover(wide, 1.5).exists()
    # the cover keeps the video's orientation
    c = media.probe(cover)
    assert c.height > c.width


def test_project_add_move_remove(clips, tmp_path):
    p = Project(tmp_path / "queue")
    a = p.add_file(clips[0])
    b = p.add_file(clips[1])
    again = p.add_file(clips[0])  # same name gets a new file name
    assert [v.id for v in p.videos] == ["v001", "v002", "v003"]
    assert again.file != a.file
    p.move("v002", -1)
    assert p.videos[0] is b
    p.remove("3", delete_files=True)
    p.save()
    assert len(Project(tmp_path / "queue").videos) == 2


def test_full_offline_run_and_handoff(clips, tmp_path):
    cfg = make_cfg(tmp_path)
    project = pipeline.open_project(cfg)
    for c in clips:
        project.add_file(c)
    project.videos[0].shopee_url = "https://s.shopee.ph/abc"
    project.videos[0].tiktok_shop_url = "https://www.tiktok.com/view/product/123"
    project.save()
    logs = []
    issues = pipeline.run_all(project, cfg, logs.append)
    assert not [i for i in issues if i.level == "error"], issues
    assert all(v.caption and v.thumbnail and v.scheduled_at for v in project.videos)
    result = pipeline.run_handoff(project, cfg, log=logs.append)
    folder = project.folder
    for name in ("handoff_prompt.md", "manifest.json", "calendar.html", "schedule.csv"):
        assert (folder / name).exists()
    manifest = json.loads((folder / "manifest.json").read_text())
    fb = [p for p in manifest["posts"] if p["id"] == "v001"][0]["platforms"]
    assert "https://s.shopee.ph/abc" in fb["facebook"]["caption"]
    assert "shopee" not in fb["tiktok"]["caption"]
    assert fb["tiktok"]["product_link"].endswith("/123")
    assert "Only you" in result["prompt"] and "Asia/Manila" in result["prompt"]
    assert all(v.status == "handed_off" for v in Project(folder).videos)


def test_checker_flags_problems(clips, tmp_path):
    cfg = make_cfg(tmp_path)
    project = pipeline.open_project(cfg)
    for c in clips:
        project.add_file(c)
    now = datetime.now(timezone.utc)
    a, b = project.videos
    a.caption = b.caption = "hello there"
    a.scheduled_at = (now - timedelta(hours=1)).isoformat()
    b.scheduled_at = (now + timedelta(days=15)).isoformat()
    b.shopee_url = "not a url"
    b.title = "x" * 120
    msgs = [i.message for i in checker.check(project, cfg.platforms, cfg.schedule, rules=cfg.rules)]
    assert any("in the past" in m for m in msgs)
    assert any("10 days" in m for m in msgs)
    assert any("Shopee link is not a valid URL" in m for m in msgs)
    assert any("over 100" in m for m in msgs)

    a.scheduled_at = b.scheduled_at = (now + timedelta(hours=3)).replace(second=0, microsecond=0).isoformat()
    msgs = [i.message for i in checker.check(project, cfg.platforms, cfg.schedule)]
    assert any("exact same time" in m for m in msgs)
    a.scheduled_at = (now + timedelta(hours=3, minutes=10)).isoformat()
    msgs = [i.message for i in checker.check(project, cfg.platforms, cfg.schedule)]
    assert any("spammy" in m for m in msgs)


def test_manual_cap_20_per_day(tmp_path):
    from autopost.project import Video

    cfg = make_cfg(tmp_path)
    project = Project(tmp_path / "queue")
    base = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=1)
    for i in range(21):
        name = f"{i}.mp4"
        (project.folder / name).write_bytes(b"x")
        project.videos.append(Video(id=f"v{i:03d}", file=name, caption="c", manual_time=True,
                                    scheduled_at=(base.replace(hour=1) + timedelta(minutes=40 * i)).isoformat()))
    msgs = [i.message for i in checker.check(project, ["youtube"], cfg.schedule)]
    assert any("limit is 20 per day" in m for m in msgs)


class FakeClient:
    def __init__(self):
        self.messages = None

    def chat(self, messages, model, json_mode=False, temperature=0.7):
        self.messages = messages
        return ('Sure! {"title": "Easy garlic rice", "caption": "Make garlic rice in 5 minutes #food #rice", '
                '"keywords": ["garlic rice", "easy recipe", "filipino breakfast", "rice hack"], '
                '"hashtags": ["#food", "rice", "Rice", "garlic rice"]}')


def test_caption_prompt_and_cleanup():
    style = StyleStore()
    style.add_text("Old caption number one, with my usual vibe ✨\n\nSecond old caption that I wrote last week!")
    client = FakeClient()
    rules = {"keywords": 3, "hashtags": True, "hashtag_count": 2, "language": "Filipino"}
    r = captions.write_caption(client, "m", "today we cook garlic rice", "rice.mp4", rules, style)
    prompt = client.messages[1]["content"]
    assert "Write in Filipino" in prompt and "usual vibe" in prompt and "exactly 3" in prompt
    assert r.keywords == ["garlic rice", "easy recipe", "filipino breakfast"]
    assert r.hashtags == ["food", "rice"]
    assert "#" not in r.caption

    r = captions.write_caption(FakeClient(), "m", "t", "rice.mp4", {"keywords": 10, "hashtags": False}, None)
    assert r.hashtags == [] and "#" not in r.caption


def test_style_samples(tmp_path):
    from autopost.style import read_document
    import docx

    assert len(split_samples("first caption is long enough\n\n---\n\nsecond caption is long too\n\nhi")) == 2
    d = docx.Document()
    d.add_paragraph("A caption from a word document")
    d.add_paragraph("")
    d.add_paragraph("Another caption from the same document")
    path = tmp_path / "caps.docx"
    d.save(path)
    store = StyleStore()
    assert store.add_file(path) == 2
    assert store.add_file(path) == 0  # no duplicates
    store.save()
    assert len(StyleStore().samples) == 2
    assert "word document" in read_document(path)


def test_compose_youtube_title_fallback():
    from autopost.project import Video

    v = Video(id="v1", file="clip.mp4", caption="First line\nmore", hashtags=["a", "b"])
    yt = handoff.compose(v, "youtube", {})
    assert yt["title"] == "First line" and yt["caption"].endswith("#a #b")


def test_cli_smoke(clips, tmp_path, capsys):
    from autopost.cli import main

    make_cfg(tmp_path)
    assert main(["add", str(clips[0].parent)]) == 0
    assert main(["style", "add", "--text", "my old caption is right here\n\nand a second one here too"]) == 0
    assert main(["run"]) == 0
    assert main(["set-time", "v001", "2030-01-01 10:00"]) == 0
    assert main(["affiliate", "v001", "--shopee", "https://s.shopee.ph/x"]) == 0
    assert main(["move", "v002", "up"]) == 0
    assert main(["schedule", "--days", "weekdays", "--window", "10:00-18:00"]) == 0
    assert main(["handoff", "--platforms", "facebook,youtube", "--force"]) == 0
    out = capsys.readouterr().out
    assert "Hand-off files written" in out and "2030-01-01 10:00" in out
