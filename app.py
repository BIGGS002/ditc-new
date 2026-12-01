"""Dominion Impact Training College — Flask app.

Serves the rewritten site + a JSON API backed by SQLite.

    pip install -r requirements.txt
    python app.py          # http://localhost:5001

No demo accounts — students sign up through the portal (Student Portal →
Create Account) and their accounts are stored in SQLite.
"""
import base64
import json
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from functools import wraps

from flask import Flask, g, jsonify, render_template, request

import database as db
from permissions import canonical_role, permissions_for

app = Flask(__name__)
app.config["SECRET_KEY"] = secrets.token_hex(32)
app.config["JSON_SORT_KEYS"] = False

SESSION_TTL_HOURS = 12
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# Phone punctuation only — a Student ID such as DIT-2026-123456 must not look
# like a number just because it contains digits.
PHONE_RE = re.compile(r"^\+?[0-9][0-9\s\-().]{5,24}$")

# Programme labels used across signup / application forms.
PROGRAMMES = {
    "Theology", "Business", "Leadership", "Technology",
    "General", "Health", "ICT",
}

# Google sign-in (Sign in with Google button in the student portal).
# Set GOOGLE_CLIENT_ID in the environment to enable it; without it the
# endpoint answers 503 and the button is not rendered.
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"

# Product analytics (PostHog). Set POSTHOG_API_KEY (the project API key,
# "phc_…" — a public write-only key, not a secret) to load the SDK in
# templates/index.html. POSTHOG_HOST switches to the EU host. Without the key
# no analytics script is rendered and the consent banner never appears.
POSTHOG_API_KEY = os.environ.get("POSTHOG_API_KEY", "").strip()
POSTHOG_HOST = os.environ.get("POSTHOG_HOST", "https://us.i.posthog.com").strip()

# One-time passcodes. A correct password never signs a student in on its own:
# a 6-digit code goes to the account's email address or phone number first.
OTP_TTL_MINUTES = 10
OTP_MAX_ATTEMPTS = 5
OTP_RESEND_SECONDS = 30

# Email delivery (SMTP). Set SMTP_HOST, SMTP_USER and SMTP_PASSWORD to send
# codes by email; SMTP_FROM defaults to SMTP_USER. SMTP_TLS=0 for a plain relay.
SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
try:
    SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
except ValueError:
    SMTP_PORT = 587
SMTP_USER = os.environ.get("SMTP_USER", "").strip()
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("SMTP_FROM", "").strip() or SMTP_USER
SMTP_USE_TLS = os.environ.get("SMTP_TLS", "1") != "0"

# SMS delivery (Twilio REST API). Set all three to text codes instead.
TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
TWILIO_FROM_NUMBER = os.environ.get("TWILIO_FROM_NUMBER", "").strip()

# Exam statuses the staff admin can set (the student portal reads these).
EXAM_STATUSES = {"available", "scheduled", "completed"}


@app.teardown_appcontext
def _close_db(exc):
    db.close_db(exc)


# ---------------------------------------------------------------- helpers
def json_error(message, status=400, **extra):
    payload = {"ok": False, "message": message}
    payload.update(extra)
    return jsonify(payload), status


def body():
    """Parse JSON body tolerantly (empty body -> {})."""
    return request.get_json(silent=True) or {}


def current_student():
    """Resolve the Bearer token to a student row, or None."""
    header = request.headers.get("Authorization", "")
    token = header[7:] if header.startswith("Bearer ") else ""
    if not token:
        return None
    row = db.get_db().execute(
        """SELECT s.* FROM sessions se
           JOIN students s ON s.student_id = se.student_id
           WHERE se.token = ? AND se.expires_at > ?""",
        (token, db.now_iso()),
    ).fetchone()
    return row


def require_auth(view):
    """401 unless a valid session token is presented."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        student = current_student()
        if student is None:
            return json_error("Please log in to continue.", 401)
        g.student = student
        return view(*args, **kwargs)
    return wrapper


def issue_session(student_id: str) -> str:
    """Create a session row and return its token."""
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    db.get_db().execute(
        """INSERT INTO sessions(token, student_id, created_at, expires_at)
           VALUES(?,?,?,?)""",
        (token, student_id, now.replace(microsecond=0).isoformat(),
         (now + timedelta(hours=SESSION_TTL_HOURS)).replace(microsecond=0).isoformat()),
    )
    db.get_db().commit()
    return token


def student_public(row) -> dict:
    return {
        "student_id": row["student_id"],
        "first_name": row["first_name"],
        "last_name": row["last_name"],
        "name": f'{row["first_name"]} {row["last_name"]}',
        "email": row["email"],
        "phone": row["phone"],
        "programme": row["programme"],
        "level": row["level"],
        "status": row["status"],
        "enrollment_date": row["enrollment_date"],
    }


# ---------------------------------------------------------------- staff helpers
def current_staff():
    """Resolve the Bearer token to a staff row, or None."""
    header = request.headers.get("Authorization", "")
    token = header[7:] if header.startswith("Bearer ") else ""
    if not token:
        return None
    return db.get_db().execute(
        """SELECT s.* FROM staff_sessions ss
           JOIN staff s ON s.id = ss.staff_id
           WHERE ss.token = ? AND ss.expires_at > ?""",
        (token, db.now_iso()),
    ).fetchone()


def require_staff(view):
    """401 unless a valid staff session token is presented.

    Staff sessions live in their own table, so a student token can
    never unlock the admin API (and vice versa).
    """
    @wraps(view)
    def wrapper(*args, **kwargs):
        staff = current_staff()
        if staff is None:
            return json_error("Staff login required.", 401)
        g.staff = staff
        return view(*args, **kwargs)
    return wrapper


def require_permission(*required):
    """403 unless the signed-in staff member's role grants every permission.

    Use below @require_staff: that resolves the session first (401), then
    this decides whether the role may perform the action (403). It resolves
    the session itself too, so it is safe to use on its own.
    """
    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            staff = getattr(g, "staff", None) or current_staff()
            if staff is None:
                return json_error("Staff login required.", 401)
            g.staff = staff
            granted = permissions_for(staff["role"])
            if any(permission not in granted for permission in required):
                return json_error(
                    "Your role does not allow this action.", 403,
                    required=list(required))
            return view(*args, **kwargs)
        return wrapper
    return decorator


def issue_staff_session(staff_id: int) -> str:
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    db.get_db().execute(
        """INSERT INTO staff_sessions(token, staff_id, created_at, expires_at)
           VALUES(?,?,?,?)""",
        (token, staff_id, now.replace(microsecond=0).isoformat(),
         (now + timedelta(hours=SESSION_TTL_HOURS)).replace(microsecond=0).isoformat()),
    )
    db.get_db().commit()
    return token


def staff_public(row) -> dict:
    """Staff fields for the client. Permissions drive which nav items show;
    the server enforces them independently on every admin route."""
    return {"id": row["id"], "name": row["name"],
            "email": row["email"], "role": row["role"],
            "role_key": canonical_role(row["role"]),
            "permissions": sorted(permissions_for(row["role"]))}


# ---------------------------------------------------------------- pages
@app.get("/")
def index():
    return render_template(
        "index.html",
        google_client_id=GOOGLE_CLIENT_ID,
        posthog_api_key=POSTHOG_API_KEY,
        posthog_host=POSTHOG_HOST,
    )


@app.get("/admin")
def admin_page():
    """Staff exam admin — login + CRUD UI (separate page, separate token)."""
    return render_template("admin.html")


@app.get("/api/health")
def health():
    return jsonify({"ok": True, "service": "ditc", "time": db.now_iso()})


# ---------------------------------------------------------------- auth
@app.post("/api/auth/signup")
def signup():
    """Create a student account. This is the endpoint the portal calls."""
    data = body()

    first = (data.get("first_name") or "").strip()
    last = (data.get("last_name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    student_id = (data.get("student_id") or "").strip().upper()
    programme = (data.get("programme") or "").strip()
    password = data.get("password") or ""
    confirm = data.get("confirm_password") or ""
    phone = (data.get("phone") or "").strip()

    missing = [label for label, value in [
        ("first name", first), ("last name", last), ("email", email),
        ("student ID", student_id), ("programme", programme), ("password", password),
    ] if not value]
    if missing:
        return json_error("Please fill in: " + ", ".join(missing) + ".")

    if not EMAIL_RE.match(email):
        return json_error("Please enter a valid email address.")
    if len(password) < 6:
        return json_error("Password must be at least 6 characters.")
    if password != confirm:
        return json_error("Passwords do not match.")
    if programme not in PROGRAMMES:
        return json_error("Please choose a valid programme.")
    if len(student_id) > 20:
        return json_error("Student ID must be 20 characters or fewer.")

    database = db.get_db()

    if database.execute(
        "SELECT 1 FROM students WHERE student_id = ?", (student_id,)
    ).fetchone():
        return json_error("That Student ID is already registered.", 409)
    if database.execute(
        "SELECT 1 FROM students WHERE email = ?", (email,)
    ).fetchone():
        return json_error("An account with that email already exists.", 409)

    salt, pw_hash = db.hash_password(password)
    today = datetime.now(timezone.utc).date().isoformat()

    try:
        database.execute(
            """INSERT INTO students
               (student_id, first_name, last_name, email, phone, programme,
                level, status, enrollment_date, password_hash, salt, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (student_id, first, last, email, phone, programme,
             "Year 1", "Active", today, pw_hash, salt, db.now_iso()),
        )
        database.execute(
            """INSERT INTO academic_history(student_id, event_date, title, description)
               VALUES(?,?,?,?)""",
            (student_id, today, "Account Created",
             "Your student account has been created successfully."),
        )
        database.commit()
    except Exception:
        database.rollback()
        return json_error("Could not create the account. Please try again.", 500)

    token = issue_session(student_id)
    student = database.execute(
        "SELECT * FROM students WHERE student_id = ?", (student_id,)
    ).fetchone()
    return jsonify({"ok": True, "token": token, "student": student_public(student)}), 201


# ---------------------------------------------------------------- one-time codes
def email_delivery_configured() -> bool:
    return bool(SMTP_HOST and SMTP_USER and SMTP_PASSWORD)


def sms_delivery_configured() -> bool:
    return bool(TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN and TWILIO_FROM_NUMBER)


def digits_only(value: str) -> str:
    return re.sub(r"\D", "", value or "")


def looks_like_phone(value: str) -> bool:
    return bool(PHONE_RE.match((value or "").strip()))


def send_otp_email(destination: str, code: str) -> tuple[bool, str | None]:
    """Email the code over SMTP. Returns (sent, error)."""
    if not email_delivery_configured():
        return False, "email delivery is not configured"
    message = EmailMessage()
    message["Subject"] = "Your DITC sign-in code"
    message["From"] = SMTP_FROM
    message["To"] = destination
    message.set_content(
        f"Your Dominion Impact Training College verification code is {code}.\n\n"
        f"It expires in {OTP_TTL_MINUTES} minutes. If you did not try to sign in, "
        "you can ignore this message."
    )
    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:
            if SMTP_USE_TLS:
                server.starttls(context=ssl.create_default_context())
            server.login(SMTP_USER, SMTP_PASSWORD)
            server.send_message(message)
        return True, None
    except Exception as exc:  # never surface SMTP internals to the browser
        app.logger.warning("OTP email to %s failed: %s", destination, exc)
        return False, "email delivery failed"


def send_otp_sms(destination: str, code: str) -> tuple[bool, str | None]:
    """Text the code through Twilio's REST API. Returns (sent, error)."""
    if not sms_delivery_configured():
        return False, "SMS delivery is not configured"
    url = ("https://api.twilio.com/2010-04-01/Accounts/"
           f"{TWILIO_ACCOUNT_SID}/Messages.json")
    payload = urllib.parse.urlencode({
        "To": destination,
        "From": TWILIO_FROM_NUMBER,
        "Body": (f"Your DITC verification code is {code}. "
                 f"It expires in {OTP_TTL_MINUTES} minutes."),
    }).encode()
    request_ = urllib.request.Request(url, data=payload, method="POST")
    credentials = base64.b64encode(
        f"{TWILIO_ACCOUNT_SID}:{TWILIO_AUTH_TOKEN}".encode()
    ).decode()
    request_.add_header("Authorization", "Basic " + credentials)
    request_.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(request_, timeout=15):
            return True, None
    except Exception as exc:
        app.logger.warning("OTP SMS to %s failed: %s", destination, exc)
        return False, "SMS delivery failed"


def deliver_otp(channel: str, destination: str, code: str) -> tuple[bool, str | None]:
    if channel == "sms":
        return send_otp_sms(destination, code)
    return send_otp_email(destination, code)


def mask_destination(destination: str, channel: str) -> str:
    """Show enough of the address for the student to recognise it, no more."""
    if channel == "email":
        name, _, domain = destination.partition("@")
        if len(name) <= 2:
            return name[:1] + "***@" + domain
        return name[0] + "***" + name[-1] + "@" + domain
    digits = digits_only(destination)
    prefix = "+" if destination.strip().startswith("+") else ""
    return prefix + "***" + digits[-4:]


def find_student(identifier: str):
    """Resolve a Student ID, email address or phone number to a student row."""
    identifier = (identifier or "").strip()
    if not identifier:
        return None
    database = db.get_db()
    row = database.execute(
        "SELECT * FROM students WHERE student_id = ?", (identifier.upper(),)
    ).fetchone()
    if row is not None:
        return row
    row = database.execute(
        "SELECT * FROM students WHERE lower(email) = ?", (identifier.lower(),)
    ).fetchone()
    if row is not None:
        return row
    # Phone numbers are stored as entered, so compare the last 9 digits —
    # 0712 345 678 and +254712345678 are the same line.
    wanted = digits_only(identifier)
    if looks_like_phone(identifier) and len(wanted) >= 9:
        wanted = wanted[-9:]
        for candidate in database.execute(
            "SELECT * FROM students WHERE phone <> ''"
        ).fetchall():
            if digits_only(candidate["phone"])[-9:] == wanted:
                return candidate
    return None


def otp_destination(row, identifier: str, requested: str) -> tuple[str | None, str | None]:
    """Pick the email address or phone number the code is delivered to."""
    email = (row["email"] or "").strip()
    phone = (row["phone"] or "").strip()
    channel = (requested or "").strip().lower()
    if channel not in ("email", "sms"):
        channel = "sms" if looks_like_phone(identifier) else "email"
    if channel == "sms" and not phone:
        channel = "email"
    if channel == "email" and not email:
        channel = "sms"
    if channel == "sms":
        return ("sms", phone) if phone else (None, None)
    return ("email", email) if email else (None, None)


