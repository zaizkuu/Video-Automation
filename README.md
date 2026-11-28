# AutoPost

A Python tool for posting short-form videos. You drop in your videos and AutoPost:

1. **Turns landscape videos into vertical reels.** Landscape videos become 9:16 (1080×1920) automatically, so they fill the screen on Reels, Shorts and TikTok. You can pick blurred background, smart crop, crop to fill, or plain bars.
2. **Edits the video.** It burns in word-by-word subtitles with the spoken word highlighted, cuts out pauses, adds a hook title for the first few seconds, levels the volume to −14 LUFS, mixes in your own background music (quieter while someone talks) and adds your logo.
3. **Writes SEO captions.** It transcribes each video's speech with Groq Whisper, then writes a title, a caption and keyword phrases. You can also have it add hashtags. If you've given it examples of your past captions, it writes in your style.
4. **Picks a cover thumbnail.** It chooses a good frame from each video and saves it next to the video. The cover is portrait or landscape to match the video. You can pick a different frame or use your own image instead.
5. **Plans posting times.** You choose the days (every day, weekdays, Mon/Wed/Fri, weekends or custom), a daily time window and a time zone. Times are spaced out automatically, and you can override any of them by hand.
6. **Checks everything before you post.** It catches times in the past, two posts at the same time, posts too close together, daily caps, caption and title length limits, TikTok's 10-day scheduling limit, missing covers and bad affiliate links.
7. **Hands off for posting.** It writes a step-by-step prompt for a browser agent, such as Claude in Chrome, that schedules each video in your own logged-in browser on TikTok, Facebook, Instagram and YouTube. It also writes a `manifest.json`, a `schedule.csv` for any scheduler tool and a `calendar.html`.
8. **Adds affiliate links.** You can attach a TikTok Shop product link to the TikTok post and a Shopee affiliate link to the Facebook caption.

You can use all of this from a **drag-and-drop web app** that runs only on your own computer, or from the **command line**.

## Install

You need **Python 3.10+** and **ffmpeg** on your PATH (`brew install ffmpeg`, `winget install ffmpeg`, or `apt install ffmpeg`).

```bash
git clone <this repo> && cd Video-Automation
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e .
```

