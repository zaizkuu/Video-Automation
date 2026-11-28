import json
import re
import subprocess

import pytest

from autopost import editor, media, pipeline
from autopost.config import Config
from autopost.project import Project

WORDS = [{"w": w, "s": s, "e": s + 0.4} for w, s in [
    ("Hello", 0.1), ("there", 0.55), ("friends.", 1.0), ("Today", 3.0), ("we", 3.45), ("make", 3.9),
    ("garlic", 4.3), ("rice", 4.7), ("fast", 5.6), ("okay?", 6.0)]]


def talk_clip(path, w=360, h=640):
    """Tone 0-1.5s, silence 1.5-3s, tone 3-7.5s (a stand-in for speech with a long pause)."""
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate=25:duration=7.5",
        "-f", "lavfi", "-i", "sine=f=300:d=1.5,apad=pad_dur=1.5[a];sine=f=500:d=4.5[b];[a][b]concat=n=2:v=0:a=1",
        "-shortest", "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


@pytest.fixture
def cfg(tmp_path):
    c = Config()
    c.update({"queue_dir": str(tmp_path / "queue"), "schedule": {"timezone": "Asia/Manila"},
              "edit": {"preset": "ultrafast"}, "reels": {"size": "360x640", "preset": "ultrafast"}})
    c.save()
    return c


def loudness(path) -> float:
    err = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path), "-af", "ebur128", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", err)[-1])


def test_keep_segments_and_remap():
    segs = editor.keep_segments(10, [(0, 1.0), (4.0, 6.0), (9.5, 10)], pad=0.2)
    assert segs == [(0.8, 4.2), (5.8, 9.7)]
    assert editor.remap(0.5, segs) == 0          # inside the cut intro -> start
    assert editor.remap(1.0, segs) == pytest.approx(0.2)
    assert editor.remap(5.0, segs) == pytest.approx(3.4)  # inside a cut -> start of next part
    assert editor.remap(6.0, segs) == pytest.approx(3.6)
    assert editor.keep_segments(5, []) == [(0.0, 5)]
    assert editor.keep_segments(5, [(1.0, 1.2)]) == [(0.0, 5)]  # too short to cut


def test_cues_grouping_and_manual_fix():
    cues = editor.build_cues(WORDS, max_words=3, max_chars=18)
    assert [editor.cue_text(c) for c in cues] == ["Hello there", "friends.", "Today we make", "garlic rice fast", "okay?"]
    fixed = editor.set_cue_text(cues[3], "garlic rice in 5 min")
    assert editor.cue_text(fixed) == "garlic rice in 5 min"
    assert fixed["words"][0]["s"] == cues[3]["start"] and fixed["words"][-1]["e"] == pytest.approx(cues[3]["end"])


def test_words_from_segments_fallback():
    words = editor.words_from_transcription({"segments": [{"start": 1, "end": 3, "text": " one two "}]})
    assert [(w["w"], w["s"], w["e"]) for w in words] == [("one", 1, 2), ("two", 2, 3)]
    words = editor.words_from_transcription({"words": [{"word": " hi", "start": 0.2, "end": 0.5}]})
    assert words == [{"w": "hi", "s": 0.2, "e": 0.5}]


def test_ass_has_highlight_hook_and_safe_text():
    o = editor.EditOptions(hook=True)
    cues = editor.build_cues(WORDS + [{"w": "{\\b1}hack", "s": 7, "e": 7.4}])
    ass = editor.build_ass(cues, 1080, 1920, o, "Big hook", 3)
    assert "PlayResY: 1920" in ass and ",Hook,," in ass and "Big hook" in ass
    assert "{\\c&H0035E1FF}HELLO{\\r} THERE" in ass  # yellow active word, ASS colours are BGR
    assert "{\\b1}" not in ass  # user text can't inject override tags
    assert editor.ass_color("#112233") == "&H00332211"
    with pytest.raises(ValueError):
        editor.ass_color("red")


def test_render_everything(tmp_path):
    src = talk_clip(tmp_path / "talk.mp4")
    music = tmp_path / "music.mp3"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=f=220:d=3", str(music)], check=True)
    logo = tmp_path / "logo.png"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=100x40", "-frames:v", "1",
                    str(logo)], check=True)
    o = editor.EditOptions(hook=True, music_file=str(music), watermark_file=str(logo), preset="ultrafast")
    plan = editor.render(src, tmp_path / "out.mp4", editor.build_cues(WORDS), "Hook!", o, srt_out=tmp_path / "out.srt")
    info = media.probe(tmp_path / "out.mp4")
    assert (info.width, info.height) == (360, 640) and info.has_audio
    assert 5.5 < info.duration < 6.6  # ~1.2 s of the 1.5 s pause removed
    assert "cut" in plan.summary(7.5) and "music" in plan.summary(7.5) and "logo" in plan.summary(7.5)
    assert abs(loudness(tmp_path / "out.mp4") - (-14)) < 1.5
    srt = (tmp_path / "out.srt").read_text()
    assert "00:00:01,800 --> " in srt and "TODAY WE MAKE" in srt  # re-timed after the cut