def create_otp(student_id: str, channel: str, destination: str) -> tuple[int, str]:
    """Store a fresh challenge and return (challenge_id, plain code)."""
    code = f"{secrets.randbelow(1000000):06d}"
    salt, code_hash = db.hash_password(code)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    database = db.get_db()
    # Only one live challenge per account: a new sign-in replaces the old code.
    database.execute("DELETE FROM otp_codes WHERE student_id = ?", (student_id,))
    cursor = database.execute(
        """INSERT INTO otp_codes(student_id, channel, destination, code_hash, salt,
                                 attempts, created_at, expires_at)
           VALUES(?,?,?,?,?,0,?,?)""",
        (student_id, channel, destination, code_hash, salt, now.isoformat(),
         (now + timedelta(minutes=OTP_TTL_MINUTES)).isoformat()),
    )
    database.commit()
    return cursor.lastrowid, code


def otp_payload(challenge: int, channel: str, destination: str, code: str,
                sent: bool, error: str | None) -> dict:
    masked = mask_destination(destination, channel)
    payload = {
        "ok": True,
        "otp_required": True,
        "challenge": challenge,
        "channel": channel,
        "destination": masked,
        "expires_in_minutes": OTP_TTL_MINUTES,
        "message": f"We sent a {OTP_TTL_MINUTES}-minute verification code to {masked}.",
    }
    if not sent:
        # No SMTP/Twilio credentials on this deployment. Hand the code back so the
        # portal still works, and say plainly why. Configuring delivery stops this.
        payload["delivery"] = error
        payload["dev_code"] = code
        payload["message"] = (
            f"{error[:1].upper()}{error[1:]} on this server, so your code is {code}. "
            "Set the email/SMS environment variables to have codes sent instead."
        )
    return payload


@app.post("/api/auth/login")
def login():
    """First sign-in step: check the password, then send a one-time code.

    The identifier may be a Student ID, email address or phone number. A correct
    password never returns a session token — the code must be confirmed at
    /api/auth/verify-otp first.
    """
    data = body()
    identifier = (data.get("identifier") or data.get("student_id")
                  or data.get("email") or data.get("phone") or "").strip()
    password = data.get("password") or ""

    if not identifier or not password:
        return json_error("Please enter your Student ID, email or phone and your password.")

    row = find_student(identifier)
    # Same generic error either way — do not leak which accounts exist.
    if row is None or not db.verify_password(password, row["salt"], row["password_hash"]):
        return json_error("Invalid login details. Check them and try again.", 401)

    channel, destination = otp_destination(row, identifier, data.get("channel"))
    if channel is None:
        return json_error(
            "This account has no email address or phone number to send a code to. "
            "Please contact the college office.", 409)

    challenge, code = create_otp(row["student_id"], channel, destination)
    sent, error = deliver_otp(channel, destination, code)
    return jsonify(otp_payload(challenge, channel, destination, code, sent, error))


@app.post("/api/auth/verify-otp")
def verify_otp():
    """Second sign-in step: exchange a valid code for a session token."""
    data = body()
    code = (data.get("code") or "").strip().replace(" ", "")
    try:
        challenge_id = int(data.get("challenge"))
    except (TypeError, ValueError):
        return json_error("Enter the verification code we sent you.")
    if not code:
        return json_error("Enter the verification code we sent you.")

    database = db.get_db()
    row = database.execute(
        "SELECT * FROM otp_codes WHERE id = ?", (challenge_id,)
    ).fetchone()
    if row is None or row["consumed_at"]:
        return json_error(
            "That verification code has already been used or has expired. "
            "Please sign in again.", 400)
    if row["expires_at"] <= db.now_iso():
        database.execute("DELETE FROM otp_codes WHERE id = ?", (challenge_id,))
        database.commit()
        return json_error("That verification code has expired. Please sign in again.", 400)
    if row["attempts"] >= OTP_MAX_ATTEMPTS:
        return json_error(
            "Too many incorrect codes. Please sign in again to get a new one.", 429)

    if not db.verify_password(code, row["salt"], row["code_hash"]):
        database.execute(
            "UPDATE otp_codes SET attempts = attempts + 1 WHERE id = ?", (challenge_id,))
        database.commit()
        left = OTP_MAX_ATTEMPTS - (row["attempts"] + 1)
        detail = f" {left} attempt(s) left." if left > 0 else " Please sign in again for a new code."
        return json_error("That code is not correct." + detail, 401)

    database.execute(
        "UPDATE otp_codes SET consumed_at = ? WHERE id = ?",
        (db.now_iso(), challenge_id))
    database.execute(
        "DELETE FROM otp_codes WHERE student_id = ? AND id <> ?",
        (row["student_id"], challenge_id))
    database.commit()

    student = database.execute(
        "SELECT * FROM students WHERE student_id = ?", (row["student_id"],)
    ).fetchone()
    token = issue_session(row["student_id"])
    return jsonify({"ok": True, "token": token, "student": student_public(student)})


@app.post("/api/auth/resend-otp")
def resend_otp():
    """Send a fresh code for an existing challenge (30-second cooldown)."""
    data = body()
    try:
        challenge_id = int(data.get("challenge"))
    except (TypeError, ValueError):
        return json_error("Start signing in again to get a new code.")

    database = db.get_db()
    row = database.execute(
        "SELECT * FROM otp_codes WHERE id = ?", (challenge_id,)
    ).fetchone()
    if row is None or row["consumed_at"]:
        return json_error("That sign-in attempt has expired. Please sign in again.", 400)

    created = datetime.fromisoformat(row["created_at"])
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    if (datetime.now(timezone.utc) - created).total_seconds() < OTP_RESEND_SECONDS:
        return json_error("Please wait a few seconds before asking for another code.", 429)

    code = f"{secrets.randbelow(1000000):06d}"
    salt, code_hash = db.hash_password(code)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    database.execute(
        """UPDATE otp_codes SET code_hash = ?, salt = ?, attempts = 0,
                                created_at = ?, expires_at = ? WHERE id = ?""",
        (code_hash, salt, now.isoformat(),
         (now + timedelta(minutes=OTP_TTL_MINUTES)).isoformat(), challenge_id))
    database.commit()

    sent, error = deliver_otp(row["channel"], row["destination"], code)
    return jsonify(otp_payload(challenge_id, row["channel"], row["destination"],
                               code, sent, error))


@app.post("/api/auth/logout")
@require_auth
def logout():
    header = request.headers.get("Authorization", "")
    token = header[7:] if header.startswith("Bearer ") else ""
    database = db.get_db()
    database.execute("DELETE FROM sessions WHERE token = ?", (token,))
    database.commit()
    return jsonify({"ok": True})


@app.get("/api/auth/me")
@require_auth
def me():
    return jsonify({"ok": True, "student": student_public(g.student)})


@app.post("/api/auth/reset-password")
def reset_password():
    """Self-service password reset for students.

    There is no mail service wired into this deployment, so the student
    proves ownership with the two pieces of data they signed up with
    (Student ID + registered email) before choosing a new password.
    Existing sessions for the account are invalidated afterwards.
    """
    data = body()
    student_id = (data.get("student_id") or "").strip().upper()
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""
    confirm = data.get("confirm_password") or ""

    if not student_id or not email or not password:
        return json_error("Please fill in your Student ID, email and a new password.")
    if not EMAIL_RE.match(email):
        return json_error("Please enter a valid email address.")
    if len(password) < 6:
        return json_error("Password must be at least 6 characters.")
    if password != confirm:
        return json_error("Passwords do not match.")

    database = db.get_db()
    row = database.execute(
        "SELECT student_id FROM students WHERE student_id = ? AND email = ?",
        (student_id, email),
    ).fetchone()
    # Generic error — never reveal which half was wrong.
    if row is None:
        return json_error("No account matches that Student ID and email.", 401)

    salt, pw_hash = db.hash_password(password)
    database.execute(
        "UPDATE students SET password_hash = ?, salt = ? WHERE student_id = ?",
        (pw_hash, salt, student_id),
    )
    # A reset means the old password may be compromised — drop all sessions.
    database.execute("DELETE FROM sessions WHERE student_id = ?", (student_id,))
    database.commit()
    return jsonify({"ok": True, "message": "Password updated. Please sign in with your new password."})


# ---------------------------------------------------------------- student data
# ---------------------------------------------------------------- google sign-in
def verify_google_credential(credential: str) -> dict | None:
    """Validate a Google ID token with Google's tokeninfo endpoint.

    Returns the claims dict on success, None when the token is invalid,
    expired, or issued to a different client. Network failures surface as
    None too — fail closed rather than letting an unverified token through.
    """
    url = GOOGLE_TOKENINFO_URL + "?id_token=" + urllib.parse.quote(credential)
    try:
        with urllib.request.urlopen(url, timeout=8) as resp:
            claims = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError, ValueError, TimeoutError):
        return None
    if not isinstance(claims, dict):
        return None
    if claims.get("aud") != GOOGLE_CLIENT_ID:
        return None
    if claims.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        return None
    try:
        if int(claims.get("exp", 0)) < int(datetime.now(timezone.utc).timestamp()):
            return None
    except (TypeError, ValueError):
        return None
    return claims


