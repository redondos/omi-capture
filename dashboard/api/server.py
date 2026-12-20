"""omi-dashboard: owner-only web API + static app (dashboard/API.md).

Access logs carry method, path without query string, status and duration:
search terms are transcript content and never reach a log.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import threading
import time
from datetime import date, datetime, timedelta
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from auth import Auth, AuthConfig, AuthError
from prom import Prom
from store import DAY, Gone, NotFound, Store, dir_bytes

log = logging.getLogger("omi-dashboard")
COOKIE = "omi_session"
MAX_BODY = 64 * 1024
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css",
                ".svg": "image/svg+xml", ".woff2": "font/woff2", ".woff": "font/woff", ".png": "image/png",
                ".ico": "image/x-icon", ".json": "application/json", ".webmanifest": "application/manifest+json"}
INLINE_SCRIPT = re.compile(rb"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S)
ZONE_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+){0,2}$")


def viewer_zone(name: str | None, default: ZoneInfo) -> ZoneInfo:
    """The browser's IANA zone from X-Omi-TZ (API.md), or `default` when it
    is absent, malformed or unknown to this image's tzdata."""
    if not name or len(name) > 64 or not ZONE_NAME.match(name):
        return default
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return default


class App:
    def __init__(self, store: Store, auth: Auth, prom: Prom, static: Path | None, origins: list[str],
                 secure_cookie: bool = True, batch_interval: float = 1800.0) -> None:
        self.store, self.auth, self.prom = store, auth, prom
        self.static = static
        self.origins = origins
        self.canonical = urlsplit(origins[0]) if origins else None
        self.secure_cookie = secure_cookie
        self.batch_interval = batch_interval
        self.sizes: dict = {"audio_bytes": None, "transcripts_bytes": None, "inbox_bytes": None}
        self.csp = self._csp()

    def _csp(self) -> str:
        hashes = []
        index = self.static / "index.html" if self.static else None
        if index and index.exists():
            for body in INLINE_SCRIPT.findall(index.read_bytes()):
                hashes.append(f"'sha256-{base64.b64encode(hashlib.sha256(body).digest()).decode()}'")
        return ("default-src 'self'; script-src 'self' " + " ".join(hashes) +
                "; style-src 'self' 'unsafe-inline'; img-src 'self' data:; media-src 'self';"
                " connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none';"
                " frame-ancestors 'none'; form-action 'self'")

    def refresh_sizes(self) -> None:
        d = self.store.data
        self.sizes = {"audio_bytes": dir_bytes(d / "audio"), "transcripts_bytes": dir_bytes(d / "transcripts"),
                      "inbox_bytes": dir_bytes(d / "inbox")}

    def status(self, tz: ZoneInfo) -> dict:
        now = self.store.clock()
        hb = self.store.latest_heartbeat()
        alerts = self.prom.alerts()
        prom_ok = alerts is not None
        device = None
        if hb:
            dev = hb.get("device", "")
            battery = self.prom.series(f'omi_ingest_pendant_battery_percent{{device="{dev}"}}',
                                       now - 86400, now, 300) if prom_ok else None
            device = {"id": dev,
                      "heartbeat": {k: hb.get(k) for k in ("sent_at", "received_at", "capturing",
                                                           "journal_chunks", "journal_bytes", "battery")},
                      "battery_24h": battery or []}
        pipeline = self.store.pipeline()
        last_batch = self.prom.scalar("max(omi_worker_last_batch_timestamp_seconds)") if prom_ok else None
        last_batch = last_batch or None
        pipeline.update(last_batch_at=last_batch,
                        next_batch_at=last_batch + self.batch_interval if last_batch else None)
        last_run = last_verify = verify_ok = None
        if prom_ok:
            q = 'max(kube_cronjob_status_last_successful_time{{namespace="omi",cronjob="{}"}})'
            last_run = self.prom.scalar(q.format("omi-archiver")) or None
            last_verify = self.prom.scalar(q.format("omi-archive-verify")) or None
            verify_ok = bool(last_verify and now - last_verify < 26 * 3600)
        return {
            "now": now, "tz": str(tz), "device": device, "pipeline": pipeline,
            "delay": self.store.delay(),
            "storage": {**self.sizes, "archive": {"last_run_at": last_run, "last_verify_at": last_verify,
                                                  "verify_ok": verify_ok,
                                                  "pending_objects": self.store.pending_archive_objects()}},
            "deletions": {"pending_b2": self.store.pending_b2_deletions()},
            "alerts": alerts or [],
            "sources": {"prometheus": "ok" if prom_ok else "unavailable"},
        }

    def gap_classifier(self, local_day: str, tz: ZoneInfo):
        start, end = self.store.local_bounds(local_day, tz)
        end = min(end, self.store.clock())
        if end <= start:
            return None
        cap = self.prom.series("max(omi_ingest_heartbeat_capturing)", start, end, 60)
        sent = self.prom.series("max(omi_ingest_heartbeat_sent_timestamp_seconds)", start, end, 60)
        if cap is None and sent is None:
            return None

        def cause(a: float, b: float) -> str:
            c = [v for t, v in cap or [] if a <= t <= b]
            s = [(t, v) for t, v in sent or [] if a <= t <= b]
            if c and sum(1 for v in c if v == 0) / len(c) >= 0.5:
                return "not_capturing"
            if s and sum(1 for t, v in s if t - v > 600) / len(s) >= 0.5:
                return "phone_away"
            return "unknown"
        return cause

    def days(self, frm: str | None, to: str | None, tz: ZoneInfo) -> dict:
        today = datetime.fromtimestamp(self.store.clock(), tz).date()
        end = date.fromisoformat(to) if to and DAY.match(to) else today
        start = date.fromisoformat(frm) if frm and DAY.match(frm) else end - timedelta(days=29)
        if (end - start).days > 61 or start > end:
            raise ValueError("range")
        out, d = [], end
        while d >= start:
            out.append(self.store.day_overview(d.isoformat(), tz))
            d -= timedelta(days=1)
        return {"days": out}