def test_render_nothing_to_do(tmp_path):
    src = talk_clip(tmp_path / "t.mp4")
    o = editor.EditOptions(subtitles=False, cut_silences=False, normalize_audio=False)
    assert editor.render(src, tmp_path / "o.mp4", [], "", o) is None
    assert not (tmp_path / "o.mp4").exists()


def test_pipeline_edit_flow(cfg, tmp_path):
    project = pipeline.open_project(cfg)
    v = project.add_file(talk_clip(tmp_path / "talk.mp4"))
    v.words = list(WORDS)
    v.title = "Garlic rice hack"
    cfg.update({"edit": {"hook": True}})
    project.save()
    pipeline.run_all(project, cfg, lambda m: None)
    assert v.file == "talk.edit.mp4" and v.pre_edit_file == "talk.mp4"
    assert "5 subtitles" in v.edit_summary and "hook" in v.edit_summary
    assert v.thumbnail == "talk.cover.jpg"  # cover from the unedited video
    assert (project.folder / "talk.edit.srt").exists()
    assert len(pipeline.open_project(cfg).videos) == 1  # unedited copy is not a new video
    assert pipeline.run_edits(project, cfg, lambda m: None) == 0  # already done
    v.cues = [editor.set_cue_text(c, editor.cue_text(c).replace("rice", "RICE")) for c in pipeline.subtitle_cues(cfg, v)]
    v.edit_stale = True
    assert pipeline.run_edits(project, cfg, lambda m: None) == 1 and not v.edit_stale
    pipeline.undo_edit(project, v)
    assert v.file == "talk.mp4" and not (project.folder / "talk.edit.mp4").exists()


def test_reel_after_edit_redoes_edit(cfg, tmp_path):
    project = pipeline.open_project(cfg)
    v = project.add_file(talk_clip(tmp_path / "wide.mp4", 640, 360))
    v.words = list(WORDS)
    project.save()
    pipeline.run_all(project, cfg, lambda m: None)
    assert v.original_file == "wide.mp4" and v.pre_edit_file == "wide.reel.mp4" and v.file == "wide.reel.edit.mp4"
    pipeline.run_reels(project, cfg, lambda m: None, only=[v], mode="fit")
    assert v.pre_edit_file == "" and v.file == "wide.reel.mp4"  # old edit dropped
    pipeline.run_edits(project, cfg, lambda m: None)
    assert v.file == "wide.reel.edit.mp4"


def test_checker_flags_stale_edit(cfg, tmp_path):
    from autopost import checker

    project = pipeline.open_project(cfg)
    v = project.add_file(talk_clip(tmp_path / "talk.mp4"))
    v.edit_stale = True
    msgs = [i.message for i in checker.check(project, cfg.platforms, cfg.schedule)]
    assert any("redo the edit" in m for m in msgs)


def test_cli_autoedit_and_subtitles(cfg, tmp_path, capsys):
    from autopost.cli import main

    main(["add", str(talk_clip(tmp_path / "talk.mp4"))])
    p = Project(cfg.queue_dir)
    p.videos[0].words = list(WORDS)
    p.save()
    assert main(["subtitles", "v001"]) == 0
    assert "garlic rice fast" in capsys.readouterr().out
    fix = tmp_path / "fix.txt"
    fix.write_text("Hello there\nfriends!\nToday we make\ngarlic rice FAST\nokay?\n")
    assert main(["subtitles", "v001", "--set", str(fix)]) == 0
    fix.write_text("only one line\n")
    assert main(["subtitles", "v001", "--set", str(fix)]) == 1
    assert main(["autoedit", "--preview", "--hook-on", "--hook", "Try this"]) == 0
    assert (p.folder / "talk.edit-preview.jpg").exists()
    assert main(["autoedit", "--no-cut"]) == 0
    v = Project(cfg.queue_dir).videos[0]
    assert v.file == "talk.edit.mp4" and "cut" not in v.edit_summary and v.hook == "Try this"
    assert "FAST" in (p.folder / "talk.edit.srt").read_text()
    assert main(["autoedit", "--undo"]) == 0
    assert Project(cfg.queue_dir).videos[0].file == "talk.mp4"