@app.post("/api/auth/google")
def google_signin():
    """Sign in (or auto-provision) a student from a Google ID token.

    The browser obtains the credential from Google Identity Services and posts
    it here; identity is verified server-side before any session is issued.
    """
    if not GOOGLE_CLIENT_ID:
        return json_error("Google sign-in is not configured on this server.", 503)

    data = body()
    credential = (data.get("credential") or "").strip()
    if not credential:
        return json_error("Missing Google credential.")

    claims = verify_google_credential(credential)
    if claims is None:
        return json_error("Google sign-in failed. Please try again.", 401)

    email = (claims.get("email") or "").strip().lower()
    if not email or claims.get("email_verified") not in (True, "true"):
        return json_error("Your Google account email is not verified.", 401)

    database = db.get_db()
    student = database.execute(
        "SELECT * FROM students WHERE email = ?", (email,)
    ).fetchone()
    created = False

    if student is None:
        # First Google sign-in for this address — provision a local account so
        # the student lands in the dashboard instead of a dead end. The password
        # is a random unreadable value: this account can only be entered via
        # Google (or the reset-password flow) until a password is set.
        name = (claims.get("name") or "").strip()
        parts = name.split() if name else []
        first = (claims.get("given_name") or (parts[0] if parts else "Student")).strip()
        last = (claims.get("family_name") or (parts[1] if len(parts) > 1 else "Google")).strip()
        today = datetime.now(timezone.utc).date().isoformat()

        for _ in range(6):
            candidate = "DIT-G-" + secrets.token_hex(4).upper()
            if not database.execute(
                "SELECT 1 FROM students WHERE student_id = ?", (candidate,)
            ).fetchone():
                break
        else:
            return json_error("Could not create your account. Please try again.", 500)

        salt, pw_hash = db.hash_password(secrets.token_urlsafe(32))
        try:
            database.execute(
                """INSERT INTO students
                   (student_id, first_name, last_name, email, phone, programme,
                    level, status, enrollment_date, password_hash, salt, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (candidate, first[:40], last[:40], email, "", "General",
                 "Year 1", "Active", today, pw_hash, salt, db.now_iso()),
            )
            database.execute(
                """INSERT INTO academic_history(student_id, event_date, title, description)
                   VALUES(?,?,?,?)""",
                (candidate, today, "Account Created",
                 "Your account was created with Google sign-in."),
            )
            database.commit()
        except Exception:
            database.rollback()
            return json_error("Could not create your account. Please try again.", 500)
        created = True
        student = database.execute(
            "SELECT * FROM students WHERE student_id = ?", (candidate,)
        ).fetchone()

    token = issue_session(student["student_id"])
    return jsonify({
        "ok": True,
        "token": token,
        "student": student_public(student),
        "created": created,
    })


@app.get("/api/student/profile")
@require_auth
def profile():
    return jsonify({"ok": True, "student": student_public(g.student)})


@app.get("/api/student/grades")
@require_auth
def grades():
    rows = db.get_db().execute(
        """SELECT course_code, course_name, grade, percentage, status
           FROM grades WHERE student_id = ? ORDER BY course_code""",
        (g.student["student_id"],),
    ).fetchall()
    return jsonify({"ok": True, "grades": [dict(r) for r in rows]})


@app.get("/api/student/history")
@require_auth
def history():
    rows = db.get_db().execute(
        """SELECT event_date, title, description FROM academic_history
           WHERE student_id = ? ORDER BY event_date DESC""",
        (g.student["student_id"],),
    ).fetchall()
    return jsonify({"ok": True, "history": [dict(r) for r in rows]})


# ---------------------------------------------------------------- exams
@app.get("/api/exams")
@require_auth
def exams():
    database = db.get_db()
    rows = database.execute(
        """SELECT id, course_code, title, exam_date, exam_time, duration_min, status
           FROM exams ORDER BY exam_date"""
    ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["question_count"] = database.execute(
            "SELECT COUNT(*) c FROM exam_questions WHERE exam_id = ?", (r["id"],)
        ).fetchone()["c"]
        sub = database.execute(
            """SELECT percentage FROM submissions
               WHERE exam_id = ? AND student_id = ?""",
            (r["id"], g.student["student_id"]),
        ).fetchone()
        if sub:
            item["status"] = "completed"
            item["score"] = sub["percentage"]
        else:
            item["score"] = None
        out.append(item)
    return jsonify({"ok": True, "exams": out})


@app.get("/api/exams/<int:exam_id>/questions")
@require_auth
def exam_questions(exam_id):
    """Questions only. The answer key never leaves the server."""
    rows = db.get_db().execute(
        "SELECT id, question, options FROM exam_questions WHERE exam_id = ? ORDER BY id",
        (exam_id,),
    ).fetchall()
    if not rows:
        return json_error("No questions are available for this exam.", 404)
    import json as _json
    return jsonify({
        "ok": True,
        "questions": [
            {"id": r["id"], "question": r["question"],
             "options": _json.loads(r["options"])}
            for r in rows
        ],
    })


@app.post("/api/exams/<int:exam_id>/submit")
@require_auth
def submit_exam(exam_id):
    """Grade on the server; store one submission per student per exam."""
    import json as _json
    data = body()
    answers = data.get("answers") or {}

    database = db.get_db()
    exam = database.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
    if exam is None:
        return json_error("Exam not found.", 404)

    student_id = g.student["student_id"]
    if database.execute(
        "SELECT 1 FROM submissions WHERE exam_id = ? AND student_id = ?",
        (exam_id, student_id),
    ).fetchone():
        return json_error("You have already submitted this exam.", 409)

    questions = database.execute(
        "SELECT id, correct_index FROM exam_questions WHERE exam_id = ? ORDER BY id",
        (exam_id,),
    ).fetchall()
    if not questions:
        return json_error("This exam has no questions.", 404)

    correct = 0
    for q in questions:
        chosen = answers.get(str(q["id"]))
        # answers arrive as ints or numeric strings from the form
        try:
            chosen = int(chosen)
        except (TypeError, ValueError):
            chosen = -1
        if chosen == q["correct_index"]:
            correct += 1

    total = len(questions)
    percentage = round(correct / total * 100)

    database.execute(
        """INSERT INTO submissions(exam_id, student_id, score, total, percentage, submitted_at)
           VALUES(?,?,?,?,?,?)""",
        (exam_id, student_id, correct, total, percentage, db.now_iso()),
    )
    database.execute(
        """INSERT INTO academic_history(student_id, event_date, title, description)
           VALUES(?,?,?,?)""",
        (student_id, datetime.now(timezone.utc).date().isoformat(),
         f'Exam Completed: {exam["title"]}',
         f"Scored {percentage}% ({correct}/{total} correct)."),
    )
    database.commit()

    return jsonify({
        "ok": True, "score": correct, "total": total, "percentage": percentage,
        "passed": percentage >= 70,
    })


# ---------------------------------------------------------------- admin: staff auth
@app.post("/api/admin/login")
def admin_login():
    """Staff sign-in. Accounts are created only via create_admin.py."""
    data = body()
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""
    if not email or not password:
        return json_error("Please enter your email and password.")
    row = db.get_db().execute(
        "SELECT * FROM staff WHERE email = ?", (email,)
    ).fetchone()
    # Same generic error either way — do not leak which emails exist.
    if row is None or not db.verify_password(password, row["salt"], row["password_hash"]):
        return json_error("Invalid email or password.", 401)
    token = issue_staff_session(row["id"])
    return jsonify({"ok": True, "token": token, "staff": staff_public(row)})


@app.post("/api/admin/reset-password")
def admin_reset_password():
    """Staff password reset — same knowledge-based flow as students.

    Staff accounts have no public signup, so identity is email + the full
    name on the account. Existing staff sessions are invalidated.
    """
    data = body()
    email = (data.get("email") or "").strip().lower()
    name = (data.get("name") or "").strip()
    password = data.get("password") or ""
    confirm = data.get("confirm_password") or ""

    if not email or not name or not password:
        return json_error("Please fill in your email, name and a new password.")
    if len(password) < 6:
        return json_error("Password must be at least 6 characters.")
    if password != confirm:
        return json_error("Passwords do not match.")

    database = db.get_db()
    row = database.execute(
        "SELECT id FROM staff WHERE email = ? AND lower(name) = lower(?)",
        (email, name),
    ).fetchone()
    if row is None:
        return json_error("No staff account matches that email and name.", 401)

    salt, pw_hash = db.hash_password(password)
    database.execute(
        "UPDATE staff SET password_hash = ?, salt = ? WHERE id = ?",
        (pw_hash, salt, row["id"]),
    )
    database.execute("DELETE FROM staff_sessions WHERE staff_id = ?", (row["id"],))
    database.commit()
    return jsonify({"ok": True, "message": "Password updated. Please sign in with your new password."})


@app.post("/api/admin/logout")
@require_staff
def admin_logout():
    header = request.headers.get("Authorization", "")
    token = header[7:] if header.startswith("Bearer ") else ""
    database = db.get_db()
    database.execute("DELETE FROM staff_sessions WHERE token = ?", (token,))
    database.commit()
    return jsonify({"ok": True})


@app.get("/api/admin/me")
@require_staff
def admin_me():
    return jsonify({"ok": True, "staff": staff_public(g.staff)})


# ---------------------------------------------------------------- staff dashboard
@app.get("/api/admin/dashboard")
@require_staff
def admin_dashboard():
    """One call that powers the staff portal overview.

    Staff-only aggregate figures: students, exams, results and the inbox of
    public forms (applications, bookings, enquiries), plus a recent-activity
    feed. The answer key is not part of this payload.
    """
    database = db.get_db()
    month = db.now_iso()[:7]
    today = datetime.now(timezone.utc).date().isoformat()

    def scalar(sql, params=()):
        row = database.execute(sql, params).fetchone()
        return (row[0] if row is not None else 0) or 0

    # --- students
    students_total = scalar("SELECT COUNT(*) FROM students")
    students_active = scalar("SELECT COUNT(*) FROM students WHERE status = 'Active'")
    students_new = scalar(
        "SELECT COUNT(*) FROM students WHERE substr(created_at, 1, 7) = ?", (month,))
    by_programme = [dict(r) for r in database.execute(
        """SELECT programme, COUNT(*) AS count FROM students
           GROUP BY programme ORDER BY count DESC, programme"""
    ).fetchall()]

    # --- exams
    exams = [dict(r) for r in database.execute(
        """SELECT e.id, e.course_code, e.title, e.exam_date, e.exam_time, e.status,
                  (SELECT COUNT(*) FROM exam_questions q WHERE q.exam_id = e.id) AS question_count
           FROM exams e ORDER BY e.exam_date, e.id"""
    ).fetchall()]
    exam_counts = {"total": len(exams), "available": 0, "scheduled": 0, "completed": 0}
    for exam in exams:
        exam_counts[exam["status"]] = exam_counts.get(exam["status"], 0) + 1
    exam_counts["questions"] = scalar("SELECT COUNT(*) FROM exam_questions")
    upcoming_exams = [
        {key: exam[key] for key in ("id", "course_code", "title", "exam_date",
                                    "exam_time", "status", "question_count")}
        for exam in exams
        if exam["exam_date"] >= today and exam["status"] != "completed"
    ][:5]

    # --- results
    submissions = scalar("SELECT COUNT(*) FROM submissions")
    average = database.execute("SELECT AVG(percentage) FROM submissions").fetchone()[0]
    passed = scalar("SELECT COUNT(*) FROM submissions WHERE percentage >= 70")
    buckets = database.execute(
        """SELECT
             COALESCE(SUM(CASE WHEN percentage < 50 THEN 1 ELSE 0 END), 0) AS low,
             COALESCE(SUM(CASE WHEN percentage >= 50 AND percentage < 70 THEN 1 ELSE 0 END), 0) AS mid,
             COALESCE(SUM(CASE WHEN percentage >= 70 AND percentage < 85 THEN 1 ELSE 0 END), 0) AS good,
             COALESCE(SUM(CASE WHEN percentage >= 85 THEN 1 ELSE 0 END), 0) AS high
           FROM submissions"""
    ).fetchone()
    recent = [dict(r) for r in database.execute(
        """SELECT s.student_id, s.score, s.total, s.percentage, s.submitted_at,
                  st.first_name, st.last_name,
                  e.title AS exam_title, e.course_code
           FROM submissions s
           JOIN students st ON st.student_id = s.student_id
           JOIN exams e ON e.id = s.exam_id
           ORDER BY s.submitted_at DESC, s.id DESC LIMIT 8"""
    ).fetchall()]
    for row in recent:
        row["student_name"] = f'{row["first_name"]} {row["last_name"]}'

    # --- content
    news_published = scalar("SELECT COUNT(*) FROM news WHERE status = 'published'")
    news_draft = scalar("SELECT COUNT(*) FROM news WHERE status = 'draft'")
    events_published = scalar("SELECT COUNT(*) FROM events WHERE status = 'published'")

    # --- inbox (public forms)
    applications = scalar("SELECT COUNT(*) FROM applications")
    applications_month = scalar(
        "SELECT COUNT(*) FROM applications WHERE substr(submitted_at, 1, 7) = ?", (month,))
    bookings = scalar("SELECT COUNT(*) FROM bookings")
    seats = scalar("SELECT SUM(seats) FROM bookings")
    messages = scalar("SELECT COUNT(*) FROM contact_messages")
    messages_month = scalar(
        "SELECT COUNT(*) FROM contact_messages WHERE substr(created_at, 1, 7) = ?", (month,))

    activity = []
    for row in database.execute(
        """SELECT first_name, last_name, email, programme, submitted_at
           FROM applications ORDER BY submitted_at DESC, id DESC LIMIT 5"""
    ).fetchall():
        activity.append({
            "kind": "application",
            "title": f'Application — {row["first_name"]} {row["last_name"]}',
            "detail": f'{row["programme"]} · {row["email"]}',
            "at": row["submitted_at"],
        })
    for row in database.execute(
        """SELECT first_name, last_name, event_name, seats, booked_at
           FROM bookings ORDER BY booked_at DESC, id DESC LIMIT 5"""
    ).fetchall():
        activity.append({
            "kind": "booking",
            "title": f'Event booking — {row["first_name"]} {row["last_name"]}',
            "detail": f'{row["event_name"]} · {row["seats"]} seat(s)',
            "at": row["booked_at"],
        })
    for row in database.execute(
        """SELECT first_name, last_name, student_id, programme, created_at
           FROM students ORDER BY created_at DESC LIMIT 5"""
    ).fetchall():
        activity.append({
            "kind": "student",
            "title": f'New student — {row["first_name"]} {row["last_name"]}',
            "detail": f'{row["student_id"]} · {row["programme"]}',
            "at": row["created_at"],
        })
    for row in database.execute(
        """SELECT name, programme, message, created_at
           FROM contact_messages ORDER BY created_at DESC, id DESC LIMIT 5"""
    ).fetchall():
        preview = (row["message"] or "").strip()
        if len(preview) > 90:
            preview = preview[:87].rstrip() + "…"
        activity.append({
            "kind": "enquiry",
            "title": f'Enquiry — {row["name"]}',
            "detail": (row["programme"] + " · " if row["programme"] else "") + preview,
            "at": row["created_at"],
        })
    activity.sort(key=lambda item: str(item["at"]), reverse=True)

    return jsonify({
        "ok": True,
        "students": {
            "total": students_total,
            "active": students_active,
            "new_this_month": students_new,
            "by_programme": by_programme,
        },
        "exams": {**exam_counts, "upcoming": upcoming_exams},
        "results": {
            "submissions": submissions,
            "average": None if average is None else round(average),
            "passed": passed,
            "pass_rate": None if not submissions else round(passed / submissions * 100),
            "distribution": [
                {"label": "0–49%", "count": buckets["low"]},
                {"label": "50–69%", "count": buckets["mid"]},
                {"label": "70–84%", "count": buckets["good"]},
                {"label": "85–100%", "count": buckets["high"]},
            ],
            "recent": recent,
        },
        "content": {
            "news_published": news_published,
            "news_draft": news_draft,
            "events_published": events_published,
            "events_upcoming": scalar(
                "SELECT COUNT(*) FROM events WHERE event_date >= ? AND status = 'published'",
                (today,)),
        },
        "inbox": {
            "applications": applications,
            "applications_this_month": applications_month,
            "bookings": bookings,
            "seats": seats,
            "messages": messages,
            "messages_this_month": messages_month,
        },
        "activity": activity[:8],
    })


# ---------------------------------------------------------------- admin: courses
COURSE_STATUSES = {"active", "archived"}


def parse_course_fields(data, *, partial=False):
    """Validate a course payload. Returns (fields, error_message)."""
    fields = {}

    if "code" in data or not partial:
        code = str(data.get("code") or "").strip().upper()
        if not code:
            return {}, "Please enter a course code."
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9\- ]{1,19}", code):
            return {}, "Course code must be 2-20 letters, digits or hyphens."
        fields["code"] = code

    if "title" in data or not partial:
        title = str(data.get("title") or "").strip()
        if not title:
            return {}, "Please enter the course title."
        if len(title) > 160:
            return {}, "Course title must be 160 characters or fewer."
        fields["title"] = title

    for key, limit in (("programme", 60), ("level", 40), ("semester", 60)):
        if key in data or not partial:
            value = str(data.get(key) or "").strip()
            if len(value) > limit:
                return {}, f"Course {key} must be {limit} characters or fewer."
            fields[key] = value

    if "lecturer_id" in data or not partial:
        raw = data.get("lecturer_id")
        if raw in (None, "", 0, "0"):
            fields["lecturer_id"] = None
        else:
            try:
                lecturer_id = int(raw)
            except (TypeError, ValueError):
                return {}, "Please pick a lecturer from the staff list."
            if db.get_db().execute(
                "SELECT 1 FROM staff WHERE id = ?", (lecturer_id,)
            ).fetchone() is None:
                return {}, "That staff member no longer exists."
            fields["lecturer_id"] = lecturer_id

    if "credit_hours" in data or not partial:
        raw = data.get("credit_hours")
        if raw in (None, ""):
            fields["credit_hours"] = 0
        else:
            try:
                credits = int(raw)
            except (TypeError, ValueError):
                return {}, "Credit hours must be a whole number."
            if not 0 <= credits <= 60:
                return {}, "Credit hours must be between 0 and 60."
            fields["credit_hours"] = credits

    if "status" in data or not partial:
        status = str(data.get("status") or "active").strip().lower()
        if status not in COURSE_STATUSES:
            return {}, "Status must be 'active' or 'archived'."
        fields["status"] = status

    return fields, None


COURSE_SELECT = """
    SELECT c.*, s.name AS lecturer_name
    FROM courses c LEFT JOIN staff s ON s.id = c.lecturer_id
"""


@app.get("/api/admin/courses")
@require_staff
@require_permission("courses:view")
def admin_list_courses():
    """Course/unit register, plus staff for the lecturer picker."""
    database = db.get_db()
    rows = database.execute(COURSE_SELECT + " ORDER BY c.code").fetchall()
    lecturers = database.execute(
        "SELECT id, name, role FROM staff ORDER BY name"
    ).fetchall()
    return jsonify({
        "ok": True,
        "courses": [dict(r) for r in rows],
        "lecturers": [dict(r) for r in lecturers],
    })


@app.post("/api/admin/courses")
@require_staff
@require_permission("courses:manage")
def admin_create_course():
    fields, err = parse_course_fields(body())
    if err:
        return json_error(err)
    database = db.get_db()
    try:
        cur = database.execute(
            """INSERT INTO courses(code, title, programme, level, semester,
                                   lecturer_id, credit_hours, status, created_at)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (fields["code"], fields["title"], fields["programme"],
             fields["level"], fields["semester"], fields["lecturer_id"],
             fields["credit_hours"], fields["status"], db.now_iso()),
        )
        database.commit()
    except sqlite3.IntegrityError:
        database.rollback()
        return json_error("A course with that code already exists.", 409)
    except Exception:
        database.rollback()
        return json_error("Could not save the course. Please try again.", 500)
    row = database.execute(
        COURSE_SELECT + " WHERE c.id = ?", (cur.lastrowid,)
    ).fetchone()
    return jsonify({"ok": True, "course": dict(row)}), 201


