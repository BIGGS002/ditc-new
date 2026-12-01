"""Role-based access control for the staff portal.

The database stores a staff member's role as display text (``staff.role``).
This module maps that text to a canonical role key, and each role to the
permissions it grants. It touches neither Flask nor SQLite, so the app, the
CLI and the tests can all import the same rules.

Adding a permission: add it to ``PERMISSIONS``, grant it in
``ROLE_PERMISSIONS``, then guard the route with
``@require_permission("the:permission")``.

A role string that is not recognised grants no module permissions at all
(fail closed — the account can sign in and see the dashboard only). Fix it
with ``python create_admin.py --email … --role "registrar"``.
"""

PERMISSIONS = {
    "students:view": "See the student register and profiles",
    "students:manage": "Admit, edit, re-issue IDs for and delete students",
    "admissions:view": "See applications submitted through the website",
    "admissions:manage": "Move applications through the workflow and enrol applicants",
    "attendance:view": "See class registers and attendance rates",
    "attendance:manage": "Take and amend class registers",
    "grades:view": "See marks, report cards and examination results",
    "grades:enter": "Record and amend continuous-assessment marks",
    "fees:view": "See invoices, payments and balances",
    "fees:manage": "Invoice students, record payments, waive and reverse",
    "exams:view": "See examinations, including the staff-only answer key",
    "exams:manage": "Create, edit and delete examinations and their questions",
    "courses:view": "See the course/unit register",
    "courses:manage": "Add, edit and remove courses/units",
    "timetable:view": "See lecture halls and the class timetable",
    "timetable:manage": "Allocate lecture halls and schedule classes",
    "invigilation:view": "See the exam invigilation roster",
    "invigilation:manage": "Assign invigilators and halls to examinations",
    "content:manage": "Publish news and events on the public website",
}

ALL_PERMISSIONS = frozenset(PERMISSIONS)

_VIEW_ONLY = {
    "students:view",
    "admissions:view",
    "attendance:view",
    "grades:view",
    "fees:view",
    "exams:view",
    "courses:view",
    "timetable:view",
    "invigilation:view",
}

# Canonical role -> permissions. Keep this list short and intentional; each
# role should describe a real job at the college, not a feature bundle.
ROLE_PERMISSIONS = {
    # Full control of the portal.
    "administrator": ALL_PERMISSIONS,
    # Reads everything and manages public content; cannot alter records,
    # money or exam papers.
    "principal": (_VIEW_ONLY | {"content:manage"}),
    # Student lifecycle, admissions, course register and public content.
    "registrar": ({"students:view", "students:manage",
                   "admissions:view", "admissions:manage",
                   "attendance:view", "grades:view",
                   "courses:view", "courses:manage",
                   "timetable:view", "timetable:manage",
                   "invigilation:view",
                   "exams:view", "fees:view", "content:manage"}),
    # Departmental oversight: the course register, with read access elsewhere.
    "hod": ({"students:view", "attendance:view",
             "grades:view", "courses:view", "courses:manage", "exams:view",
             "timetable:view", "invigilation:view"}),
    # Teaching staff: class registers and mark entry, no money or exam papers.
    "lecturer": ({"students:view", "attendance:view", "attendance:manage",
                  "grades:view", "grades:enter",
                  "courses:view", "exams:view",
                  "timetable:view", "invigilation:view"}),
    # Runs examinations; sees marks but does not enter them.
    "examinations officer": ({"students:view", "attendance:view",
                              "grades:view", "exams:view", "exams:manage",
                              "courses:view", "timetable:view",
                              "invigilation:view", "invigilation:manage"}),
    # Fees office only.
    "finance officer": ({"students:view", "admissions:view",
                         "fees:view", "fees:manage"}),
}

ROLE_CHOICES = tuple(ROLE_PERMISSIONS)

# The console shipped with a single hard-coded role before RBAC existed.
# Treat it as full access so existing accounts keep working; new accounts
# should be created with an explicit --role.
LEGACY_ROLE_ALIASES = {
    "exams admin": "administrator",
    "exam admin": "administrator",
    "admin": "administrator",
}


def canonical_role(role: str) -> str:
    """Normalise a stored role string to a key in ROLE_PERMISSIONS ('' if unknown)."""
    key = " ".join(str(role or "").split()).lower()
    key = LEGACY_ROLE_ALIASES.get(key, key)
    return key if key in ROLE_PERMISSIONS else ""


def permissions_for(role: str) -> frozenset:
    """Every permission granted to a stored role string."""
    return frozenset(ROLE_PERMISSIONS.get(canonical_role(role), ()))


__all__ = [
    "PERMISSIONS", "ROLE_PERMISSIONS", "ROLE_CHOICES", "ALL_PERMISSIONS",
    "canonical_role", "permissions_for",
]
