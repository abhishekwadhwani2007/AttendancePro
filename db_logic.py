"""SQLite persistence, v3.0 migration, PBKDF2 auth, RBAC, and audit logging."""

import datetime
import hashlib
import hmac
import os
import secrets
import sqlite3
import sys
import tempfile

import numpy as np

# ── Runtime & Data Paths ──────────────────────────────────────────────────────

if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
    BUNDLE_DIR = getattr(sys, "_MEIPASS", BASE_DIR)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    BUNDLE_DIR = BASE_DIR


def _is_dir_writable(path: str) -> bool:
    try:
        os.makedirs(path, exist_ok=True)
        fd, probe = tempfile.mkstemp(prefix=".write_probe_", dir=path)
        os.close(fd)
        os.remove(probe)
        return True
    except OSError:
        return False


def resolve_data_dir() -> str:
    """Resolve writable directory for DB, face dataset, logs, and config."""
    env_dir = os.environ.get("ATTENDANCEPRO_DATA_DIR")
    if env_dir:
        os.makedirs(env_dir, exist_ok=True)
        return env_dir
    if not getattr(sys, "frozen", False):
        return BASE_DIR
    if _is_dir_writable(BASE_DIR):
        return BASE_DIR
    local_app_data = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    fallback = os.path.join(local_app_data, "AttendancePro")
    os.makedirs(fallback, exist_ok=True)
    return fallback


DATA_DIR = resolve_data_dir()
DB_PATH = os.path.join(DATA_DIR, "attendance.db")

VALID_ROLES = ("super_admin", "admin", "user")
_PBKDF2_ITERATIONS = 150_000
_TEMP_PW_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"

DEFAULT_SETTINGS = {
    "schema_version": "3.0",
    "recognition_threshold": "0.45",
    "liveness_mode": "standard",
    "liveness_threshold": "0.65",
    "verification_dwell_sec": "1.5",
    "camera_idle_timeout_sec": "120",
    "auto_mark_enabled": "1",
    "campus_bssids": "",
    "campus_subnets": "",
    "campus_gateway_macs": "",
    "campus_enforcement": "warn",
    "min_attendance_pct": "75",
    "campus_lat": "",
    "campus_lon": "",
    "campus_radius_m": "200",
}


# ── Connection & Backup ───────────────────────────────────────────────────────

def get_db_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA cache_size = 10000")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def backup_database(dest_path: str, source_path: str | None = None) -> str:
    """Create a consistent WAL-safe snapshot using sqlite3's online backup API."""
    src_path = source_path or DB_PATH
    dest_dir = os.path.dirname(os.path.abspath(dest_path))
    if dest_dir:
        os.makedirs(dest_dir, exist_ok=True)
    src_conn = sqlite3.connect(src_path, timeout=30.0)
    dst_conn = sqlite3.connect(dest_path, timeout=30.0)
    try:
        with dst_conn:
            src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()
    return dest_path


def _now_str() -> str:
    return datetime.datetime.now().isoformat(sep=" ", timespec="seconds")


def _table_columns(cur: sqlite3.Cursor, table_name: str) -> set[str]:
    cur.execute(f"PRAGMA table_info({table_name})")
    return {row[1] for row in cur.fetchall()}


def _maybe_pre_migration_backup() -> None:
    if not os.path.exists(DB_PATH) or os.path.getsize(DB_PATH) == 0:
        return
    bak_path = f"{DB_PATH}.v25.bak"
    if os.path.exists(bak_path):
        return
    probe = sqlite3.connect(DB_PATH, timeout=30.0)
    try:
        cur = probe.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = {row[0] for row in cur.fetchall()}
        if "students" in tables and "users" not in tables:
            probe.close()
            backup_database(bak_path, DB_PATH)
            return
    finally:
        try:
            probe.close()
        except Exception:
            pass


# ── Schema & v2.5 -> v3.0 Migration ───────────────────────────────────────────

