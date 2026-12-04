#!/usr/bin/env python3
"""
Pulpit — Local Ingestion Script

Run from your Mac after Sunday service to ingest new sermons.
Bypasses the AWS IP block that affects Lambda-based ingestion.

Uses the YouTube uploads playlist API (not search API).
The search API only returns ~4 results for this channel.
The uploads playlist returns all 3,000+ videos with pagination.

Usage:
    # set env vars (see below), then:
    python3 scripts/ingest-local.py

Requirements:
    pip3 install youtube-transcript-api requests boto3 --break-system-packages
    brew install yt-dlp
"""

import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import boto3
import requests
from datetime import datetime, timezone
from youtube_transcript_api import YouTubeTranscriptApi
from rebuild_index import rebuild_index
from publish_vector_archive import publish as publish_vector_archive

# ── CONFIG ────────────────────────────────────────────────────────────────
#
# Provide config via environment variables so this can run safely as a cron job.
#
# Required:
#   - PULPIT_TRANSCRIPT_BUCKET
#   - PULPIT_YOUTUBE_CHANNEL_ID
#   - PULPIT_YOUTUBE_API_KEY
#
# Optional:
#   - PULPIT_YEAR_FILTER (default: current year)
#   - PULPIT_YEAR_FILTERS (comma-separated exact years for backlog runs, e.g. 2026,2025,2024)
#   - AWS_REGION (default: us-east-1)
#
BUCKET = os.environ["PULPIT_TRANSCRIPT_BUCKET"]
CHANNEL_ID = os.environ["PULPIT_YOUTUBE_CHANNEL_ID"]
API_KEY = os.environ["PULPIT_YOUTUBE_API_KEY"]
YEAR_FILTER = int(os.environ.get("PULPIT_YEAR_FILTER", str(datetime.now().year)))
YEAR_FILTERS_ENV = os.environ.get("PULPIT_YEAR_FILTERS", "").strip()
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")

# Throttle controls to avoid YouTube IP blocks.
# Default behavior: ingest only a small batch each run (cron will pick up the rest).
MAX_NEW_PER_RUN = int(os.environ.get("PULPIT_MAX_NEW_PER_RUN", "12"))
SLEEP_BETWEEN_TRANSCRIPTS_SEC = float(os.environ.get("PULPIT_SLEEP_SEC", "2.5"))
MAX_TRANSCRIPT_ATTEMPTS_PER_RUN = int(os.environ.get("PULPIT_MAX_TRANSCRIPT_ATTEMPTS", "40"))
REBUILD_INDEX_AFTER_INGEST = os.environ.get("PULPIT_REBUILD_INDEX", "1") == "1"

# Uploads playlist = channel ID with UC replaced by UU
UPLOADS_PLAYLIST = CHANNEL_ID.replace("UC", "UU", 1)

# ── INIT ──────────────────────────────────────────────────────────────────
s3 = boto3.client("s3", region_name=AWS_REGION)
api = YouTubeTranscriptApi()

print(f"Pulpit Local Ingest — {datetime.now().strftime('%Y-%m-%d %H:%M')}")
print(f"Channel:  {CHANNEL_ID}")
print(f"Playlist: {UPLOADS_PLAYLIST}")
print(f"Bucket:   {BUCKET}")
print("─" * 60)


def parse_year_filters():
    if YEAR_FILTERS_ENV:
        years = []
        for raw_value in YEAR_FILTERS_ENV.split(","):
            value = raw_value.strip()
            if not value:
                continue
            years.append(int(value))
        return years or [YEAR_FILTER]
    return [YEAR_FILTER]


YEAR_FILTERS = parse_year_filters()


