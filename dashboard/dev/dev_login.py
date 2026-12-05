#!/usr/bin/env python3
"""Sign in to a LOCAL dashboard with a software passkey and print the session cookie.

For screenshots and manual testing against the synthetic tree only; it talks
to http://localhost and refuses anything else.

    OMI_DASH_ENROLL_TOKEN=dev-token python dashboard/dev/dev_login.py http://localhost:8088
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "api"))
from test_api import SoftAuthenticator  # noqa: E402

import test_api  # noqa: E402


def call(base: str, path: str, body: dict, cookie: str | None = None) -> tuple[dict, str | None]:
    headers = {"Content-Type": "application/json", "X-Omi-CSRF": "1", "Origin": base}
    if cookie:
        headers["Cookie"] = f"omi_session={cookie}"
    req = urllib.request.Request(base + path, json.dumps(body).encode(), headers, method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        set_cookie = r.headers.get("Set-Cookie") or ""
        sid = set_cookie.split(";", 1)[0].split("=", 1)[1] if set_cookie.startswith("omi_session=") else None
        return json.loads(r.read()), sid


def main() -> None:
    base = sys.argv[1].rstrip("/")
    if not base.startswith(("http://localhost", "http://127.0.0.1")):
        raise SystemExit("local dashboards only")
    test_api.ORIGIN = base
    auth = SoftAuthenticator("localhost")
    opts, _ = call(base, "/api/auth/enroll/begin", {"token": os.environ["OMI_DASH_ENROLL_TOKEN"]})
    _, sid = call(base, "/api/auth/enroll/finish", {"credential": auth.create(opts), "label": "dev"})
    print(sid)


if __name__ == "__main__":
    main()
