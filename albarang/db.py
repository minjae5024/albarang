"""장부 저장소(SQLite, 표준 라이브러리만 사용).

장부를 바꾸는 일은 모두 변경 이력(events)에 함께 남긴다. 이력은 앞 이력의 해시를 이어 붙여,
중간을 고치면 그 뒤 해시가 모두 어긋나게 한다.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone

from .core import Shift, UserError

CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # 헷갈리는 I, L, O, 0, 1 제외
GENESIS = "0" * 64
KST = timezone(timedelta(hours=9))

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
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    store_id INTEGER NOT NULL REFERENCES stores(id),
    seq INTEGER NOT NULL,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    worker TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    detail TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL,
    UNIQUE (store_id, seq)
);
CREATE TABLE IF NOT EXISTS marks (
    code TEXT PRIMARY KEY,
    seen_seq INTEGER NOT NULL DEFAULT 0,
    backup_seq INTEGER NOT NULL DEFAULT 0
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


def claim_data(claim: Shift | str | None) -> dict | None:
    """이력에 남길 근무 주장."""
    if claim is None:
        return None
    if claim == "absent":
        return {"absent": True}
    return claim.to_json()


def canonical(detail: dict) -> str:
    return json.dumps(detail, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def event_hash(prev_hash: str, seq: int, at: str, actor: str, worker: str, kind: str, detail_text: str) -> str:
    body = "\n".join([prev_hash, str(seq), at, actor, worker, kind, detail_text])
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def now_text() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")


class Ledger:
    def __init__(self, path: str | None = None):
        self.lock = threading.RLock()
        self.clock = now_text          # 이력에 찍을 시각. 데모 채우기와 테스트에서 바꿔 끼운다
        self._depth = 0
        # 지정한 경로에 쓸 수 없는 실행 환경(읽기 전용 파일 시스템, 다른 사용자 번호)에서도
        # 서버가 일하도록 임시 폴더, 메모리 순으로 물러선다.
        candidates: list[str] = []
        if path is not None:
            candidates.append(path)
        else:
            if os.environ.get("ALBARANG_DB"):
                candidates.append(os.environ["ALBARANG_DB"])
            try:
                # 쓸 수 있는 임시 폴더가 하나도 없으면 gettempdir가 오류를 낸다.
                fallback = os.path.join(tempfile.gettempdir(), "albarang.db")
                if fallback not in candidates:
                    candidates.append(fallback)
            except OSError:
                pass
            candidates.append(":memory:")
        last_error: Exception | None = None
        for candidate in candidates:
            try:
                self.conn = self._open(candidate)
                self.path = candidate
                break
            except (sqlite3.Error, OSError) as e:
                last_error = e
        else:
            raise last_error  # type: ignore[misc]

    @staticmethod
    def _open(path: str) -> sqlite3.Connection:
        conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            if path != ":memory:":
                conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.executescript(SCHEMA)
            # 실제로 쓸 수 있는지 확인한다(읽기 전용이면 여기서 걸린다).
            conn.execute("CREATE TABLE IF NOT EXISTS _probe (x INTEGER)")
            conn.execute("DROP TABLE _probe")
        except Exception:
            conn.close()
            raise
        return conn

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

    @contextmanager
    def tx(self):
        """장부 변경과 이력 기록을 한 묶음으로 처리한다. 중첩해서 써도 가장 바깥에서만 확정한다."""
        with self.lock:
            outer = self._depth == 0
            if outer:
                self.conn.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                if outer:
                    self.conn.execute("ROLLBACK")
                raise
            else:
                self._depth -= 1
                if outer:
                    self.conn.execute("COMMIT")

    # -- 변경 이력 --------------------------------------------------------
    def record(self, store_id: int, actor: str, kind: str, detail: dict, worker: str = "",
               at: str | None = None) -> sqlite3.Row:
        with self.tx():
            last = self.one("SELECT seq, hash FROM events WHERE store_id=? ORDER BY seq DESC LIMIT 1", (store_id,))
            seq = (last["seq"] + 1) if last else 1
            prev = last["hash"] if last else GENESIS
            stamp = at or self.clock()
            text = canonical(detail)
            h = event_hash(prev, seq, stamp, actor, worker, kind, text)
            eid = self.run(
                "INSERT INTO events (store_id, seq, at, actor, worker, kind, detail, prev_hash, hash)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (store_id, seq, stamp, actor, worker, kind, text, prev, h),
            )
            return self.one("SELECT * FROM events WHERE id=?", (eid,))

    def events(self, store_id: int) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM events WHERE store_id=? ORDER BY seq", (store_id,))

    def verify(self, store_id: int) -> tuple[bool, int, str, int]:
        """이력 해시를 처음부터 다시 계산한다. (모두 맞음, 건수, 마지막 해시, 처음 어긋난 순번)"""
        prev = GENESIS
        count = 0
        for i, e in enumerate(self.events(store_id), start=1):
            expect = event_hash(prev, e["seq"], e["at"], e["actor"], e["worker"], e["kind"], e["detail"])
            if e["seq"] != i or e["prev_hash"] != prev or e["hash"] != expect:
                return False, count, prev, e["seq"]
            prev = e["hash"]
            count += 1
        return True, count, prev, 0

    def _worker(self, worker_id: int) -> sqlite3.Row:
        return self.one("SELECT * FROM workers WHERE id=?", (worker_id,))

    # -- 가게·직원 --------------------------------------------------------
    def create_store(self, name: str, five_plus: bool, payday: int, admin_code: str | None = None,
                     readonly: bool = False, at: str | None = None) -> sqlite3.Row:
        with self.tx():
            code = admin_code or self._fresh_code("G")
            sid = self.run(
                "INSERT INTO stores (name, five_plus, payday, admin_code, readonly) VALUES (?,?,?,?,?)",
                (name, int(five_plus), payday, code, int(readonly)),
            )
            self.record(sid, "owner", "store_created",
                        {"name": name, "five_plus": bool(five_plus), "payday": payday}, at=at)
            return self.one("SELECT * FROM stores WHERE id=?", (sid,))

    def _fresh_code(self, prefix: str) -> str:
        while True:
            code = new_code(prefix)
            if not self.one("SELECT 1 FROM stores WHERE admin_code=? UNION SELECT 1 FROM workers WHERE invite_code=?",
                            (code, code)):
                return code

    def add_worker(self, store_id: int, name: str, wage: int, pattern: dict[int, Shift], start: date,
                   end: date | None, duty: str, invite_code: str | None = None,
                   at: str | None = None) -> sqlite3.Row:
        with self.tx():
            if self.one("SELECT 1 FROM workers WHERE store_id=? AND name=?", (store_id, name)):
                raise UserError(f"'{name}' 이름의 직원이 이미 등록돼 있어요. 다른 이름(별칭)으로 등록해 주세요.")
            code = invite_code or self._fresh_code("A")
            pattern_data = {str(k): v.to_json() for k, v in pattern.items()}
            wid = self.run(
                "INSERT INTO workers (store_id, name, wage, pattern, start_date, end_date, duty, invite_code, confirmed)"
                " VALUES (?,?,?,?,?,?,?,?,0)",
                (store_id, name, wage, json.dumps(pattern_data), start.isoformat(),
                 end.isoformat() if end else None, duty, code),
            )
            self.record(store_id, "owner", "worker_added",
                        {"wage": wage, "pattern": pattern_data, "start": start.isoformat(),
                         "end": end.isoformat() if end else None, "duty": duty}, worker=name, at=at)
            return self._worker(wid)

    def store_by_admin(self, code: str) -> sqlite3.Row | None:
        return self.one("SELECT * FROM stores WHERE admin_code=?", (code,))

    def worker_by_invite(self, code: str) -> sqlite3.Row | None:
        return self.one("SELECT * FROM workers WHERE invite_code=?", (code,))

    def store(self, store_id: int) -> sqlite3.Row:
        return self.one("SELECT * FROM stores WHERE id=?", (store_id,))

    def workers(self, store_id: int) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM workers WHERE store_id=? ORDER BY id", (store_id,))

    def set_confirmed(self, worker_id: int, at: str | None = None) -> None:
        with self.tx():
            w = self._worker(worker_id)
            self.run("UPDATE workers SET confirmed=1 WHERE id=?", (worker_id,))
            self.record(w["store_id"], "worker", "contract_confirmed", {}, worker=w["name"], at=at)

    # -- 코드 다시 만들기 ---------------------------------------------------
    def reissue_admin(self, store_id: int, at: str | None = None) -> str:
        with self.tx():
            store = self.store(store_id)
            code = self._fresh_code("G")
            self.run("UPDATE stores SET admin_code=? WHERE id=?", (code, store_id))
            self.run("UPDATE OR REPLACE marks SET code=? WHERE code=?", (code, store["admin_code"]))
            self.record(store_id, "owner", "code_reissued", {"target": "owner"}, at=at)
            return code

    def reissue_invite(self, worker_id: int, at: str | None = None) -> str:
        with self.tx():
            w = self._worker(worker_id)
            code = self._fresh_code("A")
            self.run("UPDATE workers SET invite_code=? WHERE id=?", (code, worker_id))
            self.run("UPDATE OR REPLACE marks SET code=? WHERE code=?", (code, w["invite_code"]))
            self.record(w["store_id"], "owner", "code_reissued", {"target": "worker"}, worker=w["name"], at=at)
            return code

    # -- 표시(장부가 아닌 것: 어디까지 봤는지, 어디까지 보관했는지) -----------------
    def mark(self, code: str) -> dict:
        row = self.one("SELECT * FROM marks WHERE code=?", (code,))
        return {"seen_seq": row["seen_seq"], "backup_seq": row["backup_seq"]} if row else {"seen_seq": 0, "backup_seq": 0}

    def set_mark(self, code: str, seen_seq: int | None = None, backup_seq: int | None = None) -> None:
        with self.tx():
            cur = self.mark(code)
            self.run("INSERT OR REPLACE INTO marks (code, seen_seq, backup_seq) VALUES (?,?,?)",
                     (code, cur["seen_seq"] if seen_seq is None else seen_seq,
                      cur["backup_seq"] if backup_seq is None else backup_seq))

    def last_seq(self, store_id: int) -> int:
        row = self.one("SELECT COALESCE(MAX(seq), 0) AS n FROM events WHERE store_id=?", (store_id,))
        return row["n"]

    # -- 근무 변경 --------------------------------------------------------
    def add_change(self, worker_id: int, day: date, shift: Shift | None, proposer: str, reason: str,
                   at: str | None = None) -> sqlite3.Row:
        with self.tx():
            w = self._worker(worker_id)
            row = self.one("SELECT COALESCE(MAX(no), 0) + 1 AS n FROM changes WHERE worker_id=?", (worker_id,))
            cid = self.run(
                "INSERT INTO changes (worker_id, no, day, shift, proposer, reason, status) VALUES (?,?,?,?,?,?,'pending')",
                (worker_id, row["n"], day.isoformat(), json.dumps(shift.to_json()) if shift else None,
                 proposer, reason),
            )
            self.record(w["store_id"], proposer, "change_proposed",
                        {"no": row["n"], "day": day.isoformat(), "shift": shift.to_json() if shift else None,
                         "reason": reason}, worker=w["name"], at=at)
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

    def set_change_status(self, change_id: int, status: str, actor: str, at: str | None = None) -> None:
        with self.tx():
            ch = self.one("SELECT * FROM changes WHERE id=?", (change_id,))
            w = self._worker(ch["worker_id"])
            self.run("UPDATE changes SET status=? WHERE id=?", (status, change_id))
            self.record(w["store_id"], actor, "change_answered",
                        {"no": ch["no"], "day": ch["day"], "result": status}, worker=w["name"], at=at)

    # -- 근무 기록 --------------------------------------------------------
    def log(self, worker_id: int, day: date) -> sqlite3.Row | None:
        return self.one("SELECT * FROM logs WHERE worker_id=? AND day=?", (worker_id, day.isoformat()))

    def logs(self, worker_id: int, start: date, end: date) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM logs WHERE worker_id=? AND day>=? AND day<=? ORDER BY day",
                      (worker_id, start.isoformat(), end.isoformat()))

    def set_claim(self, worker_id: int, day: date, side: str, claim: Shift | str | None,
                  accepted: bool = False, at: str | None = None) -> None:
        """side(owner/worker)의 근무 기록을 남긴다. accepted면 상대 기록을 받아들인 것이다."""
        col = "worker_claim" if side == "worker" else "owner_claim"
        with self.tx():
            w = self._worker(worker_id)
            row = self.log(worker_id, day)
            before = claim_from(row[col]) if row else None
            if row:
                self.run(f"UPDATE logs SET {col}=? WHERE worker_id=? AND day=?",
                         (claim_json(claim), worker_id, day.isoformat()))
            else:
                self.run(f"INSERT INTO logs (worker_id, day, {col}) VALUES (?,?,?)",
                         (worker_id, day.isoformat(), claim_json(claim)))
            if before != claim:
                self.record(w["store_id"], side, "log_accepted" if accepted else "log_recorded",
                            {"day": day.isoformat(), "before": claim_data(before), "after": claim_data(claim)},
                            worker=w["name"], at=at)

    # -- 명세서 -----------------------------------------------------------
    def save_payslip(self, worker_id: int, month: str, data: dict, at: str | None = None) -> dict:
        """명세서를 저장하고, 발급 이력의 해시 앞 8자를 검증값(seal)으로 붙여 돌려준다."""
        with self.tx():
            w = self._worker(worker_id)
            event = self.record(
                w["store_id"], "owner", "payslip_issued",
                {"month": month, "total": data["total"], "deduct_total": data["deduct_total"], "net": data["net"]},
                worker=w["name"], at=at,
            )
            data = dict(data, seal=event["hash"][:8], seal_seq=event["seq"], issued_at=event["at"])
            self.run("INSERT OR REPLACE INTO payslips (worker_id, month, data) VALUES (?,?,?)",
                     (worker_id, month, json.dumps(data, ensure_ascii=False)))
            return data

    def payslip(self, worker_id: int, month: str) -> dict | None:
        row = self.one("SELECT data FROM payslips WHERE worker_id=? AND month=?", (worker_id, month))
        return json.loads(row["data"]) if row else None

    # -- 지우기(데모 다시 채우기용) ------------------------------------------
    def delete_store(self, admin_code: str) -> None:
        with self.tx():
            store = self.store_by_admin(admin_code)
            if not store:
                return
            self.run("DELETE FROM marks WHERE code=?", (store["admin_code"],))
            for w in self.workers(store["id"]):
                self.run("DELETE FROM marks WHERE code=?", (w["invite_code"],))
                for table in ("changes", "logs", "payslips"):
                    self.run(f"DELETE FROM {table} WHERE worker_id=?", (w["id"],))
            self.run("DELETE FROM events WHERE store_id=?", (store["id"],))
            self.run("DELETE FROM workers WHERE store_id=?", (store["id"],))
            self.run("DELETE FROM stores WHERE id=?", (store["id"],))


def worker_pattern(worker: sqlite3.Row) -> dict[int, Shift]:
    return {int(k): Shift.from_json(v) for k, v in json.loads(worker["pattern"]).items()}