def get_videos_for_year(target_year):
    """
    Fetch all videos for one exact calendar year using the uploads playlist API.

    Why not search API: YouTube search returns ~4 results for this
    channel regardless of maxResults. Known API limitation.

    Uploads playlist returns all videos reliably with pagination.
    Because uploads are newest-first, we:
      - skip videos newer than target_year
      - collect videos in target_year
      - stop once we encounter a video older than target_year
    """
    videos     = []
    page_token = None
    page_num   = 1

    while True:
        params = {
            "part":       "snippet",
            "playlistId": UPLOADS_PLAYLIST,
            "maxResults": 50,
            "key":        API_KEY
        }
        if page_token:
            params["pageToken"] = page_token

        resp = requests.get(
            "https://www.googleapis.com/youtube/v3/playlistItems",
            params=params,
            timeout=10
        )
        resp.raise_for_status()
        data  = resp.json()
        items = data.get("items", [])

        hit_old = False
        for item in items:
            snippet = item["snippet"]
            vid_id  = snippet["resourceId"]["videoId"]
            date    = snippet["publishedAt"][:10]
            video_year = int(date[:4])

            if video_year < target_year:
                hit_old = True
                break

            if video_year > target_year:
                continue

            videos.append({
                "id":           vid_id,
                "title":        snippet["title"],
                "description":  snippet.get("description", ""),
                "published_at": snippet["publishedAt"],
            })

        next_page = data.get("nextPageToken")

        if hit_old or not next_page:
            break

        print(f"  Page {page_num} ({target_year}): {len(videos)} videos so far...")
        page_token = next_page
        page_num  += 1

    return add_video_durations(videos)


def add_video_durations(videos):
    duration_by_video = get_video_durations([video["id"] for video in videos])
    for video in videos:
        video.update(duration_by_video.get(video["id"], {}))
    return videos


def get_video_durations(video_ids):
    durations = {}
    unique_ids = [video_id for video_id in dict.fromkeys(video_ids) if video_id]

    for start in range(0, len(unique_ids), 50):
        batch = unique_ids[start:start + 50]
        params = {
            "part": "contentDetails",
            "id": ",".join(batch),
            "maxResults": 50,
            "key": API_KEY,
        }
        resp = requests.get(
            "https://www.googleapis.com/youtube/v3/videos",
            params=params,
            timeout=10,
        )
        resp.raise_for_status()
        for item in resp.json().get("items", []):
            duration = item.get("contentDetails", {}).get("duration", "")
            durations[item["id"]] = {
                "duration": duration,
                "duration_seconds": parse_youtube_duration(duration),
            }

    return durations


def parse_youtube_duration(duration):
    match = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", duration or "")
    if not match:
        return 0
    days, hours, minutes, seconds = [int(value or 0) for value in match.groups()]
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def transcript_exists(video_id, target_year):
    try:
        # Stored as transcripts/<year>/<video_id>.json
        s3.head_object(Bucket=BUCKET, Key=f"transcripts/{target_year}/{video_id}.json")
        return True
    except Exception:
        # Also treat permanently skipped videos as "handled" so we don't retry forever.
        try:
            s3.head_object(Bucket=BUCKET, Key=f"transcripts/{target_year}/skips/{video_id}.json")
            return True
        except Exception:
            return False


def fetch_transcript(video_id):
    """
    Try yt-dlp first, then fall back to youtube-transcript-api.
    Some videos legitimately have no transcripts available (disabled/unprocessed/etc).
    """
    transcript_text, err = fetch_transcript_with_yt_dlp(video_id)
    if transcript_text:
        return transcript_text, None, "yt-dlp"

    try:
        tlist = api.list(video_id)

        # Prefer Korean/English if available, otherwise take first available transcript.
        try:
            transcript = tlist.find_transcript(["ko", "en"])
        except Exception:
            transcript = next(iter(tlist))

        segments = transcript.fetch()
        return " ".join([s.text for s in segments]), None, "youtube-transcript-api"
    except Exception as e:
        # Normalize message for logs (some exceptions stringify poorly / include newlines)
        msg = " ".join(str(e).split())
        if not msg:
            msg = e.__class__.__name__
        return None, f"yt-dlp: {err} | transcript-api: {msg}" if err else msg, None


