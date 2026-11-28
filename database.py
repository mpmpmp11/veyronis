"""PostgreSQL database for VEYRONIS — Production Ready with Connection Pooling."""
import contextlib
import secrets
import string
from datetime import datetime
from typing import List, Dict, Any, Optional

import psycopg2
from psycopg2 import pool
from psycopg2.extras import RealDictCursor

from settings import Config

# Global connection pool
connection_pool = None


def generate_display_id() -> str:
    """Generate a unique display ID like VY-A1B2C3"""
    chars = string.ascii_uppercase + string.digits
    # Exclude confusing chars: 0, O, I, 1
    safe_chars = ''.join(c for c in chars if c not in '0OI1')
    return "VY-" + ''.join(secrets.choice(safe_chars) for _ in range(6))


# ─── For FastAPI dependencies (plain generator) ───
def get_db():
    """FastAPI dependency – yields a live connection from the pool."""
    conn = _get_healthy_conn()
    try:
        yield conn
    except (psycopg2.OperationalError, psycopg2.InterfaceError):
        try:
            connection_pool.putconn(conn, close=True)
        except Exception:
            pass
        raise
    except Exception:
        try:
            connection_pool.putconn(conn)
        except Exception:
            pass
        raise
    else:
        try:
            connection_pool.putconn(conn)
        except Exception:
            try:
                connection_pool.putconn(conn, close=True)
            except Exception:
                pass


# ─── For internal use inside database.py (context manager) ───
def _is_connection_alive(conn) -> bool:
    """Verify a pool connection is still usable."""
    try:
        if conn.closed:
            return False
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
        return True
    except Exception:
        return False


def _get_healthy_conn():
    """Get a live connection from the pool, discarding dead ones."""
    global connection_pool
    if connection_pool is None:
        init_db()

    for attempt in range(3):
        try:
            conn = connection_pool.getconn()
        except Exception as e:
            print(f"[DB] getconn failed (attempt {attempt+1}/3): {e}")
            continue

        if _is_connection_alive(conn):
            return conn

        # Dead connection — discard and retry
        print(f"[DB] Discarding stale connection (attempt {attempt+1}/3)")
        try:
            connection_pool.putconn(conn, close=True)
        except Exception:
            pass

    raise psycopg2.OperationalError("Could not acquire healthy DB connection after 3 attempts")


@contextlib.contextmanager
def db_connection():
    """Context manager for internal database functions."""
    conn = _get_healthy_conn()
    try:
        yield conn
    except (psycopg2.OperationalError, psycopg2.InterfaceError):
        try:
            connection_pool.putconn(conn, close=True)
        except Exception:
            pass
        raise
    except Exception:
        try:
            connection_pool.putconn(conn)
        except Exception:
            pass
        raise
    else:
        try:
            connection_pool.putconn(conn)
        except Exception:
            try:
                connection_pool.putconn(conn, close=True)
            except Exception:
                pass


