#!/usr/bin/env python3
"""Pull every Hacker News comment by one user, from HN's official API.

    python pull_hn.py USERNAME

Writes hn-comments-USERNAME.json, which you can drop onto Hindsight.
Needs Python 3.8+ and nothing else.

Why not the Algolia search API? Its index has gaps. HN's own
user/<id>.json lists every item a user has posted, so this asks for each one.
Anything that can't be fetched is retried, then reported, never silently
skipped. An incomplete pull is saved as hn-comments-USERNAME-incomplete.json,
so it can't replace a complete one.

Exit codes: 0 complete, 1 failed, 2 saved but incomplete.
"""
import argparse
import concurrent.futures as cf
import html
import http.client
import json
import os
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

BASE = "https://hacker-news.firebaseio.com/v0"
TRIES = 5
GIVE_UP_AFTER = 25  # consecutive failures before deciding HN is down
LONGEST_WAIT = 300  # seconds; if HN asks for more than this, give up on the request


class FetchError(Exception):
    pass


def log(msg="", end="\n"):
    print(msg, end=end, file=sys.stderr, flush=True)


def retry_after(headers):
    """Seconds HN asked us to wait. The header holds a number or a date."""
    value = (headers.get("Retry-After") or "").strip() if headers else ""
    if value.isdigit():
        return int(value)
    try:
        return max(0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, IndexError):
        return 0


