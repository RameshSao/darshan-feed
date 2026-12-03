"""Builds data/darshan.json: today's darshan for each temple in data/temples.json.

Reads each temple's public YouTube feed (youtube.com/feeds/videos.xml), which needs
no API key and has no daily quota. Only links and video IDs are stored; no images
are copied. The app shows YouTube's own thumbnail and opens the video on YouTube.

Standard library only, so the workflow installs nothing.

    python -I scripts/collect.py            # writes data/darshan.json
    python -I scripts/collect.py --check    # prints a summary, writes nothing
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from html import unescape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLES = ROOT / "data" / "temples.json"
TIMINGS = ROOT / "data" / "timings.json"
OUT = ROOT / "data" / "darshan.json"
# Problems per source and since when, so only lasting ones are reported
# (see scripts/health_report.py). Published next to darshan.json.
HEALTH = ROOT / "data" / "health.json"

FEED = "https://www.youtube.com/feeds/videos.xml?channel_id={}"
LIVE_PAGE = "https://www.youtube.com/channel/{}/live"
WATCH_PAGE = "https://www.youtube.com/watch?v={}"
# A video's ads are looked up again after this long (creators can turn them
# on later); new videos are looked up on the run that finds them.
ADS_RECHECK_HOURS = 24
NS = {
    "a": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}
USER_AGENT = "Mozilla/5.0 (compatible; darshan-feed/1.0)"

# A video counts as "today's darshan" when it is this new.
TODAY_HOURS = 36
# The temple's picture falls back to its newest darshan video up to this old.
LATEST_DAYS = 45

# Titles that are darshan, aarti, shringar, puja or a live stream, in the
# languages these channels post in.
DARSHAN = re.compile(
    "|".join([
        r"darsh?an", r"dorshon", r"aa?rati?", r"aarti", r"arthi", r"aroti",
        r"shr?inga?r", r"sringar", r"mangal", r"bhasma?", r"abhish?ek",
        r"pooja", r"puja", r"\blive\b", r"hukamnama", r"kirtan", r"alank",
        r"homam", r"seva", r"utsav", r"pallaki",
        # Hindi / Marathi / Sanskrit
        "दर्शन", "आरती", "श्रृंगार", "शृंगार", "श्रृंगार", "मंगला", "भस्म", "लाइव",
        "लाईव", "पूजा", "अभिषेक", "झांकी",
        # Gujarati
        "દર્શન", "આરતી", "શણગાર", "પૂજા",
        # Bengali / Odia / Assamese
        "দর্শন", "আরতি", "আরতী", "ପୂଜା", "ଦର୍ଶନ", "ଆରତି",
        # Tamil
        "நேரலை", "ஒளிப்பரப்பு", "ஒளிபரப்பு", "பூஜை", "தரிசனம்", "அலங்கார",
        # Telugu
        "ప్రత్యక్షప్రసారం", "దర్శనం", "పూజ", "అలంకార", "సేవ",
        # Kannada
        "ಮಂಗಳಾರತಿ", "ದರ್ಶನ", "ಪೂಜೆ", "ಅಲಂಕಾರ",
        # Malayalam
        "ദർശനം", "പൂജ", "അലങ്കാര",
    ]),
    re.IGNORECASE,
)
# Talks, songs and news are not darshan even when they mention it.
NOT_DARSHAN = re.compile(
    r"katha|pravachan|bhajan|status|challenge|news|interview|podcast|"
    r"competition|स्पर्धा|कथा|प्रवचन|भजन|समाचार|ಪ್ರವಚನ|பிரசங்க|പ്രഭാഷണ",
    re.IGNORECASE,
)


# Skip YouTube's cookie-consent page, which servers outside India can get.
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept-Language": "en-IN,en;q=0.9",
    "Cookie": "SOCS=CAI; CONSENT=YES+1",
}


def fetch(url: str, tries: int = 3) -> bytes:
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=25) as resp:
                return resp.read()
        except Exception as exc:  # network blips: retry with backoff
            last = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{url}: {last}")


def parse_feed(xml: bytes) -> list[dict]:
    videos = []
    for entry in ET.fromstring(xml).findall("a:entry", NS):
        vid = entry.findtext("yt:videoId", default="", namespaces=NS)
        title = entry.findtext("a:title", default="", namespaces=NS).strip()
        published = entry.findtext("a:published", default="", namespaces=NS)
        if not vid or not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid) or not published:
            continue
        # A stream scheduled for later (often tomorrow's aarti) is listed
        # already, with no views yet; it can't be watched, so it is skipped.
        stats = entry.find("media:group/media:community/media:statistics", NS)
        if stats is not None and stats.get("views") == "0":
            continue
        videos.append({
            "video_id": vid,
            "title": title[:160],
            "published": dt.datetime.fromisoformat(published)
                           .astimezone(dt.timezone.utc)
                           .strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
    videos.sort(key=lambda v: v["published"], reverse=True)
    return videos


def live_now(channel_id: str) -> dict | None:
    """The channel's current live stream, or None.

    youtube.com/channel/<id>/live shows the running stream when there is one.
    Its page data names that video (currentVideoEndpoint) and, while it is live,
    marks the view counter live ("12 watching now", "isLive":true). This part is
    there even when YouTube hides the player behind a sign-in check, which it
    does for cloud servers such as GitHub's.
    """
    html = fetch(LIVE_PAGE.format(channel_id)).decode("utf-8", "ignore")
    current = re.search(
        r'"currentVideoEndpoint":\{.{0,800}?(?:"videoId":"|watch\?v=)([A-Za-z0-9_-]{11})', html)
    # The view counter of the current video: "isLive":true follows it while live.
    counter = re.search(r'"videoViewCountRenderer":\{.{0,300}?"isLive":true', html)
    title_m = re.search(
        r'"title":\{"runs":\[\{"text":"((?:[^"\\]|\\.)*)"\}\]\},"viewCount":\{"videoViewCountRenderer"',
        html)
    live = bool(current and counter)
    if "--debug-live" in sys.argv:
        print(f"    live? {channel_id}: current={current.group(1) if current else None} "
              f"live-counter={'yes' if counter else 'no'}", file=sys.stderr)
    if not live:
        return None
    raw = title_m.group(1) if title_m else ""
    try:
        title = json.loads(f'"{raw}"')
    except ValueError:
        title = raw
    return {"video_id": current.group(1), "title": title[:160]}


def has_ads(video_id: str) -> bool | None:
    """Whether YouTube can play ads on this video, or None if unknown.

    YouTube's API has no such field, so this reads the public watch page: a
    video that can carry ads lists its ad slots there (adPlacements,
    playerAds or adSlots); one that can't has none. If the page is not a
    playable video (a sign-in or bot check, removed, private), the answer
    is unknown rather than "no ads".
    """
    html = fetch(WATCH_PAGE.format(video_id)).decode("utf-8", "ignore")
    status = re.search(r'"playabilityStatus":\{"status":"([A-Z_]+)"', html)
    if not status or status.group(1) not in ("OK", "LIVE_STREAM_OFFLINE"):
        return None
    return bool(re.search(r'"(?:adPlacements|playerAds|adSlots)"\s*:', html))


def _videos_of(t: dict) -> list[dict]:
    """Every video entry a temple carries in the feed."""
    out = [t.get(k) for k in ("live", "today", "latest")]
    return [v for v in out + list(t.get("clips") or []) if v and v.get("video_id")]


def mark_ads(temples: list[dict], previous: dict, now: dt.datetime) -> tuple[int, int, int]:
    """Sets "ads" (true/false) and "ads_checked" on every video.

    The app plays a video in the app only when "ads" is false; any other video
    opens on YouTube. Answers from earlier runs are reused for a day; an
    unknown answer keeps the last known one. Returns (with ads, without, unknown).
    """
    known: dict[str, dict] = {}
    for t in previous.values():
        for v in _videos_of(t):
            if "ads" in v:
                known[v["video_id"]] = v
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    videos = [v for t in temples for v in _videos_of(t)]
    todo = []
    for v in videos:
        k = known.get(v["video_id"])
        if k:
            try:
                age = (now - dt.datetime.fromisoformat(k["ads_checked"].replace("Z", "+00:00")))
            except (KeyError, ValueError):
                age = None
            v["ads"], v["ads_checked"] = k["ads"], k.get("ads_checked", stamp)
            if age is not None and age.total_seconds() < ADS_RECHECK_HOURS * 3600:
                continue
        todo.append(v)
    answers: dict[str, bool | None] = {}
    for vid in dict.fromkeys(v["video_id"] for v in todo):
        try:
            answers[vid] = has_ads(vid)
        except Exception as exc:
            print(f"  ! ads check {vid}: {exc}", file=sys.stderr)
            answers[vid] = None
        time.sleep(0.3)  # be polite to YouTube
    for v in todo:
        a = answers.get(v["video_id"])
        if a is not None:
            v["ads"], v["ads_checked"] = a, stamp
    with_ads = sum(1 for v in videos if v.get("ads") is True)
    without = sum(1 for v in videos if v.get("ads") is False)
    return with_ads, without, len(videos) - with_ads - without


def is_darshan(title: str) -> bool:
    return bool(DARSHAN.search(title)) and not NOT_DARSHAN.search(title)


def age_hours(v: dict, now: dt.datetime) -> float:
    published = dt.datetime.strptime(v["published"], "%Y-%m-%dT%H:%M:%SZ")
    return (now - published.replace(tzinfo=dt.timezone.utc)).total_seconds() / 3600


def darshan_videos(videos: list[dict], match_any: bool = False) -> list[dict]:
    """match_any: the channel posts only darshan, often titled with just the date."""
    return [v for v in videos
            if (match_any and not NOT_DARSHAN.search(v["title"])) or is_darshan(v["title"])]


def pick(videos: list[dict], now: dt.datetime,
         match_any: bool = False) -> tuple[dict | None, dict | None]:
    darshan = darshan_videos(videos, match_any)
    today = next((v for v in darshan if age_hours(v, now) <= TODAY_HOURS), None)
    latest = next((v for v in darshan if age_hours(v, now) <= LATEST_DAYS * 24), None)
    return today, latest


# Most clips shown for one day; a few channels post a dozen homams a day.
MAX_CLIPS = 8
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def todays_clips(videos: list[dict], now: dt.datetime,
                 match_any: bool = False) -> list[dict]:
    """Every darshan clip posted on today's date in India (mangala, shringar,
    sandhya, shayan...), newest first. A clip with the same title as a newer
    one (a re-posted stream) is left out."""
    today = now.astimezone(IST).date()
    clips, seen = [], set()
    for v in darshan_videos(videos, match_any):
        posted = dt.datetime.strptime(v["published"], "%Y-%m-%dT%H:%M:%SZ")             .replace(tzinfo=dt.timezone.utc).astimezone(IST)
        if posted.date() != today:
            continue
        key = re.sub(r"\W+", "", v["title"].lower())
        if key in seen:
            continue
        seen.add(key)
        clips.append(v)
        if len(clips) == MAX_CLIPS:
            break
    return clips


PHOTO_SOURCES = ROOT / "data" / "photo_sources.json"
# A photo counts while it is this new; older photos are not "today's darshan".
PHOTO_DAYS = 2
MAX_PHOTOS = 8


def _text(url: str) -> str:
    return fetch(url).decode("utf-8", "ignore")


def _photos_salangpur(src: dict) -> list[dict]:
    html = _text(src["url"])
    out = []
    for m in re.finditer(r'https://old\.salangpurhanumanji\.org/uploads/[0-9a-f]{32}_(\d{14})\.jpg', html):
        stamp = m.group(1)
        out.append({"url": m.group(0),
                    "date": f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}",
                    "caption": ""})
    return out


def _photos_mayapur(src: dict) -> list[dict]:
    html = _text(src["url"])
    m = re.search(r'<p>(\d{2})\.(\d{2})\.(\d{4})</p>.{0,400}?media/album/(\d+)', html, re.S)
    if not m:
        return []
    day, month, year, album = m.groups()
    page = _text(f"https://www.mayapur.com/media/album/{album}")
    out = []
    for key in dict.fromkeys(re.findall(
            rf'/storage/albums/{album}/(\w+)_thumbnail\.jfif', page)):
        out.append({"url": f"https://www.mayapur.com/storage/albums/{album}/{key}_image.jfif",
                    "date": f"{year}-{month}-{day}", "caption": "",
                    "thumb": f"https://www.mayapur.com/storage/albums/{album}/{key}_thumbnail.jfif"})
    return out


def _photos_khatu(src: dict) -> list[dict]:
    html = _text(src["url"])
    out = []
    for m in re.finditer(
            r'data-date="(\d{4}-\d{2}-\d{2})T[^"]*".{0,3000}?'
            r'src="(https://www\.shrishyammandir\.com/wp-content/uploads/[^"]+?)(?:-\d+x\d+)?\.(jpe?g|png|webp)"',
            html, re.S):
        out.append({"url": f"{m.group(2)}.{m.group(3)}", "date": m.group(1), "caption": ""})
    return out


def _photos_telegram(src: dict) -> list[dict]:
    html = _text(f"https://t.me/s/{src['channel']}")
    posts = []
    for block in html.split('<div class="tgme_widget_message_wrap')[1:]:
        when = re.search(r'<time datetime="(\d{4}-\d{2}-\d{2})T', block)
        caption = re.search(r'tgme_widget_message_text[^>]*>(.*?)</div>', block, re.S)
        text = re.sub(r"<[^>]+>", " ", caption.group(1)) if caption else ""
        posts.append({
            "date": when.group(1) if when else "",
            "text": " ".join(unescape(text).split())[:120],
            "photos": re.findall(
                r"tgme_widget_message_photo_wrap[^>]*background-image:url\('(https://cdn\d*\.telesco\.pe/file/[^']+)'\)",
                block),
        })
    albums = []
    for i, post in enumerate(posts):
        if not post["photos"]:
            continue
        text = post["text"]
        # Some channels post the album first and its caption as the next message.
        if not text and i + 1 < len(posts) and not posts[i + 1]["photos"]:
            text = posts[i + 1]["text"]
        # Channels that also post event photos: keep only darshan albums.
        if src.get("caption_match") and not re.search(src["caption_match"], text, re.I):
            continue
        albums.append([{"url": url, "date": post["date"], "caption": text}
                       for url in post["photos"]])
    # The page lists oldest first; the newest album leads.
    return [p for album in reversed(albums) for p in album]


MAHAKAL_MEDIA = "https://prod-api.mahakal.brainabove.net/public/api/v1/media?date={}"
MAHAKAL_FILES = re.compile(r"https://sgp1\.digitaloceanspaces\.com/mahakal-web/mahakal-prod/media/[\w./-]+\.(?:jpe?g|png|webp)")


def _photos_mahakal(src: dict) -> list[dict]:
    """The temple's own daily media API: photos grouped by aarti, IST dates."""
    today = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=5, minutes=30)).date()
    for day in (today, today - dt.timedelta(days=1)):
        data = json.loads(fetch(MAHAKAL_MEDIA.format(day.isoformat()))).get("data") or {}
        items = [x for group in data.values() if isinstance(group, list) for x in group
                 if isinstance(x, dict) and x.get("media_type") == "image"
                 and MAHAKAL_FILES.fullmatch(str(x.get("media_url", "")))]
        if items:
            items.sort(key=lambda x: str(x.get("created_at", "")), reverse=True)
            out = []
            for x in items:
                thumb = str(x.get("thumbnail_url", ""))
                out.append({"url": x["media_url"], "date": day.isoformat(),
                            "caption": " ".join(str(x.get("category", "")).split())[:60],
                            "thumb": thumb if MAHAKAL_FILES.fullmatch(thumb) else ""})
            return out
    return []


