"""Create or rotate a staff account for the /admin exam console.

Staff accounts cannot be created through the website — only here, so the
admin area has no public signup. Re-running with the same email rotates
that account's password.

    python create_admin.py --name "Jane Otieno" --email jane@ditc.ac.ke
    python create_admin.py --name "Jane Otieno" --email jane@ditc.ac.ke \\
        --password 'their-new-password'

If --password is omitted, a strong random one is generated and printed once.
"""
import argparse
import secrets
import sys

import database as db
from permissions import ROLE_CHOICES


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Create or rotate a DITC staff (exam admin) account.")
    parser.add_argument("--name", required=True, help="Staff member's full name")
    parser.add_argument("--email", required=True, help="Login email address")
    parser.add_argument("--password", default=None,
                        help="Password to set (generated if omitted)")
    parser.add_argument("--role", default="exams admin", choices=ROLE_CHOICES,
                        help="Role that decides what the account can open "
                             "(default: exams admin — the legacy full-access role)")
    args = parser.parse_args()

    email = args.email.strip().lower()
    name = args.name.strip()
    if not name or "@" not in email:
        print("error: --name and a valid --email are required", file=sys.stderr)
        return 2

    generated = False
    password = args.password
    if not password:
        password = secrets.token_urlsafe(12)
        generated = True
    elif len(password) < 8:
        print("error: password must be at least 8 characters", file=sys.stderr)
        return 2

    db.init_db()  # ensures the staff table exists on first run
    staff_id, created = db.create_staff(name, email, password, role=args.role)

    verb = "Created" if created else "Updated (password and role set for)"
    print(f"{verb} staff account #{staff_id}: {name} <{email}> · {args.role}")
    if generated:
        print(f"Generated password (shown once, store it safely): {password}")
        print("Rotate it any time by re-running this command with --password.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
