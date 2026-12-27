#!/usr/bin/env python3
"""Build the static Twitter archive at /twitter/ from an official Twitter/X archive zip.

Usage:
    python3 tools/build_twitter.py path/to/twitter-YYYY-MM-DD-....zip

Writes, relative to the repo root:
    twitter/index.html          newest year
    twitter/<year>/index.html   every other year
    twitter/media/              tweet images (as WebP) and videos
    twitter/avatar.jpg          profile picture

Only tweets.js, profile.js, account.js and the media folders are read from the
zip. Everything else in the archive (DMs, IP logs, contacts and so on) is ignored.

Requires `cwebp` (brew install webp) to convert images. No Python packages beyond the standard library.
"""

import collections
import concurrent.futures
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from datetime import datetime
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "twitter")
MEDIA_OUT = os.path.join(OUT, "media")
TZ = ZoneInfo("Europe/London")
WEBP_QUALITY = 78
PROFILE = "https://x.com/"
zf_lock = threading.Lock()

URL_RE = re.compile(r"https?://[^\s<>\"]+")
TOKEN_RE = re.compile(r"(https?://[^\s<>\"]+|(?<![\w@])@\w{1,15}|(?<![\w#&])#\w+)")
LEADING_MENTIONS_RE = re.compile(r"^((?:@\w{1,15}\s+)+)")
RT_RE = re.compile(r"^RT @(\w{1,15}):?\s*")


def esc(s):
    return html.escape(s, quote=True)


def load_js(zf, name):
    raw = zf.read(name).decode("utf-8")
    return json.loads(raw[raw.index("=") + 1:])


def find_member(zf, suffix):
    for n in zf.namelist():
        if n.endswith(suffix):
            return n
    raise SystemExit(f"{suffix} not found in archive")


# ---------------------------------------------------------------- text

def render_text(text, tweet):
    """Turn a tweet's plain text into safe HTML with links."""
    ents = tweet.get("entities", {})
    urls = {u["url"]: u for u in ents.get("urls", [])}
    media_urls = {m["url"] for m in tweet.get("extended_entities", {}).get("media", [])}
    media_urls |= {m["url"] for m in ents.get("media", [])}

    out = []
    pos = 0
    for m in TOKEN_RE.finditer(text):
        out.append(esc(text[pos:m.start()]))
        tok = m.group(0)
        trail = ""
        if tok.startswith("http"):
            # Don't swallow trailing punctuation into a link
            while tok and tok[-1] in ".,;:!?)'’”…" and tok not in urls and tok not in media_urls:
                trail = tok[-1] + trail
                tok = tok[:-1]
            if tok in media_urls:
                out.append("")
            elif tok not in urls and "." not in tok.split("//", 1)[-1]:
                # A URL Twitter cut off mid-way (e.g. "https://…"): leave as plain text
                out.append(esc(tok))
            elif tok in urls:
                u = urls[tok]
                href = u.get("expanded_url") or tok
                label = u.get("display_url") or href
                out.append(f'<a href="{esc(href)}">{esc(label)}</a>')
            else:
                label = re.sub(r"^https?://(www\.)?", "", tok)
                if len(label) > 40:
                    label = label[:39] + "…"
                out.append(f'<a href="{esc(tok)}">{esc(label)}</a>')
        elif tok.startswith("@"):
            out.append(f'<a class="mention" href="{PROFILE}{esc(tok[1:])}">{esc(tok)}</a>')
        else:
            out.append(f'<span class="hashtag">{esc(tok)}</span>')
        out.append(esc(trail))
        pos = m.end()
    out.append(esc(text[pos:]))
    body = "".join(out).strip()
    return body.replace("\n", "<br>\n")


# ---------------------------------------------------------------- media

