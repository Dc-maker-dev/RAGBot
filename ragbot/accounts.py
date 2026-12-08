# -*- coding: utf-8 -*-
"""账号 / 邀请码 / token / 每日额度。

为什么单独一个模块：
    `flow.answer()` 早就有 `user_id`（缓存和日志都按用户分区），缺的只是「网页端认得出是谁」。
    身份、额度、限流都属于「谁在用」这一层，不该混进检索或编排，所以全部收在这里。

边界：
    * 只用标准库（sqlite3 / hashlib / secrets），不引第三方依赖；
    * 不碰 web：serve.py 调这些函数，错误统一抛 AuthError；
    * **库里不存明文**：密码存 pbkdf2 哈希，token 和邀请码只存 sha256。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import date
from pathlib import Path

DEFAULT_ASKS = 30          # 普通用户每天能问几题
DEFAULT_UPLOADS = 5        # 普通用户每天能传几份
RATE_PER_MINUTE = 6        # 每分钟最多几次，防止一口气把额度刷光
LOGIN_MAX_FAILS = 5        # 连续猜错几次就锁
LOGIN_BLOCK_SECONDS = 300  # 锁多久
TOKEN_TTL_SECONDS = 30 * 86400
PBKDF2_ROUNDS = 200_000
MIN_PASSWORD = 8
INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # 去掉 I/O/0/1，免得抄错

_STATUS_ACTIVE = "active"

_LOCK = threading.RLock()
_DB: sqlite3.Connection | None = None
_DB_PATH: Path | None = None
_RATE: dict[str, deque] = {}
_LOGIN_FAILS: dict[str, list[float]] = {}


class AuthError(Exception):
    """一句人话就能给用户看的那种错误。"""


@dataclass(frozen=True)
class User:
    id: str
    email: str
    is_admin: bool
    daily_quota: int          # 0 = 不限
    status: str


# ---------------------------------------------------------------------------
# 连接与建表
# ---------------------------------------------------------------------------

def _default_path() -> Path:
    env = os.environ.get("RAGBOT_AUTH_DB")
    if env:
        return Path(env)
    try:
        from ragbot import config

        return Path(config.DATA_DIR) / "auth" / "accounts.sqlite"
    except Exception:                                    # noqa: BLE001
        return Path(__file__).resolve().parents[1] / "data" / "auth" / "accounts.sqlite"


def _conn() -> sqlite3.Connection:
    global _DB, _DB_PATH
    with _LOCK:
        if _DB is not None:
            return _DB
        path = _default_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        _init_schema(conn)
        _DB, _DB_PATH = conn, path
        return conn


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id           TEXT PRIMARY KEY,
            email        TEXT NOT NULL UNIQUE,
            pass_hash    TEXT NOT NULL,
            salt         TEXT NOT NULL,
            created_at   REAL NOT NULL,
            status       TEXT NOT NULL DEFAULT 'active',
            is_admin     INTEGER NOT NULL DEFAULT 0,
            daily_quota  INTEGER NOT NULL DEFAULT 30
        );
        CREATE TABLE IF NOT EXISTS tokens (
            token_hash   TEXT PRIMARY KEY,
            user_id      TEXT NOT NULL,
            created_at   REAL NOT NULL,
            expires_at   REAL NOT NULL,
            last_seen    REAL
        );
        CREATE TABLE IF NOT EXISTS usage (
            user_id      TEXT NOT NULL,
            day          TEXT NOT NULL,
            asks         INTEGER NOT NULL DEFAULT 0,
            searches     INTEGER NOT NULL DEFAULT 0,
            uploads      INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, day)
        );
        CREATE TABLE IF NOT EXISTS invites (
            code_hash    TEXT PRIMARY KEY,
            note         TEXT NOT NULL DEFAULT '',
            created_at   REAL NOT NULL,
            used_by      TEXT,
            used_at      REAL
        );
        CREATE TABLE IF NOT EXISTS user_settings (
            user_id      TEXT PRIMARY KEY,
            api_key      TEXT NOT NULL DEFAULT '',
            chat_model   TEXT NOT NULL DEFAULT '',
            updated_at   REAL NOT NULL
        );
        """
    )
    conn.commit()