def init_db() -> None:
    _maybe_pre_migration_backup()
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = {row[0] for row in cur.fetchall()}

    if "classes" not in tables:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS classes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                description TEXT,
                created_at TEXT
            )
            """
        )

    if "students" not in tables:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS students (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                grno INTEGER UNIQUE,
                rollno INTEGER,
                name TEXT NOT NULL,
                std INTEGER,
                section TEXT,
                gender TEXT,
                phoneno TEXT,
                photo_path TEXT,
                class_id INTEGER,
                created_at TEXT,
                FOREIGN KEY (class_id) REFERENCES classes(id)
            )
            """
        )

    if "users" not in tables:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('super_admin', 'admin', 'user')),
                full_name TEXT NOT NULL,
                student_id INTEGER UNIQUE,
                is_active INTEGER NOT NULL DEFAULT 1,
                must_change_password INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                last_login_at TEXT,
                FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE
            )
            """
        )

    if "teacher_classes" not in tables:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS teacher_classes (
                user_id INTEGER NOT NULL,
                class_id INTEGER NOT NULL,
                assigned_at TEXT NOT NULL,
                PRIMARY KEY (user_id, class_id),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY (class_id) REFERENCES classes(id) ON DELETE CASCADE
            )
            """
        )

    if "terminals" not in tables:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS terminals (
                terminal_id TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                is_authorized INTEGER NOT NULL DEFAULT 1,
                registered_by INTEGER,
                created_at TEXT NOT NULL,
                last_seen_at TEXT,
                FOREIGN KEY (registered_by) REFERENCES users(id) ON DELETE SET NULL
            )
            """
        )

    if "face_embeddings" not in tables:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS face_embeddings (
                student_id INTEGER PRIMARY KEY,
                model_name TEXT NOT NULL DEFAULT 'arcface_mbf',
                embedding BLOB NOT NULL,
                sample_count INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE
            )
            """
        )

    if "attendance" not in tables:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS attendance (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_id INTEGER NOT NULL,
                date TEXT NOT NULL,
                time TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'P',
                marked_by_user_id INTEGER,
                terminal_id TEXT,
                campus_verified INTEGER NOT NULL DEFAULT 0,
                liveness_score REAL,
                verification_method TEXT NOT NULL DEFAULT 'manual',
                FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
                FOREIGN KEY (marked_by_user_id) REFERENCES users(id) ON DELETE SET NULL
            )
            """
        )
    else:
        cols = _table_columns(cur, "attendance")
        if "studentid" in cols and "student_id" not in cols:
            cur.execute("ALTER TABLE attendance RENAME COLUMN studentid TO student_id")
            cols = _table_columns(cur, "attendance")
        alter_defs = [
            ("marked_by_user_id", "INTEGER"),
            ("terminal_id", "TEXT"),
            ("campus_verified", "INTEGER NOT NULL DEFAULT 0"),
            ("liveness_score", "REAL"),
            ("verification_method", "TEXT NOT NULL DEFAULT 'manual'"),
        ]
        for col_name, col_type in alter_defs:
            if col_name not in cols:
                cur.execute(f"ALTER TABLE attendance ADD COLUMN {col_name} {col_type}")

        # Deduplicate legacy (student_id, date) rows before enforcing unique index.
        cur.execute(
            """
            DELETE FROM attendance
            WHERE id NOT IN (
                SELECT MIN(id) FROM attendance GROUP BY student_id, date
            )
            """
        )

    if "audit_logs" not in tables:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                actor_user_id INTEGER,
                actor_username TEXT,
                action TEXT NOT NULL,
                target TEXT,
                details TEXT,
                terminal_id TEXT,
                campus_verified INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (actor_user_id) REFERENCES users(id) ON DELETE SET NULL
            )
            """
        )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
        """
    )

    cur.execute("SELECT COUNT(*) FROM classes")
    if cur.fetchone()[0] == 0:
        cur.execute(
            "INSERT INTO classes (name, description, created_at) VALUES (?, ?, ?)",
            ("Default Class", "Default class for students", _now_str()),
        )

    for key, value in DEFAULT_SETTINGS.items():
        cur.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            (key, value),
        )
    cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('schema_version', '3.0')")

    cur.execute("CREATE INDEX IF NOT EXISTS idx_attendance_date_status ON attendance(date, status)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_attendance_student_date ON attendance(student_id, date)")
    cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_attendance_unique_day ON attendance(student_id, date)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_students_name ON students(name)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_students_class ON students(class_id)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_audit_timestamp ON audit_logs(timestamp DESC)")

    conn.commit()
    conn.close()


# ── Password Hashing & Authentication ─────────────────────────────────────────

def hash_password(password: str) -> str:
    if not password or len(password) < 4:
        raise ValueError("Password must be at least 4 characters.")
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, iter_str, salt_hex, hash_hex = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except Exception:
        return False
    candidate = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(candidate, expected)


def generate_temp_password(length: int = 8) -> str:
    return "".join(secrets.choice(_TEMP_PW_ALPHABET) for _ in range(length))


def _actor_meta(actor: dict | None) -> tuple[int | None, str | None]:
    if not actor:
        return None, None
    return actor.get("id"), actor.get("username")


def log_audit(
    action: str,
    target: str | None = None,
    details: str | None = None,
    actor: dict | None = None,
    terminal_id: str | None = None,
    campus_verified: bool = False,
    conn: sqlite3.Connection | None = None,
) -> None:
    own_conn = conn is None
    if own_conn:
        conn = get_db_connection()
    actor_id, actor_username = _actor_meta(actor)
    conn.execute(
        """
        INSERT INTO audit_logs (
            timestamp, actor_user_id, actor_username, action, target, details, terminal_id, campus_verified
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            _now_str(),
            actor_id,
            actor_username,
            action,
            target,
            details,
            terminal_id,
            1 if campus_verified else 0,
        ),
    )
    if own_conn:
        conn.commit()
        conn.close()


def get_audit_logs(limit: int = 200, action_filter: str | None = None):
    conn = get_db_connection()
    cur = conn.cursor()
    if action_filter:
        cur.execute(
            """
            SELECT id, timestamp, actor_user_id, actor_username, action, target, details, terminal_id, campus_verified
            FROM audit_logs
            WHERE action LIKE ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (f"%{action_filter}%", limit),
        )
    else:
        cur.execute(
            """
            SELECT id, timestamp, actor_user_id, actor_username, action, target, details, terminal_id, campus_verified
            FROM audit_logs
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        )
    rows = cur.fetchall()
    conn.close()
    return rows


def has_super_admin() -> bool:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM users WHERE role = 'super_admin' AND is_active = 1 LIMIT 1")
    exists = cur.fetchone() is not None
    conn.close()
    return exists


def get_teacher_class_ids(user_id: int) -> list[int]:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT class_id FROM teacher_classes WHERE user_id = ? ORDER BY class_id", (user_id,))
    ids = [int(row[0]) for row in cur.fetchall()]
    conn.close()
    return ids


def _user_row_to_session(row: sqlite3.Row, conn: sqlite3.Connection) -> dict:
    cur = conn.cursor()
    assigned_class_ids: list[int] = []
    if row["role"] == "admin":
        cur.execute("SELECT class_id FROM teacher_classes WHERE user_id = ? ORDER BY class_id", (row["id"],))
        assigned_class_ids = [int(r[0]) for r in cur.fetchall()]
    return {
        "id": int(row["id"]),
        "username": row["username"],
        "role": row["role"],
        "full_name": row["full_name"],
        "student_id": row["student_id"],
        "is_active": bool(row["is_active"]),
        "must_change_password": bool(row["must_change_password"]),
        "assigned_class_ids": assigned_class_ids,
    }


def create_user(
    username: str,
    password: str,
    role: str,
    full_name: str,
    student_id: int | None = None,
    must_change_password: bool = False,
    class_ids: list[int] | None = None,
    actor: dict | None = None,
) -> int:
    clean_username = (username or "").strip()
    clean_name = (full_name or "").strip()
    if not clean_username:
        raise ValueError("Username is required.")
    if not clean_name:
        raise ValueError("Full name is required.")
    if role not in VALID_ROLES:
        raise ValueError(f"Invalid role '{role}'. Must be one of {VALID_ROLES}.")
    if role == "user" and student_id is None:
        raise ValueError("Student user accounts must be linked to a student_id.")
    if actor is not None and actor.get("role") != "super_admin":
        # Teachers may only provision read-only student accounts when enrolling students.
        if not (actor.get("role") == "admin" and role == "user"):
            raise PermissionError("Insufficient permissions to create this user role.")

    pw_hash = hash_password(password)
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO users (
                username, password_hash, role, full_name, student_id, is_active, must_change_password, created_at
            )
            VALUES (?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (clean_username, pw_hash, role, clean_name, student_id, 1 if must_change_password else 0, _now_str()),
        )
        user_id = cur.lastrowid
        if role == "admin" and class_ids:
            now = _now_str()
            for cid in class_ids:
                cur.execute(
                    "INSERT OR IGNORE INTO teacher_classes (user_id, class_id, assigned_at) VALUES (?, ?, ?)",
                    (user_id, int(cid), now),
                )
        log_audit(
            "USER_CREATED",
            target=clean_username,
            details=f"role={role}, student_id={student_id}",
            actor=actor,
            conn=conn,
        )
        conn.commit()
        return user_id
    finally:
        conn.close()


