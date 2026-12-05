"""Owner-only sign-in: passkeys (WebAuthn, user verification required) with a
TOTP fallback, and server-side sessions.

Security notes:
- The first passkey can only be enrolled with the one-time enrollment token
  from the Kubernetes Secret, and only while no passkey exists. Later passkeys
  need a live session.
- The TOTP secret is stored AES-GCM encrypted with a key derived from the
  session key (Secret), so the state file on the share alone does not reveal it.
- Session ids are random; only their SHA-256 is persisted.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import webauthn
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

SESSION_IDLE_S = 12 * 3600
SESSION_MAX_S = 7 * 86400
REAUTH_S = 15 * 60
CHALLENGE_S = 300
TOTP_STEP = 30
TOTP_MAX_FAILS = 5
TOTP_LOCK_S = 15 * 60


class AuthError(Exception):
    def __init__(self, code: str, status: int = 401, **extra) -> None:
        super().__init__(code)
        self.code, self.status, self.extra = code, status, extra


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def totp_at(secret: bytes, step: int) -> str:
    mac = hmac.new(secret, struct.pack(">Q", step), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    return f"{(struct.unpack('>I', mac[off:off + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


@dataclass
class AuthConfig:
    rp_id: str
    origins: list[str]
    session_key: bytes
    enrollment_token: str
    state_path: Path
    rp_name: str = "Omi dashboard"


class Auth:
    def __init__(self, cfg: AuthConfig, clock=time.time) -> None:
        self.cfg = cfg
        self.clock = clock
        self._lock = threading.RLock()
        self._challenges: dict[str, tuple[str, float]] = {}
        self._aes = AESGCM(hashlib.sha256(b"omi-dash-totp\0" + cfg.session_key).digest())
        self._state = self._load()

    def _load(self) -> dict:
        try:
            st = json.loads(self.cfg.state_path.read_text())
        except FileNotFoundError:
            st = {}
        st.setdefault("user_id", b64u(secrets.token_bytes(16)))
        st.setdefault("credentials", [])
        st.setdefault("totp", None)
        st.setdefault("sessions", {})
        st.setdefault("totp_failures", [])
        return st

    def _save(self) -> None:
        path = self.cfg.state_path
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(self._state, indent=1))
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    def public_state(self, sid: str | None) -> dict:
        with self._lock:
            return {"session": self.session(sid) is not None,
                    "enrolled": {"passkeys": len(self._state["credentials"]),
                                 "totp": bool(self._state["totp"] and self._state["totp"]["confirmed"])},
                    "enrollment_open": not self._state["credentials"]}

    def passkeys(self) -> list[dict]:
        with self._lock:
            return [{"label": c["label"], "created_at": c["created_at"]} for c in self._state["credentials"]]

    def session(self, sid: str | None, touch: bool = True) -> dict | None:
        if not sid:
            return None
        now = self.clock()
        key = hashlib.sha256(sid.encode()).hexdigest()
        with self._lock:
            s = self._state["sessions"].get(key)
            if not s:
                return None
            if now > s["expires"] or now > s["created"] + SESSION_MAX_S:
                del self._state["sessions"][key]
                self._save()
                return None
            if touch and now - s["last_seen"] > 3600:
                s["last_seen"] = now
                s["expires"] = min(now + SESSION_IDLE_S, s["created"] + SESSION_MAX_S)
                self._save()
            return dict(s)

    def require_recent(self, sid: str | None) -> None:
        s = self.session(sid)
        if s is None:
            raise AuthError("auth")
        if self.clock() - s["auth_at"] > REAUTH_S:
            raise AuthError("reauth", 403)

    def _new_session(self) -> str:
        now = self.clock()
        sid = secrets.token_urlsafe(32)
        with self._lock:
            sessions = self._state["sessions"]
            for k in [k for k, s in sessions.items() if now > s["expires"]]:
                del sessions[k]
            sessions[hashlib.sha256(sid.encode()).hexdigest()] = {
                "created": now, "auth_at": now, "last_seen": now, "expires": now + SESSION_IDLE_S}
            self._save()
        return sid

    def logout(self, sid: str | None) -> None:
        if not sid:
            return
        with self._lock:
            if self._state["sessions"].pop(hashlib.sha256(sid.encode()).hexdigest(), None):
                self._save()

    def _challenge(self, kind: str) -> bytes:
        now = self.clock()
        ch = secrets.token_bytes(32)
        with self._lock:
            for k in [k for k, (_, exp) in self._challenges.items() if exp < now]:
                del self._challenges[k]
            self._challenges[b64u(ch)] = (kind, now + CHALLENGE_S)
        return ch

    def _take_challenge(self, credential: dict, kind: str) -> bytes:
        try:
            client = json.loads(unb64u(credential["response"]["clientDataJSON"]))
            ch = client["challenge"]
        except (KeyError, TypeError, ValueError):
            raise AuthError("bad_credential", 400) from None
        with self._lock:
            entry = self._challenges.pop(ch, None)
        if not entry or entry[0] != kind or entry[1] < self.clock():
            raise AuthError("challenge", 400)
        return unb64u(ch)

    def enroll_begin(self, token: str | None, sid: str | None) -> str:
        with self._lock:
            has_creds = bool(self._state["credentials"])
            if self.session(sid) is None:
                if has_creds:
                    raise AuthError("auth")
                if not token or not hmac.compare_digest(token.encode(), self.cfg.enrollment_token.encode()):
                    raise AuthError("bad_token", 403)
            opts = webauthn.generate_registration_options(
                rp_id=self.cfg.rp_id, rp_name=self.cfg.rp_name, user_name="owner",
                user_id=unb64u(self._state["user_id"]), user_display_name="Owner",
                challenge=self._challenge("enroll"),
                authenticator_selection=AuthenticatorSelectionCriteria(
                    resident_key=ResidentKeyRequirement.REQUIRED,
                    user_verification=UserVerificationRequirement.REQUIRED),
                exclude_credentials=[PublicKeyCredentialDescriptor(id=unb64u(c["id"]))
                                     for c in self._state["credentials"]],
            )
        return webauthn.options_to_json(opts)

    def enroll_finish(self, credential: dict, label: str, sid: str | None) -> tuple[str, dict | None]:
        challenge = self._take_challenge(credential, "enroll")
        try:
            v = webauthn.verify_registration_response(
                credential=credential, expected_challenge=challenge, expected_rp_id=self.cfg.rp_id,
                expected_origin=self.cfg.origins, require_user_verification=True)
        except Exception as exc:
            raise AuthError("verify_failed", 400, detail=type(exc).__name__) from None
        totp = None
        with self._lock:
            first = not self._state["credentials"]
            if not first and self.session(sid) is None:
                raise AuthError("auth")
            self._state["credentials"].append({
                "id": b64u(v.credential_id), "public_key": b64u(v.credential_public_key),
                "sign_count": v.sign_count, "label": (label or "Passkey")[:40], "created_at": self.clock()})
            if first:
                secret = secrets.token_bytes(20)
                nonce = secrets.token_bytes(12)
                self._state["totp"] = {"nonce": b64u(nonce), "ct": b64u(self._aes.encrypt(nonce, secret, b"totp")),
                                       "confirmed": False, "last_step": 0}
                b32 = base64.b32encode(secret).decode().rstrip("=")
                totp = {"secret": b32,
                        "uri": f"otpauth://totp/Omi%20dashboard:owner?secret={b32}&issuer=Omi%20dashboard"}
            self._save()
        return self._new_session(), totp

    def login_begin(self) -> str:
        with self._lock:
            creds = [PublicKeyCredentialDescriptor(id=unb64u(c["id"])) for c in self._state["credentials"]]
        if not creds:
            raise AuthError("not_enrolled", 409)
        opts = webauthn.generate_authentication_options(
            rp_id=self.cfg.rp_id, challenge=self._challenge("login"), allow_credentials=creds,
            user_verification=UserVerificationRequirement.REQUIRED)
        return webauthn.options_to_json(opts)

    def login_finish(self, credential: dict) -> str:
        challenge = self._take_challenge(credential, "login")
        with self._lock:
            cred = next((c for c in self._state["credentials"] if c["id"] == credential.get("id")), None)
        if cred is None:
            raise AuthError("unknown_credential", 401)
        try:
            v = webauthn.verify_authentication_response(
                credential=credential, expected_challenge=challenge, expected_rp_id=self.cfg.rp_id,
                expected_origin=self.cfg.origins, credential_public_key=unb64u(cred["public_key"]),
                credential_current_sign_count=cred["sign_count"], require_user_verification=True)
        except Exception as exc:
            raise AuthError("verify_failed", 401, detail=type(exc).__name__) from None
        with self._lock:
            cred["sign_count"] = v.new_sign_count
            self._save()
        return self._new_session()

    def _totp_secret(self) -> bytes:
        t = self._state["totp"]
        return self._aes.decrypt(unb64u(t["nonce"]), unb64u(t["ct"]), b"totp")

    def _check_code(self, code: str) -> bool:
        t = self._state["totp"]
        if not t or not code or len(code) != 6 or not code.isdigit():
            return False
        secret = self._totp_secret()
        now_step = int(self.clock() // TOTP_STEP)
        for step in (now_step - 1, now_step, now_step + 1):
            if step > t["last_step"] and hmac.compare_digest(totp_at(secret, step), code):
                t["last_step"] = step
                return True
        return False

    def totp_confirm(self, code: str, sid: str | None) -> None:
        with self._lock:
            if self.session(sid) is None:
                raise AuthError("auth")
            if not self._state["totp"]:
                raise AuthError("no_totp", 409)
            if not self._check_code(code):
                raise AuthError("bad_code", 400)
            self._state["totp"]["confirmed"] = True
            self._save()

    def totp_login(self, code: str) -> str:
        now = self.clock()
        with self._lock:
            fails = [t for t in self._state["totp_failures"] if now - t < TOTP_LOCK_S]
            if len(fails) >= TOTP_MAX_FAILS:
                raise AuthError("locked", 429, retry_after=int(TOTP_LOCK_S - (now - fails[0])))
            t = self._state["totp"]
            if not t or not t["confirmed"]:
                raise AuthError("no_totp", 409)
            if not self._check_code(code):
                self._state["totp_failures"] = fails + [now]
                self._save()
                raise AuthError("bad_code", 401)
            self._state["totp_failures"] = []
            self._save()
        return self._new_session()
