# Dominion Impact Training College — Flask rewrite

Your original site was a **single static HTML file**. The "student database" was a
hardcoded JavaScript object, so **every sign-up was lost on refresh**, and the
contact / booking forms only wrote to `localStorage`.

This rewrite is a real web application: **Python (Flask) + SQLite**.

- Sign-ups are stored in a database and **survive a server restart**
- Passwords are salted + PBKDF2-hashed (260k iterations) — never stored in plain text
- The exam answer key is **never sent to the browser**; grading happens on the server
- Contact, application and event-booking forms persist to tables instead of `localStorage`
- A **staff admin console** at `/admin` lets lecturers create, edit and delete exams
  and questions — changes show up in the student portal immediately

## Run it

```bash
pip install -r requirements.txt
python app.py
# open http://localhost:5000
```

The port is controllable, because other dev servers often squat on 5000:

```bash
PORT=5001 python app.py     # this build runs on http://127.0.0.1:5001
FLASK_RELOAD=0 python app.py  # disable auto-reload (needed for stable test runs)
```

`ditc.db` is created and seeded automatically on first start (it also seeds 3 news
items and 6 events so the homepage has content on first run).

### Google sign-in (optional)

The student portal shows a **Sign in with Google** button next to the normal
username/password login. It is enabled by one environment variable:

```bash
GOOGLE_CLIENT_ID="1234567890-abc.apps.googleusercontent.com" python app.py
```

