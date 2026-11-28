"""Hand-off: per-platform post text, a manifest, a calendar, and a prompt for a browser agent."""

from __future__ import annotations

import csv
import html
import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from .config import PLATFORM_NAMES

PLATFORM_HOWTO = {
    "tiktok": ("TikTok Studio (tiktok.com/tiktokstudio/upload): upload the video, set the cover from the cover "
               "file, paste the caption, set 'Who can watch' to Everyone (never 'Only you'), turn on "
               "'Schedule' and set the date and time. Needs a Creator or Business account."),
    "facebook": ("Meta Business Suite (business.facebook.com) > Create reel for the Facebook Page: upload the video, "
                 "paste the caption, set the cover image, choose 'Schedule' and set the date and time."),
    "instagram": ("Meta Business Suite > Create reel for the Instagram account (or the Instagram web composer): "
                  "upload the video, paste the caption, set the cover, schedule the date and time."),
    "youtube": ("YouTube Studio (studio.youtube.com) > Create > Upload: upload the video, paste the title and "
                "description, upload the thumbnail if the channel allows it, then Visibility > Schedule."),
}


def compose(video, platform: str, rules: dict) -> dict:
    """Final text for one platform."""
    tags = " ".join(f"#{t}" for t in video.hashtags)
    body = video.caption.strip()
    if tags:
        body = f"{body}\n\n{tags}" if body else tags
    out: dict = {"caption": body}
    if platform == "facebook" and video.shopee_url:
        label = rules.get("affiliate_label") or "Shop here (affiliate link)"
        out["caption"] = f"{body}\n\n🛒 {label}: {video.shopee_url}"
    if platform == "tiktok" and video.tiktok_shop_url:
        out["product_link"] = video.tiktok_shop_url
    if platform == "youtube":
        first_line = body.splitlines()[0] if body else ""
        out["title"] = (video.title or first_line or Path(video.file).stem)[:100]
    return out


def build_manifest(project, platforms: list[str], rules: dict, tz_name: str) -> dict:
    posts = []
    for v in sorted(project.videos, key=lambda x: x.scheduled_at or "9999"):
        plats = v.platforms or platforms
        when = v.when
        posts.append({
            "id": v.id,
            "video": str(project.file_path(v.file)),
            "cover": str(project.file_path(v.thumbnail)) if v.thumbnail else "",
            "orientation": v.orientation,
            "scheduled_at": v.scheduled_at,
            "local_time": when.strftime("%Y-%m-%d %H:%M") if when else "",
            "weekday": when.strftime("%A") if when else "",
            "platforms": {p: compose(v, p, rules) for p in plats},
            "keywords": v.keywords,
        })
    return {
        "generated": datetime.now().astimezone().isoformat(timespec="seconds"),
        "timezone": tz_name,
        "folder": str(project.folder),
        "posts": posts,
    }


def build_prompt(manifest: dict, platforms: list[str]) -> str:
    used = [p for p in platforms if any(p in post["platforms"] for post in manifest["posts"])]
    lines = [
        "# Scheduling job",
        "",
        "You are scheduling short videos in my own Chrome browser, where I am already logged in. "
        "Work through the posts below one at a time, at a normal human pace.",
        "",
        "## Rules",
        f"- All times are in the **{manifest['timezone']}** time zone. If a site shows a different zone, convert.",
        "- Use each platform's own scheduler. Do not publish anything immediately.",
        "- Never type or ask for passwords. If a site is logged out or asks for verification, stop and tell me.",
        "- TikTok visibility must be Everyone (or Friends). Never 'Only you'.",
        "- If anything does not match (wrong file, time in the past, time already taken, an error), stop and "
        "report instead of guessing.",
        "- After each post is scheduled, open the platform's scheduled/content list and confirm it is there with "
        "the right date and time.",
        "- At the end, give me a table: post id, platform, scheduled time, confirmed yes/no.",
        "",
        "## How to schedule on each platform",
    ]
    for p in used:
        lines.append(f"- **{PLATFORM_NAMES[p]}**: {PLATFORM_HOWTO[p]}")
    lines += ["", f"Files are in: `{manifest['folder']}`", "", "## Posts"]
    for post in manifest["posts"]:
        lines += ["", f"### {post['id']} — {post['weekday']} {post['local_time']}",
                  f"- Video file: `{post['video']}`"]
        if post["cover"]:
            lines.append(f"- Cover image: `{post['cover']}`")
        for p, text in post["platforms"].items():
            lines.append(f"- **{PLATFORM_NAMES[p]}**")
            if "title" in text:
                lines.append(f"  - Title: {text['title']}")
            if text.get("product_link"):
                lines.append(f"  - Add the TikTok Shop product from this link (Add link > Product): {text['product_link']}")
            caption = text["caption"].replace("\n", "\n    ")
            lines.append(f"  - {'Description' if p == 'youtube' else 'Caption'}:\n    ```\n    {caption}\n    ```")
    return "\n".join(lines) + "\n"


