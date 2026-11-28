"""Caption style training: example captions saved locally and reused as few-shot examples."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .config import app_dir

MAX_SAMPLES = 60


def read_document(path: Path) -> str:
    path = Path(path)
    ext = path.suffix.lower()
    if ext == ".docx":
        import docx  # python-docx

        return "\n".join(p.text for p in docx.Document(str(path)).paragraphs)
    if ext == ".pdf":
        from pypdf import PdfReader

        return "\n".join((page.extract_text() or "") for page in PdfReader(str(path)).pages)
    if ext in {".txt", ".md", ".csv", ""}:
        return path.read_text(encoding="utf-8", errors="replace")
    raise ValueError(f"Unsupported style file: {path.name} (use TXT, DOCX or PDF)")


def split_samples(text: str) -> list[str]:
    """Captions separated by blank lines or '---' lines."""
    text = text.replace("\r\n", "\n")
    parts = re.split(r"\n\s*(?:-{3,}|={3,}|\*{3,})?\s*\n", text)
    samples = []
    for part in parts:
        part = part.strip()
        if len(part) >= 15:  # skip headings / stray lines
            samples.append(part[:1500])
    return samples


class StyleStore:
    def __init__(self, path: Path | None = None):
        self.path = path or app_dir() / "style.json"
        self.samples: list[str] = []
        self.notes = ""
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.samples = data.get("samples", [])
            self.notes = data.get("notes", "")

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"samples": self.samples, "notes": self.notes}, indent=2, ensure_ascii=False),
                             encoding="utf-8")

    def add_text(self, text: str) -> int:
        new = [s for s in split_samples(text) if s not in self.samples]
        self.samples = (self.samples + new)[-MAX_SAMPLES:]
        return len(new)

    def add_file(self, path: Path) -> int:
        return self.add_text(read_document(path))

    def clear(self) -> None:
        self.samples, self.notes = [], ""

    def examples(self, budget_chars: int = 3500) -> list[str]:
        """The most recent samples that fit the prompt budget."""
        picked, used = [], 0
        for sample in reversed(self.samples):
            if used + len(sample) > budget_chars:
                break
            picked.append(sample)
            used += len(sample)
        return list(reversed(picked))