def make_handler(app: App) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "omi-dashboard"
        sys_version = ""

        def log_message(self, fmt: str, *args) -> None:
            return

        def _sid(self) -> str | None:
            raw = self.headers.get("Cookie")
            if not raw:
                return None
            c = SimpleCookie()
            try:
                c.load(raw)
            except Exception:
                return None
            return c[COOKIE].value if COOKIE in c else None

        def _headers(self, code: int, ctype: str, length: int, extra: dict | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(length))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", app.csp)
            if app.secure_cookie:
                self.send_header("Strict-Transport-Security", "max-age=31536000")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()

        def _json(self, code: int, obj, extra: dict | None = None) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode()
            self._headers(code, "application/json", len(body), {"Cache-Control": "no-store", **(extra or {})})
            self.wfile.write(body)
            self._code = code

        def _set_session(self, sid: str) -> dict:
            attrs = f"{COOKIE}={sid}; Path=/; HttpOnly; SameSite=Strict; Max-Age={7 * 86400}"
            return {"Set-Cookie": attrs + ("; Secure" if app.secure_cookie else "")}

        def _clear_session(self) -> dict:
            return {"Set-Cookie": f"{COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
                                  + ("; Secure" if app.secure_cookie else "")}

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise AuthError("too_large", 413)
            try:
                data = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                raise AuthError("bad_json", 400) from None
            if not isinstance(data, dict):
                raise AuthError("bad_json", 400)
            return data

        def _mutation_guard(self) -> None:
            if self.headers.get("X-Omi-CSRF") != "1":
                raise AuthError("csrf", 403)
            origin = self.headers.get("Origin")
            if origin and origin not in app.origins:
                raise AuthError("origin", 403)

        def _dispatch(self, method: str) -> None:
            t0 = time.time()
            self._code = 0
            path = urlsplit(self.path).path
            try:
                host = (self.headers.get("Host") or "").split(":")[0]
                if path != "/healthz" and app.canonical and app.canonical.hostname \
                        and host and host != app.canonical.hostname:
                    location = f"{app.canonical.scheme}://{app.canonical.netloc}{path}"
                    self._headers(308, "text/plain", 0, {"Location": location})
                    self._code = 308
                elif path == "/healthz":
                    body = b"ok\n"
                    self._headers(200, "text/plain", len(body))
                    self.wfile.write(body)
                    self._code = 200
                elif path.startswith("/api/"):
                    self._api(method, path)
                elif method == "GET":
                    self._static(path)
                else:
                    self._json(405, {"error": "method"})
            except AuthError as e:
                extra = self._clear_session() if e.code == "auth" else None
                self._json(e.status, {"error": e.code, **e.extra}, extra)
            except Gone:
                self._json(410, {"error": "deleted"})
            except NotFound:
                self._json(404, {"error": "no_day" if "/day/" in path else "no_chunk"})
            except ValueError as e:
                self._json(400, {"error": "bad_request", "detail": str(e)[:80]})
            except (BrokenPipeError, ConnectionResetError):
                self._code = 499
            except Exception:
                log.exception("handler failed path=%s", path)
                self._json(500, {"error": "internal"})
            log.info("%s %s %d %.0fms", method, path, self._code, (time.time() - t0) * 1000)

        def do_GET(self) -> None:
            self._dispatch("GET")

        def do_POST(self) -> None:
            self._dispatch("POST")

        def do_DELETE(self) -> None:
            self._dispatch("DELETE")

        def _api(self, method: str, path: str) -> None:
            sid = self._sid()
            q = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
            if method != "GET":
                self._mutation_guard()
            if path.startswith("/api/auth/"):
                return self._auth(method, path[len("/api/auth/"):], sid)
            if app.auth.session(sid) is None:
                raise AuthError("auth")
            m = re.fullmatch(r"/api/chunks/([^/]+)(/audio)?", path)
            tz = viewer_zone(self.headers.get("X-Omi-TZ"), app.store.tz)
            if method == "GET" and path == "/api/status":
                return self._json(200, app.status(tz))
            if method == "GET" and path.startswith("/api/day/"):
                day = path[len("/api/day/"):]
                app.store.local_bounds(day, tz)
                return self._json(200, app.store.day_sheet(day, app.gap_classifier(day, tz), tz))
            if method == "GET" and path == "/api/days":
                return self._json(200, app.days(q.get("from"), q.get("to"), tz))
            if method == "GET" and path == "/api/search":
                limit = max(1, min(100, int(q.get("limit", "50"))))
                return self._json(200, app.store.search(q.get("q", ""), q.get("before"), limit, tz=tz))
            if method == "GET" and path == "/api/passkeys":
                return self._json(200, {"passkeys": app.auth.passkeys()})
            if method == "POST" and path == "/api/transcribe-now":
                return self._json(202, {"requested_at": app.store.request_transcribe_now()})
            if method == "GET" and path == "/api/voices":
                return self._json(200, app.store.voices())
            if method == "POST" and path == "/api/voices/enroll":
                body = self._body()
                if not isinstance(body.get("speaker"), int) or isinstance(body.get("speaker"), bool):
                    raise ValueError("speaker must be an integer")
                if body.get("not") is not None:
                    # A correction removes prints of the wrong name, like remove.
                    app.auth.require_recent(sid)
                rid = app.store.enroll_voice(str(body.get("chunk") or ""), body["speaker"], body.get("name"),
                                             body.get("not"))
                return self._json(202, {"request": rid})
            if method == "POST" and path == "/api/voices/remove":
                body = self._body()
                app.auth.require_recent(sid)
                rid = app.store.remove_voice(body.get("name"), body.get("chunk") or None)
                return self._json(202, {"request": rid})
            if m and method == "GET" and m.group(2):
                return self._audio(app.store.audio_path(m.group(1)))
            if m and method == "GET":
                return self._json(200, app.store.chunk(m.group(1)))
            if m and method == "DELETE" and not m.group(2):
                if self.headers.get("X-Omi-Confirm") != m.group(1):
                    raise AuthError("confirm", 400)
                app.auth.require_recent(sid)
                result = app.store.delete(m.group(1))
                log.info("deleted chunk=%s b2=%s", m.group(1), result["b2"])
                return self._json(200, result)
            self._json(404, {"error": "not_found"})

        def _auth(self, method: str, action: str, sid: str | None) -> None:
            a = app.auth
            if method == "GET" and action == "state":
                return self._json(200, a.public_state(sid))
            if method != "POST":
                return self._json(404, {"error": "not_found"})
            body = self._body()
            if action == "enroll/begin":
                return self._raw_json(a.enroll_begin(body.get("token"), sid))
            if action == "enroll/finish":
                new_sid, totp = a.enroll_finish(body.get("credential") or {}, str(body.get("label") or ""), sid)
                return self._json(200, {"ok": True, "totp": totp}, self._set_session(new_sid))
            if action == "login/begin":
                return self._raw_json(a.login_begin())
            if action == "login/finish":
                return self._json(200, {"ok": True}, self._set_session(a.login_finish(body.get("credential") or {})))
            if action == "totp/confirm":
                a.totp_confirm(str(body.get("code") or ""), sid)
                return self._json(200, {"ok": True})
            if action == "totp/login":
                return self._json(200, {"ok": True}, self._set_session(a.totp_login(str(body.get("code") or ""))))
            if action == "logout":
                a.logout(sid)
                return self._json(200, {"ok": True}, self._clear_session())
            self._json(404, {"error": "not_found"})

        def _raw_json(self, text: str) -> None:
            body = text.encode()
            self._headers(200, "application/json", len(body), {"Cache-Control": "no-store"})
            self.wfile.write(body)
            self._code = 200

        def _audio(self, path: Path) -> None:
            size = path.stat().st_size
            start, end, code = 0, size - 1, 200
            rng = self.headers.get("Range")
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng or "")
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                if start > end or start >= size:
                    self._headers(416, "text/plain", 0, {"Content-Range": f"bytes */{size}"})
                    self._code = 416
                    return
                code = 206
            extra = {"Accept-Ranges": "bytes", "Cache-Control": "private, no-store"}
            if code == 206:
                extra["Content-Range"] = f"bytes {start}-{end}/{size}"
            self._headers(code, "audio/ogg", end - start + 1, extra)
            with path.open("rb") as f:
                f.seek(start)
                self.wfile.write(f.read(end - start + 1))
            self._code = code

        def _static(self, path: str) -> None:
            if not app.static:
                return self._json(404, {"error": "not_found"})
            root = app.static.resolve()
            target = (root / path.lstrip("/")).resolve()
            if root not in target.parents and target != root:
                return self._json(404, {"error": "not_found"})
            if target.is_dir() or not target.exists():
                if Path(path).suffix:
                    return self._json(404, {"error": "not_found"})
                target = root / "index.html"
            body = target.read_bytes()
            cache = "public, max-age=31536000, immutable" if "/assets/" in path else "no-cache"
            self._headers(200, STATIC_TYPES.get(target.suffix, "application/octet-stream"), len(body),
                          {"Cache-Control": cache})
            self.wfile.write(body)
            self._code = 200

    return Handler


