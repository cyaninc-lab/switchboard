"""The daemon's state: one SQLite file (paired clients, pairing codes, tree entries)."""
import hashlib, hmac, json, os, secrets, sqlite3, sys, time, uuid
from pathlib import Path

CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O/1/I/L: read aloud or typed from a terminal
CODE_TTL = 600

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (token_hash TEXT PRIMARY KEY, name TEXT, created REAL);
CREATE TABLE IF NOT EXISTS pair_codes (code TEXT PRIMARY KEY, expires REAL);
CREATE TABLE IF NOT EXISTS watches (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, entry_id TEXT, kind TEXT NOT NULL, config TEXT NOT NULL,
  action TEXT NOT NULL, instructions TEXT, mode TEXT, enabled INTEGER NOT NULL DEFAULT 1, state TEXT,
  last_fired REAL, created REAL);
CREATE TABLE IF NOT EXISTS inbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL, source TEXT, title TEXT, body TEXT,
  watch_id TEXT, entry_id TEXT, from_agent INTEGER NOT NULL DEFAULT 0, read INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS mail (
  id INTEGER PRIMARY KEY AUTOINCREMENT, to_entry TEXT NOT NULL, from_id TEXT, sender TEXT NOT NULL, remote INTEGER NOT NULL DEFAULT 0,
  text TEXT NOT NULL, sent REAL NOT NULL, late REAL, held INTEGER NOT NULL DEFAULT 0, bounce INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS accounts (name TEXT PRIMARY KEY, kind TEXT NOT NULL, secret TEXT NOT NULL, created REAL);
CREATE TABLE IF NOT EXISTS entries (
  id TEXT PRIMARY KEY, session_id TEXT NOT NULL UNIQUE, name TEXT NOT NULL, grp TEXT NOT NULL,
  pinned INTEGER NOT NULL DEFAULT 0, account TEXT, mode TEXT, created REAL);
"""
ENTRY_FIELDS = ("name", "grp", "pinned", "account", "mode", "model", "effort", "overseer")


def default_data_dir():
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "switchboard"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "switchboard"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "switchboard"


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Store:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None)  # autocommit; the CLI and server share the file
        try:
            os.chmod(path, 0o600)  # holds client token hashes and account tokens
        except OSError:
            pass
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(entries)")}
        if "cwd" not in cols:
            self.db.execute("ALTER TABLE entries ADD COLUMN cwd TEXT")  # folder of a session created in Switchboard
        if "model" not in cols:
            self.db.execute("ALTER TABLE entries ADD COLUMN model TEXT")  # None = Claude Code's default
        if "effort" not in cols:
            self.db.execute("ALTER TABLE entries ADD COLUMN effort TEXT")  # None = the model's default
        if "secret" not in {r["name"] for r in self.db.execute("PRAGMA table_info(watches)")}:
            self.db.execute("ALTER TABLE watches ADD COLUMN secret TEXT")  # a push watch's secret (its hash): fires that watch only
        if "removed" not in cols:
            self.db.execute("ALTER TABLE entries ADD COLUMN removed REAL")  # when it came off the tree (kept, restorable); None = in the tree
        if "overseer" not in cols:
            self.db.execute("ALTER TABLE entries ADD COLUMN overseer INTEGER NOT NULL DEFAULT 0")  # may read and control the others (oversee.py)

    # settings (daemon-wide, e.g. whether to listen on the Tailscale address)
    def setting(self, key, default=None):
        r = self.db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return r["value"] if r else default

    def set_setting(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, value))

    # pairing
    def new_pair_code(self):
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
        self.db.execute("INSERT INTO pair_codes VALUES (?, ?)", (code, time.time() + CODE_TTL))
        return code

    def redeem(self, code, client_name):
        """Single-use code -> long-lived token (only its hash is stored), or None."""
        self.db.execute("DELETE FROM pair_codes WHERE expires < ?", (time.time(),))
        if not self.db.execute("DELETE FROM pair_codes WHERE code = ?", ((code or "").strip().upper(),)).rowcount:
            return None
        token = secrets.token_urlsafe(32)
        self.db.execute("INSERT INTO clients VALUES (?, ?, ?)", (_hash(token), client_name or "client", time.time()))
        return token

    def peer_token(self, machine):
        """A token for another of the user's daemons (cross-machine messages); a fresh one replaces its old one."""
        name = f"peer: {machine}"
        self.db.execute("DELETE FROM clients WHERE name = ?", (name,))
        token = secrets.token_urlsafe(32)
        self.db.execute("INSERT INTO clients VALUES (?, ?, ?)", (_hash(token), name, time.time()))
        return token

    def client_for(self, token):
        row = self.db.execute("SELECT name FROM clients WHERE token_hash = ?", (_hash(token),)).fetchone()
        return row["name"] if row else None

    def clients(self):
        return [dict(r) for r in self.db.execute("SELECT name, created, token_hash FROM clients ORDER BY created")]

    def revoke(self, prefix):
        return self.db.execute("DELETE FROM clients WHERE token_hash LIKE ?", (prefix + "%",)).rowcount

    # accounts: extra Claude logins (setup-token tokens or API keys); NULL on an entry = the machine's own login
    def add_account(self, name, secret, kind="oauth"):
        if kind not in ("oauth", "api_key") or not name.strip() or not secret.strip():
            raise ValueError("bad_account")
        self.db.execute("INSERT OR REPLACE INTO accounts VALUES (?, ?, ?, ?)", (name.strip(), kind, secret.strip(), time.time()))

    def accounts(self):
        return [dict(r) for r in self.db.execute("SELECT name, kind, created FROM accounts ORDER BY name")]

    def account_env(self, name):
        """Environment that makes Claude Code use this account, or None if there's no such account."""
        r = self.db.execute("SELECT kind, secret FROM accounts WHERE name = ?", (name,)).fetchone()
        if not r:
            return None
        return {"CLAUDE_CODE_OAUTH_TOKEN": r["secret"]} if r["kind"] == "oauth" else {"ANTHROPIC_API_KEY": r["secret"]}

    def remove_account(self, name):
        self.db.execute("UPDATE entries SET account = NULL WHERE account = ?", (name,))
        return self.db.execute("DELETE FROM accounts WHERE name = ?", (name,)).rowcount > 0

    # mail: messages between sessions, from when they're sent until the recipient has them
    def add_mail(self, to_entry, sender, text, from_id=None, remote=False, late=None, bounce=False):
        return self.db.execute("INSERT INTO mail (to_entry, from_id, sender, remote, text, sent, late, bounce) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                               (to_entry, from_id, sender, int(remote), text, time.time(), late, int(bounce))).lastrowid

    def mail(self, to_entry=None):
        """What waits for a session (or everything waiting), oldest first."""
        where, args = (" WHERE to_entry = ?", (to_entry,)) if to_entry else ("", ())
        return [dict(r) for r in self.db.execute(f"SELECT * FROM mail{where} ORDER BY id", args)]

    def drop_mail(self, ids):
        self.db.executemany("DELETE FROM mail WHERE id = ?", [(i,) for i in ids])

    def hold_mail(self, to_entry):
        """The user interrupted or stopped it: what waits doesn't start it again by itself, it goes with its next turn."""
        self.db.execute("UPDATE mail SET held = 1 WHERE to_entry = ?", (to_entry,))

    def late_mail(self, ids):
        """The recipient just wrote to these messages' sender, who hadn't seen that when writing them."""
        self.db.executemany("UPDATE mail SET late = ? WHERE id = ?", [(time.time(), i) for i in ids])

    # watches
    WATCH_FIELDS = ("name", "entry_id", "kind", "config", "action", "instructions", "mode", "enabled", "state", "last_fired")

    def _watch(self, r):
        d = dict(r)
        d.pop("secret", None)  # only ever checked here
        d["config"], d["state"], d["enabled"] = json.loads(d["config"] or "{}"), json.loads(d["state"] or "null"), bool(d["enabled"])
        return d

    def watches(self):
        return [self._watch(r) for r in self.db.execute("SELECT * FROM watches ORDER BY created")]

    def watch(self, wid):
        r = self.db.execute("SELECT * FROM watches WHERE id = ?", (wid,)).fetchone()
        return self._watch(r) if r else None

    def add_watch(self, name, kind, config, action="notify", entry_id=None, instructions=None, mode=None):
        wid = uuid.uuid4().hex[:12]
        self.db.execute("INSERT INTO watches (id, name, entry_id, kind, config, action, instructions, mode, enabled, created) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
                        (wid, name, entry_id, kind, json.dumps(config), action, instructions, mode, time.time()))
        return self.watch(wid)

    def new_watch_secret(self, wid):
        """A push watch's secret: shown once, stored hashed; a new one replaces the old."""
        token = secrets.token_urlsafe(32)
        self.db.execute("UPDATE watches SET secret = ? WHERE id = ?", (_hash(token), wid))
        return token

    def watch_secret_ok(self, wid, token):
        r = self.db.execute("SELECT secret FROM watches WHERE id = ?", (wid,)).fetchone()
        return bool(r and r["secret"] and token) and hmac.compare_digest(r["secret"], _hash(token))

    def update_watch(self, wid, **changes):
        changes = {k: (json.dumps(v) if k in ("config", "state") else v) for k, v in changes.items() if k in self.WATCH_FIELDS}
        if changes:
            sets = ", ".join(f"{k} = ?" for k in changes)  # keys from WATCH_FIELDS only
            self.db.execute(f"UPDATE watches SET {sets} WHERE id = ?", (*changes.values(), wid))
        return self.watch(wid)

    def remove_watch(self, wid):
        return self.db.execute("DELETE FROM watches WHERE id = ?", (wid,)).rowcount > 0

    # inbox: what watches and woken agents have to tell you
    def add_inbox(self, source, title, body, watch_id=None, entry_id=None, from_agent=False):
        cur = self.db.execute("INSERT INTO inbox (created, source, title, body, watch_id, entry_id, from_agent) VALUES (?, ?, ?, ?, ?, ?, ?)",
                              (time.time(), source, title, body, watch_id, entry_id, int(from_agent)))
        self.db.execute("DELETE FROM inbox WHERE id NOT IN (SELECT id FROM inbox ORDER BY id DESC LIMIT 500)")  # keep the last 500
        return self.inbox_item(cur.lastrowid)

    def inbox_item(self, iid):
        r = self.db.execute("SELECT * FROM inbox WHERE id = ?", (iid,)).fetchone()
        return {**dict(r), "read": bool(r["read"]), "from_agent": bool(r["from_agent"])} if r else None

    def inbox(self, limit=100):
        return [{**dict(r), "read": bool(r["read"]), "from_agent": bool(r["from_agent"])}
                for r in self.db.execute("SELECT * FROM inbox ORDER BY id DESC LIMIT ?", (limit,))]

    def delete_inbox(self, iid):
        return self.db.execute("DELETE FROM inbox WHERE id = ?", (iid,)).rowcount > 0

    def clear_inbox(self, upto):
        """Delete all, up to the newest one the user saw: a note that came in meanwhile stays."""
        return self.db.execute("DELETE FROM inbox WHERE id <= ?", (upto,)).rowcount

    def mark_read(self, iid=None):
        if iid is None:
            self.db.execute("UPDATE inbox SET read = 1")
        else:
            self.db.execute("UPDATE inbox SET read = 1 WHERE id = ?", (iid,))

    # tree entries
    def entries(self):
        """The tree: entries not removed."""
        return [dict(r) for r in self.db.execute("SELECT * FROM entries WHERE removed IS NULL ORDER BY pinned DESC, grp, name")]

    def removed_entries(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM entries WHERE removed IS NOT NULL ORDER BY removed DESC")]

    def entry(self, entry_id):
        r = self.db.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
        return dict(r) if r else None

    def entry_by_session(self, session_id):
        r = self.db.execute("SELECT * FROM entries WHERE session_id = ?", (session_id,)).fetchone()
        return dict(r) if r else None

    def add_entry(self, session_id, name, grp, account=None, mode=None, cwd=None, model=None):
        eid = uuid.uuid4().hex[:12]
        self.db.execute("INSERT INTO entries (id, session_id, name, grp, pinned, account, mode, created, cwd, model) VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?)",
                        (eid, session_id, name, grp, account, mode, time.time(), cwd, model))
        return self.entry(eid)

    def update_entry(self, entry_id, **changes):
        changes = {k: v for k, v in changes.items() if k in ENTRY_FIELDS}
        if changes:
            sets = ", ".join(f"{k} = ?" for k in changes)  # keys come from ENTRY_FIELDS only
            self.db.execute(f"UPDATE entries SET {sets} WHERE id = ?", (*changes.values(), entry_id))
        return self.entry(entry_id)

    def set_session(self, entry_id, session_id):
        """The entry follows its conversation to a new session (Claude Code's /clear starts one)."""
        self.db.execute("UPDATE entries SET session_id = ? WHERE id = ?", (session_id, entry_id))

    def remove_entry(self, entry_id):
        """Off the tree, but kept (name, project, settings) so it can be restored."""
        return self.db.execute("UPDATE entries SET removed = ? WHERE id = ?", (time.time(), entry_id)).rowcount > 0

    def restore_entry(self, entry_id):
        self.db.execute("UPDATE entries SET removed = NULL WHERE id = ?", (entry_id,))
        return self.entry(entry_id)

    def purge_entry(self, entry_id):
        """Gone from Switchboard entirely (Delete for good)."""
        return self.db.execute("DELETE FROM entries WHERE id = ?", (entry_id,)).rowcount > 0
