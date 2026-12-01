"""Dominion Impact Training College — database layer (SQLite, stdlib only).

Schema creation, seeding, and password helpers.
Connection-per-request via Flask's `g`.
"""
import hashlib
import secrets
import sqlite3
from datetime import date, datetime, timedelta, timezone

from flask import g

DB_PATH = "ditc.db"

# PBKDF2-HMAC-SHA256. 260k iterations ~150ms/hash — intentionally slow.
PBKDF2_ITERATIONS = 260_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS students(
    student_id      TEXT PRIMARY KEY,
    first_name      TEXT NOT NULL,
    last_name       TEXT NOT NULL,
    email           TEXT NOT NULL UNIQUE,
    phone           TEXT DEFAULT '',
    programme       TEXT NOT NULL,
    level           TEXT NOT NULL DEFAULT 'Year 1',
    status          TEXT NOT NULL DEFAULT 'Active',
    enrollment_date TEXT NOT NULL,
    id_issued_on    TEXT NOT NULL DEFAULT '',
    password_hash   TEXT NOT NULL,
    salt            TEXT NOT NULL,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions(
    token      TEXT PRIMARY KEY,
    student_id TEXT NOT NULL REFERENCES students(student_id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_student ON sessions(student_id);

-- One-time codes emailed/texted during sign-in. Only a salted hash is stored;
-- a row is single-use (consumed_at) and dies with its student.
CREATE TABLE IF NOT EXISTS otp_codes(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id  TEXT NOT NULL REFERENCES students(student_id) ON DELETE CASCADE,
    channel     TEXT NOT NULL,
    destination TEXT NOT NULL,
    code_hash   TEXT NOT NULL,
    salt        TEXT NOT NULL,
    attempts    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    consumed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_otp_student ON otp_codes(student_id);

CREATE TABLE IF NOT EXISTS grades(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id  TEXT NOT NULL REFERENCES students(student_id) ON DELETE CASCADE,
    course_code TEXT NOT NULL,
    course_name TEXT NOT NULL,
    grade       TEXT NOT NULL,
    percentage  INTEGER NOT NULL,
    status      TEXT NOT NULL DEFAULT 'Pass'
);
CREATE INDEX IF NOT EXISTS idx_grades_student ON grades(student_id);

CREATE TABLE IF NOT EXISTS exams(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    course_code TEXT NOT NULL,
    title       TEXT NOT NULL,
    exam_date   TEXT NOT NULL,
    exam_time   TEXT NOT NULL,
    duration_min INTEGER NOT NULL,
    status      TEXT NOT NULL DEFAULT 'available'
);

CREATE TABLE IF NOT EXISTS exam_questions(
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    exam_id   INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
    question  TEXT NOT NULL,
    options   TEXT NOT NULL,           -- JSON array of strings
    correct_index INTEGER NOT NULL     -- NEVER sent to the client
);
CREATE INDEX IF NOT EXISTS idx_questions_exam ON exam_questions(exam_id);

CREATE TABLE IF NOT EXISTS submissions(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    exam_id     INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
    student_id  TEXT NOT NULL REFERENCES students(student_id) ON DELETE CASCADE,
    score       INTEGER NOT NULL,
    total       INTEGER NOT NULL,
    percentage  INTEGER NOT NULL,
    submitted_at TEXT NOT NULL,
    UNIQUE(exam_id, student_id)
);

CREATE TABLE IF NOT EXISTS academic_history(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id  TEXT NOT NULL REFERENCES students(student_id) ON DELETE CASCADE,
    event_date  TEXT NOT NULL,
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_history_student ON academic_history(student_id);

CREATE TABLE IF NOT EXISTS applications(
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    first_name   TEXT NOT NULL,
    last_name    TEXT NOT NULL,
    email        TEXT NOT NULL,
    phone        TEXT NOT NULL,
    country      TEXT NOT NULL,
    programme    TEXT NOT NULL,
    message      TEXT DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'received',
    enrolled_student_id TEXT NOT NULL DEFAULT '',
    submitted_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bookings(
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    event_name      TEXT NOT NULL,
    first_name      TEXT NOT NULL,
    last_name       TEXT NOT NULL,
    email           TEXT NOT NULL,
    phone           TEXT NOT NULL,
    country         TEXT NOT NULL,
    seats           INTEGER NOT NULL,
    organisation    TEXT DEFAULT '',
    special_requests TEXT DEFAULT '',
    booked_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contact_messages(
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    email      TEXT NOT NULL,
    phone      TEXT DEFAULT '',
    programme  TEXT DEFAULT '',
    message    TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- Staff accounts for the admin area (/admin). Separate from students:
-- staff are created by create_admin.py, never through public signup.
CREATE TABLE IF NOT EXISTS staff(
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    email         TEXT NOT NULL UNIQUE,
    role          TEXT NOT NULL DEFAULT 'exams admin',
    password_hash TEXT NOT NULL,
    salt          TEXT NOT NULL,
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS staff_sessions(
    token      TEXT PRIMARY KEY,
    staff_id   INTEGER NOT NULL REFERENCES staff(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_staff_sessions ON staff_sessions(staff_id);

-- Course/unit register. The timetable, class registers, gradebook and exam
-- rosters all reference a course by id; the older free-text course_code
-- columns stay for compatibility and are linked to this table where known.
CREATE TABLE IF NOT EXISTS courses(
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    code         TEXT NOT NULL UNIQUE,          -- e.g. BUS101
    title        TEXT NOT NULL,
    programme    TEXT NOT NULL DEFAULT '',
    level        TEXT NOT NULL DEFAULT '',      -- e.g. Year 1
    semester     TEXT NOT NULL DEFAULT '',      -- e.g. 2026/2027 Semester 1
    lecturer_id  INTEGER REFERENCES staff(id) ON DELETE SET NULL,
    credit_hours INTEGER NOT NULL DEFAULT 0,
    status       TEXT NOT NULL DEFAULT 'active', -- 'active' | 'archived'
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_courses_lecturer ON courses(lecturer_id);
CREATE INDEX IF NOT EXISTS idx_courses_programme ON courses(programme);

-- Lecture halls are the rooms the timetable allocates and invigilators sit in.
CREATE TABLE IF NOT EXISTS halls(
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL UNIQUE,            -- e.g. Main Hall
    location   TEXT NOT NULL DEFAULT '',        -- e.g. Ground floor, Block B
    capacity   INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

-- One row per weekly class meeting. Times are 24-hour HH:MM; the slot belongs
-- to a course in the register and may be allocated to a lecture hall.
CREATE TABLE IF NOT EXISTS timetable_slots(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id   INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    hall_id     INTEGER REFERENCES halls(id) ON DELETE SET NULL,
    day_of_week TEXT NOT NULL,                  -- Monday … Sunday
    start_time  TEXT NOT NULL,                  -- HH:MM
    end_time    TEXT NOT NULL,                  -- HH:MM
    semester    TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_slots_course ON timetable_slots(course_id);
CREATE INDEX IF NOT EXISTS idx_slots_hall ON timetable_slots(hall_id, day_of_week);

-- Who invigilates which examination, and in which hall.
CREATE TABLE IF NOT EXISTS invigilations(
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    exam_id    INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
    staff_id   INTEGER NOT NULL REFERENCES staff(id) ON DELETE CASCADE,
    hall_id    INTEGER REFERENCES halls(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    UNIQUE(exam_id, staff_id)
);
CREATE INDEX IF NOT EXISTS idx_invigilations_exam ON invigilations(exam_id);
CREATE INDEX IF NOT EXISTS idx_invigilations_staff ON invigilations(staff_id);

-- News + events shown on the public homepage. Staff manage both from /admin;
-- the homepage fetches the published rows from /api/news and /api/events.
CREATE TABLE IF NOT EXISTS news(
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    title      TEXT NOT NULL,
    body       TEXT NOT NULL,
    image      TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'published',   -- 'published' | 'draft'
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    event_date  TEXT NOT NULL,                     -- YYYY-MM-DD
    event_time  TEXT NOT NULL DEFAULT '',
    location    TEXT NOT NULL DEFAULT '',
    image       TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'published',  -- 'published' | 'draft'
    created_at  TEXT NOT NULL
);

-- Attendance register: one row per student, course and class session.
-- Staff set this from the admin console; students see it on their report.
CREATE TABLE IF NOT EXISTS attendance(
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id   TEXT NOT NULL REFERENCES students(student_id) ON DELETE CASCADE,
    course_code  TEXT NOT NULL,
    session_date TEXT NOT NULL,                     -- YYYY-MM-DD
    status       TEXT NOT NULL DEFAULT 'present',   -- present|absent|late|excused
    notes        TEXT NOT NULL DEFAULT '',
    recorded_at  TEXT NOT NULL,
    UNIQUE(student_id, course_code, session_date)
);
CREATE INDEX IF NOT EXISTS idx_attendance_course ON attendance(course_code, session_date);
CREATE INDEX IF NOT EXISTS idx_attendance_student ON attendance(student_id);

-- Fees: an invoice per term/charge, payments recorded against it.
CREATE TABLE IF NOT EXISTS fee_invoices(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id  TEXT NOT NULL REFERENCES students(student_id) ON DELETE CASCADE,
    term        TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL,
    amount      REAL NOT NULL,
    due_date    TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'unpaid',     -- 'unpaid' | 'waived'
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_invoices_student ON fee_invoices(student_id);

CREATE TABLE IF NOT EXISTS fee_payments(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id  INTEGER NOT NULL REFERENCES fee_invoices(id) ON DELETE CASCADE,
    amount      REAL NOT NULL,
    method      TEXT NOT NULL DEFAULT 'cash',
    reference   TEXT NOT NULL DEFAULT '',
    paid_at     TEXT NOT NULL,
    recorded_by TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_payments_invoice ON fee_payments(invoice_id);
"""


# Columns added after the first release. init_db() applies these to an existing
# database so an install never has to be recreated.
MIGRATIONS = [
    ("students", "id_issued_on", "TEXT NOT NULL DEFAULT ''"),
    ("applications", "enrolled_student_id", "TEXT NOT NULL DEFAULT ''"),
    # Optional link from the legacy free-text course_code columns to courses.id.
    ("grades", "course_id", "INTEGER REFERENCES courses(id) ON DELETE SET NULL"),
    ("attendance", "course_id", "INTEGER REFERENCES courses(id) ON DELETE SET NULL"),
    ("exams", "course_id", "INTEGER REFERENCES courses(id) ON DELETE SET NULL"),
]


def _migrate(db: sqlite3.Connection) -> None:
    """Add any missing columns (idempotent)."""
    for table, column, spec in MIGRATIONS:
        columns = {row["name"] for row in
                   db.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in columns:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {spec}")


# ---------------------------------------------------------------- passwords
def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    """Return (salt_hex, hash_hex). Salt is generated when not supplied."""
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ITERATIONS
    )
    return salt, digest.hex()


def verify_password(password: str, salt: str, expected_hash: str) -> bool:
    _, digest = hash_password(password, salt)
    return secrets.compare_digest(digest, expected_hash)


def create_staff(name: str, email: str, password: str,
                 role: str = "exams admin") -> tuple[int, bool]:
    """Insert (or update) a staff account. Returns (staff_id, was_created).

    Used by create_admin.py so re-running it rotates the password
    instead of failing on the UNIQUE email constraint.
    """
    salt, pw_hash = hash_password(password)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        existing = conn.execute(
            "SELECT id FROM staff WHERE email = ?", (email,)
        ).fetchone()
        if existing:
            conn.execute(
                """UPDATE staff SET name = ?, role = ?, password_hash = ?, salt = ?
                   WHERE id = ?""",
                (name, role, pw_hash, salt, existing["id"]),
            )
            conn.commit()
            return existing["id"], False
        cur = conn.execute(
            """INSERT INTO staff(name, email, role, password_hash, salt, created_at)
               VALUES(?,?,?,?,?,?)""",
            (name, email, role, pw_hash, salt, now_iso()),
        )
        conn.commit()
        return cur.lastrowid, True
    finally:
        conn.close()


# ---------------------------------------------------------------- connection
def get_db() -> sqlite3.Connection:
    """Open a connection bound to this request's `g` (one per request)."""
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(_exc=None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# ---------------------------------------------------------------- seed data
def _seed_exams(db: sqlite3.Connection) -> None:
    """Exams are shared across students; questions carry the answer key."""
    import json

    questions = [
        ("What are the four functions of management?",
         ["Planning, Organizing, Leading, Controlling",
          "Analysis, Design, Implementation, Testing",
          "Hiring, Training, Evaluation, Promotion",
          "Strategy, Tactics, Operations, Support"], 0),
        ("Which management theory focuses on human relations?",
         ["Classical Theory", "Human Relations Theory",
          "Systems Theory", "Contingency Theory"], 1),
        ("What is the primary goal of strategic management?",
         ["Maximize profits", "Create competitive advantage",
          "Minimize costs", "Increase market share only"], 1),
        ("Which of the following is NOT a stakeholder?",
         ["Employees", "Customers", "Competitors", "Shareholders"], 2),
        ("What does SWOT stand for?",
         ["Strengths, Weaknesses, Opportunities, Threats",
          "Strategy, Work, Operations, Technology",
          "Systems, Workflows, Organization, Training",
          "Situation, Wants, Options, Targets"], 0),
        ("Which leadership style is most effective in all situations?",
         ["Autocratic", "Democratic", "Laissez-faire",
          "No single style works best in all situations"], 3),
        ("What is organizational culture?",
         ["The physical office environment",
          "Shared values, beliefs, and norms",
          "The management structure",
          "Company policies and procedures"], 1),
        ("Which motivation theory suggests people are motivated by hierarchy of needs?",
         ["McGregor", "Maslow", "Herzberg", "Vroom"], 1),
        ("What is a mission statement?",
         ["Annual financial report",
          "Statement of organizational purpose and values",
          "List of employees", "Marketing campaign"], 1),
        ("Which is an example of internal analysis in business?",
         ["Market trends", "Competitor analysis",
          "Resource evaluation", "Economic conditions"], 2),
    ]

    exams = [
        ("BUS101", "Business Management Theory", "2026-09-15", "09:00 AM", 60, "available"),
        ("BUS102", "Financial Accounting Practical", "2026-09-18", "02:00 PM", 90, "scheduled"),
        ("BUS103", "Marketing Strategies Mid-Term", "2026-08-20", "10:00 AM", 120, "completed"),
    ]
    cur = db.executemany(
        """INSERT INTO exams(course_code,title,exam_date,exam_time,duration_min,status)
           VALUES(?,?,?,?,?,?)""", exams)
    # executemany() does not reliably populate lastrowid — look it up explicitly.
    exam1 = db.execute(
        "SELECT id FROM exams WHERE title = ?", (exams[0][1],)
    ).fetchone()["id"]
    db.executemany(
        """INSERT INTO exam_questions(exam_id,question,options,correct_index)
           VALUES(?,?,?,?)""",
        [(exam1, q, json.dumps(opts), ci) for q, opts, ci in questions],
    )


def _seed_news_events(db: sqlite3.Connection) -> None:
    """Seed the homepage's news feed and the events the site already advertised.

    Called only when the tables are empty, so a real database that staff have
    edited is never overwritten.
    """
    news = [
        ("Semester Registration Open", "Registration for the new semester is now open. "
         "Continuing students should complete clearance before the deadline.",
         "https://images.unsplash.com/photo-1523050854058-8df90110c9f1?w=500&h=300&fit=crop",
         "published"),
        ("New ICT Lab Commissioned", "A new computer lab with 40 workstations is now "
         "open to all Technology and ICT students.",
         "https://images.unsplash.com/photo-1517694712202-14dd9538aa97?w=500&h=300&fit=crop",
         "published"),
        ("Examination Timetable Published", "The examination timetable for all programmes "
         "is available. Check the student portal for your papers.",
         "https://images.unsplash.com/photo-1434030216411-0b793f4b4173?w=500&h=300&fit=crop",
         "published"),
    ]
    db.executemany(
        """INSERT INTO news(title, body, image, status, created_at)
           VALUES(?,?,?,?,?)""",
        [(t, b, i, s, now_iso()) for t, b, i, s in news],
    )

    events = [
        ("Graduation Ceremony", "Celebrate our graduates", "2026-12-15", "10:00 AM",
         "DITC Main Campus, Kampala",
         "https://images.unsplash.com/photo-1523580494863-6f3031224c94?w=500&h=300&fit=crop"),
        ("Leadership Summit", "Our leaders and their success stories", "2027-01-10", "09:00 AM",
         "DITC Conference Hall, Nairobi",
         "https://images.unsplash.com/photo-1552664730-d307ca884978?w=500&h=300&fit=crop"),
        ("Theological Forum", "Bible studies and open discussion", "2027-01-22", "02:00 PM",
         "DITC Chapel, Kampala",
         "https://images.unsplash.com/photo-1531482615713-2afd69097998?w=500&h=300&fit=crop"),
        ("Tech & Innovation Workshop", "Exploring digital transformation and technology in education.",
         "2027-02-05", "10:00 AM", "Tech Lab, DITC Nairobi",
         "https://images.unsplash.com/photo-1517694712202-14dd9538aa97?w=500&h=300&fit=crop"),
        ("Alumni Networking Breakfast", "Reconnect with fellow alumni and build meaningful professional relationships over breakfast.",
         "2027-02-14", "08:30 AM", "Serena Hotel, Kampala",
         "https://images.unsplash.com/photo-1514432324607-2e467f4af445?w=500&h=300&fit=crop"),
        ("Open Day & Campus Tour", "Visit our modern facilities, meet faculty, and explore why DITC is your ideal choice.",
         "2027-03-01", "09:00 AM", "DITC Main Campus",
         "https://images.unsplash.com/photo-1494173853629-672280618253?w=500&h=300&fit=crop"),
    ]
    db.executemany(
        """INSERT INTO events(title, description, event_date, event_time, location, image,
                              status, created_at)
           VALUES(?,?,?,?,?,?,'published',?)""",
        [(t, d, dt, tm, loc, img, now_iso()) for t, d, dt, tm, loc, img in events],
    )


def _backfill_courses(db: sqlite3.Connection) -> None:
    """Create a course row for every course code already in use, then link it.

    Runs once (the inserts are skipped when the code exists), so a database
    that predates the courses table immediately gains a usable register and
    every existing mark, register entry and exam points at the right course.
    """
    codes = set()
    for table in ("grades", "exams", "attendance"):
        codes.update(
            row["course_code"] for row in db.execute(
                f"SELECT DISTINCT course_code FROM {table} WHERE course_code <> ''"
            ).fetchall()
            if row["course_code"]
        )
    names = {
        row["course_code"]: row["course_name"]
        for row in db.execute(
            "SELECT course_code, MAX(course_name) AS course_name FROM grades GROUP BY course_code"
        ).fetchall()
    }
    for code in sorted(codes):
        if db.execute("SELECT 1 FROM courses WHERE code = ?", (code,)).fetchone():
            continue
        db.execute(
            """INSERT INTO courses(code, title, programme, level, semester,
                                    lecturer_id, credit_hours, status, created_at)
               VALUES(?,?, '', '', '', NULL, 0, 'active', ?)""",
            (code, names.get(code) or code, now_iso()),
        )
    for table in ("grades", "attendance", "exams"):
        db.execute(
            f"""UPDATE {table}
                SET course_id = (SELECT c.id FROM courses c WHERE c.code = {table}.course_code)
                WHERE course_id IS NULL"""
        )


def init_db() -> None:
    """Create tables and seed exam content. Safe to call repeatedly."""
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    try:
        db.executescript(SCHEMA)
        _migrate(db)
        # No demo accounts: students only exist when they sign up.
        if db.execute("SELECT COUNT(*) c FROM exams").fetchone()["c"] == 0:
            _seed_exams(db)
        if db.execute("SELECT COUNT(*) c FROM news").fetchone()["c"] == 0:
            _seed_news_events(db)
        _backfill_courses(db)
        db.commit()
    finally:
        db.close()


def purge_expired_sessions() -> None:
    """Drop expired student and staff sessions. Cheap enough on startup."""
    db = sqlite3.connect(DB_PATH)
    try:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        db.execute("DELETE FROM sessions WHERE expires_at < ?", (cutoff,))
        db.execute("DELETE FROM staff_sessions WHERE expires_at < ?", (cutoff,))
        db.commit()
    finally:
        db.close()


__all__ = [
    "DB_PATH", "get_db", "close_db", "init_db", "purge_expired_sessions",
    "hash_password", "verify_password", "now_iso",
]