def write_calendar(manifest: dict, out: Path) -> Path:
    by_day: dict = defaultdict(list)
    for post in manifest["posts"]:
        if post["local_time"]:
            by_day[post["local_time"][:10]].append(post)
    rows = []
    for day in sorted(by_day):
        d = datetime.fromisoformat(day)
        items = "".join(
            f"<li><b>{html.escape(p['local_time'][11:])}</b> {html.escape(p['id'])} · "
            f"{html.escape(', '.join(PLATFORM_NAMES[x] for x in p['platforms']))}<br>"
            f"<span>{html.escape(next(iter(p['platforms'].values()), {}).get('caption', '')[:120])}</span></li>"
            for p in by_day[day])
        rows.append(f"<section><h2>{d:%A, %d %B %Y}</h2><ul>{items}</ul></section>")
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Posting calendar</title>
<style>
:root{{--bg:#f7f7f5;--fg:#1d1d1b;--card:#fff;--muted:#6b6b66;--line:#e4e4df}}
@media (prefers-color-scheme:dark){{:root{{--bg:#151513;--fg:#ececea;--card:#1f1f1c;--muted:#a3a39c;--line:#33332f}}}}
body{{font:15px/1.5 system-ui,sans-serif;background:var(--bg);color:var(--fg);margin:0;padding:24px 16px;max-width:820px;margin:auto}}
section{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 16px;margin:12px 0}}
h1{{font-size:22px}}h2{{font-size:16px;margin:4px 0 8px}}ul{{margin:0;padding-left:18px}}li{{margin:6px 0}}
span{{color:var(--muted);font-size:13px}}
</style></head><body><h1>Posting calendar</h1>
<p><span>{len(manifest['posts'])} posts · times in {html.escape(manifest['timezone'])}</span></p>
{''.join(rows) or '<p>Nothing scheduled yet.</p>'}</body></html>"""
    out.write_text(page, encoding="utf-8")
    return out


def write_csv(manifest: dict, out: Path) -> Path:
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "platform", "local_time", "timezone", "video", "cover", "title", "caption", "product_link"])
        for post in manifest["posts"]:
            for p, text in post["platforms"].items():
                w.writerow([post["id"], p, post["local_time"], manifest["timezone"], post["video"], post["cover"],
                            text.get("title", ""), text["caption"], text.get("product_link", "")])
    return out


def write_handoff(project, platforms: list[str], rules: dict, tz_name: str) -> dict:
    manifest = build_manifest(project, platforms, rules, tz_name)
    prompt = build_prompt(manifest, platforms)
    folder = project.folder
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    (folder / "handoff_prompt.md").write_text(prompt, encoding="utf-8")
    write_calendar(manifest, folder / "calendar.html")
    write_csv(manifest, folder / "schedule.csv")
    return {"prompt": prompt, "manifest": manifest,
            "files": [str(folder / n) for n in ("handoff_prompt.md", "manifest.json", "calendar.html", "schedule.csv")]}