def authenticate_user(
    username: str,
    password: str,
    terminal_id: str | None = None,
    campus_verified: bool = False,
) -> dict | None:
    clean_username = (username or "").strip()
    if not clean_username or not password:
        return None
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM users WHERE username = ?", (clean_username,))
        row = cur.fetchone()
        if not row or not row["is_active"] or not verify_password(password, row["password_hash"]):
            log_audit(
                "LOGIN_FAILED",
                target=clean_username,
                details="invalid credentials or inactive account",
                terminal_id=terminal_id,
                campus_verified=campus_verified,
                conn=conn,
            )
            conn.commit()
            return None

        cur.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (_now_str(), row["id"]))
        session = _user_row_to_session(row, conn)
        log_audit(
            "LOGIN_SUCCESS",
            target=row["username"],
            details=f"role={row['role']}",
            actor=session,
            terminal_id=terminal_id,
            campus_verified=campus_verified,
            conn=conn,
        )
        conn.commit()
        return session
    finally:
        conn.close()


def change_password(user_id: int, old_password: str, new_password: str) -> bool:
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, username, password_hash FROM users WHERE id = ?", (user_id,))
        row = cur.fetchone()
        if not row or not verify_password(old_password, row["password_hash"]):
            return False
        new_hash = hash_password(new_password)
        cur.execute(
            "UPDATE users SET password_hash = ?, must_change_password = 0 WHERE id = ?",
            (new_hash, user_id),
        )
        log_audit(
            "PASSWORD_CHANGED",
            target=row["username"],
            actor={"id": row["id"], "username": row["username"]},
            conn=conn,
        )
        conn.commit()
        return True
    finally:
        conn.close()


def admin_reset_password(
    user_id: int,
    new_password: str,
    actor: dict | None = None,
    must_change: bool = True,
) -> None:
    require_role(actor, ("super_admin", "admin"))
    new_hash = hash_password(new_password)
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT username, role FROM users WHERE id = ?", (user_id,))
        row = cur.fetchone()
        if not row:
            raise ValueError("User not found.")
        if actor and actor.get("role") == "admin" and row["role"] != "user":
            raise PermissionError("Teachers can only reset student passwords.")
        cur.execute(
            "UPDATE users SET password_hash = ?, must_change_password = ? WHERE id = ?",
            (new_hash, 1 if must_change else 0, user_id),
        )
        log_audit("PASSWORD_RESET", target=row["username"], actor=actor, conn=conn)
        conn.commit()
    finally:
        conn.close()


def set_user_active(user_id: int, is_active: bool, actor: dict | None = None) -> None:
    require_role(actor, ("super_admin",))
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT username, role, is_active FROM users WHERE id = ?", (user_id,))
        row = cur.fetchone()
        if not row:
            raise ValueError("User not found.")
        if not is_active and row["role"] == "super_admin":
            cur.execute("SELECT COUNT(*) FROM users WHERE role = 'super_admin' AND is_active = 1")
            if cur.fetchone()[0] <= 1:
                raise ValueError("Cannot deactivate the last active Super Admin.")
        cur.execute("UPDATE users SET is_active = ? WHERE id = ?", (1 if is_active else 0, user_id))
        log_audit(
            "USER_STATUS_UPDATED",
            target=row["username"],
            details=f"is_active={is_active}",
            actor=actor,
            conn=conn,
        )
        conn.commit()
    finally:
        conn.close()


def assign_teacher_classes(user_id: int, class_ids: list[int], actor: dict | None = None) -> None:
    require_role(actor, ("super_admin",))
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT username, role FROM users WHERE id = ?", (user_id,))
        row = cur.fetchone()
        if not row or row["role"] != "admin":
            raise ValueError("Class assignments apply only to Teacher (admin) accounts.")
        cur.execute("DELETE FROM teacher_classes WHERE user_id = ?", (user_id,))
        now = _now_str()
        for cid in class_ids:
            cur.execute(
                "INSERT OR IGNORE INTO teacher_classes (user_id, class_id, assigned_at) VALUES (?, ?, ?)",
                (user_id, int(cid), now),
            )
        log_audit(
            "TEACHER_CLASSES_ASSIGNED",
            target=row["username"],
            details=f"class_ids={list(class_ids)}",
            actor=actor,
            conn=conn,
        )
        conn.commit()
    finally:
        conn.close()


def get_all_users(role_filter: str | None = None):
    conn = get_db_connection()
    cur = conn.cursor()
    query = """
        SELECT
            u.id,
            u.username,
            u.role,
            u.full_name,
            u.student_id,
            u.is_active,
            u.must_change_password,
            u.created_at,
            u.last_login_at,
            GROUP_CONCAT(c.name, ', ') AS assigned_classes
        FROM users u
        LEFT JOIN teacher_classes tc ON tc.user_id = u.id
        LEFT JOIN classes c ON c.id = tc.class_id
    """
    params = []
    if role_filter:
        query += " WHERE u.role = ?"
        params.append(role_filter)
    query += " GROUP BY u.id ORDER BY CASE u.role WHEN 'super_admin' THEN 1 WHEN 'admin' THEN 2 ELSE 3 END, u.full_name"
    cur.execute(query, params)
    rows = cur.fetchall()
    conn.close()
    return rows


# ── RBAC Guards ───────────────────────────────────────────────────────────────

def require_role(actor: dict | None, allowed_roles: tuple[str, ...]) -> None:
    if actor is None:
        return
    if actor.get("role") not in allowed_roles:
        raise PermissionError(f"Role '{actor.get('role')}' is not authorized for this action.")