def reset() -> None:
    """丢掉进内存的连接和限流窗口（测试用；不删库文件）。"""
    global _DB, _DB_PATH
    with _LOCK:
        if _DB is not None:
            try:
                _DB.close()
            except Exception:                            # noqa: BLE001
                pass
        _DB = None
        _DB_PATH = None
        _RATE.clear()
        _LOGIN_FAILS.clear()


# ---------------------------------------------------------------------------
# 哈希
# ---------------------------------------------------------------------------

def _hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                               bytes.fromhex(salt), PBKDF2_ROUNDS).hex()


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _norm_email(email: str) -> str:
    return (email or "").strip().lower()


def _check_email(email: str) -> str:
    email = _norm_email(email)
    if "@" not in email or "." not in email.rsplit("@", 1)[-1]:
        raise AuthError("邮箱格式不对")
    return email


def _check_password(password: str) -> str:
    if not password or len(password) < MIN_PASSWORD:
        raise AuthError(f"密码至少 {MIN_PASSWORD} 位")
    return password


def _norm_invite(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def _row_to_user(row: sqlite3.Row) -> User:
    return User(id=row["id"], email=row["email"], is_admin=bool(row["is_admin"]),
                daily_quota=int(row["daily_quota"]), status=row["status"])


def _find_by_email(conn: sqlite3.Connection, email: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM users WHERE email = ?", (_norm_email(email),)).fetchone()


# ---------------------------------------------------------------------------
# 建号 / 邀请码 / 注册 / 登录
# ---------------------------------------------------------------------------

def create_admin(email: str, password: str) -> User:
    email = _check_email(email)
    password = _check_password(password)
    salt = secrets.token_hex(16)
    with _LOCK:
        conn = _conn()
        if _find_by_email(conn, email) is not None:
            raise AuthError("这个邮箱已经注册过了")
        uid = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO users(id,email,pass_hash,salt,created_at,status,is_admin,daily_quota)"
            " VALUES(?,?,?,?,?,?,1,0)",
            (uid, email, _hash_password(password, salt), salt, time.time(), _STATUS_ACTIVE),
        )
        conn.commit()
        return User(uid, email, True, 0, _STATUS_ACTIVE)


def issue_invite(note: str = "") -> str:
    """生成一次性邀请码，返回明文（只在这里出现一次）。"""
    raw = "".join(secrets.choice(INVITE_ALPHABET) for _ in range(12))
    code = f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"
    with _LOCK:
        conn = _conn()
        conn.execute("INSERT INTO invites(code_hash,note,created_at) VALUES(?,?,?)",
                     (_hash_token(_norm_invite(code)), note, time.time()))
        conn.commit()
    return code


def register_open(email: str, password: str) -> tuple[User, str]:
    """开放注册：不需要邀请码；每个部署自己用，账号权限相同。"""
    email = _check_email(email)
    password = _check_password(password)
    salt = secrets.token_hex(16)
    with _LOCK:
        conn = _conn()
        conn.execute("BEGIN IMMEDIATE")
        try:
            if _find_by_email(conn, email) is not None:
                raise AuthError("这个邮箱已经注册过了")
            uid = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO users(id,email,pass_hash,salt,created_at,status,is_admin,daily_quota)"
                " VALUES(?,?,?,?,?,?,0,?)",
                (uid, email, _hash_password(password, salt), salt, time.time(),
                 _STATUS_ACTIVE, DEFAULT_ASKS),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        token = _issue_token(conn, uid)
        return User(uid, email, False, DEFAULT_ASKS, _STATUS_ACTIVE), token


def register(code: str, email: str, password: str) -> tuple[User, str]:
    email = _check_email(email)
    password = _check_password(password)
    code_hash = _hash_token(_norm_invite(code))
    if not _norm_invite(code):
        raise AuthError("邀请码无效或已被使用")

    salt = secrets.token_hex(16)
    with _LOCK:
        conn = _conn()
        conn.execute("BEGIN IMMEDIATE")
        try:
            invite = conn.execute(
                "SELECT * FROM invites WHERE code_hash = ? AND used_at IS NULL", (code_hash,)
            ).fetchone()
            if invite is None:
                raise AuthError("邀请码无效或已被使用")
            if _find_by_email(conn, email) is not None:
                raise AuthError("这个邮箱已经注册过了")
            uid = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO users(id,email,pass_hash,salt,created_at,status,is_admin,daily_quota)"
                " VALUES(?,?,?,?,?,?,0,?)",
                (uid, email, _hash_password(password, salt), salt, time.time(),
                 _STATUS_ACTIVE, DEFAULT_ASKS),
            )
            conn.execute("UPDATE invites SET used_by = ?, used_at = ? WHERE code_hash = ?",
                         (uid, time.time(), code_hash))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        token = _issue_token(conn, uid)
        return User(uid, email, False, DEFAULT_ASKS, _STATUS_ACTIVE), token