def collect_media(zf, tweets):
    """Extract each tweet's media; convert images to WebP. Returns {tweet_id: [media dicts]}."""
    members = {os.path.basename(n): n for n in zf.namelist()
               if "/tweets_media/" in n and not n.endswith("/")}
    os.makedirs(MEDIA_OUT, exist_ok=True)
    result = collections.defaultdict(list)
    to_convert = []

    for t in tweets:
        tid = t["id_str"]
        for m in t.get("extended_entities", {}).get("media", []):
            large = m.get("sizes", {}).get("large", {})
            w, h = int(large.get("w", 0) or 0), int(large.get("h", 0) or 0)
            if m["type"] == "photo":
                src_name = f"{tid}-{os.path.basename(m['media_url'])}"
                fn = os.path.splitext(src_name)[0] + ".webp"
            else:
                cands = sorted(n for n in members if n.startswith(tid + "-") and n.endswith(".mp4"))
                if not cands:
                    continue
                src_name = fn = cands[0]
            if src_name not in members:
                continue
            dest = os.path.join(MEDIA_OUT, fn)
            if not os.path.exists(dest):
                if m["type"] == "photo":
                    to_convert.append((members[src_name], dest))
                else:
                    with zf.open(members[src_name]) as src, open(dest, "wb") as dst:
                        shutil.copyfileobj(src, dst)
            result[tid].append({
                "type": m["type"],
                "file": fn,
                "w": w,
                "h": h,
                "alt": m.get("ext_alt_text") or "",
            })

    # Twitter's archive already caps images at 1200 px, so they only need re-encoding.
    with tempfile.TemporaryDirectory() as work:
        def convert(job):
            member, dest = job
            tmp = os.path.join(work, os.path.basename(member))
            with zf_lock:
                data = zf.read(member)
            with open(tmp, "wb") as f:
                f.write(data)
            subprocess.run(["cwebp", "-quiet", "-q", str(WEBP_QUALITY), "-m", "6", tmp, "-o", dest],
                           check=True)
            os.remove(tmp)
        with concurrent.futures.ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as pool:
            list(pool.map(convert, to_convert))
    return result


def render_media(items):
    if not items:
        return ""
    cls = "media" + (" media-grid" if len(items) > 1 else "")
    parts = [f'<div class="{cls}">']
    for it in items:
        src = f"/twitter/media/{esc(it['file'])}"
        dims = f' width="{it["w"]}" height="{it["h"]}"' if it["w"] and it["h"] else ""
        if it["type"] == "photo":
            parts.append(f'<img src="{src}" alt="{esc(it["alt"])}"{dims} loading="lazy" decoding="async">')
        elif it["type"] == "animated_gif":
            parts.append(f'<video src="{src}"{dims} controls loop muted playsinline preload="metadata"'
                         f' aria-label="Animated GIF"></video>')
        else:
            parts.append(f'<video src="{src}"{dims} controls playsinline preload="metadata"'
                         f' aria-label="Video"></video>')
    parts.append("</div>")
    return "".join(parts)


# ---------------------------------------------------------------- tweets

def parse_date(t):
    return datetime.strptime(t["created_at"], "%a %b %d %H:%M:%S %z %Y").astimezone(TZ)


def fmt_count(n):
    return f"{n:,}"


ICON_REPLY = '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M1.75 10c0-4.42 3.58-8 8-8h4.37c4.42 0 8.13 3.66 8.13 8.1 0 2.93-1.6 5.6-4.16 7.03L9.75 21.6v-3.62h-.01C5.29 18.08 1.75 14.45 1.75 10zm8-6c-3.32 0-6 2.69-6 6 0 3.37 2.66 6.02 6.05 6.01h1.95v2.21l6.22-3.45c1.94-1.08 3.28-3.13 3.28-5.67C21.25 6.78 18.48 4 14.12 4H9.75z"/></svg>'
ICON_RT = '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M4.5 3.88l4.43 4.14-1.37 1.46L5.5 7.55V16c0 1.1.9 2 2 2H13v2H7.5c-2.21 0-4-1.79-4-4V7.55L1.44 9.48.07 8.02 4.5 3.88zM16.5 6H11V4h5.5c2.21 0 4 1.79 4 4v8.45l2.06-1.93 1.37 1.46-4.43 4.14-4.43-4.14 1.37-1.46 2.06 1.93V8c0-1.1-.9-2-2-2z"/></svg>'
ICON_LIKE = '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M16.7 3.5c-1.8 0-3.4.9-4.7 2.5-1.3-1.6-2.9-2.5-4.7-2.5C4 3.5 1.75 6.1 1.75 9.2c0 5 6.2 9.6 9.6 11.6l.65.38.65-.38c3.4-2 9.6-6.6 9.6-11.6 0-3.1-2.25-5.7-5.55-5.7zM12 18.9C8.3 16.6 3.75 12.8 3.75 9.2c0-2 1.4-3.7 3.55-3.7 1.6 0 2.8 1 3.8 2.7l.9 1.5.9-1.5c1-1.7 2.2-2.7 3.8-2.7 2.15 0 3.55 1.7 3.55 3.7 0 3.6-4.55 7.4-8.25 9.7z"/></svg>'


