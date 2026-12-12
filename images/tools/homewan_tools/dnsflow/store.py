"""The dnsflow SQLite database: schema, migrations and small helpers."""
import sqlite3

SCHEMA_VERSION = 1

MIGRATIONS = {
    1: """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE dns_query (ts INTEGER NOT NULL, client TEXT NOT NULL, name TEXT NOT NULL);
CREATE INDEX dns_query_name_ts ON dns_query (name, ts);
CREATE INDEX dns_query_ts ON dns_query (ts);
CREATE TABLE dns_answer (ts INTEGER NOT NULL, ip TEXT NOT NULL, name TEXT NOT NULL);
CREATE INDEX dns_answer_ip_ts ON dns_answer (ip, ts);
CREATE INDEX dns_answer_ts ON dns_answer (ts);
CREATE TABLE flow_file (path TEXT PRIMARY KEY, size INTEGER NOT NULL, imported INTEGER NOT NULL);
CREATE TABLE wan (hour INTEGER PRIMARY KEY, ips TEXT NOT NULL);
CREATE TABLE conn (
    id INTEGER PRIMARY KEY, proto INTEGER NOT NULL, remote TEXT NOT NULL, rport INTEGER NOT NULL,
    lport INTEGER NOT NULL, first_ts INTEGER NOT NULL, last_ts INTEGER NOT NULL,
    device TEXT NOT NULL, tier TEXT NOT NULL, domain TEXT NOT NULL);
CREATE INDEX conn_key ON conn (proto, remote, rport, lport, last_ts);
CREATE INDEX conn_last ON conn (last_ts);
CREATE TABLE usage (
    hour INTEGER NOT NULL, device TEXT NOT NULL, tier TEXT NOT NULL, domain TEXT NOT NULL,
    remote TEXT NOT NULL, bytes INTEGER NOT NULL,
    PRIMARY KEY (hour, device, tier, domain, remote));
CREATE TABLE outside (
    hour INTEGER NOT NULL, resolver TEXT NOT NULL, port INTEGER NOT NULL, lookups INTEGER NOT NULL,
    PRIMARY KEY (hour, resolver, port));
""",
}


class NewerSchema(RuntimeError):
    pass


def connect(path):
    db = sqlite3.connect(path, timeout=60)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    v = int(get(db, "schema_version", "0"))
    if v > SCHEMA_VERSION:
        db.close()
        raise NewerSchema(f"{path} has schema {v}, newer than this release ({SCHEMA_VERSION}); update homewan")
    with db:
        for n in range(v + 1, SCHEMA_VERSION + 1):
            sql = MIGRATIONS[n]
            if n == 1:
                sql = sql.replace("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);", "")
            db.executescript("BEGIN;" + sql + f"INSERT OR REPLACE INTO meta VALUES ('schema_version', '{n}');COMMIT;")
    return db


def get(db, key, default=None):
    row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def put(db, key, value):
    db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, str(value)))