def can_access_class(actor: dict | None, class_id: int | None) -> bool:
    if actor is None or actor.get("role") == "super_admin":
        return True
    if actor.get("role") == "admin":
        return class_id is not None and int(class_id) in set(actor.get("assigned_class_ids") or [])
    return False


def _class_scope_clause(actor: dict | None, alias: str = "s") -> tuple[str, list]:
    if actor is None or actor.get("role") == "super_admin":
        return "", []
    if actor.get("role") == "admin":
        cids = list(actor.get("assigned_class_ids") or [])
        if not cids:
            return " AND 1 = 0", []
        placeholders = ",".join("?" for _ in cids)
        return f" AND {alias}.class_id IN ({placeholders})", cids
    if actor.get("role") == "user":
        sid = actor.get("student_id")
        if sid is None:
            return " AND 1 = 0", []
        return f" AND {alias}.id = ?", [int(sid)]
    return " AND 1 = 0", []


# ── Students ──────────────────────────────────────────────────────────────────

def add_student(grno, rollno, name, std, section, gender, phoneno, class_id, actor: dict | None = None) -> int:
    require_role(actor, ("super_admin", "admin"))
    if actor and not can_access_class(actor, class_id):
        raise PermissionError("You are not assigned to this class.")
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO students (grno, rollno, name, std, section, gender, phoneno, class_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (grno, rollno, name, std, section, gender, phoneno, class_id, _now_str()),
        )
        student_id = cur.lastrowid
        log_audit("STUDENT_ADDED", target=f"{name} (GR {grno})", actor=actor, conn=conn)
        conn.commit()
        return student_id
    finally:
        conn.close()


def add_student_with_login(
    grno,
    rollno,
    name,
    std,
    section,
    gender,
    phoneno,
    class_id,
    actor: dict | None = None,
    auto_create_login: bool = True,
) -> tuple[int, dict | None]:
    """Enroll a student and optionally auto-provision their read-only User login."""
    require_role(actor, ("super_admin", "admin"))
    if actor and not can_access_class(actor, class_id):
        raise PermissionError("You are not assigned to this class.")

    conn = get_db_connection()
    creds = None
    try:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO students (grno, rollno, name, std, section, gender, phoneno, class_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (int(grno), int(rollno), name.strip(), int(std), section.strip(), gender.strip().upper(), phoneno.strip(), class_id, _now_str()),
        )
        student_id = cur.lastrowid
        if auto_create_login:
            username = str(int(grno))
            temp_pw = generate_temp_password(8)
            pw_hash = hash_password(temp_pw)
            cur.execute(
                """
                INSERT INTO users (
                    username, password_hash, role, full_name, student_id, is_active, must_change_password, created_at
                )
                VALUES (?, ?, 'user', ?, ?, 1, 1, ?)
                """,
                (username, pw_hash, name.strip(), student_id, _now_str()),
            )
            creds = {"username": username, "temp_password": temp_pw}
        log_audit(
            "STUDENT_ADDED",
            target=f"{name.strip()} (GR {grno})",
            details=f"auto_login={auto_create_login}",
            actor=actor,
            conn=conn,
        )
        conn.commit()
        return student_id, creds
    finally:
        conn.close()


def provision_student_login(student_id: int, actor: dict | None = None) -> dict:
    """Create or reset a read-only User account for an existing student."""
    require_role(actor, ("super_admin", "admin"))
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, grno, name, class_id FROM students WHERE id = ?", (student_id,))
        student = cur.fetchone()
        if not student:
            raise ValueError("Student not found.")
        if actor and not can_access_class(actor, student["class_id"]):
            raise PermissionError("You are not assigned to this student's class.")

        username = str(student["grno"])
        temp_pw = generate_temp_password(8)
        pw_hash = hash_password(temp_pw)
        cur.execute("SELECT id FROM users WHERE student_id = ?", (student_id,))
        existing = cur.fetchone()
        if existing:
            cur.execute(
                "UPDATE users SET password_hash = ?, must_change_password = 1, is_active = 1 WHERE id = ?",
                (pw_hash, existing["id"]),
            )
        else:
            cur.execute(
                """
                INSERT INTO users (
                    username, password_hash, role, full_name, student_id, is_active, must_change_password, created_at
                )
                VALUES (?, ?, 'user', ?, ?, 1, 1, ?)
                """,
                (username, pw_hash, student["name"], student_id, _now_str()),
            )
        log_audit("STUDENT_LOGIN_PROVISIONED", target=username, actor=actor, conn=conn)
        conn.commit()
        return {"username": username, "temp_password": temp_pw}
    finally:
        conn.close()


def get_all_students(search_term=None, class_id=None, actor: dict | None = None):
    conn = get_db_connection()
    cur = conn.cursor()
    query = """
        SELECT id, grno, rollno, name, std, section, gender, phoneno, photo_path
        FROM students s
        WHERE 1 = 1
    """
    params: list = []
    scope_sql, scope_params = _class_scope_clause(actor, "s")
    query += scope_sql
    params.extend(scope_params)
    if class_id is not None:
        query += " AND s.class_id = ?"
        params.append(int(class_id))
    if search_term:
        s = f"%{search_term.lower()}%"
        query += " AND (LOWER(s.name) LIKE ? OR CAST(s.grno AS TEXT) LIKE ? OR CAST(s.rollno AS TEXT) LIKE ?)"
        params.extend([s, s, s])
    query += " ORDER BY s.name"
    cur.execute(query, params)
    students = cur.fetchall()
    conn.close()
    return students


def get_students_detailed(search_term=None, class_id=None, actor: dict | None = None):
    """Return students with class name, face-enrollment flag, and linked username."""
    conn = get_db_connection()
    cur = conn.cursor()
    query = """
        SELECT
            s.id,
            s.grno,
            s.rollno,
            s.name,
            s.std,
            s.section,
            s.gender,
            s.phoneno,
            s.photo_path,
            s.class_id,
            COALESCE(c.name, 'Unassigned') AS class_name,
            CASE WHEN fe.student_id IS NOT NULL THEN 1 ELSE 0 END AS has_face,
            u.username AS login_username
        FROM students s
        LEFT JOIN classes c ON c.id = s.class_id
        LEFT JOIN face_embeddings fe ON fe.student_id = s.id
        LEFT JOIN users u ON u.student_id = s.id
        WHERE 1 = 1
    """
    params: list = []
    scope_sql, scope_params = _class_scope_clause(actor, "s")
    query += scope_sql
    params.extend(scope_params)
    if class_id is not None:
        query += " AND s.class_id = ?"
        params.append(int(class_id))
    if search_term:
        s = f"%{search_term.lower()}%"
        query += " AND (LOWER(s.name) LIKE ? OR CAST(s.grno AS TEXT) LIKE ? OR CAST(s.rollno AS TEXT) LIKE ?)"
        params.extend([s, s, s])
    query += " ORDER BY s.name"
    cur.execute(query, params)
    rows = cur.fetchall()
    conn.close()
    return rows


