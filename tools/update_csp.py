#!/usr/bin/env python3
"""Refresh the script hash in index.html after you edit its JavaScript.

The page's security policy only lets this exact script run, so a changed
script is blocked until its hash is updated:   python tools/update_csp.py
Use --check to verify without writing (exit code 1 if it's out of date)."""
import base64, hashlib, pathlib, re, sys

page = pathlib.Path(__file__).resolve().parent.parent / "index.html"
# Browsers hash the script with Unix line endings, whatever the file uses.
html = page.read_bytes().decode("utf-8").replace("\r\n", "\n")
scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
if len(scripts) != 1:
    sys.exit(f"Expected exactly one inline script, found {len(scripts)}.")
digest = base64.b64encode(hashlib.sha256(scripts[0].encode("utf-8")).digest()).decode()
new, n = re.subn(r"script-src 'sha256-[^']*'", f"script-src 'sha256-{digest}'", html, count=1)
if n != 1:
    sys.exit("Couldn't find the script-src hash in index.html.")
if new == html:
    print("Hash is up to date.")
elif "--check" in sys.argv:
    sys.exit("Hash is out of date. Run: python tools/update_csp.py")
else:
    page.write_bytes(new.encode("utf-8"))
    print("Hash updated.")