The client ID is an *OAuth 2.0 Web client* you create in the
[Google Cloud console](https://console.cloud.google.com/apis/credentials) with
`http://127.0.0.1:5001/` (and your production origin) as an authorised JavaScript
origin. No client secret is needed — the browser obtains a one-use credential from
Google Identity Services and the server verifies it against Google's token endpoint,
checking the token's `aud`, `iss`, `exp` and `email_verified` claims.

Without `GOOGLE_CLIENT_ID` the button is hidden and the endpoint answers `503`, so the
site works unchanged until you configure it.

### Two-step sign-in (one-time code)

Every student sign-in is two steps. `/api/auth/login` accepts a **Student ID, email
address or phone number** plus the password, and — if the password is right — sends a
6-digit code to the email address or phone number on the account. **No session token
is issued until that code is confirmed** at `/api/auth/verify-otp`.

- Logging in with an email address mails the code; logging in with a phone number
  texts it. Logging in with a Student ID uses the account email (or the phone number
  when there is no email). `{channel: "sms"}` forces the text message.
- Codes expire after 10 minutes, allow 5 wrong attempts, are single-use, and a new
  sign-in replaces any code still outstanding. The code itself is only ever stored as
  a salted PBKDF2 hash.
- The response never contains a token in step one, and the destination is masked
  (`a***a@example.com`, `+***1222`) so it doubles as a "was that really you?" check.

Email delivery uses SMTP:

```bash
SMTP_HOST=smtp.gmail.com SMTP_PORT=587 \
SMTP_USER=you@ditc.ac.ke SMTP_PASSWORD=your-app-password \
SMTP_FROM=no-reply@ditc.ac.ke python app.py
```

SMS delivery uses Twilio:

```bash
TWILIO_ACCOUNT_SID=AC... TWILIO_AUTH_TOKEN=... TWILIO_FROM_NUMBER=+1... python app.py
```

With neither configured the site still works: the code is shown to the student in the
portal (and written to the server log) with a note that delivery is not set up. That is
a development convenience — configure SMTP or Twilio before real students use it.

### Product analytics (PostHog, optional)

The homepage and portal send a few product events — `application_form_opened`,
`application_submitted`, `student_signed_up`, `student_signed_in`, `student_signed_out`,
`exam_started`, `exam_submitted` — and identify students by their Student ID, so
funnels (apply → create account → sign in → sit an exam) and retention work.

Analytics is **opt-in**: the SDK is not started until the visitor accepts the
consent banner, and the footer's **Analytics choices** link reopens that choice.
Without a key neither the SDK nor `analytics.js` is loaded, so the site behaves
exactly as before.

```bash
POSTHOG_API_KEY="phc_your_project_key" python app.py
POSTHOG_API_KEY="phc_your_project_key" POSTHOG_HOST="https://eu.i.posthog.com" python app.py
```

The project API key (`phc_…`) is a public, write-only key — there is no secret in
the browser, and no key is committed here. The SDK is the `posthog-js` package
listed in `package.json`, vendored as an ES module because this site has no JS
bundler: `templates/index.html` maps the `posthog-js` specifier to
`static/js/vendor/posthog-js.mjs` with an import map, and
`static/js/analytics.js` is loaded as `<script type="module">` and does
`import posthog from 'posthog-js'`.

To upgrade:

```bash
npm install posthog-js@latest && cp node_modules/posthog-js/dist/module.js static/js/vendor/posthog-js.mjs
```

**No demo accounts.** Click **Student Portal → Create Account** to sign up — accounts are
stored in SQLite and persist across server restarts.

## Staff admin console

The admin area lives at **http://127.0.0.1:5001/admin**. Staff accounts are separate
from student accounts (their own `staff` / `staff_sessions` tables), so a student
session token can never reach the admin API.

Create or rotate a staff login (re-running with the same email resets the password):

```bash
python create_admin.py --name "DITC Admin" --email admin@ditc.ac.ke
# prints a generated password; or pass --password 'YourPass!123' to choose one
python create_admin.py --name "Amina Wekesa" --email amina@ditc.ac.ke --role "hod"
# --role chooses what the account can open (see Roles and permissions below)
```

There is **no public staff signup** — accounts are created only through this CLI.
Sign in at `/admin` to open the dashboard, where you can:

- **Students** — the whole register: search by name, email or Student ID, admit a
  student, edit programme/level/status, and re-issue a Student ID (marks, attendance
  and fee records follow the new ID). **Issue ID** records the date a physical card
  was handed over.
- **Admissions** — review applications from the website, move them through
  `received → reviewing → admitted → enrolled`, then **Enrol** an applicant to create
  their student account with an initial password (shown once, copy it to the student).
- **Attendance** — take a class register per course and date (present / late / absent /
  excused, with a note per student). Each student shows an overall attendance rate and
  the register prints with a signature column.
- **Marks & Reports** — record continuous-assessment marks per course; the letter grade
  (A–E) and pass/fail are derived from the mark. **Print report card** produces a full
  academic report: course marks and average, attendance by course, fee balances and
  examination results.
- **Courses & Units** — the course register every academic module hangs off: code,
  title, programme, level, semester, lecturer (picked from the staff list), credit
  hours and `active`/`archived` status. A course that already has marks, attendance
  or exams attached cannot be deleted — archive it instead. Courses that existed only
  as free-text course codes (the seeded exams, old marks and registers) are created in
  the register automatically on startup and linked to their rows.
- **Timetable & Lecture halls** — keep the hall register (name, location, capacity)
  and schedule each course's weekly classes: day, start/end time, semester and the
  allocated hall. A hall or a course cannot be booked twice in the same slot, and a
  hall still on the timetable or an invigilation roster cannot be deleted.
- **Invigilation** — assign staff to invigilate an examination and the hall they cover.
  A staff member appears once per exam, and neither an invigilator nor a hall can be
  double-booked in overlapping examinations on the same date.
- **Fees & Payments** — invoice a student per term, record payments (cash, M-Pesa, bank
  transfer, cheque, card) against a balance, waive an invoice, reverse a payment, see
  billed/collected/outstanding totals and print a fee statement.
- create an exam (course code, title, date, start time, duration, status)
- edit or delete an exam — deleting cascades to its questions and submissions
- add, edit and delete questions with a 4-option answer key (shown to staff only;
  students see the questions without the key and grading happens server-side)
- see live stats per exam: question count, submissions, average score
- publish **news** and **events** from the **Content** tab — create, edit, delete and
  flip between `draft` and `published`; published items show up in the homepage news
  feed and events grid immediately

The homepage **Upcoming Events** grid is filled entirely from `/api/events` (it ships
no hardcoded cards), so a create, edit or delete in the Content tab is what visitors
see. When nothing is published the grid shows an “no upcoming events” line instead of
stale cards, and the page refreshes the feed when you come back to it from `/admin`.

### Roles and permissions

Every staff account carries a role (`staff.role`). The role decides which sections the
portal shows and — more importantly — which API routes answer. The check lives on the
server in `require_permission()`, applied next to `require_staff` on every admin route,
so hiding a navigation item is never the only protection. A role without the permission
gets `403 {"ok": false, "message": "Your role does not allow this action.", "required": [...]}`.

Create an account with an explicit role:

```bash
python create_admin.py --name "Amina Wekesa" --email amina@ditc.ac.ke --role "hod"
```

| Role | Can do |
|---|---|
| `administrator` | Everything: students, admissions, attendance, marks, fees, exams, courses, timetable, invigilation and public content. |
| `principal` | Read every register and report, manage public content. Cannot edit student records, money, marks, exam papers, the timetable or invigilation rosters. |
| `registrar` | Run the student lifecycle: admit/edit/delete students, process and enrol applications, maintain courses, build the timetable, take public content live; view attendance, marks, exams, fees and invigilation. |
| `hod` | Departmental oversight: view students, attendance, marks, exams, the timetable and invigilation rosters, maintain the course register. No mark entry, fees, admissions or content. |
| `lecturer` | Teach: view students, courses, the timetable and invigilation rosters, take class registers, enter marks for approval, view exams. No approvals, fees, admissions or content. |
| `examinations officer` | Run examinations: create/edit exams and questions, assign invigilators and their halls; view students, courses, attendance, marks and the timetable. Cannot enter marks or build the timetable. |
| `finance officer` | Fees office: invoice, record payments, waive and reverse; view students and applications. No academic records or exams. |

The console's original single role, `exams admin`, is kept as an alias for
`administrator`, so accounts created before RBAC existed keep full access. An
unrecognised role grants no module permissions at all (fail closed — sign-in and the
dashboard still work); fix it by re-running `create_admin.py` with the same email and a
`--role`. Permission names are `area:action` (`grades:enter`, `fees:manage`, …) and
live in `permissions.py`; adding a module means adding its permission there, granting
it to the roles that need it, and decorating its routes with `@require_permission`.

## Layout

```
app.py             Flask app: pages + JSON API
database.py        SQLite schema, seeding, PBKDF2 password helpers
permissions.py     roles → permissions, used by require_permission()
templates/index.html   the site (extracted from your original file)
static/css/style.css   your original CSS, unchanged
static/js/site.js      menu, search, reveals, contact/application/booking forms
static/js/portal.js    student portal: signup, login, dashboard, exams
static/js/analytics.js PostHog wrapper: consent gate, capture + identify helpers
static/js/vendor/posthog-js.mjs posthog-js ES module build (see package.json)
static/img/            your images (renamed to URL-safe filenames)
static/pdfs/           downloadable resources
templates/admin.html    staff admin page (login → dashboard → exam editor)
static/css/admin.css     styles for the admin console
static/js/admin.js       admin client (self-contained, separate session token)
create_admin.py       CLI to create/rotate a staff account
test_api.py        272 end-to-end checks against a running server
```

## API

| Method | Endpoint | Auth | Purpose |
|---|---|---|---|
| POST | `/api/auth/signup` | – | create a student account → returns session token |
| POST | `/api/auth/login` | – | `{identifier, password}` (`identifier` = Student ID, email or phone) → `{otp_required, challenge, channel, destination}` — **no token** |
| POST | `/api/auth/verify-otp` | – | `{challenge, code}` → `{token, student}` once the 6-digit code matches |
| POST | `/api/auth/resend-otp` | – | `{challenge}` — send a fresh code (30-second cooldown) |
| POST | `/api/auth/logout` | Bearer | invalidate the session |
| GET | `/api/auth/me` | Bearer | current student (session restore) |
| POST | `/api/auth/reset-password` | – | `{student_id, email, password, confirm_password}` — self-service reset (no mail service; identity = the ID + email used at signup). Invalidates the account's sessions. |
| GET | `/api/student/profile` | Bearer | personal + enrollment info |
| GET | `/api/student/grades` | Bearer | grades table |
| GET | `/api/student/history` | Bearer | academic history |
| GET | `/api/exams` | Bearer | exams + score if already sat |
| GET | `/api/exams/<id>/questions` | Bearer | questions **only** — no answer key |
| POST | `/api/exams/<id>/submit` | Bearer | `{answers}` → server-graded result |
| POST | `/api/applications/submit` | – | Apply Now modal |
| POST | `/api/events/register` | – | event seat booking |
| POST | `/api/contact` | – | contact/enquiry message |
| POST | `/api/auth/google` | – | `{credential}` — verify a Google ID token and sign the student in (or sign them up). `400` missing credential, `401` rejected by Google, `503` when `GOOGLE_CLIENT_ID` is unset |
| GET | `/api/news` | – | published news for the homepage news feed |
| GET | `/api/events` | – | published events for the homepage events grid |
| GET | `/api/health` | – | service health check |

The page also renders `posthog_api_key` / `posthog_host` from the environment
(see **Product analytics** above) — empty values mean no analytics scripts load.

### Admin API (staff only — `staff` session token)

Every route below also checks the signed-in role: a staff member without the
permission gets `403` and the response names the permission it needed.

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/api/admin/login` | `{email, password}` → staff token |
| POST | `/api/admin/reset-password` | `{email, name, password, confirm_password}` — staff self-service reset (identity = the email + full name on the account). Invalidates the staff member's sessions. |
| POST | `/api/admin/logout` | invalidate the staff session |
| GET | `/api/admin/me` | current staff member, their role and permissions (boot check) |
| GET | `/api/admin/courses` | course/unit register + staff list for the lecturer picker |
| POST | `/api/admin/courses` | add a course (`code`, `title`, `programme`, `level`, `semester`, `lecturer_id`, `credit_hours`, `status`); duplicate code → `409` |
| PUT | `/api/admin/courses/<id>` | edit a course |
| DELETE | `/api/admin/courses/<id>` | delete an unused course; `409` when marks, attendance, exams or timetable slots still reference it |
| GET | `/api/admin/timetable` | class schedule + courses and halls for the pickers |
| POST | `/api/admin/halls` | add a lecture hall (`name`, `location`, `capacity`); duplicate name → `409` |
| DELETE | `/api/admin/halls/<id>` | delete a hall; `409` while the timetable or an invigilation roster still uses it |
| POST | `/api/admin/timetable` | schedule a class (`course_id`, `hall_id?`, `day_of_week`, `start_time`, `end_time`, `semester?`); hall/course double-booking → `409` |
| DELETE | `/api/admin/timetable/<id>` | remove a class from the schedule |
| GET | `/api/admin/invigilation` | invigilation roster + exams, staff and halls for the pickers |
| POST | `/api/admin/invigilation` | assign an invigilator (`exam_id`, `staff_id`, `hall_id?`); duplicate or overlapping duty → `409` |
| DELETE | `/api/admin/invigilation/<id>` | remove an invigilation assignment |
| GET | `/api/admin/students` | student register (`?q=`, `?programme=`, `?status=`) with average mark, attendance rate and fee balance per student |
| POST | `/api/admin/students` | admit a student (`student_id` optional — generated as `DITC-####`); returns an initial `temp_password` when none is supplied |
| PUT | `/api/admin/students/<id>` | edit a student; changing `student_id` re-issues the ID and moves every dependent record |
| POST | `/api/admin/students/<id>/issue-id` | record the Student ID card as issued (`issued_on`, today by default) |
| DELETE | `/api/admin/students/<id>` | delete a student and their marks, attendance and fee records; the linked application is unlinked and returned to `admitted` so it can be enrolled again |
| GET | `/api/admin/applications` | all applications incl. `enrolled_student_id` (`?status=`) |
| PUT | `/api/admin/applications/<id>` | move an application to `received`, `reviewing`, `admitted`, `rejected` or `enrolled` |
| POST | `/api/admin/applications/<id>/enroll` | create the student account from an application → `{student, temp_password}`; a second attempt is `409` |
| GET | `/api/admin/attendance` | class roster for `?course_code=&session_date=` (+ `?programme=`, `?level=`) with recorded statuses |
| POST | `/api/admin/attendance` | `{course_code, session_date, records:[{student_id, status, notes?}]}` — upserts the whole register; blank status removes a row |
| GET | `/api/admin/attendance/summary` | per-course attendance totals for `?student_id=` |
| GET | `/api/admin/grades` | marks (`?student_id=`, `?course_code=`) |
| POST | `/api/admin/grades` | `{student_id, course_code, course_name, percentage, grade?}` — one mark per student per course |
| PUT | `/api/admin/grades/<id>` | edit a mark; the grade letter and pass/fail follow the percentage |
| DELETE | `/api/admin/grades/<id>` | delete a mark |
| GET | `/api/admin/reports/<student_id>` | report-card payload: student, marks + average, attendance, fees + invoices, exam results |
| GET | `/api/admin/fees` | fee ledger (`?student_id=`) with paid/balance per invoice and college totals |
| POST | `/api/admin/fees` | create an invoice |
| PUT | `/api/admin/fees/<id>` | edit an invoice / waive it (`status: "waived"`) |
| DELETE | `/api/admin/fees/<id>` | delete an invoice and its payments |
| POST | `/api/admin/fees/<id>/payments` | `{amount, method, reference, paid_at}` — overpayment is rejected |
| DELETE | `/api/admin/fees/payments/<id>` | reverse a payment |
| GET | `/api/admin/exams` | all exams + stats (incl. answer-key counts) |
| POST | `/api/admin/exams` | create an exam |
| GET | `/api/admin/exams/<id>` | one exam **with** the answer key |
| PUT | `/api/admin/exams/<id>` | update exam fields |
| DELETE | `/api/admin/exams/<id>` | delete exam (+ questions + submissions) |
| POST | `/api/admin/exams/<id>/questions` | add a question |
| PUT | `/api/admin/exams/<id>/questions/<qid>` | edit a question |
| DELETE | `/api/admin/exams/<id>/questions/<qid>` | delete a question |
| GET | `/api/admin/news` | all news incl. drafts |
| POST | `/api/admin/news` | `{title, body, image?, status?}` → publish (or draft) a news item |
| PUT | `/api/admin/news/<id>` | edit a news item / flip `status` between `draft` and `published` |
| DELETE | `/api/admin/news/<id>` | delete a news item |
| GET | `/api/admin/events` | all events incl. drafts |
| POST | `/api/admin/events` | `{title, description, event_date, event_time?, location?, image?, status?}` → add an event (`event_date` is `YYYY-MM-DD`) |
| PUT | `/api/admin/events/<id>` | edit an event / flip its `status` |
| DELETE | `/api/admin/events/<id>` | delete an event |

Only `status: "published"` rows reach the public `/api/news` and `/api/events`
endpoints — drafts stay inside the console. The **Content** tab of the admin console
is the UI for all six routes.

## Testing

```bash
BASE_URL=http://127.0.0.1:5001 python test_api.py
# PASSED: 272   FAILED: 0
```

The suite also exercises the admin console end to end: staff login (auto-bootstrapping
via `create_admin.py` on a local server), exam CRUD, question CRUD, permission checks
(student token rejected by admin API, answer key hidden from students), and grading
against a staff-authored question. Override the expected staff credentials with
`ADMIN_EMAIL` / `ADMIN_PASSWORD`.

It also covers the management modules: staff-created students and Student ID re-issue
(dependent records follow), attendance rosters and invalid statuses, mark CRUD with
grade recomputation, invoices/payments/overpayment/waiver, the report-card payload, and
enrolling a website application into a working student login.

It also covers the timetable foundation: role checks for `timetable:view`/
`timetable:manage` and `invigilation:view`/`invigilation:manage`, a registrar adding a
hall and scheduling a class, double-booking and invalid-time rejection, an examinations
officer assigning an invigilator, and the cross-role `403`s in both directions.

It also covers the password-reset flows for both portals (validation errors, wrong
identity → 401, reset succeeds, old password rejected afterwards). The admin reset
test restores the original staff password at the end so the suite stays re-runnable.

Two-step sign-in is verified end to end: a correct password returns a challenge and
**no token**, a Student ID / email / phone all resolve to the same account (phone
switches the channel to `sms`), the destination comes back masked, a wrong code →
401, the correct code → 200 + token, the code cannot be reused, and an empty
verify request → 400. Because the local server has no mail/SMS provider, the code is
echoed back as `dev_code` so the suite can complete the flow — with SMTP or Twilio
configured that field is never returned.

News and events are covered end to end: public lists (shape + counts), anonymous
create rejected with 401, staff CRUD, validation errors (missing title/body, unknown
status, missing or malformed event date), **drafts hidden from the public feed**,
publishing makes an item public, edits visible publicly, double-delete → 404, bogus
staff token → 401, and news/events row counts restored so the suite stays re-runnable.

Google sign-in is checked as far as it can be without real Google credentials: the
button/error slot/GSI script/client-id are present in the rendered portal, a missing
credential → 400, a forged credential → 401 with a generic message, and the
unconfigured server path → 503 (verified in-process so it holds whether or not the
running server has `GOOGLE_CLIENT_ID` set). A real Google account sign-in still needs
a client ID of your own — see **Google sign-in** above.

The suite is re-runnable: it uses unique student IDs per run so it never collides
with data already in your database.

## Bugs fixed from the original file

- **`#tuition` and `#enroll` pointed at nothing** — the nav, mobile menu and footer
  linked to sections that didn't exist. A real Tuition section now exists; Enroll
  links to Contact.
- **`LOGO.jpeg` in the footer** didn't match the actual file `logo.jpeg` — broken on
  any case-sensitive server.
- **`onclick="switchToSignup()"` on `id="switchToSignup"`** — inside an inline
  handler the element/form scope wins, so the button's own `id` shadowed the
  function and threw *"switchToSignup is not a function"*. Same for `switchToLogin`.
  All portal buttons now use `addEventListener`.
- **`previousQuestion()` / `nextQuestion()`** were referenced by inline `onclick`
  but never defined. Also converted to listeners.
- The privacy note claimed *"this demo portal stores no personal data on a server"*,
  which is no longer true — rewritten to describe what is actually stored.

## Before you deploy

- Serve over **HTTPS** (sessions are Bearer tokens in `sessionStorage`).
- Run behind a production WSGI server (`gunicorn -w 4 app:app`), not the Flask dev server.
- Set a fixed `SECRET_KEY` from the environment instead of the random per-boot value.
- Rate-limit `/api/auth/login`.
- Back up `ditc.db` regularly; consider PostgreSQL at scale.
- Comply with the **Kenya Data Protection Act, 2019** (consent, retention, access rights).

> **Note on tuition figures:** the per-semester fees in the Tuition section are
> placeholders. Replace them with your real fee schedule in
> `templates/index.html` before publishing.
