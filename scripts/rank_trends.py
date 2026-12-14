#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# ///
"""Cross-reference trend items and rank artifacts by independent-source coverage.

Reads trend JSONL (from search_trends.py) and groups items that mention the same
artifact: an arXiv paper, a GitHub repo, or a Hugging Face model/dataset. An artifact
seen in 2+ distinct sources (e.g. x + hf-papers + reddit) is "confirmed"; one source
is "emerging". The agent decides what is hype; this only counts evidence.

Usage:
    uv run rank_trends.py x.jsonl reddit.jsonl hf.jsonl feeds.jsonl -o ranked.jsonl
    uv run rank_trends.py *.jsonl --min-sources 2 --markdown
"""

import argparse
import json
import re
import sys
from collections import defaultdict

ARXIV = re.compile(r"(?:arxiv\.org/(?:abs|pdf|html)/|arXiv:|huggingface\.co/papers/)(\d{4}\.\d{4,5})", re.I)
GITHUB = re.compile(r"github\.com/([\w.-]+/[\w.-]+?)(?:\.git|[/#?\s\"')>]|$)", re.I)
HF = re.compile(r"huggingface\.co/(?:datasets/)?([\w.-]+/[\w.-]+)", re.I)
GH_SKIP = {"sponsors/", "topics/", "features/", "orgs/", "login/", "settings/"}


def artifacts(item: dict) -> set[str]:
    blob = " ".join([item.get("url", ""), item.get("text", ""), item.get("title", ""),
                     " ".join(item.get("links", [])), json.dumps(item.get("metrics", {}))])
    found = {f"arxiv:{m}" for m in ARXIV.findall(blob)}
    found |= {f"github:{m.lower()}" for m in GITHUB.findall(blob) if not m.lower().startswith(tuple(GH_SKIP))}
    found |= {f"hf:{m.lower().rstrip('.,;:')}" for m in HF.findall(blob) if not m.lower().startswith(("papers/", "blog/", "spaces/"))}
    gh = item.get("metrics", {}).get("github")
    if isinstance(gh, str):
        found |= {f"github:{m.lower()}" for m in GITHUB.findall(gh)}
    return found


def source_key(item: dict) -> str:
    """Feeds count as one source per site, so two posts on one blog are not 'independent'."""
    if item["source"] == "feed":
        from urllib.parse import urlparse
        return "feed:" + urlparse(item.get("metrics", {}).get("feed", "")).netloc
    return item["source"]


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("inputs", nargs="+", help="Trend JSONL files")
    p.add_argument("-o", "--output", help="Ranked JSONL (default: stdout)")
    p.add_argument("--min-sources", type=int, default=1)
    p.add_argument("--markdown", action="store_true", help="Print a markdown table to stderr")
    a = p.parse_args()

    groups: dict[str, list[dict]] = defaultdict(list)
    n = 0
    for path in a.inputs:
        for line in open(path):
            if line.strip():
                n += 1
                item = json.loads(line)
                for key in artifacts(item):
                    groups[key].append(item)

    ranked = []
    for key, items in groups.items():
        sources = sorted({source_key(i) for i in items})
        if len(sources) < a.min_sources:
            continue
        ranked.append({
            "artifact": key,
            "status": "confirmed" if len(sources) >= 2 else "emerging",
            "sources": sources,
            "n_items": len(items),
            "total_score": sum(i.get("score", 0) for i in items),
            "first_seen": min((i["published"] for i in items if i.get("published")), default=""),
            "evidence": [{"source": source_key(i), "url": i["url"], "author": i.get("author", ""),
                          "score": i.get("score", 0)} for i in sorted(items, key=lambda i: -i.get("score", 0))[:5]],
        })
    ranked.sort(key=lambda r: (-len(r["sources"]), -r["total_score"]))

    out = open(a.output, "w") if a.output else sys.stdout
    for r in ranked:
        out.write(json.dumps(r, ensure_ascii=False) + "\n")
    if a.output:
        out.close()
    if a.markdown:
        print("| artifact | status | sources | items | score |\n|---|---|---|---|---|", file=sys.stderr)
        for r in ranked[:40]:
            print(f"| {r['artifact']} | {r['status']} | {', '.join(r['sources'])} | {r['n_items']} | {r['total_score']} |",
                  file=sys.stderr)
    print(f"[ok] {len(ranked)} artifacts from {n} items", file=sys.stderr)


if __name__ == "__main__":
    main()
