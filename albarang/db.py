"""장부 저장소(SQLite, 표준 라이브러리만 사용)."""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
import tempfile
import threading
from datetime import date

from .core import Shift, UserError

CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # 헷갈리는 I, L, O, 0, 1 제외

SCHEMA = """
CREATE TABLE IF NOT EXISTS stores (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    five_plus INTEGER NOT NULL,
    payday INTEGER NOT NULL,
    admin_code TEXT NOT NULL UNIQUE,
    readonly INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS workers (
    id INTEGER PRIMARY KEY,
    store_id INTEGER NOT NULL REFERENCES stores(id),
    name TEXT NOT NULL,
    wage INTEGER NOT NULL,
    pattern TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT,
    duty TEXT NOT NULL DEFAULT '',
    invite_code TEXT NOT NULL UNIQUE,
    confirmed INTEGER NOT NULL DEFAULT 0,
    UNIQUE (store_id, name)
);
CREATE TABLE IF NOT EXISTS changes (
    id INTEGER PRIMARY KEY,
    worker_id INTEGER NOT NULL REFERENCES workers(id),
    no INTEGER NOT NULL,
    day TEXT NOT NULL,
    shift TEXT,
    proposer TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    UNIQUE (worker_id, no)
);
CREATE TABLE IF NOT EXISTS logs (
    worker_id INTEGER NOT NULL REFERENCES workers(id),
    day TEXT NOT NULL,
    worker_claim TEXT,
    owner_claim TEXT,
    PRIMARY KEY (worker_id, day)
);
CREATE TABLE IF NOT EXISTS payslips (
    worker_id INTEGER NOT NULL REFERENCES workers(id),
    month TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (worker_id, month)
);
"""


def default_path() -> str:
    return os.environ.get("ALBARANG_DB") or os.path.join(tempfile.gettempdir(), "albarang.db")


def normalize_code(code) -> str:
    s = "".join(ch for ch in str(code or "").upper() if ch.isalnum())
    if len(s) >= 2 and s[0] in "GA":
        return s[0] + "-" + s[1:]
    return s


def new_code(prefix: str) -> str:
    return prefix + "-" + "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))


def claim_json(claim: Shift | str | None) -> str | None:
    """근무 주장: Shift, 'absent'(결근), None."""
    if claim is None:
        return None
    if claim == "absent":
        return json.dumps({"absent": True})
    return json.dumps(claim.to_json())


def claim_from(text: str | None) -> Shift | str | None:
    if not text:
        return None
    d = json.loads(text)
    if d.get("absent"):
        return "absent"
    return Shift.from_json(d)