class HN:
    """Fetches items with shared backoff, one request per item, many at a time."""

    def __init__(self, workers):
        self.workers = workers
        self.lock = threading.Lock()
        self.jobs = {}  # id -> Future, so threads share one request per item
        self.failed, self.empty = set(), set()
        self.streak = 0
        self.final = False  # on the last pass, remember failures instead of retrying
        self.not_before = 0.0
        self.quit = threading.Event()

    def wait(self, seconds):
        if self.quit.wait(max(0, seconds)):
            raise FetchError("stopped")

    def get(self, path):
        why = "no response"
        for attempt in range(TRIES):
            if attempt:
                self.wait(0.5 * 2 ** (attempt - 1) * random.uniform(0.75, 1.25))
            while True:  # if HN asked for a break, every thread takes it
                left = self.not_before - time.monotonic()
                if left <= 0:
                    break
                self.wait(left)
            if self.quit.is_set():
                raise FetchError("stopped")
            try:
                req = urllib.request.Request(f"{BASE}/{path}.json", headers={"User-Agent": "hindsight-pull/3.0"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                why = f"HTTP {e.code}"
                if e.code != 429 and e.code < 500:
                    break
                ask = retry_after(e.headers)
                if ask > LONGEST_WAIT:
                    break
                if ask or e.code == 429:
                    with self.lock:
                        self.not_before = max(self.not_before, time.monotonic() + max(ask, 0.5 * 2 ** attempt))
            except (OSError, ValueError, http.client.HTTPException) as e:
                # network trouble, timeouts, cut-off or broken replies
                why = str(getattr(e, "reason", e)) or type(e).__name__
        raise FetchError(why)

    def item(self, i):
        """The item, or None. self.failed and self.empty say why it's None."""
        with self.lock:
            job = self.jobs.get(i)
            mine = job is None
            if mine:
                job = self.jobs[i] = cf.Future()
        if not mine:
            return job.result()
        got, failed = None, False
        try:
            got = self.get(f"item/{i}")
            if got is not None and (not isinstance(got, dict) or got.get("id") != i):
                got, failed = None, True
        except FetchError:
            failed = True
        except BaseException as e:  # never leave other threads waiting
            job.set_exception(e)
            raise
        with self.lock:
            (self.failed.add if failed else self.failed.discard)(i)
            (self.empty.add if got is None and not failed else self.empty.discard)(i)
            self.streak = self.streak + 1 if failed else 0
            if got is None and not self.final:
                del self.jobs[i]  # it gets one more chance later
        job.set_result(got)
        return got

    def root(self, comment):
        """Follow parents up to the story, poll or job the thread hangs off."""
        node, depth = comment, 0
        while node and node.get("parent") and depth < 500:
            node = self.item(node["parent"])
            depth += 1
        return node if node and node.get("type") != "comment" else None

    def each(self, fn, things, label):
        """Run fn over things. If HN goes down, stop asking and keep what we have."""
        out, todo, done = {}, iter(things), [0]
        self.streak = 0
        errors = []

        def work():
            try:
                while not self.quit.is_set():
                    with self.lock:
                        if self.streak >= GIVE_UP_AFTER:
                            return
                        thing = next(todo, None)
                    if thing is None:
                        return
                    value = fn(thing)
                    with self.lock:
                        out[thing if isinstance(thing, int) else thing["id"]] = value
                        done[0] += 1
                        if done[0] % 50 == 0 or done[0] == len(things):
                            log(f"\r  {label}: {done[0]}/{len(things)}", end="")
            except BaseException as e:  # hand it to the main thread
                errors.append(e)
                self.quit.set()

        threads = [threading.Thread(target=work, daemon=True) for _ in range(min(self.workers, len(things)))]
        try:
            for t in threads:
                t.start()
            for t in threads:
                while t.is_alive():
                    t.join(0.2)  # short waits keep Ctrl+C working on Windows
        except BaseException:
            self.quit.set()
            raise
        finally:
            if things:
                log()
        if errors:
            raise errors[0]
        return out


def ymd(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d") if ts else None


def record(c, s):
    s = s or {}
    return {
        "id": c["id"],
        "time": c.get("time"),
        "date": ymd(c.get("time")),
        "text": c.get("text") or "",
        "parent": c.get("parent"),
        "dead": bool(c.get("dead")),
        "story_id": s.get("id"),
        "story_title": html.unescape(s["title"]) if s.get("title") else None,
        "story_url": s.get("url"),
        "permalink": f"https://news.ycombinator.com/item?id={c['id']}",
    }


def save(path, data):
    """Write to a temporary file first, so a crash can't leave half a file."""
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(description="Pull every Hacker News comment by one user.")
    ap.add_argument("username", help="HN username (case-sensitive)")
    ap.add_argument("-o", "--output", help="file to write (default: hn-comments-USERNAME.json)")
    ap.add_argument("--workers", type=int, default=12, help="requests at once, 1 to 12 (default: 12)")
    ap.add_argument("--no-titles", action="store_true", help="skip looking up thread titles (faster)")
    args = ap.parse_args()

    name = args.username.lstrip("@").strip()
    if not re.fullmatch(r"[\w-]+", name, re.ASCII):
        ap.error("HN usernames only contain letters, numbers, dashes and underscores")
    if not 1 <= args.workers <= 12:
        ap.error("--workers must be between 1 and 12")

    hn = HN(args.workers)
    try:
        user = hn.get("user/" + urllib.parse.quote(name))
    except FetchError as e:
        sys.exit(f"Couldn't reach Hacker News ({e}).")
    if not user:
        sys.exit(f"No user called {name}. HN usernames are case-sensitive.")
    ids = list(dict.fromkeys(user.get("submitted") or []))
    log(f"{name}: {len(ids)} posts since {ymd(user.get('created'))}")

    items = {i: it for i, it in hn.each(hn.item, ids, "Posts").items() if it}
    if not items and hn.failed:
        sys.exit("Hacker News stopped responding. Wait a minute and try again.")
    hn.final = True
    missed = [i for i in ids if i not in items]
    if missed:
        items.update({i: it for i, it in hn.each(hn.item, missed, "Trying again").items() if it})
    comments = [items[i] for i in ids if i in items and items[i].get("type") == "comment" and not items[i].get("deleted")]
    roots = {} if args.no_titles else hn.each(hn.root, comments, "Threads")

    gone = [i for i in ids if i not in items]
    empty = [i for i in gone if i in hn.empty and i not in hn.failed]
    missing = [i for i in gone if i in hn.failed or i not in hn.empty]
    if not comments:
        sys.exit("Couldn't load any comments. Try again in a minute." if missing else f"{name} has no comments.")

    rows = sorted((record(c, roots.get(c["id"])) for c in comments), key=lambda r: r["time"] or 0, reverse=True)
    out = args.output or f"hn-comments-{name}{'-incomplete' if missing else ''}.json"
    save(out, {
        "format": "hindsight-2", "username": name, "exported": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "complete": not missing, "submitted": len(ids), "titles": not args.no_titles,
        "missing_ids": missing, "empty_ids": empty, "comments": rows,
    })

    years = {}
    for r in rows:
        y = (r["date"] or "?")[:4]
        years[y] = years.get(y, 0) + 1
    log("  By year: " + ", ".join(f"{y}: {n}" for y, n in sorted(years.items())))
    print(f"Saved {len(rows)} comments to {out}")
    untitled = 0 if args.no_titles else sum(not r["story_title"] for r in rows)
    if untitled:
        log(f"  Note: {untitled} comments have no thread title.")
    if empty:
        log(f"  Note: Hacker News returned nothing for {len(empty)} of {len(ids)} posts, even on a second try.")
    if missing:
        log(f"INCOMPLETE: {len(missing)} of {len(ids)} posts couldn't be loaded. Run it again to try for the rest.")
        return 2
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("\nStopped. Nothing was saved.")
