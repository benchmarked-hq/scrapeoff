"""Scraper 1: Apple's free lookup API, all apps in one request. Prints JSONL with its own field names.

scrapeoff runs it once per repeat as: python3 api.py "<id>\n<id>\n..." (the {inputs:lines} placeholder).
"""
import json
import sys
import urllib.request

ids = [x.strip() for x in sys.argv[1].split("\n") if x.strip()]
url = "https://itunes.apple.com/lookup?country=us&id=" + ",".join(ids)
body = json.load(urllib.request.urlopen(url, timeout=30))
for a in body.get("results", []):
    print(json.dumps({"id": str(a.get("trackId")), "name": a.get("trackName"), "stars": a.get("averageUserRating"),
                      "seller": a.get("artistName"), "cost": a.get("price")}))