def init_db():
    """Initialize connection pool and create tables (no `with get_db()`)."""
    global connection_pool

    if connection_pool is None:
        # Append TCP keepalives so Neon doesn't drop idle connections
        _dsn = Config.DATABASE_URL
        _ka = "keepalives=1&keepalives_idle=30&keepalives_interval=10&keepalives_count=5"
        if "?" in _dsn:
            _dsn = _dsn + "&" + _ka
        else:
            _dsn = _dsn + "?" + _ka

        connection_pool = psycopg2.pool.ThreadedConnectionPool(
            minconn=2,
            maxconn=10,
            dsn=_dsn,
            cursor_factory=RealDictCursor
        )

    # ─── Manually get connection ───
    conn = connection_pool.getconn()
    try:
        with conn.cursor() as cur:
            # Users table
            cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id SERIAL PRIMARY KEY,
                    email TEXT UNIQUE NOT NULL,
                    hashed_password TEXT,
                    full_name TEXT,
                    google_id TEXT,
                    avatar_url TEXT,
                    is_pro BOOLEAN DEFAULT FALSE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    verification_token TEXT,
                    verification_token_expires TIMESTAMP,
                    is_verified BOOLEAN DEFAULT FALSE,
                    reset_token TEXT,
                    reset_token_expires TIMESTAMP,
                    is_banned BOOLEAN DEFAULT FALSE,
                    ban_reason TEXT,
                    banned_at TIMESTAMP,
                    banned_until TIMESTAMP,
                    lemon_squeezy_customer_id TEXT,
                    lemon_squeezy_subscription_id TEXT,
                    google_play_purchase_token TEXT,
                    subscription_provider TEXT,
                    subscription_status TEXT DEFAULT 'inactive',
                    subscription_ends_at TIMESTAMP
                )
            """)

            # ─── MIGRATION: Add display_id if missing ───
            cur.execute("""
                SELECT column_name 
                FROM information_schema.columns 
                WHERE table_name='users' AND column_name='display_id'
            """)
            if not cur.fetchone():
                print("[VEYRONIS] Adding display_id column to users table...")
                cur.execute("ALTER TABLE users ADD COLUMN display_id TEXT UNIQUE")
                cur.execute("""
                    UPDATE users 
                    SET display_id = 'VY-' || substr(md5(random()::text), 1, 6)
                    WHERE display_id IS NULL
                """)
                print("[VEYRONIS] display_id column added and populated.")


        

            # Conversations table
            cur.execute("""
                CREATE TABLE IF NOT EXISTS conversations (
                    id SERIAL PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    title TEXT DEFAULT 'New Chat',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    is_archived BOOLEAN DEFAULT FALSE
                )
            """)

                        # ─── MIGRATION: Add external_id column if missing ───
            cur.execute("""
                SELECT column_name
                FROM information_schema.columns
                WHERE table_name='messages' AND column_name='external_id'
            """)
            if not cur.fetchone():
                print("[VEYRONIS] Adding external_id column to messages table...")
                cur.execute("ALTER TABLE messages ADD COLUMN external_id TEXT")
                print("[VEYRONIS] external_id column added.")

            # Attachments table
            cur.execute("""
                CREATE TABLE IF NOT EXISTS attachments (
                    id SERIAL PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    conversation_id INTEGER,
                    filename TEXT NOT NULL,
                    cloudinary_url TEXT,
                    file_type TEXT,
                    size INTEGER,
                    mime_type TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Usage logs table
            cur.execute("""
                CREATE TABLE IF NOT EXISTS usage_logs (
                    id SERIAL PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    date TEXT NOT NULL,
                    count INTEGER DEFAULT 0,
                    UNIQUE(user_id, date)
                )
            """)
            
                        # Upload logs table
            cur.execute("""
                CREATE TABLE IF NOT EXISTS upload_logs (
                    id SERIAL PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    date TEXT NOT NULL,
                    image_count INTEGER DEFAULT 0,
                    doc_count INTEGER DEFAULT 0,
                    UNIQUE(user_id, date)
                )
            """)


            # Tutor Mode Tables
            cur.execute("""
                CREATE TABLE IF NOT EXISTS tutor_sessions (
                    id SERIAL PRIMARY KEY,
                    user_id TEXT REFERENCES users(email) ON DELETE CASCADE,
                    subject TEXT NOT NULL,
                    goal TEXT,
                    level TEXT,
                    state TEXT DEFAULT 'calibrate',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    last_active TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            
            cur.execute("""
                CREATE TABLE IF NOT EXISTS tutor_messages (
                    id BIGSERIAL PRIMARY KEY,
                    session_id INT REFERENCES tutor_sessions(id) ON DELETE CASCADE,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    message_type TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            cur.execute("""
                CREATE TABLE IF NOT EXISTS student_concepts (
                    user_id TEXT REFERENCES users(email) ON DELETE CASCADE,
                    concept TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    mastery NUMERIC(3, 2) DEFAULT 0.00,
                    last_practiced TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (user_id, subject, concept)
                )
            """)

            # Usage Events (Cost Tracking)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS usage_events (
                    id BIGSERIAL PRIMARY KEY,
                    user_id TEXT REFERENCES users(email) ON DELETE CASCADE,
                    provider TEXT NOT NULL,
                    task_type TEXT NOT NULL,
                    tokens_in INT DEFAULT 0,
                    tokens_out INT DEFAULT 0,
                    cost_cents NUMERIC(10, 4),
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            

            # Message Feedback table
            cur.execute("""
                CREATE TABLE IF NOT EXISTS message_feedback (
                    id SERIAL PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    message_id BIGINT NOT NULL,
                    is_helpful BOOLEAN NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(user_id, message_id)
                )
            """)

            # General Feedback table
            cur.execute("""
                CREATE TABLE IF NOT EXISTS general_feedback (
                    id SERIAL PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    message TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            
            # Rooms (Classrooms) Tables
            cur.execute("""
                CREATE TABLE IF NOT EXISTS rooms (
                    id SERIAL PRIMARY KEY,
                    user_id TEXT REFERENCES users(email) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    goal TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            
            cur.execute("""
                CREATE TABLE IF NOT EXISTS room_messages (
                    id BIGSERIAL PRIMARY KEY,
                    room_id INT REFERENCES rooms(id) ON DELETE CASCADE,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            
            # Simulation logs table
            cur.execute("""
                CREATE TABLE IF NOT EXISTS simulation_logs (
                    id SERIAL PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    sim_date TEXT NOT NULL,
                    count INTEGER DEFAULT 0,
                    UNIQUE(user_id, sim_date)
                )
            """)

            # Reports table
            cur.execute("""
                CREATE TABLE IF NOT EXISTS reports (
                    id SERIAL PRIMARY KEY,
                    reporter_user_id TEXT NOT NULL,
                    reported_message_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT DEFAULT 'pending',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    reviewed_by TEXT,
                    reviewed_at TIMESTAMP,
                    review_notes TEXT
                )
            """)

            # Admin actions table
            cur.execute("""
                CREATE TABLE IF NOT EXISTS admin_actions (
                    id SERIAL PRIMARY KEY,
                    admin_user_id TEXT NOT NULL,
                    target_user_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    reason TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    expires_at TIMESTAMP
                )
            """)

            # Indexes
            cur.execute("CREATE INDEX IF NOT EXISTS idx_messages_user_id ON messages(user_id)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_messages_conversation_id ON messages(conversation_id)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_conversations_user_id ON conversations(user_id)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_users_email ON users(email)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_users_display_id ON users(display_id)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_usage_logs_user_date ON usage_logs(user_id, date)")

                        # ─── MIGRATION: Add full_name if missing ───
            cur.execute("""
                SELECT column_name 
                FROM information_schema.columns 
                WHERE table_name='users' AND column_name='full_name'
            """)
            if not cur.fetchone():
                print("[VEYRONIS] Adding full_name column to users table...")
                cur.execute("ALTER TABLE users ADD COLUMN full_name TEXT")

        conn.commit()
    finally:
        connection_pool.putconn(conn)


def row_to_dict(row):
    return dict(row) if row else None


# ─── MESSAGES ───

def save_message(user_id: str, role: str, content: str, conversation_id: Optional[int] = None, image_data: Optional[str] = None, external_id: Optional[str] = None) -> int:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO messages (user_id, role, content, conversation_id, image_data, external_id) VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
                (user_id, role, content, conversation_id, image_data, external_id)
            )
            new_id = cur.fetchone()["id"]
            if conversation_id:
                cur.execute("UPDATE conversations SET updated_at = CURRENT_TIMESTAMP WHERE id = %s", (conversation_id,))
        conn.commit()
    return new_id

def get_history(user_id: str, limit: int = 50, conversation_id: Optional[int] = None) -> List[Dict[str, Any]]:
    with db_connection() as conn:
        with conn.cursor() as cur:
            if conversation_id:
                cur.execute(
                    "SELECT id, role, content, created_at, image_data FROM messages WHERE user_id = %s AND conversation_id = %s ORDER BY id DESC LIMIT %s",
                    (user_id, conversation_id, limit)
                )
            else:
                cur.execute(
                    "SELECT id, role, content, created_at, image_data FROM messages WHERE user_id = %s AND conversation_id IS NULL ORDER BY id DESC LIMIT %s",
                    (user_id, limit)
                )
            rows = cur.fetchall()
    return [{"id": r["id"], "role": r["role"], "content": r["content"], "time": r["created_at"], "image_data": r["image_data"]} for r in reversed(rows)]


def clear_history(user_id: str, conversation_id: Optional[int] = None):
    with db_connection() as conn:
        with conn.cursor() as cur:
            if conversation_id:
                cur.execute("DELETE FROM messages WHERE user_id = %s AND conversation_id = %s", (user_id, conversation_id))
            else:
                cur.execute("DELETE FROM messages WHERE user_id = %s AND conversation_id IS NULL", (user_id,))
        conn.commit()


# ─── CONVERSATIONS ───

def create_conversation(user_id: str, title: str = "New Chat") -> int:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO conversations (user_id, title) VALUES (%s, %s) RETURNING id", (user_id, title))
            cid = cur.fetchone()["id"]
        conn.commit()
    return cid


def get_conversations(user_id: str, include_archived: bool = False) -> List[Dict[str, Any]]:
    with db_connection() as conn:
        with conn.cursor() as cur:
            if include_archived:
                cur.execute(
                    "SELECT id, title, created_at, updated_at, is_archived FROM conversations WHERE user_id = %s ORDER BY updated_at DESC",
                    (user_id,)
                )
            else:
                cur.execute(
                    "SELECT id, title, created_at, updated_at, is_archived FROM conversations WHERE user_id = %s AND is_archived = FALSE ORDER BY updated_at DESC",
                    (user_id,)
                )
            rows = cur.fetchall()
    return [{"id": r["id"], "title": r["title"], "created_at": r["created_at"], "updated_at": r["updated_at"], "is_archived": bool(r["is_archived"])} for r in rows]


def get_archived_conversations(user_id: str) -> List[Dict[str, Any]]:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, title, created_at, updated_at, is_archived FROM conversations WHERE user_id = %s AND is_archived = TRUE ORDER BY updated_at DESC",
                (user_id,)
            )
            rows = cur.fetchall()
    return [{"id": r["id"], "title": r["title"], "created_at": r["created_at"], "updated_at": r["updated_at"], "is_archived": bool(r["is_archived"])} for r in rows]


def rename_conversation(conversation_id: int, title: str) -> bool:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE conversations SET title = %s WHERE id = %s", (title, conversation_id))
            changed = cur.rowcount > 0
        conn.commit()
    return changed


def archive_conversation(conversation_id: int, user_id: str) -> bool:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE conversations SET is_archived = TRUE WHERE id = %s AND user_id = %s",
                (conversation_id, user_id)
            )
            changed = cur.rowcount > 0
        conn.commit()
    return changed


def unarchive_conversation(conversation_id: int, user_id: str) -> bool:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE conversations SET is_archived = FALSE WHERE id = %s AND user_id = %s",
                (conversation_id, user_id)
            )
            changed = cur.rowcount > 0
        conn.commit()
    return changed


def delete_conversation(conversation_id: int):
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM messages WHERE conversation_id = %s", (conversation_id,))
            cur.execute("DELETE FROM conversations WHERE id = %s", (conversation_id,))
        conn.commit()


# ─── ATTACHMENTS ───

def save_attachment(user_id: str, conversation_id: int, filename: str, cloudinary_url: str = None,
                    file_type: str = None, size: int = None, mime_type: str = None) -> int:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO attachments (user_id, conversation_id, filename, cloudinary_url, file_type, size, mime_type)
                VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id
            """, (user_id, conversation_id, filename, cloudinary_url, file_type, size, mime_type))
            aid = cur.fetchone()["id"]
        conn.commit()
    return aid


def get_attachments(user_id: str, conversation_id: int) -> List[Dict[str, Any]]:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, filename, cloudinary_url, file_type, size, mime_type, created_at FROM attachments "
                "WHERE user_id = %s AND conversation_id = %s ORDER BY created_at DESC",
                (user_id, conversation_id)
            )
            rows = cur.fetchall()
            print(f"[DB] get_attachments: user={user_id}, conv={conversation_id}, count={len(rows)}")
    return [dict(r) for r in rows]


def delete_attachment(attachment_id: int, user_id: str) -> bool:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM attachments WHERE id = %s AND user_id = %s", (attachment_id, user_id))
            deleted = cur.rowcount > 0
        conn.commit()
    return deleted


# ─── USERS ───

def create_user(email: str, hashed_password: str = None, google_id: str = None, avatar_url: str = None, full_name: str = None) -> int:
    with db_connection() as conn:
        with conn.cursor() as cur:
            if google_id:
                existing = cur.execute("SELECT id FROM users WHERE google_id = %s", (google_id,)).fetchone()
                if existing:
                    return existing["id"]

                existing = cur.execute("SELECT id FROM users WHERE email = %s", (email,)).fetchone()
                if existing:
                    cur.execute(
                        "UPDATE users SET google_id = %s, avatar_url = %s, full_name = COALESCE(%s, full_name) WHERE id = %s",
                        (google_id, avatar_url, full_name, existing["id"])
                    )
                    conn.commit()
                    return existing["id"]

                display_id = generate_display_id()
                cur.execute(
                    "INSERT INTO users (email, google_id, avatar_url, full_name, is_pro, display_id) VALUES (%s, %s, %s, %s, FALSE, %s) RETURNING id",
                    (email, google_id, avatar_url, full_name, display_id)
                )
            else:
                if hashed_password is None:
                    raise ValueError("Password required for email registration")
                display_id = generate_display_id()
                cur.execute(
                    "INSERT INTO users (email, hashed_password, full_name, display_id) VALUES (%s, %s, %s, %s) RETURNING id",
                    (email, hashed_password, full_name, display_id)
                )
            user_id = cur.fetchone()["id"]
        conn.commit()
    return user_id


def get_user_by_email(email: str):
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, email, hashed_password, is_pro, google_id, avatar_url, is_verified, is_banned, ban_reason, display_id, full_name FROM users WHERE email = %s", (email,))
            row = cur.fetchone()
    return row_to_dict(row)

def get_user_by_id(user_id: int):
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, email, is_pro, avatar_url, is_verified, is_banned, ban_reason, display_id, full_name FROM users WHERE id = %s", (user_id,))
            row = cur.fetchone()
    return row_to_dict(row)


def get_user_by_google_id(google_id: str):
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, email, is_pro, avatar_url, display_id, full_name FROM users WHERE google_id = %s",
                (google_id,)
            )
            row = cur.fetchone()
    return row_to_dict(row)


def link_google_account(user_id: int, google_id: str, avatar_url: str = None):
    with db_connection() as conn:
        with conn.cursor() as cur:
            if avatar_url:
                cur.execute(
                    "UPDATE users SET google_id = %s, avatar_url = %s WHERE id = %s",
                    (google_id, avatar_url, user_id)
                )
            else:
                cur.execute(
                    "UPDATE users SET google_id = %s WHERE id = %s",
                    (google_id, user_id)
                )
        conn.commit()


def set_user_pro(user_id: int, is_pro: bool = True):
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE users SET is_pro = %s WHERE id = %s", (is_pro, user_id))
        conn.commit()


def update_user_password(user_id: int, hashed_password: str) -> bool:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE users SET hashed_password = %s WHERE id = %s", (hashed_password, user_id))
            changed = cur.rowcount > 0
        conn.commit()
    return changed


def delete_user(user_id: int) -> bool:
    """
    Delete a user and all cascading data.
    Relies on ON DELETE CASCADE from Phase 1 — attachments, conversations,
    messages, usage_logs, upload_logs all cascade from users.email.
    """
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
            deleted = cur.rowcount > 0
        conn.commit()
    return deleted


# ─── AUTH TOKENS ───

def set_verification_token(email: str, token: str, expires):
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE users SET verification_token = %s, verification_token_expires = %s WHERE email = %s",
                (token, expires, email)
            )
        conn.commit()


def get_user_by_verification_token(token: str):
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, email FROM users WHERE verification_token = %s AND verification_token_expires > CURRENT_TIMESTAMP",
                (token,)
            )
            row = cur.fetchone()
    return row_to_dict(row)


def verify_user(email: str):
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE users SET is_verified = TRUE, verification_token = NULL, verification_token_expires = NULL WHERE email = %s",
                (email,)
            )
        conn.commit()


