"""The web page in a real browser. Needs Node 22+ and Chrome; see pagetest.mjs."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

from testkit import ROOT, check  # noqa: E402


def test_page_in_a_browser() -> None:
    """F13 and F+8: phones, curve points by touch, the key, newer settings, faults."""
    node = shutil.which("node")
    if not node:
        print("  skip Node is not installed, so the page was not tested")
        check("Node is required on the build server", not os.environ.get("CI"))
        return
    # Several test runs may happen at the same time on one computer.
    port = os.environ.get("PAGE_PORT", "8396")
    result = subprocess.run([node, os.path.join(ROOT, "tools", "pagetest.mjs")],
                            env={**os.environ, "PYTHON": sys.executable, "PORT": port},
                            capture_output=True, text=True, timeout=95)
    print(result.stdout + result.stderr)
    check("the page passed its tests", result.returncode, 0)


def test_page_follows_the_content_policy() -> None:
    """The policy of the web process forbids styles and scripts in the markup."""
    with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as handle:
        page = handle.read()
    script = ""
    for name in sorted(os.listdir(os.path.join(ROOT, "web"))):
        if name.endswith((".js", ".css")):
            with open(os.path.join(ROOT, "web", name), encoding="utf-8") as handle:
                script += handle.read()
    check("no style in the markup", 'style="' in page or "<style" in page, False)
    check("no script in the markup", page.count("<script"), page.count('<script type="module" src="app.js">'))
    check("nothing is written as markup", any(
        word in script for word in (".innerHTML", ".outerHTML", "insertAdjacentHTML", "document.write")), False)
    check("nothing is loaded from elsewhere",
          any(word in page + script for word in ('src="http', 'href="http', "fetch('http", "url(http")), False)
    check("the page keeps no key", "localStorage" in script or "sessionStorage" in script, False)