def _issue_token(conn: sqlite3.Connection, user_id: str, ttl_seconds: float | None = None) -> str:
    ttl = TOKEN_TTL_SECONDS if ttl_seconds is None else ttl_seconds
    token = secrets.token_urlsafe(32)
    now = time.time()
    conn.execute("INSERT INTO tokens(token_hash,user_id,created_at,expires_at,last_seen)"
                 " VALUES(?,?,?,?,?)",
                 (_hash_token(token), user_id, now, now + ttl, now))
    conn.commit()
    return token


def login(email: str, password: str, ttl_seconds: float | None = None) -> str:
    email = _norm_email(email)
    with _LOCK:
        conn = _conn()
        row = _find_by_email(conn, email)
        if row is None:
            # 邮箱不存在也走一遍哈希，别让耗时泄露「这个邮箱在不在」
            _hash_password(password or "", "00" * 16)
            raise AuthError("邮箱或密码不对")
        if not hmac.compare_digest(_hash_password(password or "", row["salt"]), row["pass_hash"]):
            raise AuthError("邮箱或密码不对")
        if row["status"] != _STATUS_ACTIVE:
            raise AuthError("邮箱或密码不对")
        return _issue_token(conn, row["id"], ttl_seconds)


def resolve(token: str) -> User | None:
    if not token:
        return None
    with _LOCK:
        conn = _conn()
        row = conn.execute(
            "SELECT u.* FROM tokens t JOIN users u ON u.id = t.user_id"
            " WHERE t.token_hash = ? AND t.expires_at > ? AND u.status = ?",
            (_hash_token(token), time.time(), _STATUS_ACTIVE),
        ).fetchone()
        if row is None:
            return None
        conn.execute("UPDATE tokens SET last_seen = ? WHERE token_hash = ?",
                     (time.time(), _hash_token(token)))
        conn.commit()
        return _row_to_user(row)


def logout(token: str) -> None:
    if not token:
        return
    with _LOCK:
        conn = _conn()
        conn.execute("DELETE FROM tokens WHERE token_hash = ?", (_hash_token(token),))
        conn.commit()


# ---------------------------------------------------------------------------
# 额度与限流
# ---------------------------------------------------------------------------

_KINDS = ("asks", "searches", "uploads")


def _limit_for(user_row: sqlite3.Row, kind: str) -> int:
    if user_row["is_admin"]:
        return 0                      # 不限
    if kind == "asks":
        return int(user_row["daily_quota"])
    if kind == "uploads":
        return DEFAULT_UPLOADS
    return 0                          # 检索不限额


def consume(user_id: str, kind: str, day: str | None = None) -> tuple[bool, int, int]:
    """记一次用量。返回 (是否放行, 今日已用, 上限)；上限 0 表示不限。

    被拒的那次**不计数**——没给它服务，就不该扣它的额度。
    """
    if kind not in _KINDS:
        raise ValueError(f"未知额度类型：{kind}")
    day = day or date.today().isoformat()
    with _LOCK:
        conn = _conn()
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise AuthError("用户不存在")
        limit = _limit_for(row, kind)
        current = conn.execute("SELECT " + kind + " FROM usage WHERE user_id = ? AND day = ?",
                               (user_id, day)).fetchone()
        used = int(current[0]) if current is not None else 0
        if limit and used >= limit:
            return False, used, limit
        conn.execute(
            f"INSERT INTO usage(user_id,day,{kind}) VALUES(?,?,1)"
            f" ON CONFLICT(user_id,day) DO UPDATE SET {kind} = {kind} + 1",
            (user_id, day),
        )
        conn.commit()
        return True, used + 1, limit