MONTHS = {m: i + 1 for i, m in enumerate(
    "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())}


def _photos_iskcon_bangalore(src: dict) -> list[dict]:
    """The Hare Krishna Hill (Rajajinagar) gallery on the temple's daily page."""
    html = _text(src["url"])
    for m in re.finditer("sgb-gallery", html):
        before = " ".join(re.sub(r"<[^>]+>", " ", html[max(0, m.start() - 1500):m.start()]).split())
        # The gallery's heading is the last "Temple name (D Mon YYYY)" before it.
        headings = re.findall(r"([^()]*)\((\d{1,2}) ([A-Z][a-z]{2}) (\d{4})\)", before)
        heading = headings[-1] if headings else None
        if not heading or "Rajajinagar" not in heading[0]:
            continue
        day, mon, year = int(heading[1]), MONTHS.get(heading[2]), int(heading[3])
        if not mon:
            return []
        date = f"{year}-{mon:02d}-{day:02d}"
        block = html[m.start():html.find("</noscript>", m.start())]
        out = []
        for u in re.finditer(
                r'src="(https://www\.iskconbangalore\.org/wp-content/uploads/\d{4}/\d{2}/[^"]+?)-(\d+x\d+)(\.jpe?g)"',
                block):
            out.append({"url": u.group(1) + u.group(3), "date": date, "caption": "",
                        "thumb": u.group(1) + "-" + u.group(2) + u.group(3)})
        return out
    return []


BAPS_LONDON = "https://londonmandir.baps.org"


def _image_ok(url: str) -> bool:
    try:
        req = urllib.request.Request(url, method="HEAD", headers=HEADERS)
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status == 200 and resp.headers.get("Content-Type", "").startswith("image/")
    except Exception:
        return False


def _photos_baps_london(src: dict) -> list[dict]:
    """Daily murti darshan; today's files appear only once uploaded."""
    today = dt.datetime.now(dt.timezone.utc).date()
    for day in (today, today - dt.timedelta(days=1)):
        stamp = day.strftime("%Y%m%d")
        html = _text(f"{BAPS_LONDON}/daily-murti-darshan/?pageDate={stamp}")
        paths = list(dict.fromkeys(re.findall(
            rf"image: '(/wp-content/themes/BAPS/images/daily-murti/{stamp}/[a-z_]+_\d{{2}}\.jpg)'", html)))
        if paths and _image_ok(BAPS_LONDON + paths[0]):
            return [{"url": BAPS_LONDON + p, "date": day.isoformat(), "caption": ""} for p in paths]
    return []


PHOTO_READERS = {
    "iskcon-bangalore": _photos_iskcon_bangalore,
    "baps-neasden-london": _photos_baps_london,
    "mahakaleshwar": _photos_mahakal,
    "salangpur": _photos_salangpur,
    "mayapur": _photos_mayapur,
    "khatu-shyam": _photos_khatu,
}


def photos_for(temple_id: str, src: dict, now: dt.datetime) -> list[dict]:
    """The newest day's official darshan photos, if they are recent."""
    reader = _photos_telegram if src.get("type") == "telegram" else PHOTO_READERS.get(temple_id)
    if reader is None:
        return []
    photos = [p for p in reader(src)
              if p["date"] and p["url"].startswith("https://")]
    if not photos:
        return []
    newest = max(p["date"] for p in photos)
    age = (now.date() - dt.date.fromisoformat(newest)).days
    if age > PHOTO_DAYS:
        return []
    seen, out = set(), []
    for p in photos:
        if p["date"] == newest and p["url"] not in seen:
            seen.add(p["url"])
            out.append(p)
    return out[:MAX_PHOTOS]


def load_previous() -> dict:
    try:
        old = json.loads(OUT.read_text(encoding="utf-8"))
        return {t["id"]: t for t in old.get("temples", [])}
    except Exception:
        return {}


def load_health() -> dict:
    try:
        return json.loads(HEALTH.read_text(encoding="utf-8")).get("problems", {})
    except Exception:
        return {}


def main() -> int:
    check_only = "--check" in sys.argv
    registry = json.loads(TEMPLES.read_text(encoding="utf-8"))
    timings = (json.loads(TIMINGS.read_text(encoding="utf-8")).get("temples", {})
               if TIMINGS.exists() else {})
    photo_sources = (json.loads(PHOTO_SOURCES.read_text(encoding="utf-8")).get("sources", {})
                     if PHOTO_SOURCES.exists() else {})
    previous = load_previous()
    now = dt.datetime.now(dt.timezone.utc)

    temples, failed = [], []
    problems: dict[str, str] = {}
    for t in registry["temples"]:
        cid = t.get("channel_id") or ""
        out = {k: t.get(k, "") for k in ("id", "name", "deity", "city", "state", "region",
                                         "categories", "channel_id", "website", "needs_check")}
        if t.get("country"):
            out["country"] = t["country"]
        out["channel_url"] = f"https://www.youtube.com/channel/{cid}" if cid else ""
        out["live_url"] = f"https://www.youtube.com/channel/{cid}/live" if cid else ""
        out["today"] = out["latest"] = out["live"] = None
        out["clips"] = []
        try:
            if cid:
                videos = parse_feed(fetch(FEED.format(cid)))
                match_any = t.get("match") == "any"
                today, latest = pick(videos, now, match_any=match_any)
                out["today"], out["latest"] = today, latest
                out["clips"] = todays_clips(videos, now, match_any=match_any)
        except Exception as exc:
            failed.append(t["id"])
            problems[t["id"]] = f"YouTube feed could not be read: {str(exc)[:120]}"
            print(f"  ! {t['id']}: {exc}", file=sys.stderr)
            prev = previous.get(t["id"], {})
            # Keep yesterday's picture; it is no longer "today".
            out["today"] = None
            out["latest"] = prev.get("latest") or prev.get("today")
        try:
            out["live"] = live_now(cid) if cid else None
        except Exception as exc:
            print(f"  ! {t['id']} live check: {exc}", file=sys.stderr)
            out["live"] = None
        out["timings"] = timings.get(t["id"])
        out["photos"], out["photo_credit"] = [], ""
        src = photo_sources.get(t["id"])
        if src:
            out["photo_credit"] = src.get("credit", "")
            try:
                out["photos"] = photos_for(t["id"], src, now)
            except Exception as exc:
                print(f"  ! {t['id']} photos: {exc}", file=sys.stderr)
                problems[t["id"] + " (photos)"] = f"Photo source failed: {str(exc)[:120]}"
                prev = previous.get(t["id"], {})
                out["photos"] = prev.get("photos") or []
            else:
                if not out["photos"]:
                    problems[t["id"] + " (photos)"] = (
                        f"No official photos in the last {PHOTO_DAYS} days ({src.get('type') or 'website'})")
        # "rare": an official channel that posts darshan only now and then.
        if cid and not t.get("rare") and t["id"] not in problems and not out["today"] and not out["latest"]:
            problems[t["id"]] = f"No darshan video on its channel in {LATEST_DAYS} days"
        if not cid and not src:
            problems[t["id"]] = "No YouTube channel and no photo source"
        temples.append(out)
        time.sleep(0.4)  # be polite to YouTube

    ads_on, ads_off, ads_unknown = mark_ads(temples, previous, now)
    print(f"ads: {ads_on} videos with ads, {ads_off} without, {ads_unknown} unknown")
    if ads_unknown and ads_unknown > (ads_on + ads_off):
        problems["ads check"] = (f"Ads unknown for {ads_unknown} videos: YouTube's watch page "
                                 "may be asking for sign-in; those videos open on YouTube")
    with_today = sum(1 for t in temples if t["today"])
    live = sum(1 for t in temples if t["live"])
    with_photos = sum(1 for t in temples if t["photos"])
    print(f"{len(temples)} temples, {with_today} with today's darshan, {live} live now, {with_photos} with photos, "
          f"{len(failed)} failed{': ' + ', '.join(failed) if failed else ''}")

    if len(failed) > len(temples) // 2:
        print("More than half the feeds failed; keeping the old file.", file=sys.stderr)
        return 1
    if check_only:
        for t in temples:
            v = t["today"] or t["latest"]
            mark = "LIVE  " if t["live"] else "TODAY " if t["today"] else ("old   " if v else "none  ")
            ads = {True: "ads ", False: "    ", None: "?   "}[(v or {}).get("ads")]
            print(f"  {mark}{ads}{t['id']:22} {v['title'][:60] if v else ''}")
        return 0

    feed = {
        "schema": 1,
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        # "live" is only true around this time; the app hides it once it is old.
        "live_checked_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "categories": registry["categories"],
        "regions": registry["regions"],
        "temples": temples,
    }
    OUT.write_text(json.dumps(feed, ensure_ascii=False, indent=1) + "\n",
                   encoding="utf-8", newline="\n")
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    before = load_health()
    health = {
        "checked_at": stamp,
        "problems": {
            k: {"problem": v, "since": (before.get(k) or {}).get("since", stamp)}
            for k, v in sorted(problems.items())
        },
    }
    HEALTH.write_text(json.dumps(health, ensure_ascii=False, indent=1) + "\n",
                      encoding="utf-8", newline="\n")
    print(f"{len(problems)} source problems recorded in {HEALTH.relative_to(ROOT)}")
    print(f"Wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