def render_tweet(t, media, avatar):
    tid = t["id_str"]
    dt = parse_date(t)
    text = html.unescape(t["full_text"])
    items = media.get(tid, [])
    rt = RT_RE.match(text)

    context = ""
    if rt:
        author = rt.group(1)
        name = next((u["name"] for u in t.get("entities", {}).get("user_mentions", [])
                     if u["screen_name"].lower() == author.lower()), author)
        text = text[rt.end():]
        context = (f'<p class="context">{ICON_RT} Francois Jordaan retweeted</p>')
        avatar_html = f'<span class="avatar avatar-placeholder" aria-hidden="true">{esc(name[:1].upper())}</span>'
        who = (f'<a class="author" href="{PROFILE}{esc(author)}"><span class="name">{esc(name)}</span> '
               f'<span class="handle">@{esc(author)}</span></a>')
    else:
        avatar_html = f'<img class="avatar" src="{avatar}" alt="" width="48" height="48">'
        who = ('<span class="author"><span class="name">Francois Jordaan</span> '
               '<span class="handle">@fjordaan</span></span>')

    reply = ""
    parent = t.get("in_reply_to_status_id_str")
    if parent and not rt:
        lead = LEADING_MENTIONS_RE.match(text)
        names = []
        if lead and text[lead.end():].strip():
            names = re.findall(r"@(\w+)", lead.group(1))
            text = text[lead.end():]
        target = t.get("in_reply_to_screen_name") or (names[0] if names else "fjordaan")
        if not names:
            names = [target]
        label = ", ".join("@" + n for n in names[:3]) + (f" and {len(names) - 3} others" if len(names) > 3 else "")
        reply = (f'<p class="reply-to"><a href="{PROFILE}{esc(target)}/status/{esc(parent)}">'
                 f'Replying to {esc(label)}</a></p>')

    body = render_text(text, t)
    stamp = (f'<a class="timestamp" href="{PROFILE}fjordaan/status/{tid}">'
             f'<time datetime="{dt.isoformat()}">{dt.strftime("%-d %b %Y")}'
             f'<span class="clock">, {dt.strftime("%H:%M")}</span></time></a>')

    stats = ""
    if not rt:
        likes, rts = int(t.get("favorite_count", 0)), int(t.get("retweet_count", 0))
        bits = []
        if rts:
            bits.append(f'<li>{ICON_RT}<span class="visually-hidden">Retweets:</span> {fmt_count(rts)}</li>')
        if likes:
            bits.append(f'<li>{ICON_LIKE}<span class="visually-hidden">Likes:</span> {fmt_count(likes)}</li>')
        if bits:
            stats = f'<ul class="stats">{"".join(bits)}</ul>'

    cls = "tweet" + (" is-retweet" if rt else "") + (" is-reply" if reply else "")
    return (f'<article class="{cls}">\n'
            f'{context}'
            f'{avatar_html}\n'
            f'<div class="tweet-main">\n'
            f'<header class="tweet-header">{who} {stamp}</header>\n'
            f'{reply}'
            + (f'<p class="tweet-text">{body}</p>\n' if body else "")
            + render_media(items)
            + stats
            + '\n</div>\n</article>\n')


# ---------------------------------------------------------------- pages

def year_href(year, newest):
    return "/twitter/" if year == newest else f"/twitter/{year}/"