def get_student_by_id(student_id: int):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM students WHERE id = ?", (student_id,))
    student = cur.fetchone()
    conn.close()
    return student


def get_student_by_name(name: str):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM students WHERE LOWER(name) = LOWER(?) LIMIT 1", ((name or "").strip(),))
    student = cur.fetchone()
    conn.close()
    return student


def update_student(student_id, grno, rollno, name, std, section, gender, phoneno, class_id, actor: dict | None = None) -> None:
    require_role(actor, ("super_admin", "admin"))
    if actor and not can_access_class(actor, class_id):
        raise PermissionError("You are not assigned to this class.")
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            UPDATE students
            SET grno = ?, rollno = ?, name = ?, std = ?, section = ?, gender = ?, phoneno = ?, class_id = ?
            WHERE id = ?
            """,
            (grno, rollno, name, std, section, gender, phoneno, class_id, student_id),
        )
        cur.execute(
            "UPDATE users SET full_name = ?, username = ? WHERE student_id = ?",
            (name, str(grno), student_id),
        )
        log_audit("STUDENT_UPDATED", target=f"{name} (id={student_id})", actor=actor, conn=conn)
        conn.commit()
    finally:
        conn.close()


def delete_student(student_id: int, actor: dict | None = None) -> None:
    require_role(actor, ("super_admin", "admin"))
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT name, class_id FROM students WHERE id = ?", (student_id,))
        row = cur.fetchone()
        if row and actor and not can_access_class(actor, row["class_id"]):
            raise PermissionError("You are not assigned to this student's class.")
        cur.execute("DELETE FROM attendance WHERE student_id = ?", (student_id,))
        cur.execute("DELETE FROM face_embeddings WHERE student_id = ?", (student_id,))
        cur.execute("DELETE FROM users WHERE student_id = ?", (student_id,))
        cur.execute("DELETE FROM students WHERE id = ?", (student_id,))
        if row:
            log_audit("STUDENT_DELETED", target=f"{row['name']} (id={student_id})", actor=actor, conn=conn)
        conn.commit()
    finally:
        conn.close()


def get_student_count(actor: dict | None = None) -> int:
    conn = get_db_connection()
    cur = conn.cursor()
    scope_sql, scope_params = _class_scope_clause(actor, "s")
    cur.execute(f"SELECT COUNT(*) FROM students s WHERE 1 = 1 {scope_sql}", scope_params)
    count = cur.fetchone()[0]
    conn.close()
    return count


# ── Face Embeddings ───────────────────────────────────────────────────────────

def save_face_embedding(
    student_id: int,
    embedding: np.ndarray,
    sample_count: int = 1,
    model_name: str = "arcface_mbf",
    photo_path: str | None = None,
) -> None:
    vec = np.asarray(embedding, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(vec))
    if norm > 0:
        vec = vec / norm
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO face_embeddings (student_id, model_name, embedding, sample_count, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(student_id) DO UPDATE SET
                model_name = excluded.model_name,
                embedding = excluded.embedding,
                sample_count = excluded.sample_count,
                updated_at = excluded.updated_at
            """,
            (int(student_id), model_name, sqlite3.Binary(vec.tobytes()), int(sample_count), _now_str()),
        )
        if photo_path is not None:
            cur.execute("UPDATE students SET photo_path = ? WHERE id = ?", (photo_path, int(student_id)))
        conn.commit()
    finally:
        conn.close()


def load_all_face_embeddings(actor: dict | None = None) -> list[dict]:
    conn = get_db_connection()
    cur = conn.cursor()
    scope_sql, scope_params = _class_scope_clause(actor, "s")
    cur.execute(
        f"""
        SELECT fe.student_id, s.name, s.grno, s.class_id, fe.model_name, fe.embedding
        FROM face_embeddings fe
        JOIN students s ON s.id = fe.student_id
        WHERE 1 = 1 {scope_sql}
        ORDER BY s.id
        """,
        scope_params,
    )
    items = []
    for row in cur.fetchall():
        vec = np.frombuffer(row["embedding"], dtype=np.float32).copy()
        items.append(
            {
                "student_id": int(row["student_id"]),
                "name": row["name"],
                "grno": row["grno"],
                "class_id": row["class_id"],
                "model_name": row["model_name"],
                "embedding": vec,
            }
        )
    conn.close()
    return items


def delete_face_embedding(student_id: int) -> None:
    conn = get_db_connection()
    try:
        conn.execute("DELETE FROM face_embeddings WHERE student_id = ?", (int(student_id),))
        conn.commit()
    finally:
        conn.close()


def has_face_embedding(student_id: int) -> bool:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM face_embeddings WHERE student_id = ? LIMIT 1", (int(student_id),))
    ok = cur.fetchone() is not None
    conn.close()
    return ok


# ── Attendance ────────────────────────────────────────────────────────────────