def set_reset_token(email: str, token: str, expires):
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE users SET reset_token = %s, reset_token_expires = %s WHERE email = %s",
                (token, expires, email)
            )
        conn.commit()


def get_user_by_reset_token(token: str):
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, email FROM users WHERE reset_token = %s AND reset_token_expires > CURRENT_TIMESTAMP",
                (token,)
            )
            row = cur.fetchone()
    return row_to_dict(row)


def clear_reset_token(email: str):
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE users SET reset_token = NULL, reset_token_expires = NULL WHERE email = %s",
                (email,)
            )
        conn.commit()


# ─── USAGE LIMITS ───

def get_usage_count(user_id: str, date: str) -> int:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count FROM usage_logs WHERE user_id = %s AND date = %s",
                (user_id, date)
            )
            row = cur.fetchone()
    return row["count"] if row else 0


def increment_usage(user_id: str, date: str) -> int:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO usage_logs (user_id, date, count)
                VALUES (%s, %s, 1)
                ON CONFLICT(user_id, date) DO UPDATE SET count = usage_logs.count + 1
                RETURNING count
            """, (user_id, date))
            row = cur.fetchone()
        conn.commit()
    return row["count"] if row else 1

def flush_usage_delta(user_id: str, day: str, delta: int) -> int:
    """Add delta to a day's usage count. Returns new count."""
    if delta <= 0:
        return 0
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO usage_logs (user_id, date, count)
                VALUES (%s, %s, %s)
                ON CONFLICT(user_id, date) DO UPDATE
                    SET count = usage_logs.count + EXCLUDED.count
                RETURNING count
            """, (user_id, day, delta))
            row = cur.fetchone()
        conn.commit()
    return row["count"] if row else delta


def delete_old_attachments(hours: int = 48) -> int:
    """Delete attachments older than X hours (DB row + Cloudinary file). Returns number deleted."""
    from datetime import datetime, timedelta
    cutoff = datetime.utcnow() - timedelta(hours=hours)

    # Fetch rows first so we know which Cloudinary files to delete
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, cloudinary_url
                FROM attachments
                WHERE created_at < %s
            """, (cutoff,))
            rows = cur.fetchall()

    if not rows:
        return 0

    # Try to delete Cloudinary files first (best effort — failures don't block DB cleanup)
    try:
        import cloudinary.uploader
        from settings import Config
        if Config.cloudinary_ready():
            for row in rows:
                url = row.get("cloudinary_url") if isinstance(row, dict) else row["cloudinary_url"]
                if not url:
                    continue
                try:
                    # Extract public_id from URL, e.g.:
                    # https://res.cloudinary.com/cloud/image/upload/v123/veyronis/uploads/user/file.pdf
                    # public_id = "veyronis/uploads/user/file" (without extension)
                    parts = url.split("/upload/")
                    if len(parts) != 2:
                        continue
                    after_upload = parts[1]
                    # Strip version segment if present (v12345/)
                    if after_upload.startswith("v") and "/" in after_upload:
                        after_upload = after_upload.split("/", 1)[1]
                    public_id = after_upload.rsplit(".", 1)[0]  # strip extension
                    cloudinary.uploader.destroy(public_id, resource_type="image", invalidate=True)
                    cloudinary.uploader.destroy(public_id, resource_type="raw", invalidate=True)
                except Exception as e:
                    print(f"[CLEANUP] Cloudinary delete failed for {url}: {e}")
    except Exception as e:
        print(f"[CLEANUP] Cloudinary module error: {e}")

    # Now delete DB rows
    with db_connection() as conn:
        with conn.cursor() as cur:
            ids = [row["id"] if isinstance(row, dict) else row[0] for row in rows]
            cur.execute("""
                DELETE FROM attachments WHERE id = ANY(%s)
            """, (ids,))
            deleted = cur.rowcount
        conn.commit()

    return deleted
    
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                DELETE FROM attachments 
                WHERE created_at < %s
                RETURNING id
            """, (cutoff,))
            deleted = cur.rowcount
        conn.commit()
    return deleted

# ─── UPLOAD LIMITS ───

def get_upload_counts(user_id: str, date: str) -> dict:
    """Get today's upload counts for a user."""
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT image_count, doc_count FROM upload_logs WHERE user_id = %s AND date = %s",
                (user_id, date)
            )
            row = cur.fetchone()
    if row:
        return {"images": row["image_count"], "docs": row["doc_count"]}
    return {"images": 0, "docs": 0}


