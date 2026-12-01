"""End-to-end check of the DITC API against a running server."""
import json
import os
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:5001")
PASS = []
FAIL = []


def call(path, method="GET", data=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(BASE + path, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"raw": raw}


def check(label, cond, detail=""):
    (PASS if cond else FAIL).append(label)
    print(("  PASS  " if cond else "  FAIL  ") + label + (f"  [{detail}]" if detail and not cond else ""))


def login_with_otp(identifier, password):
    """Two-step sign-in: password, then the code the server just issued."""
    st, d = call("/api/auth/login", "POST", {"identifier": identifier, "password": password})
    if st != 200 or not d.get("challenge"):
        return st, d
    return call("/api/auth/verify-otp", "POST",
                {"challenge": d["challenge"], "code": d.get("dev_code") or ""})


# ---------------------------------------------------------------- health
print("\n== health ==")
st, d = call("/api/health")
check("health endpoint 200", st == 200 and d.get("ok") is True, f"{st} {d}")

# ---------------------------------------------------------------- homepage
print("\n== homepage ==")
req = urllib.request.Request(BASE + "/")
with urllib.request.urlopen(req, timeout=15) as r:
    html = r.read().decode()
check("homepage 200", r.status == 200)
check("homepage renders nav", "Dominion Impact" in html)
check("template uses static css", 'css/style.css' in html)
check("portal markup present", 'id="portalOverlay"' in html)
check("signup view present", 'id="signupView"' in html)
check("tuition section exists", 'id="tuition"' in html)
check("no leaked answer key in HTML", "correct_index" not in html)
check("header Apply Now button present", 'class="apply-button"' in html and "Apply Now" in html)
check("mobile drawer has Apply Now", 'id="applyMobileLink"' in html)
check("student reset view present", 'id="resetView"' in html and 'id="resetForm"' in html)
check("student forgot-password link present", 'id="forgotPasswordLink"' in html)

# ---------------------------------------------------------------- unauthenticated
print("\n== auth guards ==")
st, d = call("/api/student/profile")
check("profile 401 when logged out", st == 401, f"{st}")
st, d = call("/api/exams")
check("exams 401 when logged out", st == 401, f"{st}")
st, d = call("/api/exams/1/questions")
check("questions 401 when logged out", st == 401, f"{st}")

# ---------------------------------------------------------------- signup validation
print("\n== signup validation ==")
st, d = call("/api/auth/signup", "POST", {"first_name": "A"})
check("signup rejects missing fields", st == 400, f"{st} {d}")

st, d = call("/api/auth/signup", "POST", {
    "first_name": "Bad", "last_name": "Email", "email": "not-an-email",
    "student_id": "DIT-TEST-BAD", "programme": "Business",
    "password": "secret123", "confirm_password": "secret123"})
check("signup rejects bad email", st == 400, f"{st} {d}")

st, d = call("/api/auth/signup", "POST", {
    "first_name": "Short", "last_name": "Pwd", "email": "short@example.com",
    "student_id": "DIT-TEST-SHORT", "programme": "Business",
    "password": "abc", "confirm_password": "abc"})
check("signup rejects short password", st == 400, f"{st} {d}")

st, d = call("/api/auth/signup", "POST", {
    "first_name": "Mismatch", "last_name": "Pwd", "email": "mm@example.com",
    "student_id": "DIT-TEST-MM", "programme": "Business",
    "password": "secret123", "confirm_password": "different"})
check("signup rejects mismatched passwords", st == 400, f"{st} {d}")

# ---------------------------------------------------------------- real signup
print("\n== signup ==")
# Unique per run so the suite is re-runnable against a persistent database.
SUFFIX = str(int(time.time()))[-6:]
NEW_ID = "DIT-2026-" + SUFFIX
signup_payload = {
    "first_name": "Amina", "last_name": "Wekesa",
    "email": f"amina.{SUFFIX}@example.com",
    "student_id": NEW_ID, "programme": "Theology",
    "password": "supersecret1", "confirm_password": "supersecret1",
    "phone": "+254700111222",
}
st, d = call("/api/auth/signup", "POST", signup_payload)
check("signup returns 201", st == 201, f"{st} {d}")
token1 = d.get("token")
check("signup returns a token", bool(token1))
check("signup returns student object", d.get("student", {}).get("student_id") == NEW_ID,
      json.dumps(d)[:300])

# Duplicate checks deliberately reuse the SAME payload twice.
st, d = call("/api/auth/signup", "POST", signup_payload)
check("duplicate student_id -> 409", st == 409, f"{st} {d}")
st, d = call("/api/auth/signup", "POST",
             dict(signup_payload, student_id=NEW_ID + "X"))
check("duplicate email -> 409", st == 409, f"{st} {d}")

# ------------------------------------------------------- login + one-time code
print("\n== login + one-time code ==")
st, d = call("/api/auth/login", "POST", {"student_id": NEW_ID, "password": "wrong-pass"})
check("wrong password -> 401", st == 401, f"{st} {d}")
st, d = call("/api/auth/login", "POST", {"student_id": "DIT-NOPE-000", "password": "x"})
check("unknown id -> 401", st == 401, f"{st} {d}")

# Logging in with the email address on the account is accepted too.
st, d = call("/api/auth/login", "POST",
             {"identifier": f"amina.{SUFFIX}@example.com", "password": "supersecret1"})
check("login by email asks for a code",
      st == 200 and d.get("otp_required") is True and not d.get("token"), f"{st} {d}")
# ...and so is the phone number, which switches delivery to SMS.
st, d = call("/api/auth/login", "POST",
             {"identifier": "0700111222", "password": "supersecret1"})
check("login by phone asks for an SMS code",
      st == 200 and d.get("otp_required") is True and d.get("channel") == "sms", f"{st} {d}")

st, d = call("/api/auth/login", "POST", {"student_id": NEW_ID, "password": "supersecret1"})
check("password alone never returns a session token",
      st == 200 and d.get("otp_required") is True and not d.get("token"), f"{st} {d}")
CHALLENGE = d.get("challenge")
OTP_CODE = d.get("dev_code")
check("login sends a code to the account email",
      bool(CHALLENGE) and d.get("channel") == "email" and "@" in (d.get("destination") or ""),
      f"{st} {d}")
check("destination is masked in the response", "***" in (d.get("destination") or ""),
      d.get("destination"))

st, d = call("/api/auth/verify-otp", "POST", {})
check("verify-otp rejects an empty body", st == 400, f"{st} {d}")
wrong_code = "000000" if OTP_CODE != "000000" else "111111"
st, d = call("/api/auth/verify-otp", "POST", {"challenge": CHALLENGE, "code": wrong_code})
check("wrong code -> 401", st == 401, f"{st} {d}")
st, d = call("/api/auth/verify-otp", "POST", {"challenge": CHALLENGE, "code": OTP_CODE or ""})
check("correct code -> 200 + token", st == 200 and bool(d.get("token")), f"{st} {d}")
token2 = d.get("token")
st, d = call("/api/auth/verify-otp", "POST", {"challenge": CHALLENGE, "code": OTP_CODE or ""})
check("code cannot be used twice", st == 400 and not d.get("token"), f"{st} {d}")

# The old seeded demo account must no longer exist.
st, d = call("/api/auth/login", "POST", {"student_id": "DIT-2024-001", "password": "password"})
check("demo account removed -> 401", st == 401, f"{st} {d}")

# A second student proves data stays isolated between accounts.
SECOND_ID = "DIT-2025-" + SUFFIX
st, d = call("/api/auth/signup", "POST", {
    "first_name": "Brian", "last_name": "Otieno",
    "email": f"brian.{SUFFIX}@example.com",
    "student_id": SECOND_ID, "programme": "Business",
    "password": "supersecret1", "confirm_password": "supersecret1"})
check("second signup 201", st == 201, f"{st} {d}")
other_token = d.get("token")

# ---------------------------------------------------------------- authenticated reads
print("\n== authenticated reads ==")
st, d = call("/api/student/profile", token=token2)
check("profile 200 with token", st == 200, f"{st} {d}")
check("profile returns name", d.get("student", {}).get("name") == "Amina Wekesa",
      json.dumps(d)[:200])
check("profile returns enrolled programme",
      d.get("student", {}).get("programme") == "Theology", json.dumps(d)[:200])

st, d = call("/api/student/grades", token=token2)
check("new student has no grades", st == 200 and d.get("grades") == [], f"{st} {d}")

st, d = call("/api/student/history", token=token2)
check("new student has 'Account Created' history",
      st == 200 and any(h["title"] == "Account Created" for h in d.get("history", [])),
      f"{st} {d}")

st, d = call("/api/student/grades", token=other_token)
check("second student has no grades", st == 200 and d.get("grades") == [],
      f"{st} {d}")

st, d = call("/api/exams", token=token2)
check("exams list 200", st == 200 and len(d.get("exams", [])) >= 3, f"{st} {d}")
check("exam list hides answer key", "correct_index" not in json.dumps(d))
exams = d.get("exams", [])
available = [e for e in exams if e["status"] == "available" and e["question_count"] > 0]
check("an available exam with questions exists", bool(available), json.dumps(exams)[:300])
EXAM_ID = available[0]["id"] if available else None

# ---------------------------------------------------------------- exam flow
print("\n== exam flow ==")
st, d = call(f"/api/exams/{EXAM_ID}/questions", token=token2)
check("questions 200", st == 200, f"{st} {d}")
check("questions returned", len(d.get("questions", [])) == 10,
      f"{len(d.get('questions', []))}")
check("answer key NOT sent to client",
      "correct_index" not in json.dumps(d) and "correct" not in json.dumps(d),
      json.dumps(d)[:300])

# answer everything correctly by cheating once locally? No — we don't have the key.
# Instead submit a deliberate wrong answer and confirm grading is server-side.
questions = d.get("questions", [])
wrong_answers = {str(q["id"]): (q["options"].__len__() - 1) for q in questions}
st, d = call(f"/api/exams/{EXAM_ID}/submit", "POST", {"answers": wrong_answers}, token=token2)
check("exam submit 200", st == 200, f"{st} {d}")
check("server graded the exam", isinstance(d.get("percentage"), int), f"{st} {d}")
check("submission reports total=10", d.get("total") == 10, f"{d}")
print(f"         -> score {d.get('score')}/{d.get('total')} = {d.get('percentage')}%")

st, d = call(f"/api/exams/{EXAM_ID}/submit", "POST", {"answers": wrong_answers}, token=token2)
check("second submit blocked -> 409", st == 409, f"{st} {d}")

st, d = call("/api/exams", token=token2)
now_completed = [e for e in d.get("exams", []) if e["id"] == EXAM_ID]
check("exam now marked completed with score",
      now_completed and now_completed[0]["status"] == "completed"
      and now_completed[0]["score"] is not None,
      json.dumps(now_completed)[:300])

# different student can still take the same exam
st, d = call(f"/api/exams/{EXAM_ID}/questions", token=other_token)
check("other student can still open the exam", st == 200, f"{st} {d}")

# ---------------------------------------------------------------- public forms
print("\n== public forms ==")
st, d = call("/api/contact", "POST", {
    "name": "Test Person", "email": "test@example.com",
    "phone": "+254700000000", "programme": "ICT", "message": "Hello there"})
check("contact message 201", st == 201, f"{st} {d}")

st, d = call("/api/contact", "POST", {"name": "X", "email": "nope", "message": "hi"})
check("contact rejects bad email", st == 400, f"{st} {d}")

st, d = call("/api/applications/submit", "POST", {
    "first_name": "Jane", "last_name": "Otieno", "email": "jane@example.com",
    "phone": "+256700000000", "country": "Uganda", "programme": "Theology",
    "message": "I want to study.", "terms": True})
check("application 201", st == 201, f"{st} {d}")
check("application returns id + status",
      d.get("data", {}).get("status") == "received", f"{d}")

st, d = call("/api/applications/submit", "POST", {
    "first_name": "Jane", "last_name": "Otieno", "email": "jane@example.com",
    "phone": "+256", "country": "Uganda", "programme": "Theology", "terms": False})
check("application rejects missing terms", st == 400, f"{st} {d}")

st, d = call("/api/events/register", "POST", {
    "event_name": "Open Day", "first_name": "Peter", "last_name": "Mwangi",
    "email": "peter@example.com", "phone": "+254711111111", "country": "Kenya",
    "seats": 2, "agree_terms": True})
check("event booking 201", st == 201, f"{st} {d}")

st, d = call("/api/events/register", "POST", {
    "event_name": "Open Day", "first_name": "Peter", "last_name": "Mwangi",
    "email": "peter@example.com", "phone": "+254", "country": "Kenya",
    "seats": 99, "agree_terms": True})
check("booking rejects seats out of range", st == 400, f"{st} {d}")

# ---------------------------------------------------------------- logout
print("\n== logout ==")
st, d = call("/api/auth/logout", "POST", {}, token=token2)
check("logout 200", st == 200, f"{st} {d}")
st, d = call("/api/student/profile", token=token2)
check("token rejected after logout", st == 401, f"{st} {d}")

# ------------------------------------------------ reset password (student portal)
print("\n== student password reset ==")
SECOND_EMAIL = f"brian.{SUFFIX}@example.com"
st, d = call("/api/auth/reset-password", "POST", {"student_id": SECOND_ID})
check("reset rejects missing fields", st == 400, f"{st} {d}")
st, d = call("/api/auth/reset-password", "POST",
             {"student_id": SECOND_ID, "email": SECOND_EMAIL,
              "password": "abc", "confirm_password": "abc"})
check("reset rejects short password", st == 400, f"{st} {d}")
st, d = call("/api/auth/reset-password", "POST",
             {"student_id": SECOND_ID, "email": SECOND_EMAIL,
              "password": "newsecret1", "confirm_password": "different"})
check("reset rejects mismatched passwords", st == 400, f"{st} {d}")
st, d = call("/api/auth/reset-password", "POST",
             {"student_id": "DIT-NOPE-000", "email": "nobody@example.com",
              "password": "newsecret1", "confirm_password": "newsecret1"})
check("reset rejects unknown student -> 401", st == 401, f"{st} {d}")
# Correct identity (student id + the email they signed up with) wins.
st, d = call("/api/auth/reset-password", "POST",
             {"student_id": SECOND_ID, "email": SECOND_EMAIL,
              "password": "newsecret1", "confirm_password": "newsecret1"})
check("reset with correct identity 200", st == 200, f"{st} {d}")
st, d = call("/api/auth/login", "POST", {"student_id": SECOND_ID, "password": "supersecret1"})
check("old password rejected after reset", st == 401, f"{st} {d}")
st, d = login_with_otp(SECOND_ID, "newsecret1")
check("new password signs in after the code", st == 200 and bool(d.get("token")), f"{st} {d}")
other_token = d.get("token")

# ---------------------------------------------------------------- admin console
print("\n== admin console ==")

ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "admin@ditc.ac.ke")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "DitcAdmin!2026")

