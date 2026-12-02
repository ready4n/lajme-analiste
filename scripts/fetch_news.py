#!/usr/bin/env python3
"""
Mbledh lajmet nga Google News RSS për emrat dhe ticker-at te config.json
(e njëjta logjikë si lajme_analiste.py) dhe i shkruan te <out>/news.json.
Ekzekutohet nga GitHub Actions; aplikacioni në iPhone lexon news.json.

Përdorimi:  python scripts/fetch_news.py config.json _site/news.json [images-cache.json]
"""
import base64
import html
import json
import os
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
        src = item.find("source")
        out.append({
            "t": t, "label": label, "kind": kind, "title": title,
            "source": (src.text or "").strip() if src is not None else "",
            "src_url": (src.get("url") or "") if src is not None else "",
            "link": link,
        })
    return out


# ---------------------------------------------------------------------------
# Imazhet: Google News RSS s'i ka, prandaj (1) zbërthejmë linkun e Google për
# adresën e vërtetë të artikullit dhe (2) lexojmë og:image nga faqja.
# Rezultatet ruhen në një cache (GitHub Actions cache) që çdo herë të
# kërkohen vetëm lajmet e reja.
# ---------------------------------------------------------------------------
UA_BROWSER = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
MAX_NEW_IMAGES = int(os.environ.get("MAX_NEW_IMAGES", "150"))


def _http(url, data=None, headers=None, limit=None, timeout=15):
    h = {"User-Agent": UA_BROWSER, "Accept-Language": "en-US,en;q=0.9"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(limit) if limit else r.read()
        return r.geturl(), raw.decode("utf-8", "replace")


def gn_article_id(link):
    m = re.search(r"news\.google\.com/(?:rss/)?(?:articles|read)/([^?/#]+)", link)
    return m.group(1) if m else None


def decode_google_news(link):
    """Kthen adresën e vërtetë të artikullit, ose None."""
    aid = gn_article_id(link)
    if not aid:
        return link if link.startswith("http") else None
    # Formati i vjetër: URL-ja është brenda base64
    try:
        raw = base64.urlsafe_b64decode(aid + "=" * (-len(aid) % 4))
        m = re.search(rb"https?://[\x21-\x7e]+", raw)
        if m and b"AU_yqL" not in raw[:8]:
            return m.group(0).decode("ascii", "ignore")
    except Exception:
        pass
    # Formati i ri: duhet nënshkrimi + koha nga faqja, pastaj batchexecute
    _, page = _http(f"https://news.google.com/rss/articles/{aid}")
    sg = re.search(r'data-n-a-sg="([^"]+)"', page)
    ts = re.search(r'data-n-a-ts="([^"]+)"', page)
    if not (sg and ts):
        return None
    inner = ('["garturlreq",[["X","X",["X","X"],null,null,1,1,"US:en",null,1,null,null,null,null,null,0,1],'
             '"X","X",1,[1,1,1],1,1,null,0,0,null,0],"%s",%s,"%s"]') % (aid, ts.group(1), sg.group(1))
    body = "f.req=" + urllib.parse.quote(json.dumps([[["Fbv4je", inner, None, "generic"]]]))
    _, resp = _http("https://news.google.com/_/DotsSplashUi/data/batchexecute",
                    data=body.encode(),
                    headers={"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"})
    parsed = json.loads(resp.split("\n\n", 1)[1])[:-2]
    return json.loads(parsed[0][2])[1]


_META_RE = re.compile(r"<meta\b[^>]*>", re.I)


def find_og_image(page_html, base_url):
    found = {}
    for tag in _META_RE.findall(page_html):
        key = re.search(r'(?:property|name|itemprop)\s*=\s*["\']([^"\']+)["\']', tag, re.I)
        val = re.search(r'content\s*=\s*["\']([^"\']+)["\']', tag, re.I)
        if key and val:
            found.setdefault(key.group(1).lower(), html.unescape(val.group(1)).strip())
    for k in ("og:image", "og:image:url", "og:image:secure_url", "twitter:image", "twitter:image:src", "image"):
        v = found.get(k)
        if v and not v.startswith("data:"):
            return urllib.parse.urljoin(base_url, v)
    return ""


def resolve_image(link):
    url = decode_google_news(link)
    if not url:
        return {"url": "", "img": ""}
    try:
        final, page = _http(url, limit=400_000)
        return {"url": final, "img": find_og_image(page, final)}
    except Exception:
        return {"url": url, "img": ""}


def add_images(items, cache_path):
    cache = {}
    if cache_path and os.path.exists(cache_path):
        try:
            with open(cache_path, encoding="utf-8") as f:
                cache = json.load(f)
        except Exception:
            cache = {}
    todo, seen = [], set()
    for it in items:  # më të rejat fillimisht
        if it["link"] not in cache and it["link"] not in seen:
            seen.add(it["link"])
            todo.append(it["link"])
    todo = todo[:MAX_NEW_IMAGES]
    stats = {"new": 0, "ok": 0, "fail": 0}

    def work(link):
        try:
            return link, resolve_image(link), None
        except Exception as e:
            return link, None, e

    with ThreadPoolExecutor(max_workers=4) as ex:
        for link, res, err in ex.map(work, todo):
            stats["new"] += 1
            if res is None:
                stats["fail"] += 1
                if stats["fail"] <= 3:
                    print("  [Imazh] dështoi:", err)
                continue  # provohet sërish herën tjetër
            cache[link] = {"url": res["url"], "img": res["img"], "at": int(time.time())}
            if res["img"]:
                stats["ok"] += 1
    links = {it["link"] for it in items}
    cache = {k: v for k, v in cache.items() if k in links}  # mbaj vetëm lajmet aktuale
    for it in items:
        c = cache.get(it["link"])
        if c:
            if c.get("img"):
                it["img"] = c["img"]
            if c.get("url"):
                it["url"] = c["url"]
    if cache_path:
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, separators=(",", ":"))
    with_img = sum(1 for it in items if it.get("img"))
    print(f"Imazhe: {stats['new']} të reja të kërkuara, {stats['ok']} me foto, {stats['fail']} gabime; "
          f"gjithsej {with_img}/{len(items)} lajme me foto")