@app.put("/api/admin/courses/<int:course_id>")
@require_staff
@require_permission("courses:manage")
def admin_update_course(course_id):
    database = db.get_db()
    if database.execute(
        "SELECT 1 FROM courses WHERE id = ?", (course_id,)
    ).fetchone() is None:
        return json_error("Course not found.", 404)
    fields, err = parse_course_fields(body(), partial=True)
    if err:
        return json_error(err)
    if not fields:
        return json_error("No changes were provided.")
    # keys come from parse_course_fields' whitelist, never from client input.
    assignments = ", ".join(f"{key} = ?" for key in fields)
    try:
        database.execute(
            f"UPDATE courses SET {assignments} WHERE id = ?",
            (*fields.values(), course_id),
        )
        database.commit()
    except sqlite3.IntegrityError:
        database.rollback()
        return json_error("Another course already uses that code.", 409)
    row = database.execute(
        COURSE_SELECT + " WHERE c.id = ?", (course_id,)
    ).fetchone()
    return jsonify({"ok": True, "course": dict(row)})


@app.delete("/api/admin/courses/<int:course_id>")
@require_staff
@require_permission("courses:manage")
def admin_delete_course(course_id):
    """Delete an unused course. In-use courses are archived instead."""
    database = db.get_db()
    if database.execute(
        "SELECT 1 FROM courses WHERE id = ?", (course_id,)
    ).fetchone() is None:
        return json_error("Course not found.", 404)
    used = database.execute(
        """SELECT (SELECT COUNT(*) FROM grades WHERE course_id = ?) +
                  (SELECT COUNT(*) FROM attendance WHERE course_id = ?) +
                  (SELECT COUNT(*) FROM exams WHERE course_id = ?) +
                  (SELECT COUNT(*) FROM timetable_slots WHERE course_id = ?) AS used""",
        (course_id, course_id, course_id, course_id),
    ).fetchone()["used"]
    if used:
        return json_error(
            "This course still has marks, attendance, exams or timetable "
            "classes attached. "
            "Archive it instead of deleting it.", 409)
    database.execute("DELETE FROM courses WHERE id = ?", (course_id,))
    database.commit()
    return jsonify({"ok": True})


# ------------------------------------------- admin: halls & class timetable
DAYS_OF_WEEK = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
                "Saturday", "Sunday")
CLOCK_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def clock_minutes(value):
    """'9:30' / '09:30' -> minutes past midnight; None if not a 24-hour time."""
    match = CLOCK_RE.fullmatch(str(value or "").strip())
    if not match:
        return None
    return int(match.group(1)) * 60 + int(match.group(2))


def clock_text(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def exam_minutes(value):
    """Parse the exams table's '09:00 AM' style start time (None if unknown)."""
    match = re.fullmatch(r"(\d{1,2}):(\d{2})\s*([AaPp][Mm])?",
                         str(value or "").strip())
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if minute > 59:
        return None
    suffix = (match.group(3) or "").lower()
    if suffix:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if suffix == "pm" else 0)
    elif hour > 23:
        return None
    return hour * 60 + minute


def parse_hall_fields(data):
    """Validate a lecture hall. Returns (fields, error)."""
    name = str(data.get("name") or "").strip()
    if not name:
        return {}, "Give the hall a name."
    if len(name) > 80:
        return {}, "Hall name must be 80 characters or fewer."
    location = str(data.get("location") or "").strip()
    if len(location) > 80:
        return {}, "Location must be 80 characters or fewer."
    try:
        capacity = int(data.get("capacity") or 0)
    except (TypeError, ValueError):
        return {}, "Capacity must be a whole number."
    if not 0 <= capacity <= 10000:
        return {}, "Capacity must be between 0 and 10,000."
    return {"name": name, "location": location, "capacity": capacity}, None


def parse_hall_id(database, data):
    """Optional hall reference. Returns (hall_id, error); None means unallocated."""
    raw = data.get("hall_id")
    if raw in (None, "", 0, "0"):
        return None, None
    try:
        hall_id = int(raw)
    except (TypeError, ValueError):
        return None, "Pick a lecture hall from the list."
    if database.execute("SELECT 1 FROM halls WHERE id = ?",
                        (hall_id,)).fetchone() is None:
        return None, "That lecture hall no longer exists."
    return hall_id, None


def parse_slot_fields(data):
    """Validate one weekly class. Returns (fields, error)."""
    database = db.get_db()
    try:
        course_id = int(data.get("course_id"))
    except (TypeError, ValueError):
        return {}, "Pick a course for the class."
    if database.execute("SELECT 1 FROM courses WHERE id = ?",
                        (course_id,)).fetchone() is None:
        return {}, "That course no longer exists."
    hall_id, err = parse_hall_id(database, data)
    if err:
        return {}, err

    day = " ".join(str(data.get("day_of_week") or "").split()).capitalize()
    if day not in DAYS_OF_WEEK:
        return {}, "Day must be one of: " + ", ".join(DAYS_OF_WEEK) + "."
    start = clock_minutes(data.get("start_time"))
    end = clock_minutes(data.get("end_time"))
    if start is None or end is None:
        return {}, "Start and end times must be HH:MM (24-hour)."
    if end <= start:
        return {}, "The class must end after it starts."
    semester = str(data.get("semester") or "").strip()
    if len(semester) > 60:
        return {}, "Semester must be 60 characters or fewer."
    return {"course_id": course_id, "hall_id": hall_id,
            "day_of_week": day, "start_time": clock_text(start),
            "end_time": clock_text(end), "semester": semester}, None


def slot_clash(database, fields):
    """A hall and a course each host one class at a time."""
    rows = database.execute(
        """SELECT t.course_id, t.hall_id, c.code AS course_code
           FROM timetable_slots t JOIN courses c ON c.id = t.course_id
           WHERE t.day_of_week = ? AND t.start_time < ? AND t.end_time > ?""",
        (fields["day_of_week"], fields["end_time"], fields["start_time"]),
    ).fetchall()
    for row in rows:
        if fields["hall_id"] and row["hall_id"] == fields["hall_id"]:
            return f"{row['course_code']} already uses that hall in this slot."
        if row["course_id"] == fields["course_id"]:
            return f"{row['course_code']} already has a class in this slot."
    return None


TIMETABLE_SELECT = """
    SELECT t.*, c.code AS course_code, c.title AS course_title,
           h.name AS hall_name
    FROM timetable_slots t
    JOIN courses c ON c.id = t.course_id
    LEFT JOIN halls h ON h.id = t.hall_id
"""


def slots_monday_first(rows):
    """Order slots Monday-first rather than alphabetically by day name."""
    def key(row):
        day = row["day_of_week"]
        index = DAYS_OF_WEEK.index(day) if day in DAYS_OF_WEEK else len(DAYS_OF_WEEK)
        return (index, row["start_time"])
    return sorted(rows, key=key)


@app.get("/api/admin/timetable")
@require_staff
@require_permission("timetable:view")
def admin_list_timetable():
    """Class schedule, with courses and halls for the pickers."""
    database = db.get_db()
    slots = slots_monday_first(database.execute(TIMETABLE_SELECT).fetchall())
    courses = database.execute(
        "SELECT id, code, title FROM courses ORDER BY code").fetchall()
    halls = database.execute("SELECT * FROM halls ORDER BY name").fetchall()
    return jsonify({
        "ok": True,
        "slots": [dict(r) for r in slots],
        "courses": [dict(r) for r in courses],
        "halls": [dict(r) for r in halls],
    })


@app.post("/api/admin/halls")
@require_staff
@require_permission("timetable:manage")
def admin_create_hall():
    fields, err = parse_hall_fields(body())
    if err:
        return json_error(err)
    database = db.get_db()
    try:
        cur = database.execute(
            """INSERT INTO halls(name, location, capacity, created_at)
               VALUES(?,?,?,?)""",
            (fields["name"], fields["location"], fields["capacity"],
             db.now_iso()),
        )
        database.commit()
    except sqlite3.IntegrityError:
        database.rollback()
        return json_error("A hall with that name already exists.", 409)
    row = database.execute("SELECT * FROM halls WHERE id = ?",
                           (cur.lastrowid,)).fetchone()
    return jsonify({"ok": True, "hall": dict(row)}), 201


@app.delete("/api/admin/halls/<int:hall_id>")
@require_staff
@require_permission("timetable:manage")
def admin_delete_hall(hall_id):
    """Delete a hall nothing is using yet."""
    database = db.get_db()
    if database.execute("SELECT 1 FROM halls WHERE id = ?",
                        (hall_id,)).fetchone() is None:
        return json_error("Lecture hall not found.", 404)
    used = database.execute(
        """SELECT (SELECT COUNT(*) FROM timetable_slots WHERE hall_id = ?) +
                  (SELECT COUNT(*) FROM invigilations WHERE hall_id = ?) AS used""",
        (hall_id, hall_id),
    ).fetchone()["used"]
    if used:
        return json_error(
            "This hall is still on the timetable or an invigilation roster.", 409)
    database.execute("DELETE FROM halls WHERE id = ?", (hall_id,))
    database.commit()
    return jsonify({"ok": True})


@app.post("/api/admin/timetable")
@require_staff
@require_permission("timetable:manage")
def admin_create_slot():
    fields, err = parse_slot_fields(body())
    if err:
        return json_error(err)
    database = db.get_db()
    clash = slot_clash(database, fields)
    if clash:
        return json_error(clash, 409)
    cur = database.execute(
        """INSERT INTO timetable_slots(course_id, hall_id, day_of_week,
                                        start_time, end_time, semester,
                                        created_at)
           VALUES(?,?,?,?,?,?,?)""",
        (fields["course_id"], fields["hall_id"], fields["day_of_week"],
         fields["start_time"], fields["end_time"], fields["semester"],
         db.now_iso()),
    )
    database.commit()
    row = database.execute(TIMETABLE_SELECT + " WHERE t.id = ?",
                           (cur.lastrowid,)).fetchone()
    return jsonify({"ok": True, "slot": dict(row)}), 201


@app.delete("/api/admin/timetable/<int:slot_id>")
@require_staff
@require_permission("timetable:manage")
def admin_delete_slot(slot_id):
    database = db.get_db()
    if database.execute("SELECT 1 FROM timetable_slots WHERE id = ?",
                        (slot_id,)).fetchone() is None:
        return json_error("Class not found.", 404)
    database.execute("DELETE FROM timetable_slots WHERE id = ?", (slot_id,))
    database.commit()
    return jsonify({"ok": True})


# ----------------------------------------------- admin: exam invigilation
INVIGILATION_SELECT = """
    SELECT i.*, e.title AS exam_title, e.course_code, e.exam_date,
           e.exam_time, e.duration_min, s.name AS staff_name,
           s.role AS staff_role, h.name AS hall_name
    FROM invigilations i
    JOIN exams e ON e.id = i.exam_id
    JOIN staff s ON s.id = i.staff_id
    LEFT JOIN halls h ON h.id = i.hall_id
"""


@app.get("/api/admin/invigilation")
@require_staff
@require_permission("invigilation:view")
def admin_list_invigilation():
    """Invigilation roster, with exams, staff and halls for the pickers."""
    database = db.get_db()
    assignments = database.execute(
        INVIGILATION_SELECT + " ORDER BY e.exam_date, e.exam_time, s.name"
    ).fetchall()
    exams = database.execute(
        """SELECT id, course_code, title, exam_date, exam_time, duration_min
           FROM exams ORDER BY exam_date, exam_time""").fetchall()
    staff_rows = database.execute(
        "SELECT id, name, role FROM staff ORDER BY name").fetchall()
    halls = database.execute("SELECT * FROM halls ORDER BY name").fetchall()
    return jsonify({
        "ok": True,
        "assignments": [dict(r) for r in assignments],
        "exams": [dict(r) for r in exams],
        "staff": [dict(r) for r in staff_rows],
        "halls": [dict(r) for r in halls],
    })


@app.post("/api/admin/invigilation")
@require_staff
@require_permission("invigilation:manage")
def admin_create_invigilation():
    data = body()
    database = db.get_db()
    try:
        exam_id = int(data.get("exam_id"))
    except (TypeError, ValueError):
        return json_error("Pick an examination to invigilate.")
    exam = database.execute("SELECT * FROM exams WHERE id = ?",
                            (exam_id,)).fetchone()
    if exam is None:
        return json_error("That examination no longer exists.")
    try:
        staff_id = int(data.get("staff_id"))
    except (TypeError, ValueError):
        return json_error("Pick an invigilator from the staff list.")
    if database.execute("SELECT 1 FROM staff WHERE id = ?",
                        (staff_id,)).fetchone() is None:
        return json_error("That staff member no longer exists.")

    hall_id, err = parse_hall_id(database, data)
    if err:
        return json_error(err)

    if database.execute(
        "SELECT 1 FROM invigilations WHERE exam_id = ? AND staff_id = ?",
        (exam_id, staff_id),
    ).fetchone():
        return json_error("That staff member is already on this examination.", 409)

    start = exam_minutes(exam["exam_time"])
    if start is not None:
        end = start + int(exam["duration_min"] or 0)
        for row in database.execute(
            """SELECT i.hall_id, i.staff_id, e.title, e.exam_time,
                      e.duration_min
               FROM invigilations i JOIN exams e ON e.id = i.exam_id
               WHERE e.exam_date = ? AND i.exam_id <> ?""",
            (exam["exam_date"], exam_id),
        ).fetchall():
            other = exam_minutes(row["exam_time"])
            if other is None:
                continue
            other_end = other + int(row["duration_min"] or 0)
            if not (start < other_end and other < end):
                continue
            if row["staff_id"] == staff_id:
                return json_error(
                    f"That invigilator is already on duty for {row['title']} "
                    "at that time.", 409)
            if hall_id and row["hall_id"] == hall_id:
                return json_error(
                    f"That hall is already invigilated for {row['title']} "
                    "at that time.", 409)

    cur = database.execute(
        """INSERT INTO invigilations(exam_id, staff_id, hall_id, created_at)
           VALUES(?,?,?,?)""",
        (exam_id, staff_id, hall_id, db.now_iso()),
    )
    database.commit()
    row = database.execute(INVIGILATION_SELECT + " WHERE i.id = ?",
                           (cur.lastrowid,)).fetchone()
    return jsonify({"ok": True, "invigilation": dict(row)}), 201


@app.delete("/api/admin/invigilation/<int:invigilation_id>")
@require_staff
@require_permission("invigilation:manage")
def admin_delete_invigilation(invigilation_id):
    database = db.get_db()
    if database.execute("SELECT 1 FROM invigilations WHERE id = ?",
                        (invigilation_id,)).fetchone() is None:
        return json_error("Invigilation assignment not found.", 404)
    database.execute("DELETE FROM invigilations WHERE id = ?",
                     (invigilation_id,))
    database.commit()
    return jsonify({"ok": True})