def fetch_transcript_with_yt_dlp(video_id):
    if not shutil.which("yt-dlp"):
        return None, "yt-dlp not installed"

    tmpdir = tempfile.mkdtemp(prefix="pulpit-subs-")
    try:
        output_template = os.path.join(tmpdir, "%(id)s.%(ext)s")
        cmd = [
            "yt-dlp",
            "--skip-download",
            "--write-subs",
            "--write-auto-subs",
            "--sub-langs", "ko.*,ko,en.*,en",
            "--sub-format", "vtt",
            "--output", output_template,
            f"https://www.youtube.com/watch?v={video_id}",
        ]
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

        for subtitle_file in choose_subtitle_files(tmpdir, video_id):
            transcript_text = normalize_subtitle_file(subtitle_file)
            if transcript_text:
                return transcript_text, None

        stderr = " ".join((result.stderr or "").split())
        stdout = " ".join((result.stdout or "").split())
        return None, stderr or stdout or f"yt-dlp exited with code {result.returncode}"
    except subprocess.TimeoutExpired:
        return None, "yt-dlp subtitle fetch timed out"
    except Exception as e:
        return None, f"yt-dlp error: {e}"
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def choose_subtitle_files(tmpdir, video_id):
    files = [
        path for path in Path(tmpdir).glob(f"{video_id}*")
        if path.suffix.lower() in {".vtt", ".srt", ".ttml", ".srv3", ".json3"}
    ]

    def priority(path):
        name = path.name.lower()
        lang_rank = 0 if ".ko" in name else 1 if ".en" in name else 2
        auto_rank = 1 if "auto" in name else 0
        ext_rank = {".vtt": 0, ".srt": 1, ".ttml": 2, ".srv3": 3, ".json3": 4}.get(path.suffix.lower(), 9)
        return (lang_rank, auto_rank, ext_rank, name)

    return sorted(files, key=priority)


def normalize_subtitle_file(path: Path):
    try:
        raw = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""

    lines = []
    last_line = ""

    for line in raw.splitlines():
        text = line.strip()
        if not text:
            continue
        if text == "WEBVTT" or text.startswith("Kind:") or text.startswith("Language:") or text.startswith("NOTE"):
            continue
        if re.match(r"^\d+$", text):
            continue
        if "-->" in text:
            continue

        text = re.sub(r"<[^>]+>", "", text)
        text = re.sub(r"\{[^}]+\}", "", text)
        text = html.unescape(text).strip()
        if not text or text == last_line:
            continue
        lines.append(text)
        last_line = text

    return " ".join(lines).strip()


def looks_like_ip_block(err_msg: str) -> bool:
    m = (err_msg or "").lower()
    return (
        "blocking requests from your ip" in m
        or "ipblockedexception" in m
        or "requestblocked" in m
        or "http error 429" in m
        or "too many requests" in m
    )


def looks_like_subtitles_disabled(err_msg: str) -> bool:
    return "subtitles are disabled" in (err_msg or "").lower()


def mark_permanent_skip(video, reason: str, target_year):
    """
    Persist a "do not retry" marker in S3 for videos that will never yield a transcript
    (e.g., subtitles disabled). This prevents repeated transcript API calls on every run.
    """
    key = f"transcripts/{target_year}/skips/{video['id']}.json"
    body = {
        "video_id": video["id"],
        "title": video.get("title", ""),
        "published_at": video.get("published_at", ""),
        "youtube_url": f"https://youtube.com/watch?v={video['id']}",
        "reason": reason,
        "marked_at": datetime.now(timezone.utc).isoformat(),
    }
    s3.put_object(
        Bucket=BUCKET,
        Key=key,
        Body=json.dumps(body, ensure_ascii=False),
        ContentType="application/json"
    )


def store_sermon(video, transcript_text):
    sermon = {
        "sermon_id":   video["id"],
        "title":       video["title"],
        "date":        video["published_at"][:10],
        "youtube_url": f"https://youtube.com/watch?v={video['id']}",
        "duration":    video.get("duration", ""),
        "duration_seconds": int(video.get("duration_seconds") or 0),
        "description": video.get("description", "")[:500],
        "transcript":  transcript_text,
        "ingested_at": datetime.now(timezone.utc).isoformat()
    }
    key = f"transcripts/{sermon['date'][:4]}/{sermon['sermon_id']}.json"
    s3.put_object(
        Bucket=BUCKET,
        Key=key,
        Body=json.dumps(sermon, ensure_ascii=False),
        ContentType="application/json"
    )
    return key


# ── MAIN ──────────────────────────────────────────────────────────────────
print(f"Year scope for this run: {', '.join(str(year) for year in YEAR_FILTERS)}")
print(f"Max new ingests this run: {MAX_NEW_PER_RUN} (set PULPIT_MAX_NEW_PER_RUN to change)\n")

ingested = []
skipped = []
errors = []
transcript_attempts = 0
stopped_due_to_ip_block = False

# How many consecutive already-ingested videos before we assume
# we've caught up and stop iterating. Avoids re-walking the full
# archive on every run (and burning transcript API quota).
CONSECUTIVE_EXIST_STOP = int(os.environ.get("PULPIT_CONSECUTIVE_EXIST_STOP", "5"))
skip_keywords = ["#shorts", "교회소식", "하이라이트", "간증 영상",
                 "소풍", "수련회", "달란트", "Lock-In", "lock-in",
                 "환영인사", "감사의 말씀ㅣ", "소개", "특송"]

