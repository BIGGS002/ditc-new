import json
import urllib.request

payload = json.dumps({
    "first_name": "Verify",
    "last_name": "Analytics",
    "email": "verify.analytics@example.com",
    "student_id": "DIT-VERIFY-PH",
    "programme": "Technology",
    "password": "verify-pass-123",
    "confirm_password": "verify-pass-123",
}).encode()

req = urllib.request.Request(
    "http://127.0.0.1:5007/api/auth/signup",
    data=payload,
    headers={"Content-Type": "application/json"},
)
try:
    data = json.loads(urllib.request.urlopen(req).read().decode())
except urllib.error.HTTPError as err:
    print("signup failed:", err.code, err.read().decode()[:300])
    raise SystemExit(1)
print(data["token"])