# ---------------------------------------------------------------- admin: exams
def parse_exam_fields(data, *, partial=False):
    """Validate exam payload fields. Returns (fields, None) or ({}, error)."""
    fields = {}

    if "title" in data or not partial:
        title = str(data.get("title") or "").strip()
        if not title:
            return {}, "Please enter an exam title."
        fields["title"] = title

    if "course_code" in data or not partial:
        code = str(data.get("course_code") or "").strip().upper()
        if not code:
            return {}, "Please enter a course code."
        fields["course_code"] = code

    if "exam_date" in data or not partial:
        value = str(data.get("exam_date") or "").strip()
        try:
            datetime.strptime(value, "%Y-%m-%d")
        except ValueError:
            return {}, "Exam date must be in YYYY-MM-DD format."
        fields["exam_date"] = value

    if "exam_time" in data or not partial:
        value = str(data.get("exam_time") or "").strip()
        if not value:
            return {}, "Please enter an exam time."
        fields["exam_time"] = value

    if "duration_min" in data or not partial:
        try:
            minutes = int(data.get("duration_min"))
        except (TypeError, ValueError):
            return {}, "Duration must be a number of minutes."
        if minutes < 5 or minutes > 720:
            return {}, "Duration must be between 5 and 720 minutes."
        fields["duration_min"] = minutes

    if "status" in data or not partial:
        status = str(data.get("status") or "available").strip().lower()
        if status not in EXAM_STATUSES:
            return {}, "Status must be one of: " + ", ".join(sorted(EXAM_STATUSES)) + "."
        fields["status"] = status

    return fields, None


def parse_question(data):
    """Validate a question payload -> ({question, options, correct_index}, error)."""
    text = str(data.get("question") or "").strip()
    options = data.get("options")
    if not text:
        return None, "Please enter the question text."
    if not isinstance(options, list) or not 2 <= len(options) <= 6:
        return None, "Each question needs between 2 and 6 options."
    if not all(isinstance(o, str) and o.strip() for o in options):
        return None, "Options must be non-empty text."
    opts = [o.strip() for o in options]
    if len(set(opts)) != len(opts):
        return None, "Options must be different from each other."
    try:
        correct = int(data.get("correct_index"))
    except (TypeError, ValueError):
        return None, "Please pick which option is correct."
    if not 0 <= correct < len(opts):
        return None, "The correct answer must be one of the options."
    import json as _json
    return {"question": text, "options": _json.dumps(opts),
            "correct_index": correct}, None


def question_public(row) -> dict:
    import json as _json
    return {"id": row["id"], "question": row["question"],
            "options": _json.loads(row["options"]),
            "correct_index": row["correct_index"]}


@app.get("/api/admin/exams")
@require_staff
@require_permission("exams:view")
def admin_list_exams():
    """Every exam plus question/submission stats for the staff dashboard."""
    rows = db.get_db().execute(
        """SELECT e.*,
                  (SELECT COUNT(*) FROM exam_questions q WHERE q.exam_id = e.id) AS question_count,
                  (SELECT COUNT(*) FROM submissions s WHERE s.exam_id = e.id) AS submission_count,
                  (SELECT ROUND(AVG(percentage)) FROM submissions s WHERE s.exam_id = e.id) AS avg_score
           FROM exams e ORDER BY e.exam_date"""
    ).fetchall()
    return jsonify({"ok": True, "exams": [dict(r) for r in rows]})


@app.get("/api/admin/exams/<int:exam_id>")
@require_staff
@require_permission("exams:view")
def admin_get_exam(exam_id):
    """One exam with its questions — including the answer key (staff only)."""
    database = db.get_db()
    exam = database.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
    if exam is None:
        return json_error("Exam not found.", 404)
    questions = database.execute(
        """SELECT id, question, options, correct_index FROM exam_questions
           WHERE exam_id = ? ORDER BY id""", (exam_id,)
    ).fetchall()
    payload = dict(exam)
    payload["questions"] = [question_public(q) for q in questions]
    return jsonify({"ok": True, "exam": payload})


@app.post("/api/admin/exams")
@require_staff
@require_permission("exams:manage")
def admin_create_exam():
    fields, err = parse_exam_fields(body())
    if err:
        return json_error(err)
    database = db.get_db()
    try:
        cur = database.execute(
            """INSERT INTO exams(course_code, title, exam_date, exam_time,
               duration_min, status) VALUES(?,?,?,?,?,?)""",
            (fields["course_code"], fields["title"], fields["exam_date"],
             fields["exam_time"], fields["duration_min"], fields["status"]),
        )
        database.commit()
    except Exception:
        database.rollback()
        return json_error("Could not save the exam. Please try again.", 500)
    exam = database.execute(
        "SELECT * FROM exams WHERE id = ?", (cur.lastrowid,)
    ).fetchone()
    return jsonify({"ok": True, "exam": dict(exam)}), 201


@app.put("/api/admin/exams/<int:exam_id>")
@require_staff
@require_permission("exams:manage")
def admin_update_exam(exam_id):
    database = db.get_db()
    if database.execute("SELECT 1 FROM exams WHERE id = ?", (exam_id,)).fetchone() is None:
        return json_error("Exam not found.", 404)
    fields, err = parse_exam_fields(body(), partial=True)
    if err:
        return json_error(err)
    if not fields:
        return json_error("No changes were provided.")
    # keys come from parse_exam_fields' own whitelist, never from client input.
    assignments = ", ".join(f"{key} = ?" for key in fields)
    database.execute(
        f"UPDATE exams SET {assignments} WHERE id = ?",
        (*fields.values(), exam_id),
    )
    database.commit()
    exam = database.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
    return jsonify({"ok": True, "exam": dict(exam)})


@app.delete("/api/admin/exams/<int:exam_id>")
@require_staff
@require_permission("exams:manage")
def admin_delete_exam(exam_id):
    """Removing an exam cascades to its questions and submissions."""
    database = db.get_db()
    if database.execute("SELECT 1 FROM exams WHERE id = ?", (exam_id,)).fetchone() is None:
        return json_error("Exam not found.", 404)
    database.execute("DELETE FROM exams WHERE id = ?", (exam_id,))
    database.commit()
    return jsonify({"ok": True})


@app.post("/api/admin/exams/<int:exam_id>/questions")
@require_staff
@require_permission("exams:manage")
def admin_add_question(exam_id):
    database = db.get_db()
    if database.execute("SELECT 1 FROM exams WHERE id = ?", (exam_id,)).fetchone() is None:
        return json_error("Exam not found.", 404)
    fields, err = parse_question(body())
    if err:
        return json_error(err)
    cur = database.execute(
        """INSERT INTO exam_questions(exam_id, question, options, correct_index)
           VALUES(?,?,?,?)""",
        (exam_id, fields["question"], fields["options"], fields["correct_index"]),
    )
    database.commit()
    row = database.execute(
        "SELECT * FROM exam_questions WHERE id = ?", (cur.lastrowid,)
    ).fetchone()
    return jsonify({"ok": True, "question": question_public(row)}), 201


@app.put("/api/admin/exams/<int:exam_id>/questions/<int:question_id>")
@require_staff
@require_permission("exams:manage")
def admin_update_question(exam_id, question_id):
    database = db.get_db()
    if database.execute(
        "SELECT 1 FROM exam_questions WHERE id = ? AND exam_id = ?",
        (question_id, exam_id),
    ).fetchone() is None:
        return json_error("Question not found.", 404)
    fields, err = parse_question(body())
    if err:
        return json_error(err)
    database.execute(
        """UPDATE exam_questions SET question = ?, options = ?, correct_index = ?
           WHERE id = ? AND exam_id = ?""",
        (fields["question"], fields["options"], fields["correct_index"],
         question_id, exam_id),
    )
    database.commit()
    row = database.execute(
        "SELECT * FROM exam_questions WHERE id = ?", (question_id,)
    ).fetchone()
    return jsonify({"ok": True, "question": question_public(row)})


@app.delete("/api/admin/exams/<int:exam_id>/questions/<int:question_id>")
@require_staff
@require_permission("exams:manage")
def admin_delete_question(exam_id, question_id):
    database = db.get_db()
    if database.execute(
        "SELECT 1 FROM exam_questions WHERE id = ? AND exam_id = ?",
        (question_id, exam_id),
    ).fetchone() is None:
        return json_error("Question not found.", 404)
    database.execute(
        "DELETE FROM exam_questions WHERE id = ? AND exam_id = ?",
        (question_id, exam_id),
    )
    database.commit()
    return jsonify({"ok": True})


# ---------------------------------------------------------------- news & events (staff)
CONTENT_STATUS = {"published", "draft"}


def parse_news_fields(data, *, partial=False):
    """Validate a news payload. Returns (fields, error_message)."""
    fields = {}
    if not partial or "title" in data:
        title = (data.get("title") or "").strip()
        if not title:
            return None, "Please give the news item a title."
        if len(title) > 160:
            return None, "Title must be 160 characters or fewer."
        fields["title"] = title
    if not partial or "body" in data:
        body = (data.get("body") or "").strip()
        if not body:
            return None, "Please write the news body."
        fields["body"] = body
    if "image" in data:
        fields["image"] = (data.get("image") or "").strip()
    if "status" in data:
        status = (data.get("status") or "").strip()
        if status not in CONTENT_STATUS:
            return None, "Status must be 'published' or 'draft'."
        fields["status"] = status
    return fields, None


def parse_event_fields(data, *, partial=False):
    """Validate an event payload. Returns (fields, error_message)."""
    fields = {}
    if not partial or "title" in data:
        title = (data.get("title") or "").strip()
        if not title:
            return None, "Please give the event a title."
        if len(title) > 160:
            return None, "Title must be 160 characters or fewer."
        fields["title"] = title
    if not partial or "event_date" in data:
        event_date = (data.get("event_date") or "").strip()
        try:
            datetime.strptime(event_date, "%Y-%m-%d")
        except (TypeError, ValueError):
            return None, "Event date must be in YYYY-MM-DD format."
        fields["event_date"] = event_date
    if "description" in data:
        fields["description"] = (data.get("description") or "").strip()
    if "event_time" in data:
        fields["event_time"] = (data.get("event_time") or "").strip()
    if "location" in data:
        fields["location"] = (data.get("location") or "").strip()
    if "image" in data:
        fields["image"] = (data.get("image") or "").strip()
    if "status" in data:
        status = (data.get("status") or "").strip()
        if status not in CONTENT_STATUS:
            return None, "Status must be 'published' or 'draft'."
        fields["status"] = status
    return fields, None


@app.get("/api/admin/news")
@require_staff
@require_permission("content:manage")
def admin_list_news():
    """All news items including drafts (staff only)."""
    rows = db.get_db().execute(
        "SELECT * FROM news ORDER BY created_at DESC, id DESC"
    ).fetchall()
    return jsonify({"ok": True, "news": [dict(r) for r in rows]})


@app.post("/api/admin/news")
@require_staff
@require_permission("content:manage")
def admin_create_news():
    fields, err = parse_news_fields(body())
    if err:
        return json_error(err)
    database = db.get_db()
    try:
        cur = database.execute(
            """INSERT INTO news(title, body, image, status, created_at)
               VALUES(?,?,?,?,?)""",
            (fields["title"], fields["body"], fields.get("image", ""),
             fields.get("status", "published"), db.now_iso()),
        )
        database.commit()
    except Exception:
        database.rollback()
        return json_error("Could not save the news item. Please try again.", 500)
    row = database.execute(
        "SELECT * FROM news WHERE id = ?", (cur.lastrowid,)
    ).fetchone()
    return jsonify({"ok": True, "news": dict(row)}), 201


@app.put("/api/admin/news/<int:news_id>")
@require_staff
@require_permission("content:manage")
def admin_update_news(news_id):
    fields, err = parse_news_fields(body(), partial=True)
    if err:
        return json_error(err)
    if not fields:
        return json_error("Nothing to update.")
    database = db.get_db()
    if database.execute("SELECT 1 FROM news WHERE id = ?", (news_id,)).fetchone() is None:
        return json_error("News item not found.", 404)
    assignments = ", ".join(f"{k} = ?" for k in fields)
    database.execute(
        f"UPDATE news SET {assignments} WHERE id = ?",
        (*fields.values(), news_id),
    )
    database.commit()
    row = database.execute("SELECT * FROM news WHERE id = ?", (news_id,)).fetchone()
    return jsonify({"ok": True, "news": dict(row)})


@app.delete("/api/admin/news/<int:news_id>")
@require_staff
@require_permission("content:manage")
def admin_delete_news(news_id):
    database = db.get_db()
    if database.execute("SELECT 1 FROM news WHERE id = ?", (news_id,)).fetchone() is None:
        return json_error("News item not found.", 404)
    database.execute("DELETE FROM news WHERE id = ?", (news_id,))
    database.commit()
    return jsonify({"ok": True})


@app.get("/api/admin/events")
@require_staff
@require_permission("content:manage")
def admin_list_events():
    """All events including drafts (staff only)."""
    rows = db.get_db().execute(
        "SELECT * FROM events ORDER BY event_date, id"
    ).fetchall()
    return jsonify({"ok": True, "events": [dict(r) for r in rows]})


