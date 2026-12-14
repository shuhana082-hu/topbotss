"""SQLite ডাটাবেস। সব টাকার হিসাব পয়সায় (পূর্ণসংখ্যা) রাখা হয়: ৳১ = ১০০।"""
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from config import settings

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None


def now_dt() -> datetime:
    return datetime.now(timezone(timedelta(hours=settings.tz_offset)))


def now() -> str:
    return now_dt().strftime("%Y-%m-%d %H:%M:%S")


def today() -> str:
    return now_dt().strftime("%Y-%m-%d")


SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tg_id INTEGER UNIQUE,
  access_hash INTEGER,
  name TEXT NOT NULL DEFAULT '',
  username TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('user','reseller')),
  balance INTEGER NOT NULL DEFAULT 0 CHECK(balance >= 0),
  api_key TEXT UNIQUE,
  banned INTEGER NOT NULL DEFAULT 0,
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS packages(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('voucher','shell')),
  category TEXT NOT NULL DEFAULT '',
  price_user INTEGER NOT NULL DEFAULT 0 CHECK(price_user >= 0),
  price_reseller INTEGER NOT NULL DEFAULT 0 CHECK(price_reseller >= 0),
  cost INTEGER NOT NULL DEFAULT 0 CHECK(cost >= 0),
  supplier_code TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1,
  sort INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS vouchers(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  package_id INTEGER NOT NULL REFERENCES packages(id),
  code TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'available' CHECK(status IN ('available','sold','void')),
  order_id INTEGER,
  added_at TEXT NOT NULL,
  sold_at TEXT,
  UNIQUE(package_id, code)
);
CREATE INDEX IF NOT EXISTS idx_vouchers_pkg_status ON vouchers(package_id, status);

CREATE TABLE IF NOT EXISTS orders(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id),
  package_id INTEGER NOT NULL REFERENCES packages(id),
  kind TEXT NOT NULL,
  qty INTEGER NOT NULL,
  done_qty INTEGER NOT NULL DEFAULT 0,
  target_uid TEXT NOT NULL DEFAULT '',
  amount INTEGER NOT NULL,
  refunded INTEGER NOT NULL DEFAULT 0,
  cost INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'bot',
  client_ref TEXT,
  codes TEXT NOT NULL DEFAULT '[]',
  result TEXT NOT NULL DEFAULT '[]',
  duration REAL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(user_id, client_ref)
);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS idx_orders_created ON orders(created_at);

CREATE TABLE IF NOT EXISTS txns(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id),
  kind TEXT NOT NULL,
  amount INTEGER NOT NULL,
  balance_after INTEGER NOT NULL,
  ref TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_txns_user ON txns(user_id);

CREATE TABLE IF NOT EXISTS deposits(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id),
  method TEXT NOT NULL DEFAULT '',
  trx_id TEXT NOT NULL UNIQUE,
  amount INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','completed','rejected')),
  created_at TEXT NOT NULL,
  completed_at TEXT
);

CREATE TABLE IF NOT EXISTS sms(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sender TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL,
  method TEXT NOT NULL DEFAULT '',
  trx_id TEXT UNIQUE,
  amount INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'unused' CHECK(status IN ('unused','used','ignored')),
  received_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shell_accounts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  label TEXT NOT NULL,
  api_base TEXT NOT NULL DEFAULT '',
  api_key TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tg_id INTEGER NOT NULL,
  text TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','sent','failed')),
  error TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  sent_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_notif_status ON notifications(status);

CREATE TABLE IF NOT EXISTS commands(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  action TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings(
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL DEFAULT ''
);
"""


def init(path: str | None = None) -> None:
    global _conn
    path = path or settings.db_path
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        if _conn is not None:
            _conn.close()
        _conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA foreign_keys=ON")
        _conn.execute("PRAGMA busy_timeout=5000")
        _conn.executescript(SCHEMA)


@contextmanager
def tx():
    """একটি অ্যাটমিক ট্রানজেকশন: মাঝপথে এরর হলে সব বাতিল (rollback)।"""
    with _lock:
        assert _conn is not None, "db.init() ডাকা হয়নি"
        _conn.execute("BEGIN IMMEDIATE")
        try:
            yield _conn
        except BaseException:
            _conn.execute("ROLLBACK")
            raise
        else:
            _conn.execute("COMMIT")


def q(sql: str, args: tuple = ()) -> list[dict]:
    with _lock:
        assert _conn is not None
        return [dict(r) for r in _conn.execute(sql, args).fetchall()]


def q1(sql: str, args: tuple = ()) -> dict | None:
    rows = q(sql, args)
    return rows[0] if rows else None


def scalar(sql: str, args: tuple = ()):
    with _lock:
        assert _conn is not None
        r = _conn.execute(sql, args).fetchone()
        return r[0] if r else None
