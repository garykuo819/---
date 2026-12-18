"""Users, password hashing (PBKDF2-SHA256, stdlib) and signed session cookies."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time

from itsdangerous import BadSignature, URLSafeTimedSerializer

from . import db

ITER = 260_000
SESSION_MAX_AGE = 12 * 3600
_failed: dict[str, list[float]] = {}


def hash_password(pw: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), ITER).hex()
    return f"pbkdf2${ITER}${salt}${dk}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, it, salt, dk = stored.split("$")
    except ValueError:
        return False
    calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), int(it)).hex()
    return hmac.compare_digest(calc, dk)


def create_user(username: str, password: str, role: str = "member", display_name: str = "") -> int:
    if len(password) < 8:
        raise ValueError("密碼至少 8 碼")
    with db.tx() as c:
        cur = c.execute("INSERT INTO users(username, display_name, pw_hash, role) VALUES(?,?,?,?)",
                        (username, display_name or username, hash_password(password), role))
        return cur.lastrowid


def ensure_admin(username: str, password: str) -> str | None:
    """Create the first admin. If no password configured, generate one and return it once."""
    conn = db.connect()
    if conn.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
        return None
    generated = None
    if not password:
        password = generated = secrets.token_urlsafe(12)
    create_user(username, password, "admin", "管理者")
    return generated


def login_allowed(username: str) -> bool:
    now = time.time()
    hits = [t for t in _failed.get(username, []) if now - t < 900]
    _failed[username] = hits
    return len(hits) < 8


def authenticate(username: str, password: str) -> dict | None:
    if not login_allowed(username):
        return None
    row = db.connect().execute("SELECT * FROM users WHERE username=? AND active=1", (username,)).fetchone()
    if row and verify_password(password, row["pw_hash"]):
        _failed.pop(username, None)
        return dict(row)
    _failed.setdefault(username, []).append(time.time())
    return None


class Sessions:
    def __init__(self, secret: str):
        self.s = URLSafeTimedSerializer(secret, salt="session")

    def issue(self, user_id: int) -> str:
        return self.s.dumps({"uid": user_id})

    def read(self, token: str | None) -> dict | None:
        if not token:
            return None
        try:
            data = self.s.loads(token, max_age=SESSION_MAX_AGE)
        except BadSignature:
            return None
        row = db.connect().execute("SELECT id, username, display_name, role FROM users WHERE id=? AND active=1",
                                   (data.get("uid"),)).fetchone()
        return dict(row) if row else None