@app.post("/api/admin/events")
@require_staff
@require_permission("content:manage")
def admin_create_event():
    fields, err = parse_event_fields(body())
    if err:
        return json_error(err)
    database = db.get_db()
    try:
        cur = database.execute(
            """INSERT INTO events(title, description, event_date, event_time,
               location, image, status, created_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            (fields["title"], fields.get("description", ""), fields["event_date"],
             fields.get("event_time", ""), fields.get("location", ""),
             fields.get("image", ""), fields.get("status", "published"), db.now_iso()),
        )
        database.commit()
    except Exception:
        database.rollback()
        return json_error("Could not save the event. Please try again.", 500)
    row = database.execute(
        "SELECT * FROM events WHERE id = ?", (cur.lastrowid,)
    ).fetchone()
    return jsonify({"ok": True, "event": dict(row)}), 201


@app.put("/api/admin/events/<int:event_id>")
@require_staff
@require_permission("content:manage")
def admin_update_event(event_id):
    fields, err = parse_event_fields(body(), partial=True)
    if err:
        return json_error(err)
    if not fields:
        return json_error("Nothing to update.")
    database = db.get_db()
    if database.execute("SELECT 1 FROM events WHERE id = ?", (event_id,)).fetchone() is None:
        return json_error("Event not found.", 404)
    assignments = ", ".join(f"{k} = ?" for k in fields)
    database.execute(
        f"UPDATE events SET {assignments} WHERE id = ?",
        (*fields.values(), event_id),
    )
    database.commit()
    row = database.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    return jsonify({"ok": True, "event": dict(row)})


@app.delete("/api/admin/events/<int:event_id>")
@require_staff
@require_permission("content:manage")
def admin_delete_event(event_id):
    database = db.get_db()
    if database.execute("SELECT 1 FROM events WHERE id = ?", (event_id,)).fetchone() is None:
        return json_error("Event not found.", 404)
    database.execute("DELETE FROM events WHERE id = ?", (event_id,))
    database.commit()
    return jsonify({"ok": True})


# ---------------------------------------------------------------- public content
@app.get("/api/news")
def news_list():
    """Published news for the homepage (drafts stay staff-only)."""
    rows = db.get_db().execute(
        """SELECT id, title, body, image, status, created_at FROM news
           WHERE status = 'published' ORDER BY created_at DESC, id DESC"""
    ).fetchall()
    return jsonify({"ok": True, "news": [dict(r) for r in rows]})


@app.get("/api/events")
def events_list():
    """Published events for the homepage, soonest first."""
    rows = db.get_db().execute(
        """SELECT id, title, description, event_date, event_time, location,
                  image, status, created_at FROM events
           WHERE status = 'published' ORDER BY event_date, id"""
    ).fetchall()
    return jsonify({"ok": True, "events": [dict(r) for r in rows]})


# ---------------------------------------------------------------- public forms
@app.post("/api/applications/submit")
def submit_application():
    data = body()
    first = (data.get("first_name") or "").strip()
    last = (data.get("last_name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    phone = (data.get("phone") or "").strip()
    country = (data.get("country") or "").strip()
    programme = (data.get("programme") or "").strip()
    message = (data.get("message") or "").strip()

    missing = [l for l, v in [("first name", first), ("last name", last),
                              ("email", email), ("phone", phone),
                              ("country", country), ("programme", programme)] if not v]
    if missing:
        return json_error("Please fill in: " + ", ".join(missing) + ".")
    if not EMAIL_RE.match(email):
        return json_error("Please enter a valid email address.")
    if not data.get("terms"):
        return json_error("You must agree to the Terms & Conditions.")

    database = db.get_db()
    cur = database.execute(
        """INSERT INTO applications
           (first_name, last_name, email, phone, country, programme, message,
            status, submitted_at)
           VALUES(?,?,?,?,?,?,?,'received',?)""",
        (first, last, email, phone, country, programme, message, db.now_iso()),
    )
    database.commit()
    return jsonify({
        "ok": True,
        "data": {"id": cur.lastrowid, "status": "received"},
        "message": "Application received. We will respond within 2-3 business days.",
    }), 201


@app.post("/api/events/register")
def register_event():
    data = body()
    event_name = (data.get("event_name") or "").strip()
    first = (data.get("first_name") or "").strip()
    last = (data.get("last_name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    phone = (data.get("phone") or "").strip()
    country = (data.get("country") or "").strip()
    seats = data.get("seats") or 0
    organisation = (data.get("organisation") or "").strip()
    special = (data.get("special_requests") or "").strip()

    missing = [l for l, v in [("event", event_name), ("first name", first),
                              ("last name", last), ("email", email),
                              ("phone", phone), ("country", country)] if not v]
    if missing:
        return json_error("Please fill in: " + ", ".join(missing) + ".")
    if not EMAIL_RE.match(email):
        return json_error("Please enter a valid email address.")
    try:
        seats = int(seats)
    except (TypeError, ValueError):
        seats = 0
    if seats < 1 or seats > 5:
        return json_error("Please select between 1 and 5 seats.")
    if not data.get("agree_terms"):
        return json_error("Please agree to receive event updates.")

    database = db.get_db()
    cur = database.execute(
        """INSERT INTO bookings
           (event_name, first_name, last_name, email, phone, country, seats,
            organisation, special_requests, booked_at)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (event_name, first, last, email, phone, country, seats,
         organisation, special, db.now_iso()),
    )
    database.commit()
    return jsonify({
        "ok": True,
        "data": {"id": cur.lastrowid},
        "message": f"{seats} seat(s) reserved for {event_name}.",
    }), 201


@app.post("/api/contact")
def contact():
    data = body()
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    phone = (data.get("phone") or "").strip()
    programme = (data.get("programme") or "").strip()
    message = (data.get("message") or "").strip()

    if not name:
        return json_error("Please enter your full name.")
    if not EMAIL_RE.match(email):
        return json_error("Please enter a valid email address.")
    if not message:
        return json_error("Please enter a message.")

    database = db.get_db()
    database.execute(
        """INSERT INTO contact_messages(name, email, phone, programme, message, created_at)
           VALUES(?,?,?,?,?,?)""",
        (name, email, phone, programme, message, db.now_iso()),
    )
    database.commit()
    return jsonify({"ok": True, "message": "Thank you for your message."}), 201


# ---------------------------------------------------------------- admin: students
STUDENT_STATUSES = {"Active", "Graduated", "Suspended", "Withdrawn"}
STUDENT_LEVELS = {"Year 1", "Year 2", "Year 3", "Year 4"}
ATTENDANCE_STATUSES = {"present", "absent", "late", "excused"}
APPLICATION_STATUSES = {"received", "reviewing", "admitted", "rejected", "enrolled"}


def money(value) -> float:
    """Money values are floats rounded to cents for display."""
    return round(float(value or 0), 2)


def grade_from_percentage(percentage: int) -> str:
    if percentage >= 70:
        return "A"
    if percentage >= 60:
        return "B"
    if percentage >= 50:
        return "C"
    if percentage >= 40:
        return "D"
    return "E"


def pass_status(percentage: int) -> str:
    return "Pass" if percentage >= 40 else "Fail"


def next_student_id(database) -> str:
    """Next free DITC-#### number, continuing the existing sequence."""
    highest = 0
    for row in database.execute(
        "SELECT student_id FROM students WHERE student_id LIKE 'DITC-%'"
    ).fetchall():
        tail = str(row["student_id"]).split("-")[-1]
        if tail.isdigit():
            highest = max(highest, int(tail))
    return "DITC-%04d" % (highest + 1)


def valid_date(value: str) -> bool:
    try:
        datetime.strptime(value, "%Y-%m-%d")
        return True
    except (TypeError, ValueError):
        return False


def add_history(database, student_id: str, title: str, description: str = "") -> None:
    database.execute(
        """INSERT INTO academic_history(student_id, event_date, title, description)
           VALUES(?,?,?,?)""",
        (student_id, datetime.now(timezone.utc).date().isoformat(), title, description),
    )


@app.get("/api/admin/students")
@require_staff
@require_permission("students:view")
def admin_list_students():
    """Student register with marks, attendance and fee balances."""
    database = db.get_db()
    q = (request.args.get("q") or "").strip().lower()
    programme = (request.args.get("programme") or "").strip()
    status = (request.args.get("status") or "").strip()

    sql = """
        SELECT s.*,
               (SELECT COUNT(*) FROM grades g
                 WHERE g.student_id = s.student_id) AS course_count,
               (SELECT ROUND(AVG(g.percentage)) FROM grades g
                 WHERE g.student_id = s.student_id) AS average_mark,
               (SELECT COUNT(*) FROM attendance a
                 WHERE a.student_id = s.student_id) AS sessions,
               (SELECT COUNT(*) FROM attendance a
                 WHERE a.student_id = s.student_id
                   AND a.status IN ('present','late')) AS attended,
               (SELECT COALESCE(SUM(i.amount), 0) FROM fee_invoices i
                 WHERE i.student_id = s.student_id AND i.status != 'waived') AS billed,
               (SELECT COALESCE(SUM(p.amount), 0) FROM fee_payments p
                 JOIN fee_invoices i ON i.id = p.invoice_id
                 WHERE i.student_id = s.student_id AND i.status != 'waived') AS paid
        FROM students s
        WHERE 1 = 1
    """
    params = []
    if q:
        like = "%" + q + "%"
        sql += (" AND (lower(s.first_name || ' ' || s.last_name) LIKE ?"
                " OR lower(s.email) LIKE ? OR lower(s.student_id) LIKE ?)")
        params += [like, like, like]
    if programme:
        sql += " AND s.programme = ?"
        params.append(programme)
    if status:
        sql += " AND s.status = ?"
        params.append(status)
    sql += " ORDER BY s.last_name, s.first_name"

    students = []
    for row in database.execute(sql, params).fetchall():
        item = student_public(row)
        sessions = row["sessions"] or 0
        attended = row["attended"] or 0
        item.update({
            "course_count": row["course_count"],
            "average_mark": row["average_mark"],
            "sessions": sessions,
            "attended": attended,
            "attendance_rate": round(attended / sessions * 100) if sessions else None,
            "billed": money(row["billed"]),
            "paid": money(row["paid"]),
            "balance": money((row["billed"] or 0) - (row["paid"] or 0)),
            "id_issued_on": row["id_issued_on"],
            "created_at": row["created_at"],
        })
        students.append(item)
    return jsonify({"ok": True, "students": students})


