import json
import logging
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from unicodedata import normalize
from urllib.parse import urlsplit

from pywebpush import WebPushException, webpush
from requests import RequestException, Session

MEMBERS = {"emma": "Emma", "mom": "妈妈", "dad": "爸爸"}
PARENTS = ("mom", "dad")
INVITE_DAYS = 7

TASKS = (
    ("water", "换水", "给 EJ 换一碗干净的水", "daily", "09:00"),
    ("dental", "喂洁牙棒", "确认今天有没有喂过", "daily", "20:00"),
    ("bath", "洗澡", "安排下一次洗澡", "cycle", "09:00"),
    ("groom", "修毛", "安排下一次修毛", "cycle", "09:00"),
    ("checkup", "体检", "安排下一次体检", "cycle", "09:00"),
)

JOURNAL = {
    "meal": ("饮食", ("正常吃完", "吃了一部分", "没吃", "加餐")),
    "stool": ("排便", ("正常", "偏软", "偏硬", "稀便", "未排便")),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS member_profile (
    owner TEXT PRIMARY KEY, nickname TEXT NOT NULL,
    nickname_key TEXT NOT NULL UNIQUE, password_hash TEXT
);
CREATE TABLE IF NOT EXISTS invitation (
    token_hash TEXT PRIMARY KEY, owner TEXT NOT NULL,
    expires_at TEXT NOT NULL, used_at TEXT
);
CREATE TABLE IF NOT EXISTS task (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('daily','cycle')), due_time TEXT NOT NULL,
    repeat_days INTEGER
);
CREATE TABLE IF NOT EXISTS occurrence (
    id INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES task(id),
    due_date TEXT NOT NULL, completed_at TEXT, completed_by TEXT,
    UNIQUE(task_id, due_date)
);
CREATE UNIQUE INDEX IF NOT EXISTS cycle_open_lookup
    ON occurrence(task_id, due_date) WHERE completed_at IS NULL;
