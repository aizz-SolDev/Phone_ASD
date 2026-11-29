"""Static wiring check: every element id used by app.js exists in index.html.

Catches the classic "the button does nothing" bug class without a browser.

Run:  python tests\\test_ui_wiring.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "app" / "static"

html = (STATIC / "index.html").read_text(encoding="utf-8")
js = (STATIC / "app.js").read_text(encoding="utf-8")
css = (STATIC / "style.css").read_text(encoding="utf-8")

html_ids = set(re.findall(r'id="([^"]+)"', html))
referenced = set(re.findall(r'\$\("([^"]+)"\)', js))

# ids passed as plain string arguments to the control helpers
for pattern in (
    r'segment\(\s*"([^"]+)"',
    r'pill\(\s*"([^"]+)"',
    r'slider\(\s*"([^"]+)",\s*"([^"]+)"',
):
    for match in re.finditer(pattern, js):
        referenced.update(group for group in match.groups() if group)

# expand the `crop-${side}` / `crop-${side}-v` templates
for template in re.findall(r"\$\(`([^`]+)`\)", js):
    match = re.match(r"^([a-z-]+)\$\{side\}([a-z-]*)$", template)
    if match:
        for side in ("top", "bottom", "left", "right"):
            referenced.add(f"{match.group(1)}{side}{match.group(2)}")
    else:
        referenced.add(template)

FAILURES: list[str] = []


def expect(name: str, condition: bool, detail: object = "") -> None:
    if condition:
        print(f"  ok   {name}")
    else:
        FAILURES.append(name)
        print(f"  FAIL {name}  {detail}")


def main() -> int:
    print(f"  index.html: {len(html_ids)} id | app.js: {len(referenced)} id dirujuk")

    missing = sorted(item for item in referenced if item not in html_ids)
    expect("semua id app.js ada di index.html", not missing, missing)

    # interactive elements should actually be wired up
    wired = referenced
    unwired = sorted(
        item
        for item in html_ids
        if item not in wired and item not in {"settings-panel", "preview", "stage-empty", "gesture-bar"}
    )
    expect("semua id index.html dipakai app.js", not unwired, unwired)

    expect("index.html menutup </html>", html.rstrip().endswith("</html>"))
    expect("app.js memanggil boot()", "boot();" in js)
    expect("style.css punya variabel aksen", "--accent: #007aff;" in css)

    for must_have in (
        "/ws/stream",
        "/api/session/start",
        "/api/session/stop",
        "/api/input",
        "/api/status",
        "/api/wireless/pair",
        "/api/wireless/discover",
        "/api/session/tuning",
    ):
        expect(f"app.js memakai {must_have}", must_have in js)

    print()
    if FAILURES:
        print(f"HASIL: {len(FAILURES)} GAGAL -> {', '.join(FAILURES)}")
        return 1
    print("HASIL: wiring UI lengkap")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