@app.post("/api/admin/students")
@require_staff
@require_permission("students:manage")
def admin_create_student():
    """Admit a student directly (the admissions form uses this too)."""
    data = body()
    first = (data.get("first_name") or "").strip()
    last = (data.get("last_name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    phone = (data.get("phone") or "").strip()
    programme = (data.get("programme") or "").strip()
    level = (data.get("level") or "Year 1").strip()
    status = (data.get("status") or "Active").strip()
    enrollment = (data.get("enrollment_date") or "").strip() \
        or datetime.now(timezone.utc).date().isoformat()
    password = data.get("password") or ""

    missing = [label for label, value in [
        ("first name", first), ("last name", last), ("email", email),
        ("programme", programme)] if not value]
    if missing:
        return json_error("Please fill in: " + ", ".join(missing) + ".")
    if not EMAIL_RE.match(email):
        return json_error("Please enter a valid email address.")
    if programme not in PROGRAMMES:
        return json_error("Please choose a valid programme.")
    if level not in STUDENT_LEVELS:
        return json_error("Level must be Year 1 to Year 4.")
    if status not in STUDENT_STATUSES:
        return json_error("Unknown student status.")
    if not valid_date(enrollment):
        return json_error("Enrollment date must be in YYYY-MM-DD format.")

    database = db.get_db()
    student_id = (data.get("student_id") or "").strip().upper()
    if not student_id:
        student_id = next_student_id(database)
    if len(student_id) > 20:
        return json_error("Student ID must be 20 characters or fewer.")
    if database.execute("SELECT 1 FROM students WHERE student_id = ?",
                        (student_id,)).fetchone():
        return json_error("That Student ID is already in use.", 409)
    if database.execute("SELECT 1 FROM students WHERE email = ?", (email,)).fetchone():
        return json_error("A student with that email already exists.", 409)

    temp_password = None
    if not password:
        temp_password = secrets.token_urlsafe(8)
        password = temp_password
    if len(password) < 6:
        return json_error("Password must be at least 6 characters.")

    salt, pw_hash = db.hash_password(password)
    try:
        database.execute(
            """INSERT INTO students
               (student_id, first_name, last_name, email, phone, programme,
                level, status, enrollment_date, id_issued_on, password_hash,
                salt, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,'',?,?,?)""",
            (student_id, first, last, email, phone, programme, level, status,
             enrollment, pw_hash, salt, db.now_iso()),
        )
        add_history(database, student_id, "Admitted",
                    f"Enrolled in {programme} ({level}) by the admissions office.")
        database.commit()
    except sqlite3.Error:
        database.rollback()
        return json_error("Could not save the student. Please try again.", 500)

    row = database.execute(
        "SELECT * FROM students WHERE student_id = ?", (student_id,)).fetchone()
    return jsonify({
        "ok": True,
        "student": student_public(row),
        "temp_password": temp_password,
    }), 201


@app.put("/api/admin/students/<student_id>")
@require_staff
@require_permission("students:manage")
def admin_update_student(student_id):
    """Edit a student record, including re-issuing the Student ID."""
    database = db.get_db()
    row = database.execute(
        "SELECT * FROM students WHERE student_id = ?", (student_id,)).fetchone()
    if row is None:
        return json_error("Student not found.", 404)
    data = body()
    fields = {}

    if "first_name" in data:
        value = (data.get("first_name") or "").strip()
        if not value:
            return json_error("First name cannot be empty.")
        fields["first_name"] = value
    if "last_name" in data:
        value = (data.get("last_name") or "").strip()
        if not value:
            return json_error("Last name cannot be empty.")
        fields["last_name"] = value
    if "email" in data:
        value = (data.get("email") or "").strip().lower()
        if not EMAIL_RE.match(value):
            return json_error("Please enter a valid email address.")
        clash = database.execute(
            "SELECT 1 FROM students WHERE email = ? AND student_id != ?",
            (value, student_id)).fetchone()
        if clash:
            return json_error("Another student already uses that email.", 409)
        fields["email"] = value
    if "phone" in data:
        fields["phone"] = (data.get("phone") or "").strip()
    if "programme" in data:
        value = (data.get("programme") or "").strip()
        if value not in PROGRAMMES:
            return json_error("Please choose a valid programme.")
        fields["programme"] = value
    if "level" in data:
        value = (data.get("level") or "").strip()
        if value not in STUDENT_LEVELS:
            return json_error("Level must be Year 1 to Year 4.")
        fields["level"] = value
    if "status" in data:
        value = (data.get("status") or "").strip()
        if value not in STUDENT_STATUSES:
            return json_error("Unknown student status.")
        fields["status"] = value
    if "enrollment_date" in data:
        value = (data.get("enrollment_date") or "").strip()
        if not valid_date(value):
            return json_error("Enrollment date must be in YYYY-MM-DD format.")
        fields["enrollment_date"] = value
    if data.get("password"):
        password = data["password"]
        if len(password) < 6:
            return json_error("Password must be at least 6 characters.")
        fields["salt"], fields["password_hash"] = db.hash_password(password)

    new_id = student_id
    if "student_id" in data:
        new_id = (data.get("student_id") or "").strip().upper()
        if not new_id:
            return json_error("Student ID cannot be empty.")
        if len(new_id) > 20:
            return json_error("Student ID must be 20 characters or fewer.")
        if new_id != student_id and database.execute(
                "SELECT 1 FROM students WHERE student_id = ?", (new_id,)).fetchone():
            return json_error("That Student ID is already in use.", 409)

    if not fields and new_id == student_id:
        return json_error("Nothing to update.")

    try:
        if new_id != student_id:
            # Move the whole record: insert the new row first so every foreign
            # key always has a valid parent, move the children, drop the old row.
            # The old email is parked out of the way to keep the UNIQUE index
            # satisfied while both rows exist.
            database.execute(
                "UPDATE students SET email = ? WHERE student_id = ?",
                (f"moving.{secrets.token_hex(6)}@ditc.invalid", student_id))
            database.execute(
                """INSERT INTO students
                   (student_id, first_name, last_name, email, phone, programme,
                    level, status, enrollment_date, id_issued_on, password_hash,
                    salt, created_at)
                   SELECT ?, first_name, last_name, ?, phone, programme, level,
                          status, enrollment_date, id_issued_on, password_hash,
                          salt, created_at
                   FROM students WHERE student_id = ?""",
                (new_id, row["email"], student_id))
            for table in ("sessions", "otp_codes", "grades", "submissions",
                          "academic_history", "attendance", "fee_invoices"):
                database.execute(
                    f"UPDATE {table} SET student_id = ? WHERE student_id = ?",
                    (new_id, student_id))
            database.execute(
                "UPDATE applications SET enrolled_student_id = ? "
                "WHERE enrolled_student_id = ?", (new_id, student_id))
            database.execute(
                "DELETE FROM students WHERE student_id = ?", (student_id,))
        if fields:
            assignments = ", ".join(f"{key} = ?" for key in fields)
            database.execute(
                f"UPDATE students SET {assignments} WHERE student_id = ?",
                (*fields.values(), new_id))
        database.commit()
    except sqlite3.IntegrityError:
        database.rollback()
        return json_error("That change conflicts with another record.", 409)
    except sqlite3.Error:
        database.rollback()
        return json_error("Could not update the student. Please try again.", 500)

    if new_id != student_id:
        add_history(database, new_id, "Student ID re-issued",
                    f"Previous ID: {student_id}.")
        database.commit()

    row = database.execute(
        "SELECT * FROM students WHERE student_id = ?", (new_id,)).fetchone()
    return jsonify({"ok": True, "student": student_public(row)})


@app.post("/api/admin/students/<student_id>/issue-id")
@require_staff
@require_permission("students:manage")
def admin_issue_student_id(student_id):
    """Mark a student ID card as issued (or re-issued) today."""
    database = db.get_db()
    row = database.execute(
        "SELECT * FROM students WHERE student_id = ?", (student_id,)).fetchone()
    if row is None:
        return json_error("Student not found.", 404)
    issued = (body().get("issued_on") or "").strip() \
        or datetime.now(timezone.utc).date().isoformat()
    if not valid_date(issued):
        return json_error("Issue date must be in YYYY-MM-DD format.")
    database.execute(
        "UPDATE students SET id_issued_on = ? WHERE student_id = ?",
        (issued, student_id))
    database.commit()
    return jsonify({"ok": True, "student_id": student_id, "id_issued_on": issued})


@app.delete("/api/admin/students/<student_id>")
@require_staff
@require_permission("students:manage")
def admin_delete_student(student_id):
    database = db.get_db()
    row = database.execute(
        "SELECT first_name, last_name FROM students WHERE student_id = ?",
        (student_id,)).fetchone()
    if row is None:
        return json_error("Student not found.", 404)
    try:
        for table in ("sessions", "otp_codes", "grades", "submissions",
                      "academic_history", "attendance"):
            database.execute(f"DELETE FROM {table} WHERE student_id = ?", (student_id,))
        database.execute("DELETE FROM fee_invoices WHERE student_id = ?", (student_id,))
        # A deleted student must not leave an applicant stuck as enrolled.
        database.execute(
            "UPDATE applications SET enrolled_student_id = '', status = 'admitted' "
            "WHERE enrolled_student_id = ?", (student_id,))
        database.execute("DELETE FROM students WHERE student_id = ?", (student_id,))
        database.commit()
    except sqlite3.Error:
        database.rollback()
        return json_error("Could not delete the student.", 500)
    return jsonify({"ok": True, "message": "Student record deleted."})


# ---------------------------------------------------------------- admin: admissions
@app.get("/api/admin/applications")
@require_staff
@require_permission("admissions:view")
def admin_list_applications():
    database = db.get_db()
    status = (request.args.get("status") or "").strip()
    sql = "SELECT * FROM applications"
    params = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY submitted_at DESC, id DESC"
    rows = [dict(r) for r in database.execute(sql, params).fetchall()]
    counts = {key: 0 for key in APPLICATION_STATUSES}
    for row in database.execute(
            "SELECT status, COUNT(*) c FROM applications GROUP BY status").fetchall():
        if row["status"] in counts:
            counts[row["status"]] = row["c"]
    return jsonify({"ok": True, "applications": rows, "counts": counts})


@app.put("/api/admin/applications/<int:application_id>")
@require_staff
@require_permission("admissions:manage")
def admin_update_application(application_id):
    database = db.get_db()
    row = database.execute(
        "SELECT * FROM applications WHERE id = ?", (application_id,)).fetchone()
    if row is None:
        return json_error("Application not found.", 404)
    status = (body().get("status") or "").strip()
    if status not in APPLICATION_STATUSES:
        return json_error("Unknown application status.")
    database.execute(
        "UPDATE applications SET status = ? WHERE id = ?", (status, application_id))
    database.commit()
    row = database.execute(
        "SELECT * FROM applications WHERE id = ?", (application_id,)).fetchone()
    return jsonify({"ok": True, "application": dict(row)})


@app.post("/api/admin/applications/<int:application_id>/enroll")
@require_staff
@require_permission("admissions:manage")
def admin_enroll_application(application_id):
    """Turn an application into an active student account."""
    database = db.get_db()
    application = database.execute(
        "SELECT * FROM applications WHERE id = ?", (application_id,)).fetchone()
    if application is None:
        return json_error("Application not found.", 404)
    if application["enrolled_student_id"]:
        return json_error(
            f'This applicant is already enrolled as {application["enrolled_student_id"]}.', 409)

    data = body()
    programme = (data.get("programme") or application["programme"] or "").strip()
    if programme not in PROGRAMMES:
        return json_error("Please choose a valid programme before enrolling.")
    level = (data.get("level") or "Year 1").strip()
    if level not in STUDENT_LEVELS:
        return json_error("Level must be Year 1 to Year 4.")
    email = (application["email"] or "").strip().lower()
    if database.execute("SELECT 1 FROM students WHERE email = ?", (email,)).fetchone():
        return json_error("A student with this applicant's email already exists.", 409)

    student_id = (data.get("student_id") or "").strip().upper() \
        or next_student_id(database)
    if len(student_id) > 20:
        return json_error("Student ID must be 20 characters or fewer.")
    if database.execute("SELECT 1 FROM students WHERE student_id = ?",
                        (student_id,)).fetchone():
        return json_error("That Student ID is already in use.", 409)

    password = data.get("password") or ""
    temp_password = None
    if not password:
        temp_password = secrets.token_urlsafe(8)
        password = temp_password
    if len(password) < 6:
        return json_error("Password must be at least 6 characters.")

    salt, pw_hash = db.hash_password(password)
    today = datetime.now(timezone.utc).date().isoformat()
    try:
        database.execute(
            """INSERT INTO students
               (student_id, first_name, last_name, email, phone, programme,
                level, status, enrollment_date, id_issued_on, password_hash,
                salt, created_at)
               VALUES (?,?,?,?,?,?,?,'Active',?,'',?,?,?)""",
            (student_id, application["first_name"], application["last_name"],
             email, application["phone"], programme, level, today,
             pw_hash, salt, db.now_iso()),
        )
        add_history(database, student_id, "Admitted",
                    f"Application #{application_id} approved — enrolled in {programme}.")
        database.execute(
            "UPDATE applications SET status = 'enrolled', enrolled_student_id = ? "
            "WHERE id = ?", (student_id, application_id))
        database.commit()
    except sqlite3.Error:
        database.rollback()
        return json_error("Could not enrol the applicant. Please try again.", 500)

    row = database.execute(
        "SELECT * FROM students WHERE student_id = ?", (student_id,)).fetchone()
    return jsonify({
        "ok": True,
        "student": student_public(row),
        "temp_password": temp_password,
    }), 201


# ---------------------------------------------------------------- admin: attendance
@app.get("/api/admin/attendance")
@require_staff
@require_permission("attendance:view")
def admin_attendance_roster():
    """Roster for one course and date, with any statuses already recorded."""
    database = db.get_db()
    course_code = (request.args.get("course_code") or "").strip().upper()
    session_date = (request.args.get("session_date") or "").strip()
    programme = (request.args.get("programme") or "").strip()
    level = (request.args.get("level") or "").strip()
    if not course_code:
        return json_error("Choose a course to load its register.")
    if not session_date:
        session_date = datetime.now(timezone.utc).date().isoformat()
    if not valid_date(session_date):
        return json_error("Session date must be in YYYY-MM-DD format.")

    sql = """
        SELECT s.student_id, s.first_name, s.last_name, s.programme, s.level,
               a.status AS status, a.notes AS notes,
               (SELECT COUNT(*) FROM attendance x
                 WHERE x.student_id = s.student_id) AS sessions,
               (SELECT COUNT(*) FROM attendance x
                 WHERE x.student_id = s.student_id
                   AND x.status IN ('present','late')) AS attended
        FROM students s
        LEFT JOIN attendance a
          ON a.student_id = s.student_id
         AND a.course_code = ? AND a.session_date = ?
        WHERE s.status = 'Active'
    """
    params = [course_code, session_date]
    if programme:
        sql += " AND s.programme = ?"
        params.append(programme)
    if level:
        sql += " AND s.level = ?"
        params.append(level)
    sql += " ORDER BY s.last_name, s.first_name"

    roster = []
    for row in database.execute(sql, params).fetchall():
        sessions = row["sessions"] or 0
        roster.append({
            "student_id": row["student_id"],
            "name": f'{row["first_name"]} {row["last_name"]}',
            "programme": row["programme"],
            "level": row["level"],
            "status": row["status"] or "",
            "notes": row["notes"] or "",
            "sessions": sessions,
            "attendance_rate": round((row["attended"] or 0) / sessions * 100)
            if sessions else None,
        })
    counts = {"present": 0, "absent": 0, "late": 0, "excused": 0, "unmarked": 0}
    for item in roster:
        key = item["status"] or "unmarked"
        counts[key] = counts.get(key, 0) + 1
    return jsonify({
        "ok": True, "course_code": course_code, "session_date": session_date,
        "roster": roster, "counts": counts,
    })


@app.post("/api/admin/attendance")
@require_staff
@require_permission("attendance:manage")
def admin_save_attendance():
    """Save a whole class register in one request."""
    data = body()
    course_code = (data.get("course_code") or "").strip().upper()
    session_date = (data.get("session_date") or "").strip()
    records = data.get("records")
    if not course_code:
        return json_error("Choose a course before saving.")
    if not valid_date(session_date):
        return json_error("Session date must be in YYYY-MM-DD format.")
    if not isinstance(records, list) or not records:
        return json_error("There is nothing to save.")

    database = db.get_db()
    saved = 0
    try:
        for item in records:
            if not isinstance(item, dict):
                continue
            student_id = (item.get("student_id") or "").strip()
            status = (item.get("status") or "").strip().lower()
            notes = (item.get("notes") or "").strip()
            if not student_id:
                continue
            if status == "":
                database.execute(
                    "DELETE FROM attendance WHERE student_id = ? "
                    "AND course_code = ? AND session_date = ?",
                    (student_id, course_code, session_date))
                continue
            if status not in ATTENDANCE_STATUSES:
                return json_error("Unknown attendance status: " + status)
            if database.execute("SELECT 1 FROM students WHERE student_id = ?",
                                (student_id,)).fetchone() is None:
                return json_error("Unknown student: " + student_id)
            database.execute(
                """INSERT INTO attendance
                   (student_id, course_code, session_date, status, notes, recorded_at)
                   VALUES(?,?,?,?,?,?)
                   ON CONFLICT(student_id, course_code, session_date)
                   DO UPDATE SET status = excluded.status, notes = excluded.notes,
                                 recorded_at = excluded.recorded_at""",
                (student_id, course_code, session_date, status, notes, db.now_iso()))
            saved += 1
        database.commit()
    except sqlite3.Error:
        database.rollback()
        return json_error("Could not save the register. Please try again.", 500)
    return jsonify({"ok": True, "saved": saved,
                    "message": f"Attendance saved for {saved} student(s)."})


@app.get("/api/admin/attendance/summary")
@require_staff
@require_permission("attendance:view")
def admin_attendance_summary():
    student_id = (request.args.get("student_id") or "").strip()
    if not student_id:
        return json_error("Choose a student.")
    rows = db.get_db().execute(
        """SELECT course_code,
                  COUNT(*) AS sessions,
                  SUM(CASE WHEN status = 'present' THEN 1 ELSE 0 END) AS present,
                  SUM(CASE WHEN status = 'absent' THEN 1 ELSE 0 END) AS absent,
                  SUM(CASE WHEN status = 'late' THEN 1 ELSE 0 END) AS late,
                  SUM(CASE WHEN status = 'excused' THEN 1 ELSE 0 END) AS excused
           FROM attendance WHERE student_id = ?
           GROUP BY course_code ORDER BY course_code""",
        (student_id,)).fetchall()
    courses = []
    for row in rows:
        item = dict(row)
        attended = (item["present"] or 0) + (item["late"] or 0)
        item["rate"] = round(attended / item["sessions"] * 100) if item["sessions"] else None
        courses.append(item)
    return jsonify({"ok": True, "courses": courses})


# ---------------------------------------------------------------- admin: marks
def grade_payload(data, existing=None):
    """Validate a mark. Returns (fields, error)."""
    fields = {}
    source = dict(existing) if existing else {}
    source.update(data)

    course_code = (source.get("course_code") or "").strip().upper()
    if not course_code:
        return None, "Please enter the course code."
    if len(course_code) > 20:
        return None, "Course code must be 20 characters or fewer."
    course_name = (source.get("course_name") or "").strip()
    if not course_name:
        return None, "Please enter the course name."
    try:
        percentage = int(source.get("percentage"))
    except (TypeError, ValueError):
        return None, "Enter a mark between 0 and 100."
    if percentage < 0 or percentage > 100:
        return None, "Enter a mark between 0 and 100."

    # A new mark (or a changed percentage) always re-derives the letter grade;
    # staff can still supply one explicitly when a mark needs overriding.
    grade = (data.get("grade") or "").strip().upper()
    if grade and grade not in {"A", "B", "C", "D", "E"}:
        return None, "Grade must be A, B, C, D or E."
    fields.update({
        "course_code": course_code,
        "course_name": course_name,
        "percentage": percentage,
        "grade": grade or grade_from_percentage(percentage),
        "status": pass_status(percentage),
    })
    return fields, None


@app.get("/api/admin/grades")
@require_staff
@require_permission("grades:view")
def admin_list_grades():
    database = db.get_db()
    student_id = (request.args.get("student_id") or "").strip()
    course_code = (request.args.get("course_code") or "").strip().upper()
    sql = """SELECT g.*, s.first_name, s.last_name FROM grades g
             JOIN students s ON s.student_id = g.student_id WHERE 1 = 1"""
    params = []
    if student_id:
        sql += " AND g.student_id = ?"
        params.append(student_id)
    if course_code:
        sql += " AND g.course_code = ?"
        params.append(course_code)
    sql += " ORDER BY g.course_code, g.id"
    rows = []
    for row in database.execute(sql, params).fetchall():
        item = dict(row)
        item["student_name"] = f'{row["first_name"]} {row["last_name"]}'
        rows.append(item)
    return jsonify({"ok": True, "grades": rows})


@app.post("/api/admin/grades")
@require_staff
@require_permission("grades:enter")
def admin_create_grade():
    data = body()
    student_id = (data.get("student_id") or "").strip()
    database = db.get_db()
    if database.execute("SELECT 1 FROM students WHERE student_id = ?",
                        (student_id,)).fetchone() is None:
        return json_error("Student not found.", 404)
    fields, err = grade_payload(data)
    if err:
        return json_error(err)
    if database.execute(
        "SELECT 1 FROM grades WHERE student_id = ? AND course_code = ?",
        (student_id, fields["course_code"])
    ).fetchone():
        return json_error(
            "That student already has a mark for this course — edit the existing one.", 409)
    try:
        cur = database.execute(
            """INSERT INTO grades(student_id, course_code, course_name, grade,
                                   percentage, status)
               VALUES(?,?,?,?,?,?)""",
            (student_id, fields["course_code"], fields["course_name"],
             fields["grade"], fields["percentage"], fields["status"]))
        database.commit()
    except sqlite3.Error:
        database.rollback()
        return json_error("Could not save the mark.", 500)
    row = database.execute(
        "SELECT * FROM grades WHERE id = ?", (cur.lastrowid,)).fetchone()
    return jsonify({"ok": True, "grade": dict(row)}), 201


@app.put("/api/admin/grades/<int:grade_id>")
@require_staff
@require_permission("grades:enter")
def admin_update_grade(grade_id):
    database = db.get_db()
    existing = database.execute(
        "SELECT * FROM grades WHERE id = ?", (grade_id,)).fetchone()
    if existing is None:
        return json_error("Mark not found.", 404)
    fields, err = grade_payload(body(), existing=dict(existing))
    if err:
        return json_error(err)
    clash = database.execute(
        "SELECT 1 FROM grades WHERE student_id = ? AND course_code = ? AND id != ?",
        (existing["student_id"], fields["course_code"], grade_id)).fetchone()
    if clash:
        return json_error("Another mark for that course already exists.", 409)
    database.execute(
        """UPDATE grades SET course_code = ?, course_name = ?, grade = ?,
                             percentage = ?, status = ? WHERE id = ?""",
        (fields["course_code"], fields["course_name"], fields["grade"],
         fields["percentage"], fields["status"], grade_id))
    database.commit()
    row = database.execute("SELECT * FROM grades WHERE id = ?", (grade_id,)).fetchone()
    return jsonify({"ok": True, "grade": dict(row)})


@app.delete("/api/admin/grades/<int:grade_id>")
@require_staff
@require_permission("grades:enter")
def admin_delete_grade(grade_id):
    database = db.get_db()
    if database.execute("SELECT 1 FROM grades WHERE id = ?", (grade_id,)).fetchone() is None:
        return json_error("Mark not found.", 404)
    database.execute("DELETE FROM grades WHERE id = ?", (grade_id,))
    database.commit()
    return jsonify({"ok": True})


@app.get("/api/admin/reports/<student_id>")
@require_staff
@require_permission("grades:view")
def admin_student_report(student_id):
    """Everything the printable report card needs for one student."""
    database = db.get_db()
    student = database.execute(
        "SELECT * FROM students WHERE student_id = ?", (student_id,)).fetchone()
    if student is None:
        return json_error("Student not found.", 404)

    grades = [dict(r) for r in database.execute(
        "SELECT * FROM grades WHERE student_id = ? ORDER BY course_code",
        (student_id,)).fetchall()]
    attendance_courses = []
    for row in database.execute(
        """SELECT course_code, COUNT(*) sessions,
                  SUM(CASE WHEN status = 'present' THEN 1 ELSE 0 END) present,
                  SUM(CASE WHEN status = 'absent' THEN 1 ELSE 0 END) absent,
                  SUM(CASE WHEN status = 'late' THEN 1 ELSE 0 END) late,
                  SUM(CASE WHEN status = 'excused' THEN 1 ELSE 0 END) excused
           FROM attendance WHERE student_id = ? GROUP BY course_code""",
        (student_id,)).fetchall():
        item = dict(row)
        attended = (item["present"] or 0) + (item["late"] or 0)
        item["rate"] = round(attended / item["sessions"] * 100) if item["sessions"] else None
        attendance_courses.append(item)
    totals = {key: 0 for key in ("sessions", "present", "absent", "late", "excused")}
    for item in attendance_courses:
        for key in totals:
            totals[key] += item[key] or 0
    attended = totals["present"] + totals["late"]
    attendance = {
        **totals,
        "rate": round(attended / totals["sessions"] * 100) if totals["sessions"] else None,
        "by_course": attendance_courses,
    }

    invoices = []
    for row in database.execute(
        "SELECT * FROM fee_invoices WHERE student_id = ? ORDER BY id", (student_id,)).fetchall():
        item = dict(row)
        payments = [dict(p) for p in database.execute(
            "SELECT * FROM fee_payments WHERE invoice_id = ? ORDER BY paid_at, id",
            (row["id"],)).fetchall()]
        paid = money(sum(p["amount"] for p in payments))
        item.update({"paid": paid, "balance": money(row["amount"] - paid),
                     "payments": payments})
        invoices.append(item)
    billed = money(sum(i["amount"] for i in invoices if i["status"] != "waived"))
    paid_total = money(sum(i["paid"] for i in invoices if i["status"] != "waived"))
    fees = {"billed": billed, "paid": paid_total,
            "balance": money(billed - paid_total), "invoices": invoices}

    exams = [dict(r) for r in database.execute(
        """SELECT s.score, s.total, s.percentage, s.submitted_at,
                  e.title, e.course_code, e.exam_date
           FROM submissions s JOIN exams e ON e.id = s.exam_id
           WHERE s.student_id = ? ORDER BY e.exam_date DESC, s.id DESC""",
        (student_id,)).fetchall()]

    average = round(sum(g["percentage"] for g in grades) / len(grades)) if grades else None
    return jsonify({
        "ok": True,
        "student": student_public(student),
        "id_issued_on": student["id_issued_on"],
        "grades": grades,
        "average": average,
        "attendance": attendance,
        "fees": fees,
        "exams": exams,
        "generated_at": db.now_iso(),
    })


# ---------------------------------------------------------------- admin: fees
def invoice_summary(database, invoice_id):
    invoice = database.execute(
        "SELECT * FROM fee_invoices WHERE id = ?", (invoice_id,)).fetchone()
    if invoice is None:
        return None
    payments = [dict(p) for p in database.execute(
        "SELECT * FROM fee_payments WHERE invoice_id = ? ORDER BY paid_at, id",
        (invoice_id,)).fetchall()]
    paid = money(sum(p["amount"] for p in payments))
    item = dict(invoice)
    item.update({"paid": paid, "balance": money(invoice["amount"] - paid),
                 "payments": payments})
    return item


@app.get("/api/admin/fees")
@require_staff
@require_permission("fees:view")
def admin_list_fees():
    database = db.get_db()
    student_id = (request.args.get("student_id") or "").strip()
    sql = """SELECT i.*, s.first_name, s.last_name FROM fee_invoices i
             JOIN students s ON s.student_id = i.student_id"""
    params = []
    if student_id:
        sql += " WHERE i.student_id = ?"
        params.append(student_id)
    sql += " ORDER BY i.id DESC"
    invoices = []
    for row in database.execute(sql, params).fetchall():
        item = invoice_summary(database, row["id"])
        item["student_name"] = f'{row["first_name"]} {row["last_name"]}'
        invoices.append(item)
    billed = money(sum(i["amount"] for i in invoices if i["status"] != "waived"))
    paid = money(sum(i["paid"] for i in invoices if i["status"] != "waived"))
    return jsonify({
        "ok": True, "invoices": invoices,
        "summary": {"invoices": len(invoices), "billed": billed,
                    "paid": paid, "balance": money(billed - paid)},
    })


def invoice_fields(data, existing=None):
    source = dict(existing) if existing else {}
    source.update(data)
    description = (source.get("description") or "").strip()
    if not description:
        return None, "Describe what the fee is for."
    try:
        amount = round(float(source.get("amount")), 2)
    except (TypeError, ValueError):
        return None, "Enter a valid amount."
    if amount <= 0:
        return None, "The amount must be greater than zero."
    due_date = (source.get("due_date") or "").strip()
    if due_date and not valid_date(due_date):
        return None, "Due date must be in YYYY-MM-DD format."
    status = (source.get("status") or "unpaid").strip()
    if status not in {"unpaid", "waived"}:
        return None, "Fee status must be unpaid or waived."
    return {
        "term": (source.get("term") or "").strip()[:60],
        "description": description[:160],
        "amount": amount,
        "due_date": due_date,
        "status": status,
    }, None


@app.post("/api/admin/fees")
@require_staff
@require_permission("fees:manage")
def admin_create_invoice():
    data = body()
    student_id = (data.get("student_id") or "").strip()
    database = db.get_db()
    if database.execute("SELECT 1 FROM students WHERE student_id = ?",
                        (student_id,)).fetchone() is None:
        return json_error("Student not found.", 404)
    fields, err = invoice_fields(data)
    if err:
        return json_error(err)
    try:
        cur = database.execute(
            """INSERT INTO fee_invoices(student_id, term, description, amount,
                                         due_date, status, created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (student_id, fields["term"], fields["description"], fields["amount"],
             fields["due_date"], fields["status"], db.now_iso()))
        database.commit()
    except sqlite3.Error:
        database.rollback()
        return json_error("Could not save the invoice.", 500)
    return jsonify({"ok": True, "invoice": invoice_summary(database, cur.lastrowid)}), 201


@app.put("/api/admin/fees/<int:invoice_id>")
@require_staff
@require_permission("fees:manage")
def admin_update_invoice(invoice_id):
    database = db.get_db()
    existing = database.execute(
        "SELECT * FROM fee_invoices WHERE id = ?", (invoice_id,)).fetchone()
    if existing is None:
        return json_error("Invoice not found.", 404)
    fields, err = invoice_fields(body(), existing=dict(existing))
    if err:
        return json_error(err)
    database.execute(
        """UPDATE fee_invoices SET term = ?, description = ?, amount = ?,
                                   due_date = ?, status = ? WHERE id = ?""",
        (fields["term"], fields["description"], fields["amount"],
         fields["due_date"], fields["status"], invoice_id))
    database.commit()
    return jsonify({"ok": True, "invoice": invoice_summary(database, invoice_id)})


@app.delete("/api/admin/fees/<int:invoice_id>")
@require_staff
@require_permission("fees:manage")
def admin_delete_invoice(invoice_id):
    database = db.get_db()
    if database.execute("SELECT 1 FROM fee_invoices WHERE id = ?",
                        (invoice_id,)).fetchone() is None:
        return json_error("Invoice not found.", 404)
    database.execute("DELETE FROM fee_invoices WHERE id = ?", (invoice_id,))
    database.commit()
    return jsonify({"ok": True})


@app.post("/api/admin/fees/<int:invoice_id>/payments")
@require_staff
@require_permission("fees:manage")
def admin_record_payment(invoice_id):
    database = db.get_db()
    invoice = invoice_summary(database, invoice_id)
    if invoice is None:
        return json_error("Invoice not found.", 404)
    data = body()
    try:
        amount = round(float(data.get("amount")), 2)
    except (TypeError, ValueError):
        return json_error("Enter a valid payment amount.")
    if amount <= 0:
        return json_error("The payment must be greater than zero.")
    if invoice["status"] == "waived":
        return json_error("This invoice has been waived — no payment is due.")
    if amount > invoice["balance"] + 0.001:
        return json_error(
            f"That is more than the outstanding balance (KES {invoice['balance']:.2f}).")
    paid_at = (data.get("paid_at") or "").strip() \
        or datetime.now(timezone.utc).date().isoformat()
    if not valid_date(paid_at):
        return json_error("Payment date must be in YYYY-MM-DD format.")
    method = (data.get("method") or "cash").strip()[:30] or "cash"
    reference = (data.get("reference") or "").strip()[:60]
    try:
        cur = database.execute(
            """INSERT INTO fee_payments(invoice_id, amount, method, reference,
                                         paid_at, recorded_by, created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (invoice_id, amount, method, reference, paid_at,
             g.staff["name"], db.now_iso()))
        database.commit()
    except sqlite3.Error:
        database.rollback()
        return json_error("Could not record the payment.", 500)
    payment = database.execute(
        "SELECT * FROM fee_payments WHERE id = ?", (cur.lastrowid,)).fetchone()
    return jsonify({"ok": True, "payment": dict(payment),
                    "invoice": invoice_summary(database, invoice_id)}), 201


@app.delete("/api/admin/fees/payments/<int:payment_id>")
@require_staff
@require_permission("fees:manage")
def admin_delete_payment(payment_id):
    database = db.get_db()
    payment = database.execute(
        "SELECT * FROM fee_payments WHERE id = ?", (payment_id,)).fetchone()
    if payment is None:
        return json_error("Payment not found.", 404)
    database.execute("DELETE FROM fee_payments WHERE id = ?", (payment_id,))
    database.commit()
    return jsonify({"ok": True,
                    "invoice": invoice_summary(database, payment["invoice_id"])})


if __name__ == "__main__":
    db.init_db()
    db.purge_expired_sessions()
    # PORT env override: port 5000 is often taken by another dev server.
    port = int(os.environ.get("PORT", "5000"))
    # FLASK_RELOAD=0 disables the auto-reloader (needed for stable test runs,
    # since editing any .py file would otherwise restart mid-test).
    reload_on_change = os.environ.get("FLASK_RELOAD", "1") not in ("0", "false", "no")
    app.run(debug=True, port=port, use_reloader=reload_on_change)