CREATE TABLE IF NOT EXISTS journal (
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL,
    note TEXT NOT NULL, event_at TEXT NOT NULL, created_by TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS journal_by_time ON journal(event_at DESC);
CREATE TABLE IF NOT EXISTS reminder (
    id INTEGER PRIMARY KEY, occurrence_id INTEGER REFERENCES occurrence(id),
    owner TEXT NOT NULL, source TEXT NOT NULL, created_at TEXT NOT NULL,
    read_at TEXT, test_message INTEGER NOT NULL DEFAULT 0,
    UNIQUE(occurrence_id, owner, source)
);
CREATE TABLE IF NOT EXISTS subscription (
    endpoint TEXT PRIMARY KEY, owner TEXT NOT NULL, p256dh TEXT NOT NULL, auth TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS delivery (
    reminder_id INTEGER NOT NULL REFERENCES reminder(id) ON DELETE CASCADE,
    endpoint TEXT NOT NULL REFERENCES subscription(endpoint) ON DELETE CASCADE,
    state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
    next_at TEXT NOT NULL, PRIMARY KEY(reminder_id, endpoint)
);
"""


def utc_now():
    return datetime.now(timezone.utc)


def iso_time(value):
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def database(path):
    connection = sqlite3.connect(path, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize(path):
    with database(path) as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(SCHEMA)
        db.executemany(
            "INSERT OR IGNORE INTO task(id,name,description,kind,due_time) VALUES(?,?,?,?,?)",
            TASKS,
        )


def ensure_daily(db, today):
    db.execute(
        """INSERT OR IGNORE INTO occurrence(task_id, due_date)
           SELECT id, ? FROM task WHERE kind='daily'""",
        (today.isoformat(),),
    )


def member_names(db):
    overrides = db.execute("SELECT owner, nickname FROM member_profile").fetchall()
    return MEMBERS | {row["owner"]: row["nickname"] for row in overrides}


def nickname_key(nickname):
    return normalize("NFKC", nickname).casefold()


def set_profile(db, owner, nickname, password_hash=None):
    key = nickname_key(nickname)
    if any(member != owner and nickname_key(default) == key for member, default in MEMBERS.items()):
        raise ValueError("这个昵称是家里另一位成员的默认名称，请换一个。")
    db.execute(
        """INSERT INTO member_profile(owner, nickname, nickname_key, password_hash) VALUES(?, ?, ?, ?)
           ON CONFLICT(owner) DO UPDATE SET nickname=excluded.nickname,
              nickname_key=excluded.nickname_key,
              password_hash=COALESCE(excluded.password_hash, member_profile.password_hash)""",
        (owner, nickname, key, password_hash),
    )


def issue_invite(db, owner, now):
    token = secrets.token_urlsafe(32)
    db.execute(
        "DELETE FROM invitation WHERE expires_at<=? OR (owner=? AND used_at IS NULL)",
        (iso_time(now), owner),
    )
    db.execute(
        "INSERT INTO invitation(token_hash, owner, expires_at) VALUES(?, ?, ?)",
        (sha256(token.encode("ascii")).hexdigest(), owner,
         iso_time(now + timedelta(days=INVITE_DAYS))),
    )
    return token


def redeem_invite(db, token, now):
    timestamp = iso_time(now)
    row = db.execute(
        """UPDATE invitation SET used_at=?
           WHERE token_hash=? AND used_at IS NULL AND expires_at>? RETURNING owner""",
        (timestamp, sha256(token.encode("ascii")).hexdigest(), timestamp),
    ).fetchone()
    return row["owner"] if row else None


def enqueue(db, occurrence_id, owner, source, now, endpoint=None):
    insert = db.execute(
        """INSERT OR IGNORE INTO reminder(occurrence_id,owner,source,created_at,test_message)
           VALUES(?,?,?,?,?)""",
        (occurrence_id, owner, source, now, int(source == "test")),
    )
    if insert.rowcount:
        db.execute(
            """INSERT INTO delivery(reminder_id,endpoint,next_at)
               SELECT ?, endpoint, ? FROM subscription
               WHERE owner=? AND (? IS NULL OR endpoint=?)""",
            (insert.lastrowid, now, owner, endpoint, endpoint),
        )
        return insert.lastrowid
    return None


def generate_reminders(path, zone):
    current = utc_now().astimezone(zone)
    today, local_time = current.date().isoformat(), current.strftime("%H:%M")
    now = iso_time(current)
    with database(path) as db:
        db.execute("BEGIN IMMEDIATE")
        ensure_daily(db, current.date())
        rows = db.execute(
            """SELECT o.id FROM occurrence o JOIN task t ON t.id=o.task_id
               WHERE o.completed_at IS NULL AND
               ((o.due_date = ? AND t.due_time <= ?) OR (o.due_date < ? AND t.kind='cycle'))
               AND EXISTS (
                   SELECT 1 FROM (SELECT 'mom' AS owner UNION ALL SELECT 'dad') p
                   WHERE NOT EXISTS (
                       SELECT 1 FROM reminder r
                       WHERE r.occurrence_id=o.id AND r.owner=p.owner AND r.source='scheduled'
                   )
               )""",
            (today, local_time, today),
        ).fetchall()
        for row in rows:
            for owner in PARENTS:
                enqueue(db, row["id"], owner, "scheduled", now)


def valid_push_endpoint(endpoint):
    if not isinstance(endpoint, str) or len(endpoint) > 1700:
        return False
    try:
        url = urlsplit(endpoint)
        host = url.hostname or ""
        allowed = (
            host in {"fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com"}
            or host.endswith((".push.apple.com", ".notify.windows.com", ".wns.windows.com"))
        )
        return bool(
            allowed and url.scheme == "https" and url.port in (None, 443)
            and not url.username and not url.password and url.path.startswith("/")
            and not any(char.isspace() or char == "\\" for char in endpoint)
        )
    except ValueError:
        return False


def send_deliveries(path, private_key, origin):
    if not private_key:
        return
    now = utc_now()
    with database(path) as db:
        rows = db.execute(
            """SELECT d.*, r.occurrence_id, r.test_message, r.owner,
                      s.owner AS subscriber, s.p256dh, s.auth,
                      o.completed_at, t.name
               FROM delivery d
               JOIN reminder r ON r.id=d.reminder_id
               JOIN subscription s ON s.endpoint=d.endpoint
               LEFT JOIN occurrence o ON o.id=r.occurrence_id
               LEFT JOIN task t ON t.id=o.task_id
               WHERE d.state='pending' AND d.next_at <= ? ORDER BY d.next_at LIMIT 8""",
            (iso_time(now),),
        ).fetchall()
    with Session() as push_session:
        push_session.max_redirects = 0
        for row in rows:
            if row["occurrence_id"] and row["completed_at"] or row["owner"] != row["subscriber"]:
                update_delivery(path, row, "skipped", now)
                continue
            payload = {
                "title": "EJ's Diary",
                "body": "这台设备已收到 EJ 的测试通知。" if row["test_message"] else f"待处理：{row['name']}",
                # Resolve against the receiving worker's scope, including existing /ej/ subscriptions.
                "url": "reminders/" if row["test_message"] else f"reminder/{row['reminder_id']}",
                "tag": f"ej-{row['reminder_id']}",
            }
            try:
                webpush(
                    subscription_info={
                        "endpoint": row["endpoint"],
                        "keys": {"p256dh": row["p256dh"], "auth": row["auth"]},
                    },
                    data=json.dumps(payload, ensure_ascii=False),
                    vapid_private_key=private_key, vapid_claims={"sub": origin}, ttl=3600,
                    requests_session=push_session, timeout=7,
                )
            except WebPushException as exc:
                status = exc.response.status_code if exc.response is not None else 0
                if status in (404, 410):
                    with database(path) as db:
                        db.execute("DELETE FROM subscription WHERE endpoint=?", (row["endpoint"],))
                    continue
                retry = status == 0 or status == 429 or status >= 500
                update_delivery(path, row, "pending" if retry and row["attempts"] < 3 else "failed", now)
                logging.warning("EJ push service returned status %s", status)
            except RequestException:
                update_delivery(path, row, "pending" if row["attempts"] < 3 else "failed", now)
                logging.warning("EJ push service timed out or was unreachable")
            else:
                update_delivery(path, row, "sent", now)


def update_delivery(path, row, state, now):
    delay = timedelta(minutes=2 ** row["attempts"])
    with database(path) as db:
        db.execute(
            """UPDATE delivery SET state=?, attempts=attempts+1, next_at=?
               WHERE reminder_id=? AND endpoint=?""",
            (state, iso_time(now + delay), row["reminder_id"], row["endpoint"]),
        )


def complete(db, occurrence_id, actor, now, today):
    db.execute("BEGIN IMMEDIATE")
    row = db.execute(
        """SELECT o.*, t.kind, t.repeat_days FROM occurrence o
           JOIN task t ON t.id=o.task_id WHERE o.id=?""",
        (occurrence_id,),
    ).fetchone()
    if row is None or row["kind"] == "daily" and row["due_date"] != today.isoformat():
        return False
    if row["completed_at"]:
        return True
    db.execute(
        "UPDATE occurrence SET completed_at=?, completed_by=? WHERE id=?",
        (now, actor, occurrence_id),
    )
    if row["kind"] == "cycle" and row["repeat_days"]:
        next_date = today + timedelta(days=row["repeat_days"])
        db.execute(
            "INSERT OR IGNORE INTO occurrence(task_id,due_date) VALUES(?,?)",
            (row["task_id"], next_date.isoformat()),
        )
    return True


def save_task_plan(db, task_id, kind, name, note, clock, due, interval, *, create=False):
    if create:
        db.execute(
            """INSERT INTO task(id, kind, name, description, due_time, repeat_days)
               VALUES(?, ?, ?, ?, ?, ?)""",
            (task_id, kind, name, note, clock, interval),
        )
    else:
        db.execute(
            "UPDATE task SET name=?, description=?, due_time=?, repeat_days=? WHERE id=?",
            (name, note, clock, interval, task_id),
        )
    if kind == "cycle":
        reschedule_cycle(db, task_id, due)


def reschedule_cycle(db, task_id, due):
    if due and db.execute(
        """SELECT 1 FROM occurrence WHERE task_id=? AND due_date=?
           AND completed_at IS NOT NULL""",
        (task_id, due),
    ).fetchone():
        raise ValueError("这天的事项已经完成，请选择另一天。")

    pending = db.execute(
        "SELECT id, due_date FROM occurrence WHERE task_id=? AND completed_at IS NULL", (task_id,),
    ).fetchone()
    if pending:
        if pending["due_date"] == due:
            return
        db.execute("DELETE FROM reminder WHERE occurrence_id=?", (pending["id"],))
        if due:
            db.execute("UPDATE occurrence SET due_date=? WHERE id=?", (due, pending["id"]))
        else:
            db.execute("DELETE FROM occurrence WHERE id=?", (pending["id"],))
    elif due:
        db.execute(
            "INSERT INTO occurrence(task_id,due_date) VALUES(?,?)",
            (task_id, due),
        )