req = urllib.request.Request(BASE + "/admin")
try:
    with urllib.request.urlopen(req, timeout=15) as r:
        admin_html = r.read().decode()
    check("admin page 200", r.status == 200)
except Exception as e:
    admin_html = ""
    check("admin page 200", False, str(e))
check("admin page has staff login form", 'id="loginForm"' in admin_html)
check("admin page has forgot-password link", 'id="adminForgotLink"' in admin_html)
check("admin page has staff reset view", 'id="resetView"' in admin_html and 'id="adminResetForm"' in admin_html)
check("admin page is noindex", "noindex" in admin_html)

st, d = call("/api/admin/exams")
check("admin exams 401 without token", st == 401, f"{st} {d}")
st, d = call("/api/admin/login", "POST", {"email": "nobody@ditc.ac.ke", "password": "x"})
check("bogus staff login -> 401", st == 401, f"{st} {d}")

st, d = call("/api/admin/login", "POST",
             {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
if st != 200 and ("127.0.0.1" in BASE or "localhost" in BASE):
    # Bootstrap the staff account locally so the admin checks can run.
    import subprocess
    import sys as _sys
    subprocess.run([_sys.executable, "create_admin.py", "--name", "DITC Admin",
                    "--email", ADMIN_EMAIL, "--password", ADMIN_PASSWORD],
                   capture_output=True, timeout=90)
    st, d = call("/api/admin/login", "POST",
                 {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
check("staff login works", st == 200 and bool(d.get("token")), f"{st} {d}")
admin_token = d.get("token")
check("staff login returns staff object",
      d.get("staff", {}).get("email") == ADMIN_EMAIL, json.dumps(d)[:300])

st, d = call("/api/admin/me", token=admin_token)
check("admin me returns role", d.get("staff", {}).get("role") == "exams admin",
      f"{st} {d}")

# A student session must never unlock the staff API.
st, d = call("/api/admin/exams", token=other_token)
check("student token rejected by admin API", st == 401, f"{st} {d}")

print("\n== admin exam CRUD ==")
ADMIN_EXAM = {
    "course_code": "ADM" + SUFFIX[-4:],
    "title": f"Admin-Created Exam {SUFFIX}",
    "exam_date": "2026-12-01",
    "exam_time": "10:00 AM",
    "duration_min": 45,
    "status": "available",
}
st, d = call("/api/admin/exams", "POST", ADMIN_EXAM, token=admin_token)
check("create exam 201", st == 201, f"{st} {d}")
check("create exam returns id", isinstance(d.get("exam", {}).get("id"), int), f"{d}")
ADMIN_EXAM_ID = d.get("exam", {}).get("id")

st, d = call("/api/admin/exams", "POST", dict(ADMIN_EXAM, title=""), token=admin_token)
check("create rejects empty title", st == 400, f"{st} {d}")
st, d = call("/api/admin/exams", "POST", dict(ADMIN_EXAM, status="weird"), token=admin_token)
check("create rejects bad status", st == 400, f"{st} {d}")
st, d = call("/api/admin/exams", "POST", dict(ADMIN_EXAM, exam_date="next Tuesday"),
             token=admin_token)
check("create rejects bad date", st == 400, f"{st} {d}")

st, d = call(f"/api/admin/exams/{ADMIN_EXAM_ID}/questions", "POST",
             {"question": "What is 2 + 2?", "options": ["3", "4", "5", "6"],
              "correct_index": 1}, token=admin_token)
check("add question 201", st == 201, f"{st} {d}")
st, d = call(f"/api/admin/exams/{ADMIN_EXAM_ID}/questions", "POST",
             {"question": "Pick the largest.", "options": ["1", "2", "3", "4"],
              "correct_index": 3}, token=admin_token)
check("add second question 201", st == 201, f"{st} {d}")

st, d = call(f"/api/admin/exams/{ADMIN_EXAM_ID}/questions", "POST",
             {"question": "Bad?", "options": ["a", "a"], "correct_index": 0},
             token=admin_token)
check("question rejects duplicate options", st == 400, f"{st} {d}")
st, d = call(f"/api/admin/exams/{ADMIN_EXAM_ID}/questions", "POST",
             {"question": "Bad?", "options": ["a", "b"], "correct_index": 5},
             token=admin_token)
check("question rejects out-of-range answer", st == 400, f"{st} {d}")

st, d = call(f"/api/admin/exams/{ADMIN_EXAM_ID}", token=admin_token)
admin_questions = d.get("exam", {}).get("questions", [])
check("admin sees questions with answer key",
      st == 200 and len(admin_questions) == 2
      and "correct_index" in json.dumps(d), f"{st} {d}")
QID_A = admin_questions[0]["id"] if len(admin_questions) == 2 else None
QID_B = admin_questions[1]["id"] if len(admin_questions) == 2 else None

st, d = call("/api/admin/exams", token=admin_token)
mine = [e for e in d.get("exams", []) if e.get("id") == ADMIN_EXAM_ID]
check("dashboard shows new exam with stats",
      mine and mine[0]["question_count"] == 2 and mine[0]["submission_count"] == 0,
      json.dumps(mine)[:300])

# update the exam
st, d = call(f"/api/admin/exams/{ADMIN_EXAM_ID}", "PUT",
             {"duration_min": 30, "status": "scheduled"}, token=admin_token)
check("update exam 200", st == 200 and d.get("exam", {}).get("duration_min") == 30,
      f"{st} {d}")
st, d = call(f"/api/admin/exams/{ADMIN_EXAM_ID}", "PUT",
             {"duration_min": 100000}, token=admin_token)
check("update rejects absurd duration", st == 400, f"{st} {d}")

# students see the exam staff created — with the key withheld
st, d = call("/api/exams", token=other_token)
mine = [e for e in d.get("exams", []) if e.get("id") == ADMIN_EXAM_ID]
check("student list includes admin-created exam",
      mine and mine[0]["status"] == "scheduled" and mine[0]["question_count"] == 2,
      json.dumps(mine)[:300])
check("student exam list hides answer key", "correct_index" not in json.dumps(d))

st, d = call(f"/api/exams/{ADMIN_EXAM_ID}/questions", token=other_token)
check("student opens admin-created exam (2 questions)",
      st == 200 and len(d.get("questions", [])) == 2, f"{st} {d}")
check("answer key NOT sent to student", "correct_index" not in json.dumps(d),
      json.dumps(d)[:300])

# open it and let a student sit it — grading must honour the staff-set key
st, d = call(f"/api/admin/exams/{ADMIN_EXAM_ID}", "PUT",
             {"status": "available"}, token=admin_token)
check("status flipped to available", st == 200, f"{st} {d}")
st, d = call(f"/api/exams/{ADMIN_EXAM_ID}/submit", "POST",
             {"answers": {str(QID_A): 1, str(QID_B): 3}}, token=other_token)
check("student graded 100% against staff answer key",
      st == 200 and d.get("score") == 2 and d.get("total") == 2
      and d.get("percentage") == 100, f"{st} {d}")

# edit a question, then delete question + exam
st, d = call(f"/api/admin/exams/{ADMIN_EXAM_ID}/questions/{QID_A}", "PUT",
             {"question": "What is 2 + 2? (edited)",
              "options": ["3", "4", "5", "6"], "correct_index": 0},
             token=admin_token)
check("update question 200", st == 200, f"{st} {d}")
st, d = call(f"/api/admin/exams/{ADMIN_EXAM_ID}", token=admin_token)
q_a = [q for q in d.get("exam", {}).get("questions", []) if q["id"] == QID_A]
check("edited question keeps new answer key",
      q_a and q_a[0]["correct_index"] == 0 and "edited" in q_a[0]["question"],
      json.dumps(q_a)[:300])

st, d = call(f"/api/admin/exams/{ADMIN_EXAM_ID}/questions/{QID_B}", "DELETE",
             token=admin_token)
check("delete question 200", st == 200, f"{st} {d}")
st, d = call(f"/api/admin/exams/{ADMIN_EXAM_ID}", token=admin_token)
check("question count drops to 1",
      len(d.get("exam", {}).get("questions", [])) == 1, f"{st} {d}")

st, d = call("/api/admin/exams", "DELETE", token=admin_token)
# Path exists (POST) but not for DELETE -> Flask answers 405, or 404 if not.
check("delete exam without id rejected", st in (404, 405), f"{st} {d}")
st, d = call(f"/api/admin/exams/{ADMIN_EXAM_ID}", "DELETE", token=admin_token)
check("delete exam 200", st == 200, f"{st} {d}")
st, d = call(f"/api/admin/exams/{ADMIN_EXAM_ID}", token=admin_token)
check("deleted exam 404 for staff", st == 404, f"{st} {d}")
st, d = call(f"/api/exams/{ADMIN_EXAM_ID}/questions", token=other_token)
check("deleted exam 404 for students", st == 404, f"{st} {d}")
st, d = call("/api/exams", token=other_token)
check("deleted exam gone from student list",
      not [e for e in d.get("exams", []) if e.get("id") == ADMIN_EXAM_ID], f"{st}")

# ---------------------------------------------- staff: students, admissions, attendance, marks, fees
print("\n== staff: students & student IDs ==")
MS_ID = "DIT-CRM-" + SUFFIX
st, d = call("/api/admin/students", token=admin_token)
check("student register 200 for staff", st == 200 and isinstance(d.get("students"), list),
      f"{st} {d}")
st, d = call("/api/admin/students", token=other_token)
check("student token rejected by student register", st == 401, f"{st} {d}")

st, d = call("/api/admin/students", "POST", {
    "student_id": MS_ID, "first_name": "Mercy", "last_name": "Otieno",
    "email": f"mercy.{SUFFIX}@example.com", "phone": "+254700555111",
    "programme": "Business", "level": "Year 2",
}, token=admin_token)
check("staff creates a student", st == 201 and d.get("student", {}).get("student_id") == MS_ID,
      f"{st} {d}")
check("staff-created student gets an initial password", bool(d.get("temp_password")),
      json.dumps(d)[:200])

st, d = call("/api/admin/students", "POST", {
    "student_id": MS_ID, "first_name": "Dup", "last_name": "Student",
    "email": f"dup.{SUFFIX}@example.com", "programme": "Business",
}, token=admin_token)
check("duplicate Student ID -> 409", st == 409, f"{st} {d}")

st, d = call("/api/admin/students", "POST", {
    "first_name": "No", "last_name": "Programme",
    "email": f"nop.{SUFFIX}@example.com",
}, token=admin_token)
check("student without programme rejected", st == 400, f"{st} {d}")

st, d = call("/api/admin/students", token=admin_token)
row = next((s for s in d.get("students", []) if s["student_id"] == MS_ID), None)
check("created student appears in register", row is not None, json.dumps(d)[:200])

st, d = call(f"/api/admin/students/{MS_ID}/issue-id", "POST", {}, token=admin_token)
check("issue Student ID 200", st == 200 and d.get("id_issued_on"), f"{st} {d}")

st, d = call(f"/api/admin/students/{MS_ID}", "PUT",
             {"first_name": "Mercy", "last_name": "Otieno-Achieng", "level": "Year 3"},
             token=admin_token)
check("staff edits a student", st == 200
      and d.get("student", {}).get("last_name") == "Otieno-Achieng"
      and d.get("student", {}).get("level") == "Year 3", f"{st} {d}")

st, d = call(f"/api/admin/students/{MS_ID}", "PUT", {"level": "Year 9"}, token=admin_token)
check("invalid level rejected", st == 400, f"{st} {d}")

print("\n== staff: attendance ==")
SESSION = "2026-01-15"
st, d = call(f"/api/admin/attendance?course_code=BUS101&session_date={SESSION}",
             token=admin_token)
check("attendance roster 200", st == 200 and isinstance(d.get("roster"), list), f"{st} {d}")
check("roster includes the new student",
      any(s["student_id"] == MS_ID for s in d.get("roster", [])), json.dumps(d)[:200])
st, d = call("/api/admin/attendance", "GET", token=admin_token)
check("attendance requires a course", st == 400, f"{st} {d}")

st, d = call("/api/admin/attendance", "POST", {
    "course_code": "BUS101", "session_date": SESSION,
    "records": [{"student_id": MS_ID, "status": "late", "notes": "Traffic"}],
}, token=admin_token)
check("save attendance 200", st == 200 and d.get("saved") == 1, f"{st} {d}")

st, d = call(f"/api/admin/attendance?course_code=BUS101&session_date={SESSION}",
             token=admin_token)
rec = next((s for s in d.get("roster", []) if s["student_id"] == MS_ID), None)
check("saved attendance appears on the roster", rec is not None and rec["status"] == "late",
      json.dumps(d)[:250])

st, d = call("/api/admin/attendance", "POST", {
    "course_code": "BUS101", "session_date": SESSION,
    "records": [{"student_id": MS_ID, "status": "holiday"}],
}, token=admin_token)
check("invalid attendance status rejected", st == 400, f"{st} {d}")

st, d = call(f"/api/admin/attendance/summary?student_id={MS_ID}", token=admin_token)
check("attendance summary groups by course",
      st == 200 and d.get("courses") and d["courses"][0]["rate"] == 100, f"{st} {d}")

print("\n== staff: marks & reports ==")
st, d = call("/api/admin/grades", "POST", {
    "student_id": MS_ID, "course_code": "BUS101", "course_name": "Business Management",
    "percentage": 78,
}, token=admin_token)
check("record a mark", st == 201 and d.get("grade", {}).get("grade") == "A"
      and d.get("grade", {}).get("status") == "Pass", f"{st} {d}")
GRADE_ID = d.get("grade", {}).get("id")

st, d = call("/api/admin/grades", "POST", {
    "student_id": MS_ID, "course_code": "BUS101", "course_name": "Business Management",
    "percentage": 60,
}, token=admin_token)
check("duplicate course mark -> 409", st == 409, f"{st} {d}")
st, d = call("/api/admin/grades", "POST", {
    "student_id": MS_ID, "course_code": "BUS102", "course_name": "Accounting",
    "percentage": 120,
}, token=admin_token)
check("mark above 100 rejected", st == 400, f"{st} {d}")

st, d = call(f"/api/admin/grades/{GRADE_ID}", "PUT", {"percentage": 55}, token=admin_token)
check("edit a mark recomputes grade", st == 200
      and d.get("grade", {}).get("grade") == "C"
      and d.get("grade", {}).get("status") == "Pass", f"{st} {d}")

st, d = call(f"/api/admin/grades?student_id={MS_ID}", token=admin_token)
st, d = call(f"/api/admin/grades/{GRADE_ID}", "PUT", {"grade": "B"}, token=admin_token)
check("staff can still override the letter", st == 200
      and d.get("grade", {}).get("grade") == "B", f"{st} {d}")
st, d = call(f"/api/admin/grades/{GRADE_ID}", "PUT", {"percentage": 55}, token=admin_token)
check("mark follows the percentage once the override is cleared", st == 200
      and d.get("grade", {}).get("grade") == "C", f"{st} {d}")

st, d = call(f"/api/admin/grades?student_id={MS_ID}", token=admin_token)
check("student marks list", st == 200 and len(d.get("grades", [])) == 1, f"{st} {d}")

print("\n== staff: fees & payments ==")
st, d = call("/api/admin/fees", "POST", {
    "student_id": MS_ID, "description": "Semester tuition", "term": "Semester 1, 2026",
    "amount": 25000, "due_date": "2026-02-01",
}, token=admin_token)
check("create an invoice", st == 201 and d.get("invoice", {}).get("balance") == 25000,
      f"{st} {d}")
INVOICE_ID = d.get("invoice", {}).get("id")

st, d = call(f"/api/admin/fees/{INVOICE_ID}/payments", "POST",
             {"amount": 10000, "method": "mpesa", "reference": "MPESA-TEST"}, token=admin_token)
check("record a payment", st == 201 and d.get("invoice", {}).get("balance") == 15000,
      f"{st} {d}")
PAYMENT_ID = d.get("payment", {}).get("id")

st, d = call(f"/api/admin/fees/{INVOICE_ID}/payments", "POST",
             {"amount": 999999}, token=admin_token)
check("overpayment rejected", st == 400, f"{st} {d}")

st, d = call(f"/api/admin/fees?student_id={MS_ID}", token=admin_token)
check("fee ledger totals the balance", st == 200
      and d.get("summary", {}).get("billed") == 25000
      and d.get("summary", {}).get("paid") == 10000
      and d.get("summary", {}).get("balance") == 15000, f"{st} {d}")

st, d = call(f"/api/admin/fees/{INVOICE_ID}", "PUT", {"status": "waived"}, token=admin_token)
check("waive an invoice", st == 200 and d.get("invoice", {}).get("status") == "waived",
      f"{st} {d}")
st, d = call(f"/api/admin/fees/{INVOICE_ID}", "PUT", {"status": "unpaid"}, token=admin_token)
check("invoice can be made payable again", st == 200, f"{st} {d}")

print("\n== staff: report card payload & ID re-issue ==")
st, d = call(f"/api/admin/reports/{MS_ID}", token=admin_token)
check("report card payload 200", st == 200, f"{st} {d}")
check("report carries marks, attendance and fees",
      len(d.get("grades", [])) == 1
      and d.get("attendance", {}).get("rate") == 100
      and d.get("fees", {}).get("balance") == 15000
      and d.get("average") == 55, json.dumps(d)[:400])

NEW_MS_ID = "DIT-CRM2-" + SUFFIX
st, d = call(f"/api/admin/students/{MS_ID}", "PUT", {"student_id": NEW_MS_ID}, token=admin_token)
check("Student ID can be re-issued", st == 200
      and d.get("student", {}).get("student_id") == NEW_MS_ID, f"{st} {d}")
st, d = call(f"/api/admin/reports/{MS_ID}", token=admin_token)
check("old Student ID is gone", st == 404, f"{st} {d}")
st, d = call(f"/api/admin/reports/{NEW_MS_ID}", token=admin_token)
check("marks and fees follow the new ID",
      st == 200 and len(d.get("grades", [])) == 1
      and d.get("fees", {}).get("balance") == 15000, f"{st} {d}")
st, d = call(f"/api/admin/grades?student_id={MS_ID}", token=admin_token)
check("no orphaned marks under the old ID", st == 200 and d.get("grades") == [], f"{st} {d}")

print("\n== staff: admissions ==")
APPLICANT_EMAIL = f"applicant.{SUFFIX}@example.com"
st, d = call("/api/applications/submit", "POST", {
    "first_name": "Peter", "last_name": "Kamau", "email": APPLICANT_EMAIL,
    "phone": "+254711222333", "country": "Kenya", "programme": "ICT",
    "message": "I would like to join.", "terms": True,
})
check("public application accepted", st == 201, f"{st} {d}")
APP_ID = d.get("data", {}).get("id")

st, d = call("/api/admin/applications", token=admin_token)
check("staff sees applications", st == 200
      and any(a["id"] == APP_ID for a in d.get("applications", [])), f"{st} {d}")
st, d = call(f"/api/admin/applications/{APP_ID}", "PUT", {"status": "reviewing"},
             token=admin_token)
check("application status can be advanced", st == 200
      and d.get("application", {}).get("status") == "reviewing", f"{st} {d}")

st, d = call(f"/api/admin/applications/{APP_ID}/enroll", "POST", {"level": "Year 1"},
             token=admin_token)
check("application enrols into a student", st == 201
      and d.get("student", {}).get("email") == APPLICANT_EMAIL
      and bool(d.get("temp_password")), f"{st} {d}")
ENROLLED_ID = d.get("student", {}).get("student_id")
TEMP_ENROLL_PW = d.get("temp_password")
st, d = call(f"/api/admin/applications/{APP_ID}/enroll", "POST", {}, token=admin_token)
check("second enrolment refused -> 409", st == 409, f"{st} {d}")

st, d = login_with_otp(APPLICANT_EMAIL, TEMP_ENROLL_PW)
check("enrolled student signs in with the initial password",
      st == 200 and bool(d.get("token")), f"{st} {d}")

print("\n== staff: delete student cascades ==")
st, d = call(f"/api/admin/students/{NEW_MS_ID}", "DELETE", token=admin_token)
check("delete student 200", st == 200, f"{st} {d}")
st, d = call(f"/api/admin/reports/{NEW_MS_ID}", token=admin_token)
check("deleted student gone", st == 404, f"{st} {d}")
if ENROLLED_ID:
    st, d = call(f"/api/admin/students/{ENROLLED_ID}", "DELETE", token=admin_token)
    check("delete enrolled applicant 200", st == 200, f"{st} {d}")
    st, d = call("/api/admin/applications", token=admin_token)
    linked = next((a for a in d.get("applications", []) if a["id"] == APP_ID), {})
    check("deleting the student unlinks the application",
          linked.get("enrolled_student_id") in (None, "")
          and linked.get("status") == "admitted", f"{st} {linked}")
    st, d = call(f"/api/admin/applications/{APP_ID}/enroll", "POST", {"level": "Year 1"},
                 token=admin_token)
    check("applicant can be re-enrolled after deletion", st == 201, f"{st} {d}")
    REENROLLED_ID = d.get("student", {}).get("student_id")
    if REENROLLED_ID:
        st, d = call(f"/api/admin/students/{REENROLLED_ID}", "DELETE", token=admin_token)
        check("re-enrolled student cleaned up", st == 200, f"{st} {d}")

# staff logout
st, d = call("/api/admin/logout", "POST", {}, token=admin_token)
check("staff logout 200", st == 200, f"{st} {d}")
st, d = call("/api/admin/exams", token=admin_token)
check("staff token rejected after logout", st == 401, f"{st} {d}")

# ---------------------------------------------- reset password (admin portal)
print("\n== staff password reset ==")
TEMP_PW = "TempReset!123"
st, d = call("/api/admin/reset-password", "POST", {"email": ADMIN_EMAIL})
check("staff reset rejects missing fields", st == 400, f"{st} {d}")
st, d = call("/api/admin/reset-password", "POST",
             {"email": ADMIN_EMAIL, "name": "DITC Admin",
              "password": "abc", "confirm_password": "abc"})
check("staff reset rejects short password", st == 400, f"{st} {d}")
st, d = call("/api/admin/reset-password", "POST",
             {"email": ADMIN_EMAIL, "name": "DITC Admin",
              "password": TEMP_PW, "confirm_password": "nope"})
check("staff reset rejects mismatch", st == 400, f"{st} {d}")
st, d = call("/api/admin/reset-password", "POST",
             {"email": "ghost@ditc.ac.ke", "name": "Nobody",
              "password": TEMP_PW, "confirm_password": TEMP_PW})
check("staff reset rejects unknown identity -> 401", st == 401, f"{st} {d}")
st, d = call("/api/admin/reset-password", "POST",
             {"email": ADMIN_EMAIL, "name": "wrong name",
              "password": TEMP_PW, "confirm_password": TEMP_PW})
check("staff reset rejects wrong name -> 401", st == 401, f"{st} {d}")
st, d = call("/api/admin/reset-password", "POST",
             {"email": ADMIN_EMAIL, "name": "DITC Admin",
              "password": TEMP_PW, "confirm_password": TEMP_PW})
check("staff reset with correct identity 200", st == 200, f"{st} {d}")
st, d = call("/api/admin/login", "POST", {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
check("old staff password rejected after reset", st == 401, f"{st} {d}")
st, d = call("/api/admin/login", "POST", {"email": ADMIN_EMAIL, "password": TEMP_PW})
check("new staff password signs in", st == 200 and bool(d.get("token")), f"{st} {d}")
admin_token = d.get("token")
st, d = call("/api/admin/logout", "POST", {}, token=admin_token)
check("staff can log out after reset", st == 200, f"{st} {d}")
# Restore the original password so the suite stays re-runnable.
st, d = call("/api/admin/reset-password", "POST",
             {"email": ADMIN_EMAIL, "name": "DITC Admin",
              "password": ADMIN_PASSWORD, "confirm_password": ADMIN_PASSWORD})
check("staff password restored for re-runs", st == 200, f"{st} {d}")
st, d = call("/api/admin/login", "POST", {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
check("restored staff password signs in", st == 200 and bool(d.get("token")), f"{st} {d}")
admin_token = d.get("token")
st, d = call("/api/admin/logout", "POST", {}, token=admin_token)
check("final staff logout 200", st == 200, f"{st} {d}")

# ---------------------------------------------- news & events (staff publish)
print("\n== news & events ==")
st, d = call("/api/news")
news_rows = d.get("news", [])
BASE_NEWS = len(news_rows) if st == 200 else -1
check("public news list 200", st == 200 and BASE_NEWS >= 0, f"{st} {d}")
check("news items carry title/body/created_at",
      all(all(k in n for k in ("title", "body", "created_at")) for n in news_rows),
      json.dumps(news_rows)[:200])
st, d = call("/api/events")
event_rows = d.get("events", [])
BASE_EVENTS = len(event_rows) if st == 200 else -1
check("public events list 200", st == 200 and BASE_EVENTS >= 0, f"{st} {d}")
check("events carry title/event_date/description",
      all(all(k in e for k in ("title", "event_date", "description"))
          for e in event_rows), json.dumps(event_rows)[:200])

st, d = call("/api/admin/news", "POST", {"title": "x", "body": "y"})
check("anonymous cannot create news -> 401", st == 401, f"{st} {d}")
st, d = call("/api/admin/events", "POST", {"title": "x"})
check("anonymous cannot create event -> 401", st == 401, f"{st} {d}")

st, d = call("/api/admin/login", "POST",
             {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
check("staff login for content section", st == 200 and bool(d.get("token")),
      f"{st} {d}")
content_token = d.get("token")

# create --------------------------------------------------------------
st, d = call("/api/admin/news", "POST",
             {"title": "Suite test news", "body": "Body written by the suite.",
              "image": "https://example.com/news.jpg"}, token=content_token)
check("staff creates news 201", st == 201 and d.get("news", {}).get("id"),
      f"{st} {d}")
NEWS_ID = d.get("news", {}).get("id")
st, d = call("/api/news")
check("new item appears on public news feed",
      any(n.get("id") == NEWS_ID for n in d.get("news", [])),
      json.dumps(d)[:300])
check("public news never exposes status internals as drafts",
      all(n.get("status", "published") == "published" for n in d.get("news", [])))

# validation ----------------------------------------------------------
st, d = call("/api/admin/news", "POST", {"body": "no title"}, token=content_token)
check("news without title rejected 400", st == 400, f"{st} {d}")
st, d = call("/api/admin/news", "POST", {"title": "t"}, token=content_token)
check("news without body rejected 400", st == 400, f"{st} {d}")
st, d = call("/api/admin/news", "POST",
             {"title": "t", "body": "b", "status": "weird"}, token=content_token)
check("news rejects unknown status 400", st == 400, f"{st} {d}")
st, d = call("/api/admin/events", "POST", {"title": "t"}, token=content_token)
check("event without date rejected 400", st == 400, f"{st} {d}")
st, d = call("/api/admin/events", "POST",
             {"title": "t", "description": "d", "event_date": "15/01/2027"},
             token=content_token)
check("event rejects malformed date 400", st == 400, f"{st} {d}")
st, d = call("/api/admin/news", "POST", {"title": "t", "body": "b"},
             token="bogus-token")
check("bogus staff token rejected 401", st == 401, f"{st} {d}")

# drafts stay off the public site --------------------------------------
st, d = call("/api/admin/news", "POST",
             {"title": "Draft item", "body": "Not public yet.", "status": "draft"},
             token=content_token)
DRAFT_ID = d.get("news", {}).get("id")
check("staff can save a draft 201", st == 201 and DRAFT_ID, f"{st} {d}")
st, d = call("/api/news")
check("draft is NOT on the public feed",
      not any(n.get("id") == DRAFT_ID for n in d.get("news", [])),
      json.dumps(d)[:300])
st, d = call(f"/api/admin/news/{DRAFT_ID}", "PUT", {"status": "published"},
             token=content_token)
check("publishing the draft 200", st == 200, f"{st} {d}")
st, d = call("/api/news")
check("published item now public",
      any(n.get("id") == DRAFT_ID for n in d.get("news", [])),
      json.dumps(d)[:300])

# edit ----------------------------------------------------------------
st, d = call(f"/api/admin/news/{NEWS_ID}", "PUT",
             {"title": "Suite test news (edited)"}, token=content_token)
check("staff edits news 200", st == 200, f"{st} {d}")
st, d = call("/api/news")
check("edit visible publicly",
      any("(edited)" in n.get("title", "") for n in d.get("news", [])),
      json.dumps(d)[:300])

# events create + public visibility ------------------------------------
st, d = call("/api/admin/events", "POST",
             {"title": "Suite test event", "description": "Desc",
              "event_date": "2027-03-04", "event_time": "10:00 AM",
              "location": "Main Hall"}, token=content_token)
check("staff creates event 201", st == 201 and d.get("event", {}).get("id"),
      f"{st} {d}")
EVENT_ID = d.get("event", {}).get("id")
st, d = call("/api/events")
check("event appears on public events feed",
      any(e.get("id") == EVENT_ID for e in d.get("events", [])),
      json.dumps(d)[:300])
check("homepage events grid wired for JS",
      'id="eventsGrid"' in html)
check("homepage has no hardcoded demo event cards",
      'class="event-card"' not in html,
      f"{html.count('class=\"event-card\"')} static cards still in the template")
check("homepage news section present", 'id="news"' in html and
      'id="newsGrid"' in html)
with urllib.request.urlopen(urllib.request.Request(
        BASE + "/static/js/site.js"), timeout=15) as r:
    site_js = r.read().decode()
check("events grid clears itself when nothing is published",
      "No upcoming events right now" in site_js and
      "keep the static fallback cards" not in site_js)
check("public content refetches after admin edits",
      "cache: 'no-store'" in site_js and "pageshow" in site_js)

# cleanup -------------------------------------------------------------
st, d = call(f"/api/admin/news/{NEWS_ID}", "DELETE", token=content_token)
check("delete news 200", st == 200, f"{st} {d}")
st, d = call(f"/api/admin/news/{NEWS_ID}", "DELETE", token=content_token)
check("deleting same news again 404", st == 404, f"{st} {d}")
st, d = call(f"/api/admin/events/{EVENT_ID}", "DELETE", token=content_token)
check("delete event 200", st == 200, f"{st} {d}")
st, d = call(f"/api/admin/news/{DRAFT_ID}", "DELETE", token=content_token)
check("delete draft 200", st == 200, f"{st} {d}")
st, d = call("/api/news")
check("news count restored", len(d.get("news", [])) == BASE_NEWS,
      f"{len(d.get('news', []))} != {BASE_NEWS}")
st, d = call("/api/events")
check("events count restored", len(d.get("events", [])) == BASE_EVENTS,
      f"{len(d.get('events', []))} != {BASE_EVENTS}")
st, d = call("/api/admin/logout", "POST", {}, token=content_token)
check("staff logs out of content section", st == 200, f"{st} {d}")

# ---------------------------------------------------------------- RBAC + courses
print("\n== roles & permissions ==")
import sqlite3
import subprocess
import sys

st, d = call("/api/admin/login", "POST",
             {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
rbac_token = d.get("token")
check("administrator signs in for RBAC checks", st == 200 and rbac_token, f"{st} {d}")
st, d = call("/api/admin/me", token=rbac_token)
admin_perms = d.get("staff", {}).get("permissions") or []
check("me returns the role's permissions",
      "students:manage" in admin_perms and "fees:manage" in admin_perms
      and "content:manage" in admin_perms, json.dumps(d)[:300])
check("legacy 'exams admin' role maps to administrator",
      d.get("staff", {}).get("role_key") == "administrator", json.dumps(d)[:300])

FIN_EMAIL = f"finance.{SUFFIX}@ditc.ac.ke"
subprocess.run([sys.executable, "create_admin.py", "--name", "Finance Test",
                "--email", FIN_EMAIL, "--password", "FinancePass!1",
                "--role", "finance officer"], capture_output=True, timeout=120)
st, d = call("/api/admin/login", "POST",
             {"email": FIN_EMAIL, "password": "FinancePass!1"})
check("finance officer can sign in", st == 200 and d.get("token"), f"{st} {d}")
fin_token = d.get("token")
check("finance role arrives with only its permissions",
      "fees:manage" in (d.get("staff", {}).get("permissions") or [])
      and "students:manage" not in (d.get("staff", {}).get("permissions") or []))

st, d = call("/api/admin/fees", token=fin_token)
check("finance officer opens fees", st == 200, f"{st} {d}")
st, d = call("/api/admin/dashboard", token=fin_token)
check("finance officer opens the dashboard", st == 200, f"{st} {d}")
st, d = call("/api/admin/students", token=fin_token)
check("finance officer can look up students", st == 200, f"{st} {d}")
st, d = call("/api/admin/students", "POST", {"first_name": "No"}, token=fin_token)
check("finance officer cannot admit students (403)", st == 403, f"{st} {d}")
check("403 names the missing permission",
      d.get("required") == ["students:manage"], json.dumps(d)[:300])
st, d = call("/api/admin/exams", token=fin_token)
check("finance officer blocked from exams (403)", st == 403, f"{st} {d}")
st, d = call("/api/admin/courses", token=fin_token)
check("finance officer blocked from courses (403)", st == 403, f"{st} {d}")

print("\n== courses ==")
st, d = call("/api/admin/courses", token=rbac_token)
check("course register 200", st == 200 and isinstance(d.get("courses"), list),
      f"{st} {d}")
check("course register lists staff for the lecturer picker",
      isinstance(d.get("lecturers"), list) and len(d["lecturers"]) >= 1,
      json.dumps(d)[:300])
lecturer_id = d["lecturers"][0]["id"] if d.get("lecturers") else None

COURSE_CODE = "TST" + SUFFIX[-4:]
st, d = call("/api/admin/courses", "POST",
             {"code": COURSE_CODE, "title": "Suite Test Course",
              "programme": "Business", "level": "Year 1",
              "semester": "2026/2027 Semester 1", "lecturer_id": lecturer_id,
              "credit_hours": 3, "status": "active"}, token=rbac_token)
check("create course 201", st == 201, f"{st} {d}")
COURSE_ID = d.get("course", {}).get("id")
check("course keeps lecturer, credits and code",
      d.get("course", {}).get("lecturer_id") == lecturer_id
      and d.get("course", {}).get("credit_hours") == 3
      and d.get("course", {}).get("code") == COURSE_CODE, json.dumps(d)[:300])

st, d = call("/api/admin/courses", "POST",
             {"code": COURSE_CODE, "title": "Duplicate"}, token=rbac_token)
check("duplicate course code 409", st == 409, f"{st} {d}")
st, d = call("/api/admin/courses", "POST",
             {"code": "!", "title": "Bad code"}, token=rbac_token)
check("invalid course code 400", st == 400, f"{st} {d}")
st, d = call("/api/admin/courses", "POST",
             {"code": "OK" + SUFFIX[-4:], "title": ""}, token=rbac_token)
check("course without a title 400", st == 400, f"{st} {d}")
st, d = call("/api/admin/courses", "POST",
             {"code": "OK" + SUFFIX[-4:], "title": "Bad lecturer",
              "lecturer_id": 999999}, token=rbac_token)
check("unknown lecturer 400", st == 400, f"{st} {d}")

st, d = call(f"/api/admin/courses/{COURSE_ID}", "PUT",
             {"title": "Suite Test Course (edited)", "status": "archived"},
             token=rbac_token)
check("edit course 200", st == 200
      and d.get("course", {}).get("title") == "Suite Test Course (edited)"
      and d.get("course", {}).get("status") == "archived", f"{st} {d}")

# A course with an exam attached must be archived, not deleted.
st, d = call("/api/admin/exams", "POST",
             {"course_code": COURSE_CODE, "title": "Course link exam",
              "exam_date": "2027-04-01", "exam_time": "09:00 AM",
              "duration_min": 30, "status": "scheduled"}, token=rbac_token)
LINK_EXAM_ID = d.get("exam", {}).get("id")
conn = sqlite3.connect(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    "ditc.db"))
conn.execute("UPDATE exams SET course_id = ? WHERE id = ?",
             (COURSE_ID, LINK_EXAM_ID))
conn.commit()
conn.close()
st, d = call(f"/api/admin/courses/{COURSE_ID}", "DELETE", token=rbac_token)
check("delete refused while an exam references the course (409)", st == 409,
      f"{st} {d}")
call(f"/api/admin/exams/{LINK_EXAM_ID}", "DELETE", token=rbac_token)
st, d = call(f"/api/admin/courses/{COURSE_ID}", "DELETE", token=rbac_token)
check("delete unused course 200", st == 200, f"{st} {d}")
st, d = call(f"/api/admin/courses/{COURSE_ID}", "DELETE", token=rbac_token)
check("deleting the same course again 404", st == 404, f"{st} {d}")

print("\n== timetable & invigilation ==")
import permissions as permission_rules

check("registrar may edit the timetable",
      "timetable:manage" in permission_rules.permissions_for("registrar"))
check("principal timetable is read-only",
      "timetable:view" in permission_rules.permissions_for("principal")
      and "timetable:manage" not in permission_rules.permissions_for("principal"))
check("lecturer sees the timetable without editing it",
      "timetable:view" in permission_rules.permissions_for("lecturer")
      and "timetable:manage" not in permission_rules.permissions_for("lecturer"))
check("examinations officer runs invigilation",
      "invigilation:manage" in permission_rules.permissions_for("examinations officer"))
check("registrar sees invigilation but cannot edit it",
      "invigilation:view" in permission_rules.permissions_for("registrar")
      and "invigilation:manage" not in permission_rules.permissions_for("registrar"))
check("principal invigilation is read-only",
      "invigilation:view" in permission_rules.permissions_for("principal")
      and "invigilation:manage" not in permission_rules.permissions_for("principal"))

REG_EMAIL = f"registrar.{SUFFIX}@ditc.ac.ke"
OFFICER_EMAIL = f"exams.{SUFFIX}@ditc.ac.ke"
subprocess.run([sys.executable, "create_admin.py", "--name", "Registrar Test",
                "--email", REG_EMAIL, "--password", "RegistrarPass!1",
                "--role", "registrar"], capture_output=True, timeout=120)
subprocess.run([sys.executable, "create_admin.py", "--name", "Officer Test",
                "--email", OFFICER_EMAIL, "--password", "OfficerPass!1",
                "--role", "examinations officer"], capture_output=True, timeout=120)
st, d = call("/api/admin/login", "POST",
             {"email": REG_EMAIL, "password": "RegistrarPass!1"})
reg_token = d.get("token")
check("registrar signs in for timetable checks", st == 200 and reg_token, f"{st} {d}")
st, d = call("/api/admin/login", "POST",
             {"email": OFFICER_EMAIL, "password": "OfficerPass!1"})
off_token = d.get("token")
check("examinations officer signs in", st == 200 and off_token, f"{st} {d}")

st, d = call("/api/admin/timetable", token=reg_token)
check("registrar opens the timetable",
      st == 200 and isinstance(d.get("slots"), list)
      and isinstance(d.get("halls"), list), f"{st} {d}")
check("timetable offers courses from the register",
      bool((d.get("courses") or [{}])[0].get("id")), json.dumps(d)[:300])
SLOT_COURSE_ID = (d.get("courses") or [{}])[0].get("id")

HALL_NAME = "Suite Hall " + SUFFIX
st, d = call("/api/admin/halls", "POST",
             {"name": HALL_NAME, "location": "Block T", "capacity": 120},
             token=reg_token)
check("registrar adds a lecture hall", st == 201, f"{st} {d}")
HALL_ID = d.get("hall", {}).get("id")
st, d = call("/api/admin/halls", "POST", {"name": HALL_NAME}, token=reg_token)
check("duplicate hall name 409", st == 409, f"{st} {d}")
st, d = call("/api/admin/halls", "POST", {"name": ""}, token=reg_token)
check("hall without a name 400", st == 400, f"{st} {d}")

st, d = call("/api/admin/timetable", "POST",
             {"course_id": SLOT_COURSE_ID, "hall_id": HALL_ID,
              "day_of_week": "Monday", "start_time": "09:00",
              "end_time": "10:30", "semester": "Suite Semester"},
             token=reg_token)
check("registrar schedules a class in a hall", st == 201
      and d.get("slot", {}).get("hall_name") == HALL_NAME, f"{st} {d}")
SLOT_ID = d.get("slot", {}).get("id")
st, d = call("/api/admin/timetable", "POST",
             {"course_id": SLOT_COURSE_ID, "hall_id": HALL_ID,
              "day_of_week": "Monday", "start_time": "10:00",
              "end_time": "11:00"}, token=reg_token)
check("hall double-booking 409", st == 409, f"{st} {d}")
st, d = call("/api/admin/timetable", "POST",
             {"course_id": SLOT_COURSE_ID, "day_of_week": "Tuesday",
              "start_time": "11:00", "end_time": "10:00"}, token=reg_token)
check("class ending before it starts 400", st == 400, f"{st} {d}")

st, d = call("/api/admin/invigilation", "POST",
             {"exam_id": 1, "staff_id": 1}, token=reg_token)
check("registrar cannot assign invigilators (403)", st == 403, f"{st} {d}")
check("403 names the invigilation permission",
      d.get("required") == ["invigilation:manage"], json.dumps(d)[:300])
st, d = call("/api/admin/halls", "POST", {"name": "Officer Hall " + SUFFIX},
             token=off_token)
check("examinations officer cannot add halls (403)", st == 403, f"{st} {d}")

st, d = call("/api/admin/timetable", token=off_token)
check("examinations officer can read the timetable", st == 200, f"{st} {d}")
st, d = call("/api/admin/invigilation", token=off_token)
check("examinations officer opens the roster",
      st == 200 and isinstance(d.get("assignments"), list)
      and isinstance(d.get("exams"), list) and isinstance(d.get("staff"), list),
      f"{st} {d}")
ROSTER_EXAM = (d.get("exams") or [{}])[0]
ROSTER_STAFF = (d.get("staff") or [{}])[0]

st, d = call("/api/admin/invigilation", "POST",
             {"exam_id": ROSTER_EXAM.get("id"), "staff_id": ROSTER_STAFF.get("id"),
              "hall_id": HALL_ID}, token=off_token)
check("examinations officer assigns an invigilator", st == 201
      and d.get("invigilation", {}).get("hall_name") == HALL_NAME, f"{st} {d}")
INVIGILATION_ID = d.get("invigilation", {}).get("id")
st, d = call("/api/admin/invigilation", "POST",
             {"exam_id": ROSTER_EXAM.get("id"), "staff_id": ROSTER_STAFF.get("id")},
             token=off_token)
check("duplicate invigilator 409", st == 409, f"{st} {d}")
st, d = call("/api/admin/invigilation", "POST",
             {"exam_id": 999999, "staff_id": ROSTER_STAFF.get("id")},
             token=off_token)
check("unknown examination 400", st == 400, f"{st} {d}")
st, d = call("/api/admin/invigilation", token=reg_token)
check("registrar sees the invigilation roster",
      st == 200 and any(a.get("id") == INVIGILATION_ID
                        for a in d.get("assignments", [])), f"{st} {d}")

st, d = call(f"/api/admin/halls/{HALL_ID}", "DELETE", token=reg_token)
check("hall in use cannot be deleted (409)", st == 409, f"{st} {d}")
st, d = call(f"/api/admin/invigilation/{INVIGILATION_ID}", "DELETE",
             token=reg_token)
check("registrar cannot delete assignments (403)", st == 403, f"{st} {d}")
st, d = call(f"/api/admin/invigilation/{INVIGILATION_ID}", "DELETE",
             token=off_token)
check("examinations officer removes an assignment", st == 200, f"{st} {d}")
st, d = call(f"/api/admin/timetable/{SLOT_ID}", "DELETE", token=reg_token)
check("registrar removes a class", st == 200, f"{st} {d}")
st, d = call(f"/api/admin/halls/{HALL_ID}", "DELETE", token=reg_token)
check("unused hall deletes", st == 200, f"{st} {d}")
st, d = call(f"/api/admin/halls/{HALL_ID}", "DELETE", token=reg_token)
check("deleting the same hall again 404", st == 404, f"{st} {d}")

print("\n== timetable cleanup ==")
conn = sqlite3.connect(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    "ditc.db"))
for email in (REG_EMAIL, OFFICER_EMAIL):
    row = conn.execute("SELECT id FROM staff WHERE email = ?", (email,)).fetchone()
    if row:
        conn.execute("DELETE FROM staff_sessions WHERE staff_id = ?", (row[0],))
        conn.execute("DELETE FROM staff WHERE id = ?", (row[0],))
conn.commit()
conn.close()
call("/api/admin/logout", "POST", {}, token=reg_token)
call("/api/admin/logout", "POST", {}, token=off_token)
check("timetable test accounts removed", True)

# Remove the role-test account so a suite run leaves no extra staff.
conn = sqlite3.connect(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    "ditc.db"))
row = conn.execute("SELECT id FROM staff WHERE email = ?", (FIN_EMAIL,)).fetchone()
if row:
    conn.execute("DELETE FROM staff_sessions WHERE staff_id = ?", (row[0],))
    conn.execute("DELETE FROM staff WHERE id = ?", (row[0],))
    conn.commit()
conn.close()
call("/api/admin/logout", "POST", {}, token=rbac_token)
call("/api/admin/logout", "POST", {}, token=fin_token)

# ---------------------------------------------------- Google sign-in
print("\n== google sign-in ==")
req = urllib.request.Request(BASE + "/")
with urllib.request.urlopen(req, timeout=15) as r:
    ghtml = r.read().decode()
google_configured = 'data-client-id="' in ghtml
if google_configured:
    check("portal has Google sign-in button", 'id="googleButton"' in ghtml)
    check("portal has Google error slot", 'id="googleError"' in ghtml)
    check("GSI script loaded", "accounts.google.com/gsi/client" in ghtml)
    check("client id injected for GSI", 'data-client-id="' in ghtml,
          "no data-client-id attribute")
else:
    # Server started without GOOGLE_CLIENT_ID: the button must be hidden, not broken.
    check("portal hides Google sign-in when unconfigured",
          'id="googleButton"' not in ghtml and 'id="googleError"' not in ghtml,
          "button rendered without a client id")

st, d = call("/api/auth/google", "POST", {})
check("google rejects missing credential 400", st == 400, f"{st} {d}")
st, d = call("/api/auth/google", "POST", {"credential": "garbage.jwt.token"})
check("google rejects forged credential (401/503)", st in (401, 503), f"{st} {d}")
if st == 401:
    check("google failure message is generic",
          "aud" not in json.dumps(d).lower() and "tokeninfo" not in json.dumps(d).lower(),
          json.dumps(d))

# The 503 path is checked in-process so it works whether or not the running
# server was started with GOOGLE_CLIENT_ID set.
import subprocess as _sp
import sys as _sys
_r = _sp.run([_sys.executable, "-c",
              "import os; os.environ['GOOGLE_CLIENT_ID']='';"
              "from app import app;"
              "print(app.test_client().post('/api/auth/google', "
              "json={'credential':'x'}).status_code)"],
             capture_output=True, text=True, timeout=180,
             cwd=os.path.dirname(os.path.abspath(__file__)))
check("unconfigured google -> 503", _r.stdout.strip().endswith("503"),
      (_r.stdout + _r.stderr)[-300:])

# ---------------------------------------------------------------- summary
print("\n" + "=" * 60)
print(f"PASSED: {len(PASS)}   FAILED: {len(FAIL)}")
if FAIL:
    print("Failures:")
    for f in FAIL:
        print("  - " + f)
print("=" * 60)
raise SystemExit(1 if FAIL else 0)