def increment_upload_count(user_id: str, date: str, file_type: str) -> dict:
    """Increment upload count for a user. Returns updated counts."""
    with db_connection() as conn:
        with conn.cursor() as cur:
            if file_type == "image":
                cur.execute("""
                    INSERT INTO upload_logs (user_id, date, image_count, doc_count)
                    VALUES (%s, %s, 1, 0)
                    ON CONFLICT(user_id, date) DO UPDATE SET image_count = upload_logs.image_count + 1
                    RETURNING image_count, doc_count
                """, (user_id, date))
            else:
                cur.execute("""
                    INSERT INTO upload_logs (user_id, date, image_count, doc_count)
                    VALUES (%s, %s, 0, 1)
                    ON CONFLICT(user_id, date) DO UPDATE SET doc_count = upload_logs.doc_count + 1
                    RETURNING image_count, doc_count
                """, (user_id, date))
            row = cur.fetchone()
        conn.commit()
    return {"images": row["image_count"], "docs": row["doc_count"]}

    # ─── REPORTS ───

def save_report(reporter_user_id: str, reported_message_id: str, reason: str):
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO reports (reporter_user_id, reported_message_id, reason)
                VALUES (%s, %s, %s) RETURNING id
            """, (reporter_user_id, reported_message_id, reason))
            report_id = cur.fetchone()["id"]
        conn.commit()
    return report_id


def get_reports(status: str = None):
    with db_connection() as conn:
        with conn.cursor() as cur:
            if status:
                cur.execute(
                    "SELECT * FROM reports WHERE status = %s ORDER BY created_at DESC",
                    (status,)
                )
            else:
                cur.execute("SELECT * FROM reports ORDER BY created_at DESC")
            rows = cur.fetchall()
    return [dict(r) for r in rows]


def review_report(report_id: int, status: str, admin_user_id: str, notes: str = ""):
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE reports
                SET status = %s, reviewed_by = %s, reviewed_at = CURRENT_TIMESTAMP, review_notes = %s
                WHERE id = %s
            """, (status, admin_user_id, notes, report_id))
        conn.commit()
    return True

    # ─── MESSAGE FEEDBACK (Helpful / Not Helpful) ───