# ---------------------------------------------------------------------------
# Ticker-at e përmendur në tituj (njësoj si TickerDetect.kt në Android)
# ---------------------------------------------------------------------------
STOP_SYMBOLS = set(['A', 'I', 'AI', 'CEO', 'CFO', 'COO', 'CTO', 'US', 'USA', 'UK', 'EU', 'IPO', 'ETF', 'ETFS', 'EPS', 'GDP', 'FED', 'SEC', 'FDA', 'FTC', 'DOJ', 'IT', 'ON', 'ALL', 'CAN', 'ARE', 'NOW', 'BIG', 'AN', 'OR', 'BE', 'GO', 'SO', 'UP', 'AT', 'BY', 'TV', 'PC', 'EV', 'EVS', 'API', 'CPU', 'GPU', 'GPUS', 'HBM', 'DRAM', 'NAND', 'Q1', 'Q2', 'Q3', 'Q4', 'YOY', 'ATH', 'PT', 'OK', 'NEW', 'ONE', 'TOP', 'BUY', 'SELL', 'HOLD', 'LOW', 'HIGH', 'NYSE', 'DOW', 'SPX', 'CNBC', 'WSJ', 'FT', 'AP', 'AM', 'PM', 'ET', 'PE', 'VC', 'IRA', 'LLC', 'INC', 'CORP', 'OUT', 'FOR', 'HAS', 'NOT', 'ITS', 'WAS', 'AND', 'THE', 'KEY', 'RUN', 'SEE', 'ANY', 'DAY', 'WAY', 'MAN', 'ARM64', 'OPEN', 'REAL', 'BEST', 'GOOD', 'WELL', 'FAST', 'PLAY', 'LIFE', 'TECH', 'CASH', 'GAIN', 'LOVE', 'MOVE', 'NICE', 'PLUS', 'SAFE', 'TRUE', 'VERY', 'WISH', 'YOU', 'HE', 'WE', 'ME', 'MY', 'NO', 'IN', 'IS', 'OF', 'TO', 'DO', 'IF', 'AS', 'OI', 'RSI', 'MACD', 'EMA', 'SMA', 'VWAP', 'ATR', 'OTC', 'ADR', 'AUM', 'NAV', 'CPI', 'PPI', 'PMI', 'FOMC', 'ECB', 'BOJ', 'IMF', 'OPEC', 'WTI', 'LNG', 'USD', 'EUR', 'JPY', 'CNY', 'BTC', 'ETH', 'IoT', 'LLM', 'AGI', 'SAAS'])
STOP_NAMES = set(['target', 'visa', 'gap', 'block', 'match', 'snap', 'shell', 'booking', 'progressive', 'public', 'equity', 'energy', 'realty', 'first', 'general', 'american', 'united', 'national', 'global', 'capital', 'southern', 'federal', 'pioneer', 'carrier', 'alliance', 'chart', 'edge', 'core', 'trade', 'bank', 'sun', 'coin', 'box', 'dollar', 'general mills', 'progress', 'vertex', 'nextera', 'american express', 'sea', 'arm', 'on', 'unity', 'ally', 'best buy', 'boston', 'pacific', 'atlantic', 'western', 'eastern', 'northern', 'liberty', 'magnolia', 'summit', 'frontier', 'constellation', 'insight', 'elevance', 'welltower', 'american tower', 'williams', 'duke', 'dominion', 'entergy', 'xylem', 'fortive', 'veralto', 'amentum', 'corning', 'aptiv', 'hubbell', 'masco', 'graco', 'nucor', 'steel', 'ball', 'crown', 'loews', 'markel', 'aon', 'cme', 'ice', 'dover', 'parker', 'lennar', 'pulte', 'toll', 'church', 'copart', 'cintas', 'paychex', 'gartner', 'verisk', 'jpmorgan', 'jpmorgan chase', 'jp morgan', 'goldman sachs', 'morgan stanley', 'wells fargo', 'citigroup', 'bank of america', 'barclays', 'ubs group', 'jefferies financial', 'raymond james financial', 'piper sandler', 'stifel financial', 'bank of montreal', 'royal bank of canada', 'hsbc', 'deutsche bank', 'mizuho financial', 'nasdaq', 'nyse', 'cboe global markets', 'cboe', 's&p global', 'intercontinental exchange', 'dow', 'evercore', 'truist financial', 'keycorp', 'toronto dominion bank', 'the toronto-dominion bank'])
BROKER_SYMBOLS = set(['JPM', 'GS', 'MS', 'WFC', 'C', 'BAC', 'BCS', 'UBS', 'JEF', 'RJF', 'PIPR', 'SF', 'BMO', 'RY', 'TD', 'HSBC', 'DB', 'MFG', 'EVR', 'TFC', 'KEY', 'CM', 'BNS', 'NMR', 'LAZ', 'HLI', 'COWN'])
ALIASES = dict([('google', 'GOOGL'), ('alphabet', 'GOOGL'), ('facebook', 'META'), ('meta', 'META'), ('tsmc', 'TSM'), ('super micro', 'SMCI'), ('supermicro', 'SMCI'), ('berkshire', 'BRK.B'), ('berkshire hathaway', 'BRK.B'), ('amazon', 'AMZN'), ('coca-cola', 'KO'), ('exxon', 'XOM'), ('walmart', 'WMT'), ('netflix', 'NFLX'), ('salesforce', 'CRM'), ('broadcom', 'AVGO'), ('qualcomm', 'QCOM'), ('micron', 'MU'), ('intel', 'INTC'), ('nvidia', 'NVDA'), ('tesla', 'TSLA'), ('apple', 'AAPL'), ('microsoft', 'MSFT'), ('oracle', 'ORCL'), ('palantir', 'PLTR'), ('marvell', 'MRVL'), ('coreweave', 'CRWV'), ('applied materials', 'AMAT'), ('lam research', 'LRCX'), ('asml', 'ASML'), ('texas instruments', 'TXN'), ('analog devices', 'ADI'), ('western digital', 'WDC'), ('seagate', 'STX'), ('sandisk', 'SNDK'), ('dell', 'DELL'), ('ibm', 'IBM'), ('cisco', 'CSCO'), ('arista', 'ANET'), ('adobe', 'ADBE'), ('uber', 'UBER'), ('disney', 'DIS'), ('boeing', 'BA'), ('nike', 'NKE'), ('starbucks', 'SBUX'), ("mcdonald's", 'MCD'), ('pfizer', 'PFE'), ('eli lilly', 'LLY'), ('lilly', 'LLY'), ('novo nordisk', 'NVO'), ('unitedhealth', 'UNH'), ('costco', 'COST'), ('shopify', 'SHOP'), ('snowflake', 'SNOW'), ('crowdstrike', 'CRWD'), ('palo alto networks', 'PANW'), ('synopsys', 'SNPS'), ('cadence', 'CDNS'), ('on semiconductor', 'ON'), ('onsemi', 'ON'), ('arm holdings', 'ARM'), ('skyworks', 'SWKS'), ('qorvo', 'QRVO'), ('lattice', 'LSCC'), ('wolfspeed', 'WOLF'), ('coherent', 'COHR'), ('lumentum', 'LITE'), ('astera labs', 'ALAB'), ('credo', 'CRDO'), ('monolithic power', 'MPWR'), ('microchip', 'MCHP'), ('nxp', 'NXPI'), ('globalfoundries', 'GFS'), ('amkor', 'AMKR'), ('teradyne', 'TER'), ('kla', 'KLAC'), ('entegris', 'ENTG'), ('rambus', 'RMBS'), ('silicon labs', 'SLAB'), ('ambarella', 'AMBA')])
_DET = {}