def peek(user_id: str, day: str | None = None) -> dict:
    day = day or date.today().isoformat()
    with _LOCK:
        conn = _conn()
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise AuthError("用户不存在")
        usage = conn.execute("SELECT * FROM usage WHERE user_id = ? AND day = ?",
                             (user_id, day)).fetchone()
        out = {}
        for kind in _KINDS:
            used = int(usage[kind]) if usage is not None else 0
            limit = _limit_for(row, kind)
            out[kind] = {
                "used": used,
                "limit": limit,
                "remaining": None if limit == 0 else max(0, limit - used),
            }
        return out


def rate_ok(user_id: str, now: float | None = None) -> bool:
    """每分钟滑动窗口；只拦突发，不改每日额度。"""
    now = time.time() if now is None else now
    with _LOCK:
        q = _RATE.setdefault(user_id, deque())
        while q and now - q[0] >= 60:
            q.popleft()
        if len(q) >= RATE_PER_MINUTE:
            return False
        q.append(now)
        return True


# ---------------------------------------------------------------------------
# 登录失败限次
#
# 暴露到公网以后，登录页就是唯一的入口：没有这道闸，别人可以拿链接慢慢猜密码。
# key 用 "email:xxx" 和 "ip:x.x.x.x" 两种，任一触发就拦。
# 代价要说清楚：攻击者狂刷某个邮箱也能把本人锁在外面，所以要等 5 分钟。
# ---------------------------------------------------------------------------