def _read_secret(d: Path, name: str, env: str) -> str:
    if os.environ.get(env):
        return os.environ[env]
    return (d / name).read_text().strip()


def background(app: App, interval: float = 120.0, backfill_days: int = 400) -> None:
    last_sizes = 0.0
    back = 2
    while True:
        try:
            today = datetime.fromtimestamp(app.store.clock(), app.store.tz).date()
            for day in (today, today - timedelta(days=1)):
                app.store.warm(day.isoformat())
            if back <= backfill_days:
                app.store.warm((today - timedelta(days=back)).isoformat())
                back += 1
            if time.time() - last_sizes > 600:
                app.refresh_sizes()
                last_sizes = time.time()
        except Exception:
            log.exception("background pass failed")
        time.sleep(interval)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    e = os.environ.get
    data = Path(e("OMI_DATA", "/data"))
    tz = ZoneInfo(e("OMI_TZ", "America/New_York"))
    secrets_dir = Path(e("OMI_DASH_SECRETS", "/etc/omi-dashboard"))
    origins = [o.strip() for o in e("OMI_DASH_ORIGINS", "https://omi.example.com").split(",") if o.strip()]
    session_key = bytes.fromhex(_read_secret(secrets_dir, "session-key", "OMI_DASH_SESSION_KEY"))
    if len(session_key) < 32:
        raise SystemExit("session-key must be at least 32 bytes of hex")
    auth = Auth(AuthConfig(rp_id=e("OMI_DASH_RP_ID", "omi.example.com"), origins=origins,
                           session_key=session_key,
                           enrollment_token=_read_secret(secrets_dir, "enrollment-token", "OMI_DASH_ENROLL_TOKEN"),
                           state_path=data / "dashboard" / "auth.json"))
    static = Path(e("OMI_DASH_STATIC", "/app/static"))
    app = App(Store(data, tz), auth, Prom(e("OMI_PROM_URL")), static if static.is_dir() else None, origins,
              secure_cookie=e("OMI_DASH_INSECURE_COOKIE") != "1",
              batch_interval=float(e("OMI_BATCH_INTERVAL", "1800")))
    threading.Thread(target=background, args=(app,), daemon=True).start()
    port = int(e("OMI_DASH_PORT", "8080"))
    log.info("started port=%d rp_id=%s static=%s prometheus=%s", port, auth.cfg.rp_id,
             bool(app.static), bool(app.prom.base))
    ThreadingHTTPServer(("", port), make_handler(app)).serve_forever()


if __name__ == "__main__":
    main()
