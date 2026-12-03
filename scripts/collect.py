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
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLES = ROOT / "data" / "temples.json"
TIMINGS = ROOT / "data" / "timings.json"
OUT = ROOT / "data" / "darshan.json"

FEED = "https://www.youtube.com/feeds/videos.xml?channel_id={}"
LIVE_PAGE = "https://www.youtube.com/channel/{}/live"
NS = {
    "a": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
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

    youtube.com/channel/<id>/live carries the player data of the running stream
    when there is one (videoDetails.isLive); otherwise the channel page or an
    upcoming stream.
    """
    html = fetch(LIVE_PAGE.format(channel_id)).decode("utf-8", "ignore")
    # The player data sits in different scripts depending on the page variant
    # (servers abroad get a lighter page), so look for videoDetails anywhere.
    details = {}
    for m in re.finditer(r'"videoDetails":\s*\{', html):
        try:
            obj, _ = json.JSONDecoder().raw_decode(html[m.end() - 1:])
        except ValueError:
            continue
        if obj.get("videoId"):
            details = obj
            break
    vid = details.get("videoId", "")
    live = (details.get("isLive") is True and not details.get("isUpcoming")
            and details.get("channelId") in (None, channel_id)
            and re.fullmatch(r"[A-Za-z0-9_-]{11}", vid or ""))
    if "--debug-live" in sys.argv and not details:
        k = html.find('"isLive":true')
        ps = re.search(r'"playabilityStatus":\{"status":"([A-Z_]+)"', html)
        cv = re.search(r'"currentVideoEndpoint":\{.{0,400}?"videoId":"([A-Za-z0-9_-]{11})"', html)
        print(f"    ctx {channel_id}: status={ps.group(1) if ps else None} "
              f"current={cv.group(1) if cv else None} "
              f"around={html[max(0, k - 160):k + 40]!r}", file=sys.stderr)
    if "--debug-live" in sys.argv:
        print(f"    live? {channel_id}: player={'yes' if details else 'no'} "
              f"isLive={details.get('isLive')} upcoming={details.get('isUpcoming')} "
              f"-> {'LIVE ' + vid if live else 'no'} "
              f"[{len(html)}b, isLive:true x{html.count(chr(34) + 'isLive' + chr(34) + ':true')}, "
              f"videoId x{html.count(chr(34) + 'videoId' + chr(34))}]", file=sys.stderr)
    if not live:
        return None
    return {"video_id": vid, "title": str(details.get("title", ""))[:160]}


def is_darshan(title: str) -> bool:
    return bool(DARSHAN.search(title)) and not NOT_DARSHAN.search(title)


def age_hours(v: dict, now: dt.datetime) -> float:
    published = dt.datetime.strptime(v["published"], "%Y-%m-%dT%H:%M:%SZ")
    return (now - published.replace(tzinfo=dt.timezone.utc)).total_seconds() / 3600


def pick(videos: list[dict], now: dt.datetime,
         match_any: bool = False) -> tuple[dict | None, dict | None]:
    """match_any: the channel posts only darshan, often titled with just the date."""
    darshan = [v for v in videos
               if (match_any and not NOT_DARSHAN.search(v["title"])) or is_darshan(v["title"])]
    today = next((v for v in darshan if age_hours(v, now) <= TODAY_HOURS), None)
    latest = next((v for v in darshan if age_hours(v, now) <= LATEST_DAYS * 24), None)
    return today, latest


def load_previous() -> dict:
    try:
        old = json.loads(OUT.read_text(encoding="utf-8"))
        return {t["id"]: t for t in old.get("temples", [])}
    except Exception:
        return {}


def main() -> int:
    check_only = "--check" in sys.argv
    registry = json.loads(TEMPLES.read_text(encoding="utf-8"))
    timings = (json.loads(TIMINGS.read_text(encoding="utf-8")).get("temples", {})
               if TIMINGS.exists() else {})
    previous = load_previous()
    now = dt.datetime.now(dt.timezone.utc)

    temples, failed = [], []
    for t in registry["temples"]:
        cid = t["channel_id"]
        out = {k: t[k] for k in ("id", "name", "deity", "city", "state", "region",
                                 "categories", "channel_id", "website", "needs_check")}
        out["channel_url"] = f"https://www.youtube.com/channel/{cid}"
        out["live_url"] = f"https://www.youtube.com/channel/{cid}/live"
        try:
            today, latest = pick(parse_feed(fetch(FEED.format(cid))), now,
                                 match_any=t.get("match") == "any")
            out["today"], out["latest"] = today, latest
        except Exception as exc:
            failed.append(t["id"])
            print(f"  ! {t['id']}: {exc}", file=sys.stderr)
            prev = previous.get(t["id"], {})
            # Keep yesterday's picture; it is no longer "today".
            out["today"] = None
            out["latest"] = prev.get("latest") or prev.get("today")
        try:
            out["live"] = live_now(cid)
        except Exception as exc:
            print(f"  ! {t['id']} live check: {exc}", file=sys.stderr)
            out["live"] = None
        out["timings"] = timings.get(t["id"])
        temples.append(out)
        time.sleep(0.4)  # be polite to YouTube

    with_today = sum(1 for t in temples if t["today"])
    live = sum(1 for t in temples if t["live"])
    print(f"{len(temples)} temples, {with_today} with today's darshan, {live} live now, "
          f"{len(failed)} failed{': ' + ', '.join(failed) if failed else ''}")

    if len(failed) > len(temples) // 2:
        print("More than half the feeds failed; keeping the old file.", file=sys.stderr)
        return 1
    if check_only:
        for t in temples:
            v = t["today"] or t["latest"]
            mark = "LIVE  " if t["live"] else "TODAY " if t["today"] else ("old   " if v else "none  ")
            print(f"  {mark}{t['id']:22} {v['title'][:60] if v else ''}")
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
    print(f"Wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
