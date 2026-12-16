"""Canonical JSON and an integrity-checked local event and memory store."""
import hashlib
import json
import sqlite3
import time


def canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def verify_events(rows):
    parent = None
    for index, row in enumerate(rows, 1):
        payload = {k: v for k, v in row.items() if k != "hash"}
        if row.get("previous") != parent or row.get("sequence") != index or digest(payload) != row.get("hash"):
            return False
        parent = row["hash"]
    return True


class Journal:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS events (incident TEXT, sequence INTEGER, body TEXT,
                PRIMARY KEY (incident, sequence));
            CREATE TABLE IF NOT EXISTS memory (incident TEXT PRIMARY KEY, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS trust (profile TEXT PRIMARY KEY, uses INTEGER NOT NULL,
                successes INTEGER NOT NULL, updated REAL NOT NULL);
        """)

    def write(self, incident, kind, detail, snapshot):
        last = self.db.execute(
            "SELECT sequence, body FROM events WHERE incident = ? ORDER BY sequence DESC LIMIT 1", (incident,)
        ).fetchone()
        event = {"incident": incident, "sequence": last[0] + 1 if last else 1, "kind": kind,
                 "at": time.time(), "detail": detail, "snapshot": snapshot,
                 "previous": json.loads(last[1])["hash"] if last else None}
        event["hash"] = digest(event)
        with self.db:
            self.db.execute("INSERT INTO events VALUES (?, ?, ?)", (incident, event["sequence"], canonical(event)))
        return event

    def events(self, incident):
        return [json.loads(row[0]) for row in self.db.execute(
            "SELECT body FROM events WHERE incident = ? ORDER BY sequence", (incident,)
        )]

    def history(self):
        rows = self.db.execute("""SELECT body FROM events WHERE sequence = 1
            ORDER BY rowid DESC LIMIT 60""").fetchall()
        return [json.loads(row[0]) for row in rows]

    def remember(self, record):
        with self.db:
            self.db.execute("INSERT INTO memory VALUES (?, ?)", (record["incident"], canonical(record)))

    def memories(self):
        return [json.loads(row[0]) for row in self.db.execute("SELECT body FROM memory ORDER BY rowid DESC LIMIT 50")]

    def record_trust(self, profile, success):
        """Count one live execution of a repair profile (the sorted set of actions)."""
        with self.db:
            self.db.execute("""INSERT INTO trust VALUES (?, 1, ?, ?)
                ON CONFLICT(profile) DO UPDATE SET uses = uses + 1, successes = successes + excluded.successes,
                updated = excluded.updated""", (profile, int(bool(success)), time.time()))
        return self.trust(profile)

    def trust(self, profile):
        row = self.db.execute("SELECT uses, successes FROM trust WHERE profile = ?", (profile,)).fetchone()
        uses, successes = row if row else (0, 0)
        return {"profile": profile, "uses": uses, "successes": successes,
                "score": round(successes / uses, 3) if uses else None}

    def trust_scores(self):
        return [self.trust(row[0]) for row in self.db.execute("SELECT profile FROM trust ORDER BY updated DESC LIMIT 50")]