To get real AI captions, get a free API key at [console.groq.com](https://console.groq.com) and save it:

```bash
autopost config set groq_api_key gsk_...
```

(Or set the `GROQ_API_KEY` environment variable.) Without a key, AutoPost writes simple placeholder captions so you can still try everything else.

## Use the app

```bash
autopost ui
```

The app opens at `http://127.0.0.1:8765`. It has four tabs:

- **Queue:** drop videos, press **Run everything**, preview or change the vertical version of each landscape video, fix subtitle words, set hook text, preview and redo edits, then edit captions, times, covers, affiliate links and platforms for each video.
- **Schedule & rules:** set days, time window, posts per day, time zone, keyword count, hashtags, language and default platforms.
- **Caption style:** paste your past captions or upload TXT, DOCX or PDF files.
- **Hand off:** create the posting prompt, copy it into your browser agent, and open the calendar.

## Use the command line

```bash
autopost add ~/Desktop/new-videos/            # copies them into the to-post folder
autopost style add old_captions.docx          # optional: learn your voice
autopost run                                  # reels + captions + auto edit + covers + schedule + check
autopost list
autopost set-time v003 "2026-12-05 19:30"     # pick a time by hand ('auto' to undo)
autopost move v004 up                         # change the order, then `autopost schedule`
autopost reel --preview --mode smart          # one still per landscape video, to compare styles
autopost reel v002 --mode crop --position left  # redo one video's vertical version
autopost reel v002 --undo                     # back to the original landscape video
autopost subtitles v002                       # show subtitle lines (one per subtitle)
autopost subtitles v002 --set fixed.txt       # fix wrong words, then re-edit:
autopost autoedit v002 --hook "3 rice mistakes"  # edit again with your hook text
autopost autoedit --preview                   # one still per video showing the subtitle/hook/logo look
autopost autoedit --music song.mp3 --logo logo.png --save   # set default music and logo
autopost autoedit v002 --undo                 # back to the unedited video
autopost thumbs v002 --at 4.5                 # cover = frame at 4.5 s (or --image cover.png)
autopost affiliate v001 --tiktok-shop https://... --shopee https://...
autopost schedule --days mwf --window 10:00-20:00 --per-day 6 --tz Asia/Manila
autopost check
autopost handoff --platforms tiktok,facebook --print
```

Run `autopost <command> -h` for all options and `autopost config show` to see every setting.

## Auto edit

**Run everything** edits each video after writing its captions. It makes `<name>.edit.mp4` and posts that file. The unedited video is kept, so **Use unedited** (or `autopost autoedit <id> --undo`) switches back. Each step can be turned off in **Schedule & rules → Auto edit**, or with `autopost config set edit.<setting> …`:

| Step | Default | Notes |
|---|---|---|
| Subtitles | on | Word timings come from Groq Whisper, so you need a Groq key. Shows up to 3 words at a time, in capitals, white with a black outline, with the spoken word in yellow, in the lower third (above TikTok's buttons). Font, size, colours and position can be changed. Fix wrong words in the app (one line per subtitle) or with `autopost subtitles`. A matching `.srt` file is saved next to the edited video, which you can upload to YouTube. |
| Cut silences | on | Removes pauses longer than 0.6 s that are quieter than −35 dB, keeping 0.15 s on each side so speech isn't clipped. Subtitles are re-timed to match. |
| Hook text | off | Large text in a box for the first 3 s. It uses the video's hook text, or the AI title if the hook is left blank. |
| Level the volume | on | −14 LUFS, the level TikTok, Reels and Shorts play at. |
| Background music | off (no file) | Your own track, looped to the video's length. It gets quieter while someone talks. Only use music you have the rights to. |
| Logo | off (no file) | PNG in a corner, with size and opacity settings. |

Covers come from the unedited video, so they don't show half a subtitle. If you fix subtitles or change the hook after editing, the check warns until you press **Redo edit**. Changing a video's vertical style also redoes its edit.

The font has to be installed on your computer. Subtitles need an ffmpeg with libass, which the Homebrew, gyan.dev (Windows) and apt builds all have.

## Landscape to vertical reels

When you press **Run everything** (or run `autopost reel`), every landscape video gets a vertical copy named `<name>.reel.mp4`, and that copy is the one that gets posted. The original stays in the folder, so **Use original** (or `autopost reel <id> --undo`) switches back. Portrait videos are left alone. Square videos are only converted if you turn on `reels.include_square`.

| Style | What it looks like | Best for |
|---|---|---|
| `blur` (default) | The whole video in the middle, with a blurred, darker copy filling the top and bottom. `zoom` (1 to 2) makes the middle bigger by trimming its sides. | Anything. Nothing gets cut off. |
| `smart` | Fills the screen by cropping the sides. It looks for where the movement and detail are and keeps that part. | One person or subject who isn't in the centre |
| `crop` | Fills the screen, keeping the `left`, `center` or `right` part (or any position from 0 to 1) | Subject is always in the same place |
| `fit` | The whole video with plain bars (`bar_color`) | Slides, screen recordings |

Smart crop picks one crop position for the whole clip. It doesn't follow a subject that moves across the frame. The video is re-encoded as H.264/AAC MP4. Use `reels.crf` (lower is better quality) and `reels.preset` (faster or smaller) to trade quality against speed. To turn off automatic converting, run `autopost config set reels.auto false`. To make your choices the default, run `autopost reel --mode smart --save`.

## Scheduling rules

| Rule | Default |
|---|---|
| Fewer than 10 videos | all on one day |
| 10 or more videos | **auto-space**: spread evenly over your allowed days, `per_day` each (max **100/day**) |
| Times you pick by hand | kept as they are and avoided by the planner; at most **20/day** |
| Daily window | 09:00 to 21:00, on a 5-minute grid |
| Minimum gap between posts | 30 minutes |
| First post | at least 20 minutes from now |
| Time zone | this computer's, or any IANA zone such as `America/New_York` |
| Random offset per post | 0 minutes (`jitter_minutes`) |

## Files

- `~/.autopost/config.json` stores your settings and Groq key, kept on your computer only. `~/.autopost/style.json` stores your caption examples.
- The to-post folder (default `~/AutoPost/to-post`) holds the videos, the `*.cover.jpg` covers, `queue.json` and the hand-off files.

## Notes and limits

- **AutoPost doesn't log in to or post to your social accounts itself.** The hand-off prompt is for an agent driving *your* browser, where you're already logged in. You can also follow it by hand or import `schedule.csv` into a scheduler tool. Automating social sites can go against their terms, so the risk to your accounts is yours.
- TikTok needs a Creator or Business account to schedule, and you can only schedule up to 10 days ahead. The prompt tells the agent to always use **Everyone** visibility.
- Affiliate links only work if you have your own TikTok Shop affiliate or Shopee Affiliate access.
- Groq model names can change. If one is retired, update `transcribe_model` / `caption_model` in settings.

## Development

```bash
pip install -e '.[dev]'
pytest
```
