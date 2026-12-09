"""Scraper 2: the public App Store page, one app per run, read from its JSON-LD block. Prints one JSON object.

scrapeoff runs it once per app and repeat as: python3 page.py <id> (the {input} placeholder).
"""
import json
import re
import sys
import urllib.request

app = sys.argv[1].strip()
req = urllib.request.Request(f"https://apps.apple.com/us/app/id{app}", headers={"User-Agent": "Mozilla/5.0"})
html = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")
for block in re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', html, re.S):
    d = json.loads(block)
    if d.get("@type") == "SoftwareApplication":
        print(json.dumps({"app": app, "software": d}))
        break
