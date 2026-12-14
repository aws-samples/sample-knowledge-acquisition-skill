#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# ///
"""Gather what practitioners are discussing right now (X, Reddit, HN, Hugging Face, feeds).

Every subcommand writes trend-item JSONL (one object per line) with a common schema:
  source, title, url, author, published, text, score, metrics, query

Subcommands and credentials:
  x          X API v2 recent search / user timelines.  Needs X_BEARER_TOKEN (paid API tier).
  reddit     Subreddit top/hot/new or search.          Uses REDDIT_CLIENT_ID + REDDIT_CLIENT_SECRET
             (free app-only OAuth) if set, else the public JSON endpoint, which Reddit often blocks.
  hn         Hacker News via Algolia.                  No key.
  hf-papers  Hugging Face daily papers.                No key.
  hf-models  Hugging Face trending models/datasets.    No key.
  feed       RSS/Atom feeds (lab blogs, newsletters).  No key.

Examples:
  uv run search_trends.py x --query "vision-language-action min_faves:100" --days 7 -o x.jsonl
  uv run search_trends.py x --user svlevine --max-results 20
  uv run search_trends.py x --preset robotics --days 7 -o x_robotics.jsonl
  uv run search_trends.py reddit --subreddit LocalLLaMA --sort top --period week
  uv run search_trends.py hn --query "robot learning" --days 14 --min-points 50
  uv run search_trends.py hf-papers --days 7 --min-upvotes 20
  uv run search_trends.py hf-models --kind models --max-results 30
  uv run search_trends.py feed --preset labs --days 14
"""

import argparse
import base64
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).parent))
from url_utils import USER_AGENT, safe_urlopen  # noqa: E402

PRESETS = json.loads((Path(__file__).parent / "trend_sources.json").read_text())
MAX_TEXT = 2000


def _get(url: str, headers: dict | None = None, data: bytes | None = None, timeout: int = 30) -> bytes:
    req = Request(url, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})})
    try:
        with safe_urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            if raw[:2] == b"\x1f\x8b":  # some servers gzip regardless of Accept-Encoding
                import gzip
                raw = gzip.decompress(raw)
            return raw
    except Exception as e:  # urllib raises several types; report uniformly
        code = getattr(e, "code", None)
        hint = ""
        if code == 429:
            hint = " (rate limited; wait and retry, do not hammer)"
        elif code in (401, 403):
            hint = " (auth required or blocked)"
        raise RuntimeError(f"GET {url.split('?')[0]} failed: {e}{hint}") from e


def _json(url: str, headers: dict | None = None, data: bytes | None = None) -> object:
    return json.loads(_get(url, headers, data))


