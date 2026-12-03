import base64
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import click
from flask import (
    Flask, abort, flash, g, jsonify, redirect, render_template, request, session, url_for,
)
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

from care import (
    INVITE_DAYS, JOURNAL, MEMBERS, PARENTS, complete, database, enqueue, ensure_daily,
    generate_reminders, initialize, iso_time, issue_invite, member_names, nickname_key,
    redeem_invite, save_task_plan, send_deliveries, set_profile,
    utc_now, valid_push_endpoint,
)

from tips import daily_tip

WEEKDAYS = "一二三四五六日"
CLOCK = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
INVITE_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
PASSWORD_METHOD = "pbkdf2:sha256:600000"


def create_app():
    app = Flask(__name__)
    prefix = os.environ.get("APP_PREFIX", "").rstrip("/")
    origin = os.environ.get("APP_ORIGIN", "http://127.0.0.1:8000").rstrip("/")
    zone = ZoneInfo(os.environ.get("CARE_TIMEZONE", "Asia/Shanghai"))
    path = Path(os.environ.get("DATA_PATH", "data/care.sqlite3"))
    summary_token = os.environ.get("SUMMARY_TOKEN", "")
    push_key = os.environ.get("PUSH_PUBLIC_KEY", "")
    app.config.update(
        SECRET_KEY=os.environ["SESSION_SECRET"],
        SESSION_COOKIE_NAME="ej_session", SESSION_COOKIE_PATH=f"{prefix}/",
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=origin.startswith("https:"),
        PERMANENT_SESSION_LIFETIME=timedelta(days=60),
        MAX_CONTENT_LENGTH=16 * 1024,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    initialize(path)
    original_wsgi = app.wsgi_app

    def with_prefix(environ, start):
        if prefix:
            environ["SCRIPT_NAME"] = prefix
            incoming = environ["PATH_INFO"]
            if incoming.startswith(f"{prefix}/"):
                environ["PATH_INFO"] = incoming[len(prefix):]
        return original_wsgi(environ, start)

    app.wsgi_app = with_prefix
    wake_worker = threading.Event()
    attempts = {}
    attempt_lock = threading.Lock()
    dummy_password = generate_password_hash(secrets.token_urlsafe(), method=PASSWORD_METHOD)
    invite_base = f"{origin}{prefix}/register/#"

    def local_now():
        return utc_now().astimezone(zone)

    def csrf_token():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(24)
        return session["csrf"]

    def owner_only():
        if g.member != "emma":
            abort(403)

    def go(endpoint="today", **kwargs):
        return redirect(url_for(endpoint, **kwargs), code=303)

    def remember(owner):
        return_to = session.get("return_to")
        session.clear()
        session["member"] = owner
        session.permanent = True
        if return_to:
            return redirect(f"{prefix}{return_to}", code=303)
        return go()

    def display_names():
        if "member_names" not in g:
            with database(path) as db:
                g.member_names = member_names(db)
        return g.member_names

    def limited_login():
        bucket = int(time.monotonic() // 60)
        with attempt_lock:
            for old in list(attempts):
                if old < bucket - 1:
                    del attempts[old]
            if sum(attempts.values()) >= 24:
                return True
            attempts[bucket] = attempts.get(bucket, 0) + 1
        return False

    def check_csrf():
        if request.method == "GET":
            return
        sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf", "")
        if "csrf" not in session or not secrets.compare_digest(
            session["csrf"].encode(), sent.encode()
        ):
            abort(400, description="页面已过期，请刷新后再试。")

    @app.before_request
    def load_member():
        g.member = session.get("member")
        if g.member not in MEMBERS:
            g.member = None
        endpoint = request.endpoint
        if endpoint is None or endpoint in {"static", "worker", "health", "summary"}:
            return None
        check_csrf()
        if not g.member and endpoint not in {"login", "register"}:
            if request.method == "GET" and endpoint in {"reminder_link", "reminders"}:
                session["return_to"] = request.path
            return go("login")
        return None

    @app.after_request
    def secure_response(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self'; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.context_processor
    def common():
        return {"members": display_names() if g.get("member") else MEMBERS,
                "csrf_token": csrf_token, "push_key": push_key}

    @app.template_filter("small_date")
    def small_date(raw):
        if not raw:
            return "未安排"
        day = date.fromisoformat(raw)
        return f"{day.month}月{day.day}日"

    @app.template_filter("time_local")
    def time_local(raw, pattern="%H:%M"):
        return datetime.fromisoformat(raw).astimezone(zone).strftime(pattern)

    @app.get("/health")
    def health():
        with database(path) as db:
            db.execute("SELECT id FROM task LIMIT 1").fetchone()
        return {"status": "ok"}

    @app.get("/sw.js")
    def worker():
        response = app.send_static_file("sw.js")
        response.headers["Service-Worker-Allowed"] = f"{prefix}/"
        return response

    @app.route("/login/", methods=["GET", "POST"])
    def login():
        if g.member:
            return go()
        error = None
        nickname = ""
        if request.method == "POST":
            nickname = request.form.get("nickname", "").strip()
            password = request.form.get("password", "")
            if limited_login():
                return render_template("login.html", nickname=nickname[:24],
                                       error="尝试次数过多，请稍后再试。"), 429
            if 1 <= len(nickname) <= 24 and 1 <= len(password) <= 128:
                with database(path) as db:
                    account = db.execute(
                        "SELECT owner, password_hash FROM member_profile WHERE nickname_key=?",
                        (nickname_key(nickname),),
                    ).fetchone()
                stored = account["password_hash"] if account else None
                if check_password_hash(stored or dummy_password, password) and stored:
                    return remember(account["owner"])
            error = "昵称或密码有误。如果你还没设置密码，可以用家庭邀请链接登录。"
        return render_template("login.html", error=error, nickname=nickname[:24]), 400 if error else 200

    @app.route("/register/", methods=["GET", "POST"])
    def register():
        if request.method == "GET":
            return render_template("register.html")
        token = request.form.get("invite_token") or request.form.get("invite_url", "")
        token = token.strip().removeprefix(invite_base)
        nickname = request.form.get("nickname", "").strip()
        password = request.form.get("password", "")
        if not INVITE_TOKEN.fullmatch(token):
            return render_template("register.html", nickname=nickname[:24],
                                   error="请输入完整的 EJ 家庭邀请链接。"), 400
        try:
            validate_profile(nickname, password)
        except ValueError as error:
            return render_template("register.html", token=token, nickname=nickname[:24],
                                   error=str(error)), 400
        try:
            with database(path) as db:
                owner = redeem_invite(db, token, utc_now())
                if owner:
                    password_hash = generate_password_hash(password, method=PASSWORD_METHOD) if password else None
                    set_profile(db, owner, nickname, password_hash)
        except (ValueError, sqlite3.IntegrityError) as error:
            message = str(error) if isinstance(error, ValueError) else "这个昵称已经有人使用，请换一个。"
            return render_template("register.html", token=token, nickname=nickname,
                                   error=message), 409
        if not owner:
            return render_template(
                "register.html", nickname=nickname,
                error="这个邀请链接已使用或已过期。请登录，或请 Emma 生成新链接。",
            ), 410
        return remember(owner)

    @app.route("/profile/", methods=["GET", "POST"])
    def profile():
        if request.method == "POST":
            nickname = request.form.get("nickname", "").strip()
            password = request.form.get("password", "")
            try:
                validate_profile(nickname, password)
                password_hash = generate_password_hash(password, method=PASSWORD_METHOD) if password else None
                with database(path) as db:
                    set_profile(db, g.member, nickname, password_hash)
            except (ValueError, sqlite3.IntegrityError) as error:
                message = str(error) if isinstance(error, ValueError) else "这个昵称已经有人使用，请换一个。"
                return render_template("profile.html", error=message, invite_days=INVITE_DAYS), 400
            flash("个人资料已保存。")
            return go("profile")
        return render_template("profile.html", invite_days=INVITE_DAYS)

    @app.post("/profile/invite")
    def create_invite():
        owner_only()
        recipient = request.form.get("recipient")
        if recipient not in MEMBERS:
            abort(400, description="请选择家庭成员。")
        with database(path) as db:
            token = issue_invite(db, recipient, utc_now())
        return render_template("profile.html", invite_url=invite_base + token,
                               invite_days=INVITE_DAYS, recipient=recipient)

    @app.cli.command("issue-family-invites")
    @click.argument("owners", nargs=-1, type=click.Choice(list(MEMBERS)), required=True)
    def issue_family_invites(owners):
        """Generate invitation links. Redirect output to a private file."""
        with database(path) as db:
            now = utc_now()
            lines = [f"{owner.upper()}_INVITE_LINK={invite_base}{issue_invite(db, owner, now)}"
                     for owner in dict.fromkeys(owners)]
        click.echo("\n".join(lines))

    @app.post("/logout")
    def logout():
        session.clear()
        return go("login")

    @app.route("/", methods=["GET", "POST"])
    def today():
        current = local_now()
        day = current.date()
        editor = None
        care_error = None
        if request.method == "POST":
            owner_only()
            editor = {
                "id": request.form.get("task_id", ""),
                "kind": request.form.get("kind", ""),
                "creating": request.form.get("creating") == "1",
                "name": request.form.get("name", "").strip(),
                "description": request.form.get("description", "").strip(),
                "due_time": request.form.get("due_time", ""),
                "due_date": request.form.get("due_date", ""),
                "repeat_days": request.form.get("repeat_days", ""),
            }
            if editor["kind"] not in {"daily", "cycle"} or (
                editor["creating"] and not re.fullmatch(r"[a-f0-9]{32}", editor["id"])
            ):
                abort(400, description="照护任务无效，请重新打开表单。")
            try:
                if not 1 <= len(editor["name"]) <= 48:
                    raise ValueError("任务名称须为 1 至 48 个字符。")
                if len(editor["description"]) > 300:
                    raise ValueError("备注最多 300 个字符。")
                clock, due, interval = care_schedule_values(editor, editor["kind"])
                with database(path) as db:
                    db.execute("BEGIN IMMEDIATE")
                    task = db.execute("SELECT kind FROM task WHERE id=?", (editor["id"],)).fetchone()
                    if not editor["creating"] and not task:
                        abort(404, description="这项照护任务已不存在。")
                    if task and task["kind"] != editor["kind"]:
                        abort(409, description="照护类型已变化，请刷新后再试。")
                    # Retrying the same create form must not add a second task.
                    if not editor["creating"] or task is None:
                        save_task_plan(
                            db, editor["id"], editor["kind"], editor["name"],
                            editor["description"], clock, due, interval, create=editor["creating"],
                        )
                        if editor["creating"] and editor["kind"] == "daily":
                            ensure_daily(db, day)
            except ValueError as exc:
                care_error = str(exc)
            else:
                wake_worker.set()
                flash("已新增照护任务。" if editor["creating"] else "照护任务已更新。")
                return go(_anchor=f"{editor['kind']}-care")

        start = iso_time(datetime.combine(day, datetime.min.time(), zone))
        end = iso_time(datetime.combine(day + timedelta(days=1), datetime.min.time(), zone))
        with database(path) as db:
            ensure_daily(db, day)
            daily = db.execute(
                """SELECT t.*, o.id AS occurrence_id, o.due_date, o.completed_at, o.completed_by
                   FROM task t JOIN occurrence o ON t.id=o.task_id
                   WHERE t.kind='daily' AND o.due_date=? ORDER BY t.rowid""",
                (day.isoformat(),),
            ).fetchall()
            cycles = db.execute(
                """SELECT t.*, o.id AS occurrence_id, o.due_date, hero.last_done
                   FROM task t LEFT JOIN occurrence o ON t.id=o.task_id AND o.completed_at IS NULL
                   LEFT JOIN (
                       SELECT task_id, MAX(completed_at) AS last_done FROM occurrence GROUP BY task_id
                   ) AS hero ON hero.task_id=t.id
                   WHERE t.kind='cycle' ORDER BY (o.due_date IS NULL), o.due_date, t.rowid"""
            ).fetchall()
            records = db.execute(
                """SELECT * FROM journal WHERE event_at >= ? AND event_at < ?
                   ORDER BY event_at DESC, id DESC""",
                (start, end),
            ).fetchall()
            unread = db.execute(
                "SELECT count(*) FROM reminder WHERE owner=? AND read_at IS NULL AND test_message=0",
                (g.member,),
            ).fetchone()[0]
        if editor is None and g.member == "emma":
            task_id = request.args.get("edit")
            kind = request.args.get("add")
            if task_id:
                task = next((row for row in daily + cycles if row["id"] == task_id), None)
                if task is None:
                    abort(404, description="这项照护任务已不存在。")
                editor = dict(task) | {"creating": False}
            elif kind in {"daily", "cycle"}:
                editor = {"id": secrets.token_hex(16), "kind": kind, "creating": True,
                          "name": "", "description": "", "due_time": "09:00",
                          "due_date": "", "repeat_days": ""}
        return render_template(
            "today.html", daily=daily, cycles=cycles, today=day.isoformat(),
            display_date=f"{day.month}月{day.day}日 · 星期{WEEKDAYS[day.weekday()]}",
            complete_count=sum(bool(row["completed_at"]) for row in daily),
            kinds=JOURNAL, records=records, unread=unread, tip=daily_tip(day),
            editor=editor, care_error=care_error,
        ), 400 if care_error else 200

    @app.get("/task/<int:occurrence_id>/")
    def task_detail(occurrence_id):
        with database(path) as db:
            task = db.execute(
                """SELECT o.*,t.name,t.description,t.kind,t.due_time
                   FROM occurrence o JOIN task t ON t.id=o.task_id WHERE o.id=?""",
                (occurrence_id,),
            ).fetchone()
        if not task:
            abort(404, description="这个照护事项已调整，请在今天页面查看最新安排。")
        return render_template("task.html", task=task, parents=PARENTS)

    @app.post("/task/<int:occurrence_id>/complete")
    def finish_task(occurrence_id):
        current = local_now()
        with database(path) as db:
            if not complete(db, occurrence_id, g.member, iso_time(current), current.date()):
                abort(404, description="这个事项已过期或调整，请查看今天的安排。")
        flash("完成状态已同步给家人。")
        return go()

    @app.post("/task/<int:occurrence_id>/remind")
    def remind(occurrence_id):
        owner_only()
        recipient = request.form.get("recipient")
        if recipient not in PARENTS:
            abort(400, description="请选择要提醒的家人。")
        current = local_now()
        with database(path) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT o.completed_at,o.due_date,t.kind FROM occurrence o
                   JOIN task t ON t.id=o.task_id WHERE o.id=?""",
                (occurrence_id,),
            ).fetchone()
            if not row or row["completed_at"] or (
                row["kind"] == "daily" and row["due_date"] != current.date().isoformat()
            ):
                abort(409, description="这个事项已完成或已经更新，请刷新后再试。")
            reminder_id = enqueue(db, occurrence_id, recipient, "emma", iso_time(current))
        wake_worker.set()
        name = display_names()[recipient]
        flash(f"已创建给{name}的提醒。" if reminder_id else f"已给{name}发过这项提醒。")
        return go("task_detail", occurrence_id=occurrence_id)

    @app.route("/journal/", methods=["GET", "POST"])
    def journal():
        now = local_now()
        if request.method == "POST":
            kind = request.form.get("kind")
            status = request.form.get("status")
            note = request.form.get("note", "").strip()
            raw_time = request.form.get("event_at", "")
            try:
                event = datetime.strptime(raw_time, "%Y-%m-%dT%H:%M").replace(tzinfo=zone) if raw_time else now
            except ValueError:
                abort(400, description="请选择正确的记录时间。")
            if kind not in JOURNAL or status not in JOURNAL[kind][1] or len(note) > 300 or event > now:
                abort(400, description="请检查记录内容。时间应在现在或之前，备注最多 300 字。")
            with database(path) as db:
                db.execute(
                    "INSERT INTO journal(kind,status,note,event_at,created_by) VALUES(?,?,?,?,?)",
                    (kind, status, note, iso_time(event), g.member),
                )
            flash("已保存到 EJ 的照护日记。")
            return go("today")
        try:
            page = max(1, min(100000, int(request.args.get("page", 1))))
        except ValueError:
            page = 1
        with database(path) as db:
            history = db.execute(
                "SELECT * FROM journal ORDER BY event_at DESC,id DESC LIMIT 31 OFFSET ?",
                ((page - 1) * 30,),
            ).fetchall()
        return render_template(
            "journal.html", kinds=JOURNAL, history=history[:30], page=page, more=len(history) > 30,
            selected=request.args.get("kind"), now=now.strftime("%Y-%m-%dT%H:%M"),
        )

    @app.get("/reminders/")
    def reminders():
        with database(path) as db:
            notices = db.execute(
                """SELECT r.*,o.completed_at,t.name
                   FROM reminder r LEFT JOIN occurrence o ON o.id=r.occurrence_id
                   LEFT JOIN task t ON t.id=o.task_id
                   WHERE r.owner=? AND r.test_message=0 ORDER BY r.id DESC LIMIT 75""",
                (g.member,),
            ).fetchall()
        return render_template("reminders.html", notices=notices)

    @app.get("/reminder/<int:reminder_id>")
    def reminder_link(reminder_id):
        with database(path) as db:
            notice = db.execute(
                "SELECT * FROM reminder WHERE id=? AND owner=?",
                (reminder_id, g.member),
            ).fetchone()
            if not notice:
                abort(404, description="这条提醒属于其他成员，或对应安排已更新。")
            db.execute(
                "UPDATE reminder SET read_at=? WHERE id=? AND read_at IS NULL",
                (iso_time(utc_now()), reminder_id),
            )
        if notice["occurrence_id"]:
            return go("task_detail", occurrence_id=notice["occurrence_id"])
        return go("reminders")

    @app.route("/schedule/", methods=["GET", "POST"])
    def schedule():
        owner_only()
        if request.method == "POST":
            task_id = request.form.get("task_id")
            try:
                with database(path) as db:
                    db.execute("BEGIN IMMEDIATE")
                    task = db.execute("SELECT * FROM task WHERE id=?", (task_id,)).fetchone()
                    if not task:
                        abort(404)
                    clock, due, interval = care_schedule_values(request.form, task["kind"])
                    save_task_plan(db, task_id, task["kind"], task["name"], task["description"],
                                   clock, due, interval)
            except ValueError as exc:
                abort(400, description=str(exc))
            wake_worker.set()
            flash("计划已更新。")
            return go("schedule")
        with database(path) as db:
            tasks = db.execute(
                """SELECT t.*,o.due_date FROM task t LEFT JOIN occurrence o
                   ON o.task_id=t.id AND t.kind='cycle' AND o.completed_at IS NULL ORDER BY t.rowid"""
            ).fetchall()
        return render_template("schedule.html", tasks=tasks, timezone=zone.key)

    @app.post("/api/push/")
    def push():
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return {"error": "通知设置格式有误。"}, 400
        endpoint = body.get("endpoint")
        if not push_key or not valid_push_endpoint(endpoint):
            return {"error": "此浏览器的推送服务暂不受支持。"}, 400
        action = body.get("action")
        with database(path) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT owner FROM subscription WHERE endpoint=?", (endpoint,),
            ).fetchone()
            if action == "disable":
                db.execute("DELETE FROM subscription WHERE endpoint=? AND owner=?", (endpoint, g.member))
            elif action == "test":
                if not existing or existing["owner"] != g.member:
                    return {"error": "请先开启这台设备的通知。"}, 400
                since = iso_time(utc_now() - timedelta(minutes=1))
                already = db.execute(
                    """SELECT 1 FROM reminder r JOIN delivery d ON d.reminder_id=r.id
                       WHERE d.endpoint=? AND r.test_message=1 AND r.created_at>=?""",
                    (endpoint, since),
                ).fetchone()
                if already:
                    return {"error": "请等一分钟再发送测试通知。"}, 429
                enqueue(db, None, g.member, "test", iso_time(utc_now()), endpoint)
            elif action == "enable":
                keys = body.get("keys")
                if not isinstance(keys, dict) or not valid_push_keys(keys):
                    return {"error": "浏览器的通知订阅无效，请重试。"}, 400
                if existing and existing["owner"] != g.member:
                    db.execute("DELETE FROM subscription WHERE endpoint=?", (endpoint,))
                db.execute(
                    """INSERT INTO subscription(endpoint,owner,p256dh,auth) VALUES(?,?,?,?)
                       ON CONFLICT(endpoint) DO UPDATE SET p256dh=excluded.p256dh,auth=excluded.auth""",
                    (endpoint, g.member, keys["p256dh"], keys["auth"]),
                )
            elif action == "status":
                return {"active": bool(existing and existing["owner"] == g.member)}
            else:
                return {"error": "未知的通知操作。"}, 400
        wake_worker.set()
        return {"ok": True}

    @app.get("/api/summary/")
    def summary():
        bearer = request.headers.get("Authorization", "")
        if not summary_token or not secrets.compare_digest(
            bearer.encode(), f"Bearer {summary_token}".encode()
        ):
            return jsonify(error="unauthorized"), 401
        day = local_now().date()
        with database(path) as db:
            ensure_daily(db, day)
            rows = db.execute(
                """SELECT o.id, t.name, t.kind, o.due_date, t.due_time FROM occurrence o
                   JOIN task t ON t.id=o.task_id
                   WHERE o.completed_at IS NULL AND
                   ((t.kind='daily' AND o.due_date=?) OR (t.kind='cycle' AND o.due_date<=?))
                   ORDER BY o.due_date, t.due_time""",
                (day.isoformat(), (day + timedelta(days=7)).isoformat()),
            ).fetchall()
        return {
            "date": day.isoformat(), "timezone": zone.key,
            "open_tasks": [dict(row) | {"url": origin + url_for("task_detail", occurrence_id=row["id"])} for row in rows],
        }

    @app.errorhandler(HTTPException)
    def friendly_error(error):
        if request.path.startswith("/api/"):
            return jsonify(error=error.description), error.code
        return render_template("error.html", description=error.description), error.code

    if os.environ.get("REMINDER_WORKER") == "1":
        private_key = os.environ.get("PUSH_PRIVATE_KEY")

        def reminder_loop():
            while True:
                try:
                    generate_reminders(path, zone)
                    send_deliveries(path, private_key, origin)
                except Exception as exc:
                    app.logger.error("EJ reminder worker encountered %s", type(exc).__name__)
                wake_worker.wait(30)
                wake_worker.clear()

        threading.Thread(target=reminder_loop, name="ej-reminders", daemon=True).start()

    return app


def care_schedule_values(form, kind):
    clock = form.get("due_time", "")
    if not CLOCK.fullmatch(clock):
        raise ValueError("请选择有效的提醒时间。")
    if kind == "daily":
        return clock, None, None
    due = form.get("due_date") or None
    raw_interval = form.get("repeat_days")
    try:
        if due and date.fromisoformat(due).isoformat() != due:
            raise ValueError
        interval = int(raw_interval) if raw_interval else None
        if interval is not None and not 1 <= interval <= 3650:
            raise ValueError
    except ValueError:
        raise ValueError("请检查下次日期和重复间隔，间隔须为 1 至 3650 天。") from None
    return clock, due, interval


def validate_profile(nickname, password):
    if not 1 <= len(nickname) <= 24 or re.search(r"[\x00-\x1f\x7f]", nickname):
        raise ValueError("请输入 1 至 24 个字符作为昵称。")
    if password and not 10 <= len(password) <= 128:
        raise ValueError("密码须为 10 至 128 个字符，也可以先留空。")


def valid_push_keys(keys):
    def decode(field, size):
        raw = keys.get(field)
        if not isinstance(raw, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,90}={0,2}", raw):
            return False
        try:
            return len(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))) == size
        except ValueError:
            return False

    return decode("p256dh", 65) and decode("auth", 16)