def save_message_feedback(user_id: str, message_id: str, is_helpful: bool) -> bool:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO message_feedback (user_id, message_id, is_helpful)
                VALUES (%s, %s, %s)
                ON CONFLICT (user_id, message_id) 
                DO UPDATE SET is_helpful = EXCLUDED.is_helpful
            """, (user_id, message_id, is_helpful))
        conn.commit()
    return True

# ─── GENERAL FEEDBACK ───
def save_general_feedback(user_id: str, message: str) -> int:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO general_feedback (user_id, message) 
                VALUES (%s, %s) RETURNING id
            """, (user_id, message))
            fb_id = cur.fetchone()["id"]
        conn.commit()
    return fb_id


# ─── TUTOR MODE QUERIES ───
def create_tutor_session(user_id: str, subject: str, goal: str, level: str) -> int:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO tutor_sessions (user_id, subject, goal, level)
                VALUES (%s, %s, %s, %s) RETURNING id
            """, (user_id, subject, goal, level))
            session_id = cur.fetchone()["id"]
        conn.commit()
    return session_id

def save_tutor_message(session_id: int, role: str, content: str, message_type: str = "chat"):
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO tutor_messages (session_id, role, content, message_type)
                VALUES (%s, %s, %s, %s)
            """, (session_id, role, content, message_type))
            cur.execute("UPDATE tutor_sessions SET last_active = CURRENT_TIMESTAMP WHERE id = %s", (session_id,))
        conn.commit()

