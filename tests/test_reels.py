import subprocess

import pytest

from autopost import media, pipeline, reels
from autopost.config import Config
from autopost.project import Project


@pytest.fixture
def cfg(tmp_path):
    c = Config()
    c.update({"queue_dir": str(tmp_path / "queue"), "schedule": {"timezone": "Asia/Manila"},
              "reels": {"size": "360x640", "preset": "ultrafast"}})
    c.save()
    return c


def left_action_clip(path):
    """Dark landscape clip with a moving pattern on the left third."""
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=0x202020:size=640x360:rate=25:duration=3",
                    "-f", "lavfi", "-i", "testsrc=size=120x120:rate=25:duration=3", "-filter_complex",
                    "[0:v][1:v]overlay=x='40+20*sin(t*3)':y=120", "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


@pytest.mark.parametrize("mode", reels.MODES)
def test_every_mode_makes_vertical_video(clips, tmp_path, mode):
    src = clips[0].parent / "wide_with_audio.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=2",
                    "-f", "lavfi", "-i", "sine=duration=2", "-shortest", "-pix_fmt", "yuv420p", str(src)], check=True)
    out, pos = reels.convert(src, tmp_path / f"{mode}.mp4", mode=mode, size="360x640", preset="ultrafast",
                             zoom=1.4 if mode == "blur" else 1.0)
    info = media.probe(out)
    assert (info.width, info.height) == (360, 640) and info.has_audio
    assert abs(info.duration - 2) < 0.3 and 0 <= pos <= 1


def test_smart_crop_finds_the_action(tmp_path):
    clip = left_action_clip(tmp_path / "left.mp4")
    assert reels.find_focus(clip) < 0.3


def test_position_and_size_parsing():
    assert reels.parse_position("left") == 0 and reels.parse_position("0.25") == 0.25
    with pytest.raises(ValueError):
        reels.parse_position("2")
    with pytest.raises(ValueError):
        reels.parse_size("1081x1920")
    with pytest.raises(ValueError):
        reels.build_filter("spin", 1080, 1920)


def test_run_converts_landscape_only_and_can_undo(clips, cfg):
    project = pipeline.open_project(cfg)
    portrait, wide = (project.add_file(c) for c in clips)
    project.save()
    pipeline.run_all(project, cfg, lambda m: None)
    assert portrait.original_file == "" and portrait.orientation == "portrait"
    assert wide.original_file == "wide.mp4" and wide.file == "wide.reel.mp4"
    assert wide.orientation == "portrait" and (wide.width, wide.height) == (360, 640)
    assert wide.thumbnail == "wide.reel.cover.jpg"  # new cover in the new shape
    # the original is still there but is not picked up as a new video
    assert len(pipeline.open_project(cfg).videos) == 2
    # running again does not convert twice
    assert pipeline.run_reels(project, cfg, lambda m: None) == 0
    # redo with another mode
    pipeline.run_reels(project, cfg, lambda m: None, only=[wide], mode="fit")
    assert wide.reel_mode == "fit"
    pipeline.undo_reel(project, wide)
    project.save()
    assert wide.file == "wide.mp4" and wide.orientation == "landscape"
    assert not (project.folder / "wide.reel.mp4").exists()


def test_auto_off_leaves_landscape_and_checker_warns(clips, cfg):
    cfg.update({"reels": {"auto": False}})
    project = pipeline.open_project(cfg)
    project.add_file(clips[1])
    issues = pipeline.run_all(project, cfg, lambda m: None)
    assert project.videos[0].original_file == ""
    assert any("Landscape video" in i.message for i in issues)


def test_cli_reel(clips, cfg, capsys):
    from autopost.cli import main

    assert main(["add", str(clips[1])]) == 0
    assert main(["reel", "--preview", "--mode", "crop", "--position", "right"]) == 0
    assert (Project(cfg.queue_dir).folder / "wide.reel-preview.jpg").exists()
    assert main(["reel", "--mode", "smart"]) == 0
    v = Project(cfg.queue_dir).videos[0]
    assert v.reel_mode == "smart" and v.file == "wide.reel.mp4"
    assert main(["reel", "--undo"]) == 0
    assert Project(cfg.queue_dir).videos[0].file == "wide.mp4"


def test_in_progress_files_are_not_registered(tmp_path):
    p = Project(tmp_path / "queue")
    (p.folder / "clip.reel.mp4.part").write_bytes(b"half written")
    assert p.scan() == []
    p.save()
    assert not list(p.folder.glob("*.tmp"))