class Ledger:
    def __init__(self, path: str | None = None):
        self.path = path or default_path()
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)

    # -- 기본 ------------------------------------------------------------
    def q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def one(self, sql: str, args: tuple = ()) -> sqlite3.Row | None:
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def run(self, sql: str, args: tuple = ()) -> int:
        with self.lock:
            return self.conn.execute(sql, args).lastrowid

    # -- 가게·직원 --------------------------------------------------------
    def create_store(self, name: str, five_plus: bool, payday: int, admin_code: str | None = None,
                     readonly: bool = False) -> sqlite3.Row:
        with self.lock:
            code = admin_code or self._fresh_code("G")
            sid = self.run(
                "INSERT INTO stores (name, five_plus, payday, admin_code, readonly) VALUES (?,?,?,?,?)",
                (name, int(five_plus), payday, code, int(readonly)),
            )
            return self.one("SELECT * FROM stores WHERE id=?", (sid,))

    def _fresh_code(self, prefix: str) -> str:
        while True:
            code = new_code(prefix)
            if not self.one("SELECT 1 FROM stores WHERE admin_code=? UNION SELECT 1 FROM workers WHERE invite_code=?",
                            (code, code)):
                return code

    def add_worker(self, store_id: int, name: str, wage: int, pattern: dict[int, Shift], start: date,
                   end: date | None, duty: str, invite_code: str | None = None, confirmed: bool = False) -> sqlite3.Row:
        with self.lock:
            if self.one("SELECT 1 FROM workers WHERE store_id=? AND name=?", (store_id, name)):
                raise UserError(f"'{name}' 이름의 직원이 이미 등록돼 있어요. 다른 이름(별칭)으로 등록해 주세요.")
            code = invite_code or self._fresh_code("A")
            wid = self.run(
                "INSERT INTO workers (store_id, name, wage, pattern, start_date, end_date, duty, invite_code, confirmed)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (store_id, name, wage, json.dumps({str(k): v.to_json() for k, v in pattern.items()}),
                 start.isoformat(), end.isoformat() if end else None, duty, code, int(confirmed)),
            )
            return self.one("SELECT * FROM workers WHERE id=?", (wid,))

    def store_by_admin(self, code: str) -> sqlite3.Row | None:
        return self.one("SELECT * FROM stores WHERE admin_code=?", (code,))

    def worker_by_invite(self, code: str) -> sqlite3.Row | None:
        return self.one("SELECT * FROM workers WHERE invite_code=?", (code,))

    def store(self, store_id: int) -> sqlite3.Row:
        return self.one("SELECT * FROM stores WHERE id=?", (store_id,))

    def workers(self, store_id: int) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM workers WHERE store_id=? ORDER BY id", (store_id,))

    def set_confirmed(self, worker_id: int) -> None:
        self.run("UPDATE workers SET confirmed=1 WHERE id=?", (worker_id,))

    # -- 근무 변경 --------------------------------------------------------
    def add_change(self, worker_id: int, day: date, shift: Shift | None, proposer: str, reason: str,
                   status: str = "pending") -> sqlite3.Row:
        with self.lock:
            row = self.one("SELECT COALESCE(MAX(no), 0) + 1 AS n FROM changes WHERE worker_id=?", (worker_id,))
            cid = self.run(
                "INSERT INTO changes (worker_id, no, day, shift, proposer, reason, status) VALUES (?,?,?,?,?,?,?)",
                (worker_id, row["n"], day.isoformat(), json.dumps(shift.to_json()) if shift else None,
                 proposer, reason, status),
            )
            return self.one("SELECT * FROM changes WHERE id=?", (cid,))

    def changes(self, worker_id: int, start: date | None = None, end: date | None = None,
                status: str | None = None) -> list[sqlite3.Row]:
        sql, args = "SELECT * FROM changes WHERE worker_id=?", [worker_id]
        if start:
            sql += " AND day>=?"
            args.append(start.isoformat())
        if end:
            sql += " AND day<=?"
            args.append(end.isoformat())
        if status:
            sql += " AND status=?"
            args.append(status)
        return self.q(sql + " ORDER BY no", tuple(args))

    def change(self, worker_id: int, no: int) -> sqlite3.Row | None:
        return self.one("SELECT * FROM changes WHERE worker_id=? AND no=?", (worker_id, no))

    def set_change_status(self, change_id: int, status: str) -> None:
        self.run("UPDATE changes SET status=? WHERE id=?", (status, change_id))

    # -- 근무 기록 --------------------------------------------------------
    def log(self, worker_id: int, day: date) -> sqlite3.Row | None:
        return self.one("SELECT * FROM logs WHERE worker_id=? AND day=?", (worker_id, day.isoformat()))

    def logs(self, worker_id: int, start: date, end: date) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM logs WHERE worker_id=? AND day>=? AND day<=? ORDER BY day",
                      (worker_id, start.isoformat(), end.isoformat()))

    def set_claim(self, worker_id: int, day: date, side: str, claim: Shift | str | None) -> None:
        col = "worker_claim" if side == "worker" else "owner_claim"
        with self.lock:
            if self.log(worker_id, day):
                self.run(f"UPDATE logs SET {col}=? WHERE worker_id=? AND day=?",
                         (claim_json(claim), worker_id, day.isoformat()))
            else:
                self.run(f"INSERT INTO logs (worker_id, day, {col}) VALUES (?,?,?)",
                         (worker_id, day.isoformat(), claim_json(claim)))

    # -- 명세서 -----------------------------------------------------------
    def save_payslip(self, worker_id: int, month: str, data: dict) -> None:
        self.run("INSERT OR REPLACE INTO payslips (worker_id, month, data) VALUES (?,?,?)",
                 (worker_id, month, json.dumps(data, ensure_ascii=False)))

    def payslip(self, worker_id: int, month: str) -> dict | None:
        row = self.one("SELECT data FROM payslips WHERE worker_id=? AND month=?", (worker_id, month))
        return json.loads(row["data"]) if row else None

    # -- 지우기(데모 다시 채우기용) ------------------------------------------
    def delete_store(self, admin_code: str) -> None:
        with self.lock:
            store = self.store_by_admin(admin_code)
            if not store:
                return
            for w in self.workers(store["id"]):
                for table in ("changes", "logs", "payslips"):
                    self.run(f"DELETE FROM {table} WHERE worker_id=?", (w["id"],))
            self.run("DELETE FROM workers WHERE store_id=?", (store["id"],))
            self.run("DELETE FROM stores WHERE id=?", (store["id"],))


def worker_pattern(worker: sqlite3.Row) -> dict[int, Shift]:
    return {int(k): Shift.from_json(v) for k, v in json.loads(worker["pattern"]).items()}