def get_tutor_history(session_id: int) -> list:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT role, content FROM tutor_messages WHERE session_id = %s ORDER BY id ASC", (session_id,))
            rows = cur.fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in rows]

def update_mastery(user_id: str, subject: str, concept: str, is_correct: bool):
    with db_connection() as conn:
        with conn.cursor() as cur:
            # Check if concept exists
            cur.execute("SELECT mastery FROM student_concepts WHERE user_id = %s AND subject = %s AND concept = %s", (user_id, subject, concept))
            row = cur.fetchone()
            
            if row:
                current = float(row["mastery"])
                delta = 0.15 if is_correct else -0.10
                new_mastery = max(0.0, min(1.0, current + delta))
                cur.execute("""
                    UPDATE student_concepts SET mastery = %s, last_practiced = CURRENT_TIMESTAMP 
                    WHERE user_id = %s AND subject = %s AND concept = %s
                """, (new_mastery, user_id, subject, concept))
            else:
                new_mastery = 0.15 if is_correct else 0.0
                cur.execute("""
                    INSERT INTO student_concepts (user_id, subject, concept, mastery)
                    VALUES (%s, %s, %s, %s)
                """, (user_id, subject, concept, new_mastery))
        conn.commit()


# ─── ROOM QUERIES ───

def create_room(user_id: str, name: str, subject: str, goal: str) -> int:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO rooms (user_id, name, subject, goal)
                VALUES (%s, %s, %s, %s) RETURNING id
            """, (user_id, name, subject, goal))
            room_id = cur.fetchone()["id"]
        conn.commit()
    return room_id

def get_user_rooms(user_id: str) -> list:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, name, subject, created_at FROM rooms WHERE user_id = %s ORDER BY created_at DESC", (user_id,))
            rows = cur.fetchall()
    return [dict(r) for r in rows]

def save_room_message(room_id: int, role: str, content: str):
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO room_messages (room_id, role, content)
                VALUES (%s, %s, %s)
            """, (room_id, role, content))
        conn.commit()