def _build_detector(tsv_path):
    rows = []
    with open(tsv_path, encoding="utf-8") as f:
        for line in f:
            p = line.rstrip("\n").split("\t")
            if len(p) >= 3 and p[0]:
                rows.append((p[0], p[1]))
    syms = {s for s, _ in rows}
    top = {s for s, _ in rows[:1500]}
    names = {}
    for s, n in rows[:800]:
        c = clean_company_name(n)
        if c.endswith(".com"):
            c = c[:-4]
        c = c.strip().lower()
        if len(c) < 4 or c in STOP_NAMES or c == s.lower():
            continue
        names.setdefault(c, s)
    for k, v in ALIASES.items():
        if v in syms:
            names[k] = v
    _DET.update(syms=syms, top=top, names=names)


_RE_EXPL = [re.compile(r"\(([A-Z]{1,5}(?:\.[A-Z])?)\)"), re.compile(r"\$([A-Z]{1,5}(?:\.[A-Z])?)\b"),
            re.compile(r"(?:NASDAQ|NYSE|AMEX|NYSEARCA|NYSEAMERICAN|Nasdaq|Nyse)\s*:\s*([A-Z]{1,5}(?:\.[A-Z])?)")]
_RE_UP = re.compile(r"\b[A-Z]{2,5}\b")
_RE_WORD = re.compile(r"[A-Za-z][A-Za-z.'&-]*")


