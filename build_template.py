"""ONE-OFF extraction script — ALREADY RUN. Do not run it again.

It reads the original static file and OVERWRITES
    static/css/style.css
    templates/index.html
which have since been hand-edited to fix bugs the original had:

  * a real #tuition section (the original linked to one that didn't exist)
  * dead #enroll anchors retargeted
  * inline onclick handlers removed (id-shadowed the functions -> "not a function")
  * the privacy note corrected

Re-running this would silently revert all of the above. It is kept only
as a record of how the split was done. To regenerate deliberately, pass
--force.
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).parent
SRC = pathlib.Path(r"C:\Users\BIGGS\Desktop\index (5).html")

OUT_CSS = ROOT / "static" / "css" / "style.css"
OUT_TPL = ROOT / "templates" / "index.html"

if "--force" not in sys.argv:
    for p in (OUT_CSS, OUT_TPL):
        if p.exists():
            sys.exit(
                f"Refusing to overwrite {p.relative_to(ROOT)} — it has been hand-edited\n"
                "since extraction (tuition section, inline-handler fixes, privacy note).\n"
                "Re-run with --force only if you really want to discard those changes."
            )

if not SRC.exists():
    sys.exit(f"source not found: {SRC}")

html = SRC.read_text(encoding="utf-8")

# ---------------------------------------------------------------- CSS
style = re.search(r"<style>(.*?)</style>", html, re.S)
if not style:
    sys.exit("no <style> block found")
css = style.group(1)
(ROOT / "static" / "css").mkdir(parents=True, exist_ok=True)
(ROOT / "static" / "css" / "style.css").write_text(css, encoding="utf-8")
print(f"style.css  : {len(css.splitlines())} lines")

# ---------------------------------------------------------------- BODY
body = re.search(r"<body>(.*?)</body>", html, re.S).group(1)
# drop both inline <script> blocks (portal + API) -> they become static/js/*.js
n_scripts = len(re.findall(r"<script>.*?</script>", body, re.S))
body = re.sub(r"<script>.*?</script>", "", body, flags=re.S)
print(f"removed    : {n_scripts} inline script blocks")

# ---------------------------------------------------------------- images -> url_for()
# longest-first so "GRADUATION 4" wins over "GRADUATION", etc.
IMG = {
    "MOSES WAFULA-BUNGOMA COUNTY CO-ODINATOR.jpeg": "moses-wafula.jpeg",
    "DR. AMBASSADOR ALEX MWAVURA.jpeg":             "alex-mwavura.jpeg",
    "Apostle Dr. Ken Ndubi.jpeg":                   "ken-ndubi.jpeg",
    "DR. AUSTIN DARWIN.jpeg":                       "austin-darwin.jpeg",
    "DR. DAN NYASENDE.jpeg":                        "dan-nyasende.jpeg",
    "MR VITALIS WANYAMA.jpeg":                      "vitalis-wanyama.jpeg",
    "STAFF MEMBER 1.JPG":                           "staff-member-1.jpg",
    "STAFF MEMBER 3.png":                           "staff-member-3.png",
    "STAFF MEMBER.JPG":                             "staff-member.jpg",
    "STAFF PHOTOS.jpeg":                            "staff-photos.jpeg",
    "GRADUATION 4.jpeg":                            "graduation-4.jpeg",
    "GRADUATION.jpeg":                              "graduation.jpeg",
    "FLYERS.jpeg":                                  "flyers.jpeg",
    "LOGO.jpeg":                                    "logo.jpeg",   # footer used wrong case
    "banner.jpeg":                                  "banner.jpeg",
    "logo.jpeg":                                    "logo.jpeg",
}
for old in sorted(IMG, key=len, reverse=True):
    new = IMG[old]
    body = body.replace(f'src="{old}"',
                        f'src="{{{{ url_for(\'static\', filename=\'img/{new}\') }}}}"')

# any leftover local src we did not map = bug
leftover = [s for s in re.findall(r'src="([^"]+)"', body)
            if not s.startswith(("http", "{{"))]
if leftover:
    print("UNMAPPED IMAGES:", leftover)

# ---------------------------------------------------------------- head
head = re.search(r"<head>(.*?)</head>", html, re.S).group(1)
head = re.sub(r"<style>.*?</style>",
              '<link rel="stylesheet" href="{{ url_for(\'static\', filename=\'css/style.css\') }}">',
              head, flags=re.S)

# ---------------------------------------------------------------- scripts before </body>
body += """
    <script src="{{ url_for('static', filename='js/site.js') }}"></script>
    <script src="{{ url_for('static', filename='js/portal.js') }}"></script>
"""

tpl = f"<!DOCTYPE html>{head}<body>{body}</body></html>\n"

# Jinja uses {{ }} / {{% %}}: make sure no stray Jinja-looking braces from the JS/CSS
(ROOT / "templates").mkdir(exist_ok=True)
(ROOT / "templates" / "index.html").write_text(tpl, encoding="utf-8")
print(f"template   : {len(tpl.splitlines())} lines")
print("OK")