def login_allowed(key: str, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    with _LOCK:
        hits = [t for t in _LOGIN_FAILS.get(key, ()) if now - t < LOGIN_BLOCK_SECONDS]
        if hits:
            _LOGIN_FAILS[key] = hits
        else:
            _LOGIN_FAILS.pop(key, None)
        return len(hits) < LOGIN_MAX_FAILS


def note_login_failure(key: str, now: float | None = None) -> None:
    now = time.time() if now is None else now
    with _LOCK:
        _LOGIN_FAILS.setdefault(key, []).append(now)


def clear_login_failures(key: str) -> None:
    with _LOCK:
        _LOGIN_FAILS.pop(key, None)


# ---------------------------------------------------------------------------
# 管理用
# ---------------------------------------------------------------------------

def set_quota(email: str, asks: int | None = None) -> None:
    if asks is not None and asks < 0:
        raise ValueError("额度不能是负数")
    with _LOCK:
        conn = _conn()
        row = _find_by_email(conn, email)
        if row is None:
            raise AuthError("找不到这个邮箱")
        if asks is not None:
            conn.execute("UPDATE users SET daily_quota = ? WHERE id = ?", (asks, row["id"]))
        conn.commit()


def set_password(email: str, password: str) -> None:
    """改密码，并让这个账号手上所有 token 立刻失效（可能是密码泄露才来改的）。"""
    password = _check_password(password)
    salt = secrets.token_hex(16)
    with _LOCK:
        conn = _conn()
        row = _find_by_email(conn, email)
        if row is None:
            raise AuthError("找不到这个邮箱")
        conn.execute("UPDATE users SET pass_hash = ?, salt = ? WHERE id = ?",
                     (_hash_password(password, salt), salt, row["id"]))
        conn.execute("DELETE FROM tokens WHERE user_id = ?", (row["id"],))
        conn.commit()


def _verify_password(row: sqlite3.Row, password: str) -> bool:
    return hmac.compare_digest(_hash_password(password or "", row["salt"]), row["pass_hash"])


def change_password(user_id: str, old_password: str, new_password: str,
                    keep_token: str = "") -> None:
    """自助改密码：必须验证原密码；改完让**其它会话**失效，当前会话保留。

    保留当前 token 是为了不让用户改完密码就被踢出去；其它设备的 token 全部作废，
    这样「密码可能泄露」时的处置仍然有效。
    """
    new_password = _check_password(new_password)
    with _LOCK:
        conn = _conn()
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise AuthError("账号不存在")
        if not _verify_password(row, old_password):
            raise AuthError("原密码不对")
        salt = secrets.token_hex(16)
        conn.execute("UPDATE users SET pass_hash = ?, salt = ? WHERE id = ?",
                     (_hash_password(new_password, salt), salt, user_id))
        if keep_token:
            conn.execute("DELETE FROM tokens WHERE user_id = ? AND token_hash != ?",
                         (user_id, _hash_token(keep_token)))
        else:
            conn.execute("DELETE FROM tokens WHERE user_id = ?", (user_id,))
        conn.commit()


def change_email(user_id: str, password: str, new_email: str) -> User:
    """换邮箱：要求当前密码；新邮箱不能被别人占用。

    token 绑定的是 user_id，换邮箱不需要重新登录。
    """
    new_email = _check_email(new_email)
    with _LOCK:
        conn = _conn()
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise AuthError("账号不存在")
        if not _verify_password(row, password):
            raise AuthError("密码不对")
        other = _find_by_email(conn, new_email)
        if other is not None and other["id"] != user_id:
            raise AuthError("这个邮箱已经被占用了")
        conn.execute("UPDATE users SET email = ? WHERE id = ?", (new_email, user_id))
        conn.commit()
        updated = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return _row_to_user(updated)


def set_status(email: str, status: str) -> None:
    with _LOCK:
        conn = _conn()
        row = _find_by_email(conn, email)
        if row is None:
            raise AuthError("找不到这个邮箱")
        conn.execute("UPDATE users SET status = ? WHERE id = ?", (status, row["id"]))
        conn.commit()


def count_users() -> int:
    with _LOCK:
        return int(_conn().execute("SELECT COUNT(*) FROM users").fetchone()[0])


def list_users(day: str | None = None) -> list[dict]:
    day = day or date.today().isoformat()
    with _LOCK:
        conn = _conn()
        rows = conn.execute(
            "SELECT u.*, COALESCE(s.asks,0) AS asks_used, COALESCE(s.uploads,0) AS uploads_used"
            " FROM users u LEFT JOIN usage s ON s.user_id = u.id AND s.day = ?"
            " ORDER BY u.created_at",
            (day,),
        ).fetchall()
        return [
            {
                "email": r["email"],
                "is_admin": bool(r["is_admin"]),
                "status": r["status"],
                "daily_quota": int(r["daily_quota"]),
                "asks_used": int(r["asks_used"]),
                "uploads_used": int(r["uploads_used"]),
            }
            for r in rows
        ]


def get_llm_settings(user_id: str) -> dict:
    """用户的模型接入设置。没有记录时返回空 Key，走服务器 .env 兜底。"""
    with _LOCK:
        row = _conn().execute(
            "SELECT api_key, chat_model, updated_at FROM user_settings WHERE user_id = ?",
            (user_id,)).fetchone()
    if row is None:
        return {"api_key": "", "chat_model": "", "updated_at": 0.0}
    return {"api_key": row["api_key"] or "", "chat_model": row["chat_model"] or "",
            "updated_at": float(row["updated_at"] or 0)}


def set_llm_settings(user_id: str, *, api_key: str | None = None,
                     chat_model: str | None = None) -> dict:
    """只更新传入的字段；api_key 传空字符串表示清除自己的 Key。"""
    import time as _time

    with _LOCK:
        conn = _conn()
        row = conn.execute("SELECT * FROM user_settings WHERE user_id = ?", (user_id,)).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO user_settings(user_id,api_key,chat_model,updated_at) VALUES(?,?,?,?)",
                (user_id, api_key or "", chat_model or "", _time.time()))
        else:
            next_key = row["api_key"] if api_key is None else (api_key or "")
            next_model = row["chat_model"] if chat_model is None else (chat_model or "")
            conn.execute(
                "UPDATE user_settings SET api_key = ?, chat_model = ?, updated_at = ? WHERE user_id = ?",
                (next_key, next_model, _time.time(), user_id))
        conn.commit()
    return get_llm_settings(user_id)