def _clean(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", unescape(text)).strip()[:MAX_TEXT]


def _iso(ts: float | int | None) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else ""


def _cutoff(days: int | None) -> datetime | None:
    return datetime.now(timezone.utc) - timedelta(days=days) if days else None


def _item(source, title, url, author="", published="", text="", score=0, metrics=None, query=""):
    return {
        "source": source, "title": _clean(title)[:300], "url": url, "author": author,
        "published": published, "text": _clean(text), "score": score,
        "metrics": metrics or {}, "query": query,
    }


def _parse_dt(s: str) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime
        return parsedate_to_datetime(s).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- X

def _x_call(path: str, params: dict) -> dict:
    token = os.environ.get("X_BEARER_TOKEN")
    if not token:
        raise RuntimeError(
            "X_BEARER_TOKEN is not set. The X API v2 requires a paid developer tier. "
            "Without it, discover X content via web search (`site:x.com <topic>`) and read "
            "individual posts with the agent's web fetch."
        )
    return _json(f"https://api.x.com/2/{path}?{urlencode(params)}", {"Authorization": f"Bearer {token}"})


def _x_items(resp: dict, query: str) -> list[dict]:
    users = {u["id"]: u["username"] for u in resp.get("includes", {}).get("users", [])}
    out = []
    for t in resp.get("data", []):
        m = t.get("public_metrics", {})
        handle = users.get(t.get("author_id"), "")
        score = m.get("like_count", 0) + 2 * m.get("retweet_count", 0) + m.get("quote_count", 0)
        out.append(_item("x", t["text"][:120], f"https://x.com/{handle or 'i'}/status/{t['id']}", handle,
                         t.get("created_at", ""), t["text"], score, m, query))
        for u in t.get("entities", {}).get("urls", []):
            if u.get("expanded_url"):
                out[-1].setdefault("links", []).append(u["expanded_url"])
    return out


def cmd_x(a) -> list[dict]:
    fields = {"tweet.fields": "created_at,public_metrics,author_id,entities", "expansions": "author_id",
              "user.fields": "username"}
    items: list[dict] = []
    start = (_cutoff(a.days) or datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    queries = list(a.query or [])
    if a.preset:
        queries += [f"{q} -is:retweet lang:en" for q in PRESETS["x_queries"][a.preset]]
    for q in queries:
        resp = _x_call("tweets/search/recent", {"query": q, "max_results": min(max(a.max_results, 10), 100),
                                                "start_time": start, **fields})
        items += _x_items(resp, q)
        time.sleep(1)
    users = list(a.user or [])
    if a.preset:
        users += PRESETS["x_accounts"][a.preset]
    for u in dict.fromkeys(users):
        try:
            uid = _x_call(f"users/by/username/{u.lstrip('@')}", {})["data"]["id"]
            resp = _x_call(f"users/{uid}/tweets", {"max_results": min(max(a.max_results, 5), 100),
                                                   "exclude": "retweets,replies", "start_time": start, **fields})
            items += _x_items(resp, f"from:{u}")
        except (RuntimeError, KeyError) as e:
            print(f"[warn] x user {u}: {e}", file=sys.stderr)
        time.sleep(1)
    if a.min_score:
        items = [i for i in items if i["score"] >= a.min_score]
    return items


# ---------------------------------------------------------------- Reddit

def _reddit_token() -> str | None:
    cid, secret = os.environ.get("REDDIT_CLIENT_ID"), os.environ.get("REDDIT_CLIENT_SECRET")
    if not (cid and secret):
        return None
    auth = base64.b64encode(f"{cid}:{secret}".encode()).decode()
    resp = _json("https://www.reddit.com/api/v1/access_token", {"Authorization": f"Basic {auth}"},
                 b"grant_type=client_credentials")
    return resp["access_token"]


def cmd_reddit(a) -> list[dict]:
    token = _reddit_token()
    base = "https://oauth.reddit.com" if token else "https://www.reddit.com"
    headers = {"Authorization": f"bearer {token}"} if token else {}
    subs = list(a.subreddit or [])
    if a.preset:
        subs += PRESETS["subreddits"][a.preset]
    items = []
    for sub in dict.fromkeys(subs):
        if a.query:
            url = (f"{base}/r/{sub}/search.json?"
                   + urlencode({"q": a.query, "restrict_sr": 1, "sort": a.sort, "t": a.period, "limit": a.max_results}))
        else:
            url = f"{base}/r/{sub}/{a.sort}.json?" + urlencode({"t": a.period, "limit": a.max_results})
        try:
            data = _json(url, headers)
        except (RuntimeError, ValueError) as e:
            print(f"[warn] reddit r/{sub}: {e}. Set REDDIT_CLIENT_ID/REDDIT_CLIENT_SECRET "
                  f"(free app at reddit.com/prefs/apps) or use web search `site:reddit.com/r/{sub}`.",
                  file=sys.stderr)
            continue
        for c in data["data"]["children"]:
            d = c["data"]
            items.append(_item("reddit", d["title"], "https://www.reddit.com" + d["permalink"],
                               d.get("author", ""), _iso(d.get("created_utc")), d.get("selftext", ""),
                               d.get("score", 0),
                               {"comments": d.get("num_comments", 0), "upvote_ratio": d.get("upvote_ratio"),
                                "subreddit": sub, "link": d.get("url")}, a.query or f"r/{sub}"))
        time.sleep(2)
    if a.min_score:
        items = [i for i in items if i["score"] >= a.min_score]
    return items


# ---------------------------------------------------------------- Hacker News

def cmd_hn(a) -> list[dict]:
    params = {"query": a.query, "tags": "story", "hitsPerPage": a.max_results}
    filters = []
    if a.days:
        filters.append(f"created_at_i>{int((_cutoff(a.days)).timestamp())}")
    if a.min_points:
        filters.append(f"points>={a.min_points}")
    if filters:
        params["numericFilters"] = ",".join(filters)
    data = _json("https://hn.algolia.com/api/v1/search?" + urlencode(params))
    return [_item("hn", h.get("title", ""), h.get("url") or f"https://news.ycombinator.com/item?id={h['objectID']}",
                  h.get("author", ""), h.get("created_at", ""), "", h.get("points") or 0,
                  {"comments": h.get("num_comments", 0),
                   "discussion": f"https://news.ycombinator.com/item?id={h['objectID']}"}, a.query)
            for h in data["hits"]]


# ---------------------------------------------------------------- Hugging Face

def cmd_hf_papers(a) -> list[dict]:
    cutoff = _cutoff(a.days)
    items = []
    day = datetime.now(timezone.utc).date()
    for offset in range(a.days or 1):
        d = (day - timedelta(days=offset)).isoformat()
        try:
            data = _json(f"https://huggingface.co/api/daily_papers?date={d}&limit=100")
        except RuntimeError as e:
            print(f"[warn] hf-papers {d}: {e}", file=sys.stderr)
            continue
        for e in data:
            p = e["paper"]
            if p.get("upvotes", 0) < a.min_upvotes:
                continue
            items.append(_item("hf-papers", p["title"], f"https://huggingface.co/papers/{p['id']}",
                               ", ".join(x["name"] for x in p.get("authors", [])[:3]),
                               p.get("publishedAt", ""), p.get("summary", ""), p.get("upvotes", 0),
                               {"arxiv_id": p["id"], "github": p.get("githubRepo"),
                                "github_stars": p.get("githubStars"), "comments": e.get("numComments")}, d))
    items.sort(key=lambda i: -i["score"])
    return items[: a.max_results] if a.max_results else items


def cmd_hf_models(a) -> list[dict]:
    kind = "models" if a.kind == "models" else "datasets"
    params = {"sort": "trendingScore", "limit": a.max_results}
    if a.pipeline_tag:
        params["pipeline_tag"] = a.pipeline_tag
    if a.search:
        params["search"] = a.search
    data = _json(f"https://huggingface.co/api/{kind}?" + urlencode(params))
    prefix = "" if kind == "models" else "datasets/"
    return [_item(f"hf-{kind}", d["id"], f"https://huggingface.co/{prefix}{d['id']}", d["id"].split("/")[0],
                  d.get("createdAt", ""), " ".join(d.get("tags", [])[:15]), d.get("trendingScore", 0),
                  {"likes": d.get("likes"), "downloads": d.get("downloads"), "pipeline": d.get("pipeline_tag")},
                  a.search or "trending")
            for d in data]


# ---------------------------------------------------------------- RSS / Atom

def _parse_feed(xml: bytes, url: str) -> list[dict]:
    root = ET.fromstring(xml)
    items = []
    for e in root.iter():
        tag = e.tag.split("}")[-1]
        if tag not in ("item", "entry"):
            continue
        f = {c.tag.split("}")[-1]: c for c in e}
        links = [c for c in e if c.tag.split("}")[-1] == "link"]
        links.sort(key=lambda c: c.get("rel") not in (None, "alternate"))
        link = (links[0].get("href") or links[0].text or "") if links else ""
        body = next((f[k].text for k in ("encoded", "content", "summary", "description") if k in f and f[k].text), "")
        date = next((f[k].text for k in ("pubDate", "published", "updated", "date") if k in f and f[k].text), "")
        dt = _parse_dt(date)
        author = next((f[k].text or "" for k in ("creator", "author") if k in f and (f[k].text or "").strip()), "")
        items.append(_item("feed", f["title"].text if "title" in f else "", link.strip(), author.strip(),
                           dt.isoformat() if dt else date, body, 0, {"feed": url}, url))
    return items


def cmd_feed(a) -> list[dict]:
    urls = list(a.url or [])
    if a.preset:
        urls += PRESETS["feeds"][a.preset]
    cutoff = _cutoff(a.days)
    items = []
    for u in dict.fromkeys(urls):
        try:
            got = _parse_feed(_get(u), u)
        except (RuntimeError, ET.ParseError) as e:
            print(f"[warn] feed {u}: {e}", file=sys.stderr)
            continue
        for i in got:
            dt = _parse_dt(i["published"])
            if cutoff and dt and dt < cutoff:
                continue
            items.append(i)
        time.sleep(0.5)
    items.sort(key=lambda i: i["published"], reverse=True)
    return items


# ---------------------------------------------------------------- CLI

def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-o", "--output", help="Output JSONL (default: stdout)")
    sub = p.add_subparsers(dest="cmd", required=True)

    x = sub.add_parser("x", help="X recent search / user timelines (X_BEARER_TOKEN)")
    x.add_argument("--query", action="append", help="X search query (operators allowed); repeatable")
    x.add_argument("--user", action="append", help="Handle whose recent posts to fetch; repeatable")
    x.add_argument("--preset", choices=list(PRESETS["x_queries"]), help="Use queries + accounts from trend_sources.json")
    x.add_argument("--days", type=int, default=7, help="Recent search covers at most 7 days")
    x.add_argument("--max-results", type=int, default=20)
    x.add_argument("--min-score", type=int, default=0, help="likes + 2*retweets + quotes")
    x.set_defaults(fn=cmd_x)

    r = sub.add_parser("reddit", help="Subreddit listing or search")
    r.add_argument("--subreddit", action="append")
    r.add_argument("--preset", choices=list(PRESETS["subreddits"]))
    r.add_argument("--query", help="Search within the subreddit(s)")
    r.add_argument("--sort", default="top", choices=["top", "hot", "new", "relevance", "comments"])
    r.add_argument("--period", default="week", choices=["day", "week", "month", "year", "all"])
    r.add_argument("--max-results", type=int, default=25)
    r.add_argument("--min-score", type=int, default=0)
    r.set_defaults(fn=cmd_reddit)

    h = sub.add_parser("hn", help="Hacker News stories via Algolia")
    h.add_argument("--query", required=True)
    h.add_argument("--days", type=int, default=30)
    h.add_argument("--min-points", type=int, default=0)
    h.add_argument("--max-results", type=int, default=30)
    h.set_defaults(fn=cmd_hn)

    hp = sub.add_parser("hf-papers", help="Hugging Face daily papers")
    hp.add_argument("--days", type=int, default=7)
    hp.add_argument("--min-upvotes", type=int, default=0)
    hp.add_argument("--max-results", type=int, default=50)
    hp.set_defaults(fn=cmd_hf_papers)

    hm = sub.add_parser("hf-models", help="Hugging Face trending models or datasets")
    hm.add_argument("--kind", choices=["models", "datasets"], default="models")
    hm.add_argument("--pipeline-tag", help="e.g. robotics, text-generation, image-text-to-text")
    hm.add_argument("--search")
    hm.add_argument("--max-results", type=int, default=30)
    hm.set_defaults(fn=cmd_hf_models)

    f = sub.add_parser("feed", help="RSS/Atom feeds")
    f.add_argument("--url", action="append")
    f.add_argument("--preset", choices=list(PRESETS["feeds"]))
    f.add_argument("--days", type=int, default=14)
    f.set_defaults(fn=cmd_feed)

    a = p.parse_args()
    if a.cmd == "x" and not (a.query or a.user or a.preset):
        p.error("x needs --query, --user or --preset")
    if a.cmd == "reddit" and not (a.subreddit or a.preset):
        p.error("reddit needs --subreddit or --preset")
    if a.cmd == "feed" and not (a.url or a.preset):
        p.error("feed needs --url or --preset")
    try:
        items = a.fn(a)
    except RuntimeError as e:
        print(f"[error] {e}", file=sys.stderr)
        sys.exit(1)

    out = open(a.output, "w") if a.output else sys.stdout
    for i in items:
        out.write(json.dumps(i, ensure_ascii=False) + "\n")
    if a.output:
        out.close()
    print(f"[ok] {len(items)} items from {a.cmd}", file=sys.stderr)


if __name__ == "__main__":
    main()