def mark_attendance(
    student_id: int,
    date: str,
    time: str,
    status: str = "P",
    marked_by_user_id: int | None = None,
    terminal_id: str | None = None,
    campus_verified: bool = False,
    liveness_score: float | None = None,
    verification_method: str = "manual",
    actor: dict | None = None,
) -> bool:
    """Insert attendance for (student_id, date). Returns False if already marked."""
    require_role(actor, ("super_admin", "admin"))
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        if actor and actor.get("role") == "admin":
            cur.execute("SELECT class_id FROM students WHERE id = ?", (student_id,))
            st = cur.fetchone()
            if not st or not can_access_class(actor, st["class_id"]):
                raise PermissionError("You are not assigned to this student's class.")

        if marked_by_user_id is None and actor is not None:
            marked_by_user_id = actor.get("id")

        cur.execute(
            """
            INSERT OR IGNORE INTO attendance (
                student_id, date, time, status, marked_by_user_id, terminal_id,
                campus_verified, liveness_score, verification_method
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(student_id),
                date,
                time,
                status,
                marked_by_user_id,
                terminal_id,
                1 if campus_verified else 0,
                liveness_score,
                verification_method,
            ),
        )
        inserted = cur.rowcount > 0
        if inserted:
            log_audit(
                "ATTENDANCE_MARKED",
                target=f"student_id={student_id}",
                details=f"date={date}, status={status}, method={verification_method}",
                actor=actor,
                terminal_id=terminal_id,
                campus_verified=campus_verified,
                conn=conn,
            )
        conn.commit()
        return inserted
    finally:
        conn.close()


def check_attendance_exists(student_id: int, date: str) -> bool:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM attendance WHERE student_id = ? AND date = ?", (student_id, date))
    row = cur.fetchone()
    conn.close()
    return row is not None


def get_attendance_count_today(actor: dict | None = None) -> int:
    conn = get_db_connection()
    cur = conn.cursor()
    today = str(datetime.date.today())
    scope_sql, scope_params = _class_scope_clause(actor, "s")
    cur.execute(
        f"""
        SELECT COUNT(DISTINCT a.student_id)
        FROM attendance a
        JOIN students s ON s.id = a.student_id
        WHERE a.date = ? AND a.status = 'P' {scope_sql}
        """,
        [today, *scope_params],
    )
    count = cur.fetchone()[0]
    conn.close()
    return count


def get_total_attendance_today(actor: dict | None = None) -> int:
    conn = get_db_connection()
    cur = conn.cursor()
    today = str(datetime.date.today())
    scope_sql, scope_params = _class_scope_clause(actor, "s")
    cur.execute(
        f"""
        SELECT COUNT(*)
        FROM attendance a
        JOIN students s ON s.id = a.student_id
        WHERE a.date = ? {scope_sql}
        """,
        [today, *scope_params],
    )
    count = cur.fetchone()[0]
    conn.close()
    return count


def get_attendance_trend_detailed(ndays: int = 7, actor: dict | None = None):
    conn = get_db_connection()
    cur = conn.cursor()
    today = datetime.date.today()
    date_range = [today - datetime.timedelta(days=ndays - 1 - i) for i in range(ndays)]
    start_date, end_date = str(date_range[0]), str(date_range[-1])

    scope_sql, scope_params = _class_scope_clause(actor, "s")
    cur.execute(
        f"""
        SELECT a.date, COUNT(DISTINCT a.student_id)
        FROM attendance a
        JOIN students s ON s.id = a.student_id
        WHERE a.date BETWEEN ? AND ? AND a.status = 'P' {scope_sql}
        GROUP BY a.date
        """,
        [start_date, end_date, *scope_params],
    )
    counts_by_date = dict(cur.fetchall())
    conn.close()

    iso_dates = [str(d) for d in date_range]
    display_dates = [d.strftime("%m/%d") for d in date_range]
    counts = [counts_by_date.get(str(d), 0) for d in date_range]
    return iso_dates, display_dates, counts


def get_attendance_last_n_days(ndays: int = 7, actor: dict | None = None):
    _, display_dates, counts = get_attendance_trend_detailed(ndays=ndays, actor=actor)
    return display_dates, counts


def get_attendance_trend_by_name(name: str, ndays: int = 7):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT id FROM students WHERE LOWER(name) = LOWER(?) LIMIT 1", ((name or "").strip(),))
    row = cur.fetchone()
    if not row:
        conn.close()
        return [], []
    student_id = row[0]

    today = datetime.date.today()
    date_range = [today - datetime.timedelta(days=ndays - 1 - i) for i in range(ndays)]
    start_date, end_date = str(date_range[0]), str(date_range[-1])

    cur.execute(
        "SELECT date, COUNT(*) FROM attendance "
        "WHERE student_id = ? AND date BETWEEN ? AND ? AND status = 'P' GROUP BY date",
        (student_id, start_date, end_date),
    )
    counts_by_date = dict(cur.fetchall())
    conn.close()

    dates = [d.strftime("%m/%d") for d in date_range]
    counts = [counts_by_date.get(str(d), 0) for d in date_range]
    return dates, counts


def get_recent_attendance(limit: int = 5, actor: dict | None = None):
    conn = get_db_connection()
    cur = conn.cursor()
    scope_sql, scope_params = _class_scope_clause(actor, "s")
    cur.execute(
        f"""
        SELECT s.name, a.date, a.time, a.status
        FROM attendance a
        JOIN students s ON a.student_id = s.id
        WHERE 1 = 1 {scope_sql}
        ORDER BY a.date DESC, a.time DESC
        LIMIT ?
        """,
        [*scope_params, limit],
    )
    records = cur.fetchall()
    conn.close()
    return records


def get_attendance_reports(
    from_date: str,
    to_date: str,
    name_filter: str | None = None,
    class_id: int | None = None,
    actor: dict | None = None,
):
    conn = get_db_connection()
    cur = conn.cursor()
    query = """
        SELECT
            s.name,
            s.grno,
            s.rollno,
            s.std || '-' || s.section,
            a.date,
            a.time,
            a.status
        FROM attendance a
        JOIN students s ON a.student_id = s.id
        WHERE a.date BETWEEN ? AND ?
    """
    params: list = [from_date, to_date]
    scope_sql, scope_params = _class_scope_clause(actor, "s")
    query += scope_sql
    params.extend(scope_params)
    if class_id is not None:
        query += " AND s.class_id = ?"
        params.append(int(class_id))
    if name_filter:
        query += " AND LOWER(s.name) LIKE ?"
        params.append(f"%{name_filter.lower()}%")
    query += " ORDER BY a.date DESC, a.time DESC"
    cur.execute(query, params)
    records = cur.fetchall()
    conn.close()
    return records


def get_student_attendance_summary(student_id: int, days: int | None = None) -> dict:
    """Compute student attendance % over active recorded class days (not raw calendar days)."""
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT s.*, COALESCE(c.name, 'Unassigned') AS class_name,
               CASE WHEN fe.student_id IS NOT NULL THEN 1 ELSE 0 END AS has_face
        FROM students s
        LEFT JOIN classes c ON c.id = s.class_id
        LEFT JOIN face_embeddings fe ON fe.student_id = s.id
        WHERE s.id = ?
        """,
        (student_id,),
    )
    student = cur.fetchone()
    if not student:
        conn.close()
        raise ValueError("Student not found.")

    date_filter = ""
    params: list = [student_id]
    class_session_params: list = [student["class_id"]]
    if days is not None:
        end_d = datetime.date.today()
        start_d = end_d - datetime.timedelta(days=days)
        date_filter = " AND date BETWEEN ? AND ?"
        params.extend([str(start_d), str(end_d)])
        class_session_params.extend([str(start_d), str(end_d)])

    cur.execute(
        f"""
        SELECT date, time, status, campus_verified, liveness_score, verification_method
        FROM attendance
        WHERE student_id = ? {date_filter}
        ORDER BY date DESC, time DESC
        """,
        params,
    )
    logs = cur.fetchall()

    # Count distinct dates where attendance was taken for this student's class.
    cur.execute(
        f"""
        SELECT COUNT(DISTINCT a.date)
        FROM attendance a
        JOIN students s ON s.id = a.student_id
        WHERE s.class_id = ? {date_filter.replace('date', 'a.date')}
        """,
        class_session_params,
    )
    total_class_days = int(cur.fetchone()[0])
    present_days = sum(1 for r in logs if r["status"] == "P")
    denominator = max(total_class_days, len(logs))
    percentage = (present_days / denominator * 100.0) if denominator > 0 else 0.0
    conn.close()
    return {
        "student": dict(student),
        "present_days": present_days,
        "total_days": denominator,
        "percentage": round(percentage, 2),
        "logs": [dict(r) for r in logs],
    }