def detect_tickers(title):
    if not _DET:
        return []
    syms, top, names = _DET["syms"], _DET["top"], _DET["names"]
    found = {}

    def add(pos, s):
        if s not in found.values() and pos not in found:
            found[pos] = s

    for rx in _RE_EXPL:
        for m in rx.finditer(title):
            if m.group(1) in syms:
                add(m.start(), m.group(1))
    letters = sum(ch.isalpha() for ch in title)
    upper = sum(ch.isupper() for ch in title)
    if not (letters and upper * 100 // letters > 60):
        for m in _RE_UP.finditer(title):
            s = m.group(0)
            if s in top and s not in STOP_SYMBOLS and s not in BROKER_SYMBOLS:
                add(m.start(), s)
    words = list(_RE_WORD.finditer(title))
    i = 0
    while i < len(words):
        matched = 0
        for n in (3, 2, 1):
            if i + n > len(words):
                continue
            phrase = " ".join(w.group(0).rstrip(".'").lower() for w in words[i:i + n])
            if phrase.endswith("'s"):
                phrase = phrase[:-2]
            sym = names.get(phrase)
            if not sym or sym in BROKER_SYMBOLS or not words[i].group(0)[0].isupper():
                continue
            add(words[i].start(), sym)
            matched = n
            break
        i += matched or 1
    return [found[k] for k in sorted(found)][:4]


def yahoo_quotes(symbols):
    """Çmimi i fundit + ndryshimi i ditës (%) nga Yahoo Finance."""
    out = {}

    def one(s):
        try:
            req = urllib.request.Request(
                "https://query1.finance.yahoo.com/v8/finance/chart/%s?range=1d&interval=1d" % s.replace(".", "-"),
                headers={"User-Agent": UA_BROWSER})
            with urllib.request.urlopen(req, timeout=15) as r:
                meta = json.load(r)["chart"]["result"][0]["meta"]
            price = float(meta["regularMarketPrice"])
            prev = meta.get("chartPreviousClose") or meta.get("previousClose")
            pct = (price - prev) / prev * 100 if prev else 0.0
            return s, {"p": round(price, 2), "c": round(pct, 2)}
        except Exception:
            return s, None

    with ThreadPoolExecutor(max_workers=6) as ex:
        for s, q in ex.map(one, sorted(symbols)):
            if q:
                out[s] = q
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
    if os.environ.get("NO_IMAGES") != "1":
        add_images(items, sys.argv[3] if len(sys.argv) > 3 else None)
    # ticker-at në tituj + çmimet nga Yahoo
    quotes = {}
    try:
        _build_detector(os.path.join(os.path.dirname(os.path.abspath(cfg_path)), "site", "tickers.tsv"))
        all_syms = set()
        for it in items:
            tk = detect_tickers(it["title"])
            if tk:
                it["tk"] = tk
                all_syms.update(tk)
        quotes = yahoo_quotes(all_syms)
        print(f"Ticker në tituj: {len(all_syms)} simbole, {len(quotes)} çmime nga Yahoo")
    except Exception as e:
        print("  [Ticker/Yahoo] gabim:", e)
    result = {
        "updated": int(time.time() * 1000),
        "names": cfg.get("names", []),
        "tickers": cfg.get("tickers", []),
        "errors": errors,
        "quotes": quotes,
        "items": items,
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, separators=(",", ":"))
    print(f"{len(items)} lajme, {len(errors)} gabime")
    for e in errors:
        print("  [Gabim]", e)


if __name__ == "__main__":
    main()
