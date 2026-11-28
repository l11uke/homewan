"""Domain categories from public lists, a weekly download cache and a local override file.

Lists are read line by line and only the names this week's queries need are
kept, so memory stays small even though some lists hold hundreds of thousands
of domains.
"""
import csv
import os
import time
import urllib.request

from .domains import parents

BLP = "https://blocklistproject.github.io/Lists/alt-version/{}-nl.txt"
HAGEZI = "https://cdn.jsdelivr.net/gh/hagezi/dns-blocklists@latest/wildcard/native.{}-onlydomains.txt"

# (category, source id, url). Earlier rows win when a domain is on several lists,
# so the most specific or most serious category comes first.
SOURCES = [
    ("Malware and phishing", "blp-malware", BLP.format("malware")),
    ("Malware and phishing", "blp-phishing", BLP.format("phishing")),
    ("Malware and phishing", "blp-ransomware", BLP.format("ransomware")),
    ("Scams and fraud", "blp-scam", BLP.format("scam")),
    ("Scams and fraud", "blp-fraud", BLP.format("fraud")),
    ("Adult", "blp-porn", BLP.format("porn")),
    ("Gambling", "blp-gambling", BLP.format("gambling")),
    ("Piracy and torrents", "blp-piracy", BLP.format("piracy")),
    ("Piracy and torrents", "blp-torrent", BLP.format("torrent")),
    ("Crypto", "blp-crypto", BLP.format("crypto")),
    ("Drugs", "blp-drugs", BLP.format("drugs")),
    ("Social: Facebook", "blp-facebook", BLP.format("facebook")),
    ("Social: TikTok", "blp-tiktok", BLP.format("tiktok")),
    ("Social: Twitter/X", "blp-twitter", BLP.format("twitter")),
    ("Messaging: WhatsApp", "blp-whatsapp", BLP.format("whatsapp")),
    ("Device telemetry: Amazon", "hz-amazon", HAGEZI.format("amazon")),
    ("Device telemetry: Apple", "hz-apple", HAGEZI.format("apple")),
    ("Device telemetry: Samsung", "hz-samsung", HAGEZI.format("samsung")),
    ("Device telemetry: LG webOS", "hz-lgwebos", HAGEZI.format("lgwebos")),
    ("Device telemetry: Roku", "hz-roku", HAGEZI.format("roku")),
    ("Device telemetry: Microsoft", "hz-winoffice", HAGEZI.format("winoffice")),
    ("Device telemetry: TikTok", "hz-tiktok", HAGEZI.format("tiktok")),
    ("Device telemetry: Xiaomi", "hz-xiaomi", HAGEZI.format("xiaomi")),
    ("Device telemetry: Huawei", "hz-huawei", HAGEZI.format("huawei")),
    ("Device telemetry: OPPO/Realme", "hz-oppo", HAGEZI.format("oppo-realme")),
    ("Device telemetry: Vivo", "hz-vivo", HAGEZI.format("vivo")),
    ("Smart TV", "blp-smart-tv", BLP.format("smart-tv")),
    ("Tracking", "blp-tracking", BLP.format("tracking")),
    ("Ads", "blp-ads", BLP.format("ads")),
]
UNCATEGORISED = "Uncategorised"
MAX_AGE = 7 * 86400


def _download(url, dest, opener):
    tmp = dest + ".tmp"
    with opener(url) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 16):
            f.write(chunk)
    os.replace(tmp, dest)


def refresh(cache_dir, now=None, opener=None):
    """Download lists older than a week. Returns the source ids with no usable copy."""
    now = now or time.time()
    opener = opener or (lambda url: urllib.request.urlopen(url, timeout=60))
    os.makedirs(cache_dir, exist_ok=True)
    missing = []
    for _, sid, url in SOURCES:
        path = os.path.join(cache_dir, sid + ".txt")
        fresh = os.path.exists(path) and now - os.path.getmtime(path) < MAX_AGE
        if fresh:
            continue
        try:
            _download(url, path, opener)
        except OSError:
            if not os.path.exists(path):
                missing.append(sid)
    return missing


def _list_names(path):
    """Names from a list file: one domain per line, comments and hosts-style prefixes ignored."""
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.split("#", 1)[0].strip().lower()
            if not line:
                continue
            parts = line.split()
            name = parts[-1]
            if name.startswith("*."):
                name = name[2:]
            yield name.strip(".")


def load_overrides(path):
    out = {}
    if not path or not os.path.exists(path):
        return out
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.reader(line for line in f if line.strip() and not line.lstrip().startswith("#")):
            if len(row) >= 2 and row[0].strip().lower() != "domain":
                out[row[0].strip().lower().strip(".")] = row[1].strip()
    return out


def classify(domains, cache_dir, overrides=None):
    """Map each domain to a category. A list entry matches the name and its subdomains."""
    domains = {d.lower().strip(".") for d in domains if d}
    wanted = {p for d in domains for p in parents(d)}
    hit = {}                                     # list name -> category of the first list naming it
    for category, sid, _ in SOURCES:
        path = os.path.join(cache_dir, sid + ".txt")
        if not os.path.exists(path):
            continue
        for name in _list_names(path):
            if name in wanted and name not in hit:
                hit[name] = category
    overrides = overrides or {}
    out = {}
    for d in domains:
        chain = parents(d)
        cat = next((overrides[p] for p in chain if p in overrides), None)
        cat = cat or next((hit[p] for p in chain if p in hit), UNCATEGORISED)
        out[d] = cat
    return out
