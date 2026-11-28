"""Registrable base domains, from the Public Suffix List snapshot bundled with tldextract (no network)."""
import tldextract

_extract = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)


def base_domain(name):
    """'ads.example.co.uk' -> 'example.co.uk'. None for local names, reverse lookups and service records."""
    name = (name or "").strip(".").lower()
    if not name or name.endswith(".arpa") or name.startswith("_") or "." not in name:
        return None
    r = _extract(name)
    if not r.suffix or not r.domain:
        return None
    return f"{r.domain}.{r.suffix}"


def parents(name):
    """'a.b.example.com' -> ['a.b.example.com', 'b.example.com', 'example.com', 'com']."""
    parts = (name or "").strip(".").lower().split(".")
    return [".".join(parts[i:]) for i in range(len(parts)) if parts[i]]