def render_page(year, tweets, years, counts, media, profile, total, first, last, avatar):
    newest = years[0]
    nav = ['<nav class="years" aria-label="Years">', "<ul>"]
    for y in years:
        cur = ' aria-current="page"' if y == year else ""
        nav.append(f'<li><a href="{year_href(y, newest)}"{cur}>{y}'
                   f' <span class="count">{fmt_count(counts[y])}</span></a></li>')
    nav += ["</ul>", "</nav>"]
    nav = "\n".join(nav)

    sections = []
    by_month = collections.OrderedDict()
    for t in tweets:
        key = parse_date(t).strftime("%Y-%m")
        by_month.setdefault(key, []).append(t)
    for key, ts in by_month.items():
        month = datetime.strptime(key, "%Y-%m").strftime("%B %Y")
        sections.append(f'<section class="month" aria-labelledby="m-{key}">\n'
                        f'<h2 id="m-{key}">{month} <span class="count">{fmt_count(len(ts))} tweets</span></h2>\n'
                        + "".join(render_tweet(t, media, avatar) for t in ts)
                        + "</section>\n")

    idx = years.index(year)
    pager = ['<nav class="pager" aria-label="Older and newer tweets">']
    if idx + 1 < len(years):
        y = years[idx + 1]
        pager.append(f'<a rel="next" href="{year_href(y, newest)}">Older: {y} →</a>')
    if idx > 0:
        y = years[idx - 1]
        pager.append(f'<a rel="prev" href="{year_href(y, newest)}">← Newer: {y}</a>')
    pager.append("</nav>")

    bio = esc(profile.get("description", {}).get("bio", ""))
    canonical = f"https://fjordaan.net{year_href(year, newest)}"
    return f"""<!DOCTYPE html>
<html lang="en-GB">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Tweets from {year} – Francois Jordaan (@fjordaan) Twitter archive</title>
  <meta name="description" content="An archive of {fmt_count(total)} tweets by Francois Jordaan (@fjordaan), {first}–{last}. This page: {fmt_count(counts[year])} tweets from {year}.">
  <link rel="canonical" href="{canonical}">
  <link rel="icon" href="/favicon.svg" type="image/svg+xml">
  <link rel="stylesheet" href="/css/style.css">
  <link rel="stylesheet" href="/css/twitter.css">
</head>
<body class="twitter-page">
  <header class="archive-header">
    <img class="archive-avatar" src="{avatar}" alt="" width="96" height="96">
    <div>
      <h1>Francois Jordaan <span class="handle">@fjordaan</span></h1>
      <p class="archive-bio">{bio}</p>
      <p class="archive-meta">An archive of {fmt_count(total)} tweets, {first}–{last}. Joined Twitter in December 2006. <a href="/">fjordaan.net</a></p>
    </div>
  </header>
  {nav}
  <main class="feed">
    <h2 class="visually-hidden">Tweets from {year}</h2>
{"".join(sections)}
  </main>
  {"".join(pager)}
</body>
</html>
"""


def main():
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    zf = zipfile.ZipFile(sys.argv[1])
    tweets = [t["tweet"] for t in load_js(zf, find_member(zf, "data/tweets.js"))]
    profile = load_js(zf, find_member(zf, "data/profile.js"))[0]["profile"]
    tweets.sort(key=lambda t: int(t["id_str"]), reverse=True)

    os.makedirs(OUT, exist_ok=True)
    avatar_member = next(n for n in zf.namelist() if "/profile_media/" in n and not n.endswith("/"))
    with zf.open(avatar_member) as src, open(os.path.join(OUT, "avatar.jpg"), "wb") as dst:
        shutil.copyfileobj(src, dst)
    avatar = "/twitter/avatar.jpg"

    media = collect_media(zf, tweets)

    by_year = collections.OrderedDict()
    for t in tweets:
        by_year.setdefault(parse_date(t).year, []).append(t)
    years = list(by_year)
    counts = {y: len(ts) for y, ts in by_year.items()}
    first, last = years[-1], years[0]

    # Remove pages for years that no longer exist
    for name in os.listdir(OUT):
        if name.isdigit() and (int(name) not in counts or int(name) == years[0]):
            shutil.rmtree(os.path.join(OUT, name))

    for y, ts in by_year.items():
        page = render_page(y, ts, years, counts, media, profile, len(tweets), first, last, avatar)
        d = OUT if y == years[0] else os.path.join(OUT, str(y))
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "index.html"), "w", encoding="utf-8") as f:
            f.write(page)
        print(f"{y}: {len(ts)} tweets")
    print(f"Total: {len(tweets)} tweets, {sum(len(v) for v in media.values())} media files")


if __name__ == "__main__":
    main()
