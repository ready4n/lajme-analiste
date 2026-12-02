#!/usr/bin/env python3
"""
Mbledh lajmet nga Google News RSS për emrat dhe ticker-at te config.json
(e njëjta logjikë si lajme_analiste.py) dhe i shkruan te <out>/news.json.
Ekzekutohet nga GitHub Actions; aplikacioni në iPhone lexon news.json.

Përdorimi:  python scripts/fetch_news.py config.json _site/news.json
"""
import json
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime

MAX_DAYS = 365  # aplikacioni filtron vetë 1–365 ditë

CUT_MARKERS = [
    " common stock", " class a", " class b", " class c", " ordinary share",
    " american depositary", " american depository", " depositary share", " capital stock",
    " common shares", " warrant", " units", " unit ", " subordinate voting",
    " sponsored ads", " ads", " each representing", " shares of beneficial",
]
SUFFIXES = {
    "inc.", "inc", "corporation", "corp.", "corp", "incorporated", "ltd.", "ltd", "limited",
    "plc", "n.v.", "nv", "s.a.", "sa", "ag", "se", "co.", "company", "holdings", "holding",
    "group", "l.p.", "lp", "llc", "(the)",
}


def clean_company_name(raw: str) -> str:
    """'NVIDIA Corporation Common Stock' -> 'NVIDIA' (njësoj si në versionin Android)."""
    s = re.sub(r"\s+", " ", raw or "").strip()
    low = s.lower()
    cut = len(s)
    for m in CUT_MARKERS:
        i = low.find(m)
        if 0 < i < cut:
            cut = i
    s = s[:cut].strip().rstrip(", -")
    while True:
        words = s.split(" ")
        if len(words) > 1 and words[-1].lower().rstrip(",") in SUFFIXES:
            s = " ".join(words[:-1]).rstrip(", -")
        else:
            break
    return s


def ticker_query(symbol: str, company: str) -> str:
    c = clean_company_name(company)
    if not c or c.lower() == symbol.lower():
        return f"{symbol} stock"
    return f"{symbol} {c} stock"


def fetch(query: str, label: str, kind: str, cutoff_ms: int):
    url = ("https://news.google.com/rss/search?q=" + urllib.parse.quote(query)
           + "&hl=en-US&gl=US&ceid=US:en")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; LajmeAnalisteApp/1.0)"})
    with urllib.request.urlopen(req, timeout=25) as r:
        data = r.read()
    root = ET.fromstring(data)
    out = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = item.findtext("pubDate")
        if not (title and link and pub):
            continue
        try:
            t = int(parsedate_to_datetime(pub).timestamp() * 1000)
        except Exception:
            continue
        if t < cutoff_ms:
            continue
        out.append({
            "t": t, "label": label, "kind": kind, "title": title,
            "source": (item.findtext("source") or "").strip(), "link": link,
        })
    return out


def main():
    cfg_path, out_path = sys.argv[1], sys.argv[2]
    with open(cfg_path, encoding="utf-8") as f:
        cfg = json.load(f)

    cutoff = int((time.time() - MAX_DAYS * 86400) * 1000)
    jobs = [(n, n, "name") for n in cfg.get("names", [])]
    jobs += [(ticker_query(t["symbol"], t.get("company", "")), t["symbol"], "ticker")
             for t in cfg.get("tickers", [])]

    items, errors = [], []

    def run(job):
        query, label, kind = job
        for attempt in range(3):
            try:
                return fetch(query, label, kind, cutoff)
            except Exception as e:  # provo sërish 2 herë
                err = e
                time.sleep(2 + attempt * 3)
        errors.append(f"{label}: {err}")
        return []

    with ThreadPoolExecutor(max_workers=6) as ex:
        for res in ex.map(run, jobs):
            items.extend(res)

    items.sort(key=lambda x: x["t"], reverse=True)
    result = {
        "updated": int(time.time() * 1000),
        "names": cfg.get("names", []),
        "tickers": cfg.get("tickers", []),
        "errors": errors,
        "items": items,
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, separators=(",", ":"))
    print(f"{len(items)} lajme, {len(errors)} gabime")
    for e in errors:
        print("  [Gabim]", e)


if __name__ == "__main__":
    main()