for target_year in YEAR_FILTERS:
    videos = get_videos_for_year(target_year)
    print(f"Found {len(videos)} videos from {target_year}\n")
    consecutive_exists = 0

    for video in videos:
        vid = video["id"]
        title = video["title"][:55]
        date = video["published_at"][:10]

        if transcript_exists(vid, target_year):
            print(f"  EXIST {date}  {title}")
            skipped.append(vid)
            consecutive_exists += 1
            if consecutive_exists >= CONSECUTIVE_EXIST_STOP:
                print(f"\n{CONSECUTIVE_EXIST_STOP} consecutive existing videos in {target_year} — moving to the next year.")
                break
            continue

        consecutive_exists = 0  # reset on any non-existing video

        # Only ingest sermons by senior pastor 이혜진
        if "이혜진" not in video["title"]:
            print(f"  SKIP  {date}  {title} (not 이혜진 pastor)")
            skipped.append(vid)
            continue

        # Skip videos that are clearly not sermons
        # Shorts, announcements, highlights rarely have transcripts
        if any(kw.lower() in title.lower() for kw in skip_keywords):
            print(f"  SKIP  {date}  {title} (non-sermon)")
            skipped.append(vid)
            continue

        if transcript_attempts >= MAX_TRANSCRIPT_ATTEMPTS_PER_RUN:
            print(f"\nReached PULPIT_MAX_TRANSCRIPT_ATTEMPTS={MAX_TRANSCRIPT_ATTEMPTS_PER_RUN}. Stopping to avoid IP blocks.")
            break

        transcript_text, err, transcript_source = fetch_transcript(vid)
        transcript_attempts += 1

        if not transcript_text:
            if looks_like_ip_block(err):
                print(f"  STOP  {date}  {title} (YouTube IP block detected)")
                print(f"         → {err}")
                print("         → Exiting early to avoid making the block worse. Try again later.")
                stopped_due_to_ip_block = True
                break

            if looks_like_subtitles_disabled(err):
                mark_permanent_skip(video, err, target_year)
                print(f"  SKIP  {date}  {title} (subtitles disabled — marked)")
                print(f"         → {err}")
                skipped.append(vid)
                time.sleep(SLEEP_BETWEEN_TRANSCRIPTS_SEC)
                continue

            # No transcript available is common; treat as a skip (with reason) not a fatal error.
            print(f"  SKIP  {date}  {title} (no transcript)")
            print(f"         → {err}")
            skipped.append(vid)
            time.sleep(SLEEP_BETWEEN_TRANSCRIPTS_SEC)
            continue

        store_sermon(video, transcript_text)
        print(f"  ✅    {date}  {title} ({transcript_source})")
        ingested.append(vid)
        time.sleep(SLEEP_BETWEEN_TRANSCRIPTS_SEC)  # be polite to YouTube

        if len(ingested) >= MAX_NEW_PER_RUN:
            print(f"\nReached MAX_NEW_PER_RUN={MAX_NEW_PER_RUN}. Stopping (cron will continue next run).")
            break

    if stopped_due_to_ip_block or transcript_attempts >= MAX_TRANSCRIPT_ATTEMPTS_PER_RUN or len(ingested) >= MAX_NEW_PER_RUN:
        break

print("─" * 60)
print(f"Ingested: {len(ingested)}  |  Skipped: {len(skipped)}  |  Errors: {len(errors)}")

if ingested:
    print(f"\nUploaded to s3://{BUCKET}/transcripts/")
    if REBUILD_INDEX_AFTER_INGEST:
        print("\nRefreshing chunked search index...")
        rebuild_index(bucket=BUCKET, region=AWS_REGION)
        vector_index_arn = os.environ.get("PULPIT_VECTOR_INDEX_ARN")
        if not vector_index_arn:
            try:
                manifest = json.loads(s3.get_object(
                    Bucket=BUCKET, Key="indexes/retrieval/manifest.json"
                )["Body"].read())
                vector_index_arn = manifest["index_arn"]
            except s3.exceptions.NoSuchKey:
                pass
        if vector_index_arn:
            publish_vector_archive(BUCKET, AWS_REGION, vector_index_arn)
