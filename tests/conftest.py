import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Keep config/style out of the real home folder."""
    monkeypatch.setenv("AUTOPOST_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    return tmp_path / "home"


def make_clip(path: Path, w: int, h: int, seconds: float = 3, audio: bool = True) -> Path:
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    args = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size={w}x{h}:rate=25:duration={seconds}"]
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-shortest"]
    args += ["-pix_fmt", "yuv420p", str(path)]
    subprocess.run(args, check=True)
    return path


@pytest.fixture
def clips(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    return [make_clip(src / "my_cooking tip.mp4", 360, 640), make_clip(src / "wide.mp4", 640, 360, audio=False)]