# ── Classes ───────────────────────────────────────────────────────────────────

def get_all_classes(actor: dict | None = None):
    conn = get_db_connection()
    cur = conn.cursor()
    if actor and actor.get("role") == "admin":
        cids = list(actor.get("assigned_class_ids") or [])
        if not cids:
            conn.close()
            return []
        placeholders = ",".join("?" for _ in cids)
        cur.execute(f"SELECT id, name FROM classes WHERE id IN ({placeholders}) ORDER BY name", cids)
    elif actor and actor.get("role") == "user":
        cur.execute(
            """
            SELECT c.id, c.name FROM classes c
            JOIN students s ON s.class_id = c.id
            WHERE s.id = ?
            """,
            (actor.get("student_id"),),
        )
    else:
        cur.execute("SELECT id, name FROM classes ORDER BY name")
    rows = cur.fetchall()
    conn.close()
    return rows


def get_classes_detailed(actor: dict | None = None):
    conn = get_db_connection()
    cur = conn.cursor()
    where = ""
    params: list = []
    if actor and actor.get("role") == "admin":
        cids = list(actor.get("assigned_class_ids") or [])
        if not cids:
            conn.close()
            return []
        placeholders = ",".join("?" for _ in cids)
        where = f"WHERE c.id IN ({placeholders})"
        params.extend(cids)
    elif actor and actor.get("role") == "user":
        conn.close()
        return []
    cur.execute(
        f"""
        SELECT c.id, c.name, c.description, c.created_at, COUNT(s.id) AS student_count
        FROM classes c
        LEFT JOIN students s ON s.class_id = c.id
        {where}
        GROUP BY c.id ORDER BY c.name
        """,
        params,
    )
    rows = cur.fetchall()
    conn.close()
    return rows


def add_class(name: str, description: str, actor: dict | None = None) -> int:
    require_role(actor, ("super_admin",))
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO classes (name, description, created_at) VALUES (?, ?, ?)",
            (name.strip(), (description or "").strip(), _now_str()),
        )
        cid = cur.lastrowid
        log_audit("CLASS_CREATED", target=name.strip(), actor=actor, conn=conn)
        conn.commit()
        return cid
    finally:
        conn.close()


def delete_class(class_id: int, actor: dict | None = None) -> None:
    require_role(actor, ("super_admin",))
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM students WHERE class_id = ?", (class_id,))
        if cur.fetchone()[0] > 0:
            raise ValueError("Move or delete students before deleting this class.")
        cur.execute("SELECT name FROM classes WHERE id = ?", (class_id,))
        row = cur.fetchone()
        cur.execute("DELETE FROM classes WHERE id = ?", (class_id,))
        if row:
            log_audit("CLASS_DELETED", target=row["name"], actor=actor, conn=conn)
        conn.commit()
    finally:
        conn.close()


def get_class_student_count(class_id: int) -> int:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM students WHERE class_id = ?", (class_id,))
    count = cur.fetchone()[0]
    conn.close()
    return count


def get_class_id_by_name(class_name: str):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT id FROM classes WHERE LOWER(name) = LOWER(?)", ((class_name or "").strip(),))
    row = cur.fetchone()
    conn.close()
    return row[0] if row else None


# ── Pre-Enroll Roster Import (Option 2) ───────────────────────────────────────

def _normalize_gender(raw: str) -> str:
    val = (raw or "").strip().upper()
    if val in ("M", "MALE"):
        return "M"
    if val in ("F", "FEMALE"):
        return "F"
    if val in ("O", "OTHER"):
        return "O"
    raise ValueError(f"Invalid gender '{raw}' (use M/F)")


def _resolve_import_class_id(cur: sqlite3.Cursor, row: dict, default_class_id: int | None) -> int:
    class_name = (row.get("class") or row.get("class_name") or "").strip()
    if class_name:
        cur.execute("SELECT id FROM classes WHERE LOWER(name) = LOWER(?)", (class_name,))
        found = cur.fetchone()
        if found:
            return int(found[0])
    std = str(row.get("std", "")).strip()
    sec = str(row.get("section", "")).strip()
    if std and sec:
        candidate = f"Class {std} - {sec}"
        cur.execute("SELECT id FROM classes WHERE LOWER(name) = LOWER(?)", (candidate,))
        found = cur.fetchone()
        if found:
            return int(found[0])
    if default_class_id is not None:
        return int(default_class_id)
    cur.execute("SELECT id FROM classes ORDER BY id LIMIT 1")
    first = cur.fetchone()
    if not first:
        raise ValueError("No classes exist in the database.")
    return int(first[0])


