#!/usr/bin/env python3
"""Operon creator-discovery worker.

Claims a queued search from Operon's Control Center, finds candidate Instagram usernames in
public sources through the agent-reach CLI, and submits the usernames only. Operon then
verifies every username through Meta's official Business Discovery API; nothing this worker
collects (follower counts, posts, metrics) is ever sent or stored.

Setup (once):
    pip install -e .            # from the repository root, installs `agent-reach`
    export OPERON_FUNCTIONS_URL=https://<project-ref>.supabase.co/functions/v1
    export DISCOVERY_WORKER_TOKEN=<same value as the Supabase secret>

Run:
    python operon_worker/worker.py            # process every queued search, then exit
    python operon_worker/worker.py --loop     # keep checking every 5 minutes (Ctrl+C to stop)

The Instagram source uses a logged-in browser session. Only enable it on a secondary
Instagram account, never your main account or Operon's.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

# Paths on instagram.com that are not profiles.
RESERVED = {
    "p", "reel", "reels", "tv", "explore", "stories", "accounts", "about", "developer", "legal",
    "direct", "web", "static", "tags", "locations", "challenge", "privacy", "terms", "help", "api",
    "instagram", "share", "s", "graphql", "oauth", "emails", "press", "blog", "download", "lite",
}
IG_URL = re.compile(r"(?:https?://)?(?:www\.|m\.)?instagr(?:am\.com|\.am)/([A-Za-z0-9._]{1,30})(?=[/?#\s\"')\]]|$)", re.I)
IG_MENTION = re.compile(r"(?:instagram|insta|\bIG\b)[^\n@]{0,25}@([A-Za-z0-9._]{2,30})", re.I)

MAX_PAGES_PER_JOB = 12      # pages opened with `web read`
MAX_PER_SOURCE = 60
PAUSE_SECONDS = 2.0         # between upstream calls, to stay polite


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def clean(username: str) -> str | None:
    u = username.strip().strip(".").lower()
    if not re.fullmatch(r"[a-z0-9._]{1,30}", u) or u in RESERVED or u.isdigit():
        return None
    return u


def extract(text: str) -> set[str]:
    found = set()
    for m in IG_URL.finditer(text or ""):
        u = clean(m.group(1))
        if u:
            found.add(u)
    for m in IG_MENTION.finditer(text or ""):
        u = clean(m.group(1))
        if u:
            found.add(u)
    return found


# --- Operon API -----------------------------------------------------------------------------

class Operon:
    def __init__(self, base: str, token: str):
        self.url = base.rstrip("/") + "/discovery-worker"
        self.token = token

    def call(self, body: dict) -> dict:
        req = urllib.request.Request(
            self.url, data=json.dumps(body).encode(), method="POST",
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="ignore")[:200]
            raise RuntimeError(f"Operon returned {e.code}: {detail}") from None


# --- agent-reach ----------------------------------------------------------------------------

def reach(*args: str, timeout: int = 90) -> list[dict]:
    """Run one agent-reach command and return its items ([] on any failure)."""
    try:
        out = subprocess.run(["agent-reach", *args], capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError) as e:
        log(f"  agent-reach {' '.join(args[:2])}: {e}")
        return []
    finally:
        time.sleep(PAUSE_SECONDS)
    try:
        payload = json.loads(out.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return []
    if not payload.get("ok"):
        err = payload.get("error") or {}
        log(f"  agent-reach {' '.join(args[:2])}: {err.get('code')} {str(err.get('message', ''))[:120]}")
        return []
    return payload.get("items") or []


def item_text(item: dict) -> str:
    return " ".join(str(item.get(k) or "") for k in ("title", "url", "author", "text"))


def queries(job: dict) -> list[str]:
    niche, country = job["niche"], (job.get("country") or "").strip()
    place = f" {country}" if country else ""
    return [
        f"top {niche} Instagram creators{place}",
        f"best {niche} influencers{place} Instagram",
        f"{niche} content creators to follow{place}",
    ]


def from_web(job: dict) -> dict[str, str]:
    found: dict[str, str] = {}
    pages: list[str] = []
    for q in queries(job):
        for item in reach("web", "search", q, "--limit", "8"):
            for u in extract(item_text(item)):
                found.setdefault(u, item.get("url") or "")
            if item.get("url") and "instagram.com" not in item["url"]:
                pages.append(item["url"])
    # Listicles name creators in the body, so open the top result pages.
    for url in list(dict.fromkeys(pages))[:MAX_PAGES_PER_JOB]:
        for item in reach("web", "read", url, timeout=60):
            for u in extract(item_text(item)):
                found.setdefault(u, url)
        if len(found) >= MAX_PER_SOURCE:
            break
    return found


def from_channel(channel: str, job: dict) -> dict[str, str]:
    found: dict[str, str] = {}
    for q in queries(job)[:2]:
        for item in reach(channel, "search", q, "--limit", "10"):
            for u in extract(item_text(item)):
                found.setdefault(u, item.get("url") or "")
    return found


def from_instagram(job: dict) -> dict[str, str]:
    found: dict[str, str] = {}
    country = (job.get("country") or "").strip()
    for q in [job["niche"], f"{job['niche']} {country}".strip()]:
        for item in reach("instagram", "search", q, "--limit", "15", timeout=120):
            raw = item.get("raw") or {}
            name = raw.get("username") if isinstance(raw, dict) else None
            candidates = {clean(name)} if name else extract(item_text(item))
            for u in filter(None, candidates):
                found.setdefault(u, f"https://www.instagram.com/{u}/")
    return found


SOURCES = {
    "web": from_web,
    "youtube": lambda job: from_channel("youtube", job),
    "reddit": lambda job: from_channel("reddit", job),
    "instagram": from_instagram,
}


def process(api: Operon, job: dict) -> None:
    log(f"Job {job['id'][:8]}: {job['niche']} ({', '.join(job['sources'])})")
    candidates: list[dict] = []
    seen: set[str] = set()
    for source in job["sources"]:
        fn = SOURCES.get(source)
        if not fn:
            continue
        try:
            results = fn(job)
        except Exception as e:  # one broken source should not sink the job
            log(f"  {source} failed: {e}")
            continue
        added = 0
        for u, url in results.items():
            if u in seen or added >= MAX_PER_SOURCE:
                continue
            seen.add(u)
            added += 1
            candidates.append({"username": u, "source": source, "source_url": url or None})
        log(f"  {source}: {added} usernames")
    stored = api.call({"action": "submit", "job_id": job["id"], "candidates": candidates}).get("stored", 0)
    log(f"  submitted {len(candidates)}, {stored} stored for review")


def run_once(api: Operon) -> int:
    done = 0
    while True:
        job = api.call({"action": "claim"}).get("job")
        if not job:
            return done
        try:
            process(api, job)
        except Exception as e:
            log(f"  job failed: {e}")
            try:
                api.call({"action": "fail", "job_id": job["id"], "error": str(e)[:300]})
            except Exception:
                pass
        done += 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Operon creator-discovery worker")
    parser.add_argument("--loop", action="store_true", help="keep checking for new searches")
    parser.add_argument("--interval", type=int, default=300, help="seconds between checks with --loop")
    args = parser.parse_args()

    base, token = os.environ.get("OPERON_FUNCTIONS_URL", ""), os.environ.get("DISCOVERY_WORKER_TOKEN", "")
    if not base or not token:
        print("Set OPERON_FUNCTIONS_URL and DISCOVERY_WORKER_TOKEN first.", file=sys.stderr)
        return 2
    if not shutil.which("agent-reach"):
        print("agent-reach is not installed. Run `pip install -e .` from the repository root.", file=sys.stderr)
        return 2
    api = Operon(base, token)
    while True:
        n = run_once(api)
        log(f"Processed {n} search(es).")
        if not args.loop:
            return 0
        time.sleep(max(60, args.interval))


if __name__ == "__main__":
    sys.exit(main())