def get_room_history(room_id: int) -> list:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT role, content FROM room_messages WHERE room_id = %s ORDER BY id ASC", (room_id,))
            rows = cur.fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in rows]


def log_usage(user_id: str, provider: str, task_type: str, tokens_in: int, tokens_out: int, cost_cents: float):
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO usage_events (user_id, provider, task_type, tokens_in, tokens_out, cost_cents)
                VALUES (%s, %s, %s, %s, %s, %s)
            """, (user_id, provider, task_type, tokens_in, tokens_out, cost_cents))
        conn.commit()

def create_room(user_id: str, name: str, subject: str, goal: str) -> int:
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO rooms (user_id, name, subject, goal) VALUES (%s, %s, %s, %s) RETURNING id", (user_id, name, subject, goal))
            room_id = cur.fetchone()["id"]
        conn.commit()
    return room_id
        

def get_weakest_concepts(user_id: str, limit: int = 3) -> list:
    """Get the concepts with the lowest mastery for the daily warmup."""
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT subject, concept, mastery 
                FROM student_concepts 
                WHERE user_id = %s AND mastery < 0.8
                ORDER BY mastery ASC 
                LIMIT %s
            """, (user_id, limit))
            rows = cur.fetchall()
    return [dict(r) for r in rows]

def get_room_notes_by_chat(conversation_id: int) -> str:
    with db_connection() as conn:
        with conn.cursor() as cur:
            # Join conversations to rooms to get the notes for this specific chat
            cur.execute("""
                SELECT r.notes 
                FROM rooms r 
                JOIN conversations c ON c.room_id = r.id 
                WHERE c.id = %s
            """, (conversation_id,))
            row = cur.fetchone()
            
            if row and row["notes"]:
                context = "\n\n--- ROOM CONTEXT ---\n"
                for n in row["notes"]:
                    context += f"[{n['title']}]: {n['content']}\n"
                return context
    return ""
def check_daily_quota(user_id: str, provider: str, is_pro: bool) -> tuple[bool, int, int]:
    """Returns (allowed, used_today, limit). limit=0 means 'not available on this tier'."""
    with db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT COUNT(*) AS count
                FROM usage_events
                WHERE user_id = %s AND provider = %s
                AND created_at >= CURRENT_DATE
            """, (user_id, provider))
            count = cur.fetchone()["count"]

    limits = {
        "free": {"deepseek": 20},
        "pro":  {"deepseek": 100_000, "openai": 100, "gemini": 100},
    }
    tier = "pro" if is_pro else "free"
    limit = limits[tier].get(provider)

    if limit is None:
        return (False, count, 0)   # model not available on this tier
    return (count < limit, count, limit)

# ─── INIT ───
init_db()