# AI Stream Clipper → YouTube Shorts

Pipeline: **download VOD** (yt-dlp) → **transcribe** (faster-whisper, local, free)
→ **pick highlights** (Claude, on your subscription via `claude -p`, using transcript + audio loudness)
→ **cut 9:16 shorts with captions** (ffmpeg) → **auto-upload** (YouTube Data API).

## Setup (one time)

1. **Install tools**
   ```powershell
   winget install Gyan.FFmpeg
   pip install -r requirements.txt
   ```
   Restart the terminal after installing ffmpeg so it's on PATH.

2. **Claude**: the Claude Code CLI must be logged into your Pro/Max account.
   Run `claude` once and use `/login` if needed. Highlight picking then runs on your
   subscription and counts toward its usage limits. A 4-hour stream is about 6 calls.
   Note: if `ANTHROPIC_API_KEY` is set in your environment, the CLI bills that key
   instead. Unset it if you want the subscription to be used.

3. **Edit `config.yaml`**: add the streamers (Twitch/Kick/YouTube VOD pages).

4. **YouTube API credentials**
   - Go to console.cloud.google.com, create a project, and enable **YouTube Data API v3**.
   - Set up the OAuth consent screen (External) and add your Google account as a **test user**.
   - Credentials → Create → OAuth client ID → **Desktop app** → download the JSON →
     save it next to `run.py` as `client_secret.json`.
   - On the first upload a browser opens. Pick the channel and allow access, and
     `token.json` is saved for later runs.

   ⚠️ Until Google audits your API project, videos uploaded through it are **locked to private**.
   To post publicly, submit the YouTube API audit form (free; it takes a while) from the API's quota page.
   The default quota is 10,000 units/day, which is about **6 uploads/day**. Extra clips queue up in
   `state.json` and upload on the next run.

## Dashboard (easiest)

Double-click **Start Clipper.bat** (or run `python ui.py`). It opens http://127.0.0.1:5055, where you can:
- Run the clipper on all your streamers, or paste one VOD URL
- Watch each clip, edit its title and description, and approve or reject it
- Post the approved clips to YouTube, and see what's already posted
- Add or edit streamers and change settings
- Turn on auto mode (checks every N minutes while the dashboard is open)
- Follow the live activity log

With `require_approval: true` (the default), nothing posts until you approve it.

## Claude edits

With `smart_edit: true` (the default), each picked moment is edited instead of just cut. Claude reads the
word-by-word transcript and writes an edit plan, saved next to each clip as `edit_plan.json`:

- **Cold open:** the payoff plays first, then a flash and a line like "HOW DID WE GET HERE?" before the story starts.
- **Jump cuts:** quiet pauses where nobody is talking are cut out automatically.
- **Hook title:** a boxed title stays at the top of the screen for the whole Short.
- **Zooms:** punch-ins on reactions and a shake on screams.
- **Highlighted captions:** key words show up big and in red.
- **Meme sounds:** any `.mp3` you put in `sfx/` (for example `vine_boom.mp3` or `bruh.mp3`) can be used. Each sound's volume is measured once, and the stream dips slightly while it plays.

If an edit fails, the clip falls back to a plain cut, so no moment is lost.

## Ask Claude (find streams + auto-schedules)

The **Ask Claude** tab is a chat box. Ask things like "find Kai Cenat's newest stream and
clip it" or "clip Speed's new streams every day". Claude searches YouTube (via yt-dlp, no API
quota), queues VODs for clipping, and can create its own schedules:

- **scout** - at a set time Claude runs again with a saved instruction, finds new streams and queues them (max 2 per run)
- **clip_url** - clip one specific VOD later (e.g. after a live stream ends)

Schedules run while the dashboard is open. Clips still wait in the review queue for your
approval before anything is posted. Runs on your Claude subscription through `claude -p`.

## Command line

```powershell
python run.py --url https://www.twitch.tv/videos/123456789 --streamer Name --no-upload   # test one VOD, check the clips
python run.py                 # all streamers once
python run.py --loop 3600     # run forever, checking hourly
```

Output goes to `work/<vod>/clip_XX/short.mp4`, with `highlights.json` showing Claude's picks and scores.
To run it automatically without leaving a terminal open, add a Windows Task Scheduler job that runs
`python run.py` every few hours in this folder.

## Rules that keep the channel alive
- Only clip streamers who **allow it** (many run public clipping programs), and keep the credit line.
- YouTube's "reused content" policy can deny monetization for raw reuploads. Captions and
  vertical edits help, but adding your own commentary/edits matters most.
- Watch the first batches yourself (`--no-upload`) before letting it post automatically.

## Tuning
- `whisper_model: medium` or `large-v3` gives better captions (a GPU is strongly recommended).
- To change what counts as a "good moment", edit `PROMPT` in `clipper/highlights.py`.
- `claude_model: opus` in the config makes the picks better, but they use more of your usage limit.