def bulk_import_students(
    students_data,
    default_class_id: int | None = None,
    auto_create_login: bool = True,
    actor: dict | None = None,
) -> dict:
    """Pre-enroll student roster from CSV rows without faking face embeddings."""
    require_role(actor, ("super_admin", "admin"))
    conn = get_db_connection()
    imported = 0
    errors: list[str] = []
    credentials: list[dict] = []
    try:
        cur = conn.cursor()
        for idx, raw_row in enumerate(students_data, start=1):
            row = {str(k).strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in raw_row.items() if k}
            try:
                grno = int(row["grno"])
                rollno = int(row["rollno"])
                name = str(row["name"]).strip()
                if not name:
                    raise ValueError("Name is empty")
                std = int(row["std"])
                section = str(row["section"]).strip()
                gender = _normalize_gender(str(row.get("gender", "")))
                phoneno = str(row.get("phoneno", "")).strip()
                cid = _resolve_import_class_id(cur, row, default_class_id)
                if actor and not can_access_class(actor, cid):
                    raise PermissionError(f"Not assigned to class_id={cid}")

                cur.execute(
                    """
                    INSERT INTO students (grno, rollno, name, std, section, gender, phoneno, class_id, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (grno, rollno, name, std, section, gender, phoneno, cid, _now_str()),
                )
                sid = cur.lastrowid
                if auto_create_login:
                    username = str(grno)
                    temp_pw = generate_temp_password(8)
                    cur.execute(
                        """
                        INSERT INTO users (
                            username, password_hash, role, full_name, student_id, is_active, must_change_password, created_at
                        )
                        VALUES (?, ?, 'user', ?, ?, 1, 1, ?)
                        """,
                        (username, hash_password(temp_pw), name, sid, _now_str()),
                    )
                    credentials.append({"grno": grno, "name": name, "username": username, "temp_password": temp_pw})
                imported += 1
            except Exception as ex:
                errors.append(f"Row {idx}: {ex}")
        if imported > 0:
            log_audit(
                "ROSTER_IMPORTED",
                target=f"{imported} students",
                details=f"skipped={len(errors)}",
                actor=actor,
                conn=conn,
            )
        conn.commit()
    finally:
        conn.close()
    return {"imported": imported, "skipped": len(errors), "errors": errors, "credentials": credentials}


# ── Settings & Campus Terminals ───────────────────────────────────────────────

def get_setting(key: str, default: str | None = None) -> str | None:
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT value FROM settings WHERE key = ?", (key,))
    row = cur.fetchone()
    conn.close()
    if row is not None and row[0] is not None:
        return row[0]
    return DEFAULT_SETTINGS.get(key, default)


def get_all_settings() -> dict[str, str]:
    merged = dict(DEFAULT_SETTINGS)
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT key, value FROM settings")
    for k, v in cur.fetchall():
        if v is not None:
            merged[k] = v
    conn.close()
    return merged


def set_setting(key: str, value: str, actor: dict | None = None) -> None:
    require_role(actor, ("super_admin",))
    conn = get_db_connection()
    try:
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, str(value)))
        log_audit("SETTING_UPDATED", target=key, details=f"value={value}", actor=actor, conn=conn)
        conn.commit()
    finally:
        conn.close()


def set_settings_bulk(updates: dict[str, str], actor: dict | None = None) -> None:
    require_role(actor, ("super_admin",))
    conn = get_db_connection()
    try:
        for k, v in updates.items():
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (k, str(v)))
        log_audit("SETTINGS_BULK_UPDATED", target=",".join(sorted(updates.keys())), actor=actor, conn=conn)
        conn.commit()
    finally:
        conn.close()


def register_terminal(
    terminal_id: str,
    label: str,
    is_authorized: bool = True,
    actor: dict | None = None,
) -> None:
    require_role(actor, ("super_admin",))
    conn = get_db_connection()
    try:
        actor_id = actor.get("id") if actor else None
        now = _now_str()
        conn.execute(
            """
            INSERT INTO terminals (terminal_id, label, is_authorized, registered_by, created_at, last_seen_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(terminal_id) DO UPDATE SET
                label = excluded.label,
                is_authorized = excluded.is_authorized,
                last_seen_at = excluded.last_seen_at
            """,
            (terminal_id.strip(), label.strip(), 1 if is_authorized else 0, actor_id, now, now),
        )
        log_audit(
            "TERMINAL_REGISTERED",
            target=terminal_id.strip(),
            details=f"label={label.strip()}, authorized={is_authorized}",
            actor=actor,
            terminal_id=terminal_id.strip(),
            conn=conn,
        )
        conn.commit()
    finally:
        conn.close()


def get_terminal(terminal_id: str):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM terminals WHERE terminal_id = ?", (terminal_id,))
    row = cur.fetchone()
    conn.close()
    return row


def get_all_terminals():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM terminals ORDER BY created_at DESC")
    rows = cur.fetchall()
    conn.close()
    return rows


def set_terminal_authorized(terminal_id: str, is_authorized: bool, actor: dict | None = None) -> None:
    require_role(actor, ("super_admin",))
    conn = get_db_connection()
    try:
        conn.execute(
            "UPDATE terminals SET is_authorized = ? WHERE terminal_id = ?",
            (1 if is_authorized else 0, terminal_id),
        )
        log_audit(
            "TERMINAL_STATUS_UPDATED",
            target=terminal_id,
            details=f"authorized={is_authorized}",
            actor=actor,
            terminal_id=terminal_id,
            conn=conn,
        )
        conn.commit()
    finally:
        conn.close()


def clear_demo_data(keep_classes: bool = True) -> dict:
    """Back up DB and remove fake/demo student, attendance, and face records."""
    bak = backup_database(f"{DB_PATH}.pre_clean_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.bak")
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM attendance")
        cur.execute("DELETE FROM face_embeddings")
        cur.execute("DELETE FROM users WHERE role = 'user'")
        cur.execute("DELETE FROM students")
        if not keep_classes:
            cur.execute("DELETE FROM teacher_classes")
            cur.execute("DELETE FROM classes")
            cur.execute(
                "INSERT INTO classes (name, description, created_at) VALUES (?, ?, ?)",
                ("Default Class", "Default class for students", _now_str()),
            )
        conn.commit()
    finally:
        conn.close()
    return {"backup_path": bak}
