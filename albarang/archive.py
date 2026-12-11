"""장부 보관과 복원.

가게 장부(직원, 근무 변경, 근무 기록, 명세서)를 압축한 보관 코드로 내보내고, 그 코드로 되살린다.
컨테이너가 다시 떠서 기록이 지워져도 사장이 가진 보관 코드로 복원할 수 있다.
표준 라이브러리(zlib, base64, hashlib)만 쓴다.
"""
from __future__ import annotations

import base64
import hashlib
import json
import zlib

from . import service
from .core import UserError
from .db import Ledger

PREFIX = "ALB1"
SIDE = {"owner": "o", "worker": "w"}
SIDE_BACK = {"o": "owner", "w": "worker"}
STATUS = {"pending": "p", "accepted": "a", "rejected": "r"}
STATUS_BACK = {v: k for k, v in STATUS.items()}


def _claim(text):
    """저장된 근무 주장(JSON 글) → 짧은 표기."""
    if not text:
        return None
    d = json.loads(text)
    if d.get("absent"):
        return "x"
    return [d["start"], d["end"], d.get("brk", 0)]


def _claim_back(v):
    if v is None:
        return None
    if v == "x":
        return json.dumps({"absent": True})
    return json.dumps({"start": v[0], "end": v[1], "brk": v[2]})


def pack(data: dict) -> str:
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    body = base64.urlsafe_b64encode(zlib.compress(raw, 9)).decode("ascii").rstrip("=")
    check = hashlib.sha256(raw).hexdigest()[:10]
    return f"{PREFIX}.{body}.{check}"


def unpack(code: str) -> dict:
    text = "".join(str(code or "").split())
    parts = text.split(".")
    if len(parts) != 3 or parts[0] != PREFIX:
        raise UserError("보관 코드 형식이 아니에요. 'ALB1.'으로 시작하는 코드 전체를 빠짐없이 붙여 넣어 주세요.")
    try:
        body = parts[1] + "=" * (-len(parts[1]) % 4)
        raw = zlib.decompress(base64.urlsafe_b64decode(body))
    except Exception:  # noqa: BLE001
        raise UserError("보관 코드를 읽지 못했어요. 코드가 중간에 잘리거나 바뀐 것 같아요. 전체를 다시 붙여 넣어 주세요.") from None
    if hashlib.sha256(raw).hexdigest()[:10] != parts[2]:
        raise UserError("보관 코드의 확인값이 맞지 않아요. 코드가 일부 바뀐 것 같아요. 전체를 다시 붙여 넣어 주세요.")
    return json.loads(raw)


def export_ledger(ledger: Ledger, admin_code) -> str:
    ctx = service.resolve(ledger, admin_code, need_worker=False)
    if ctx.role != "owner":
        raise UserError("장부 보관은 사장님의 관리 코드(G-로 시작)로만 할 수 있어요.")
    store = ctx.store
    workers = ledger.workers(store["id"])
    index = {w["id"]: i for i, w in enumerate(workers)}
    ok, count, head, _ = ledger.verify(store["id"])
    data = {
        "v": 1,
        "s": [store["name"], store["five_plus"], store["payday"], store["admin_code"]],
        "w": [[w["name"], w["wage"], json.loads(w["pattern"]), w["start_date"], w["end_date"], w["duty"],
               w["invite_code"], w["confirmed"]] for w in workers],
        "c": [], "l": [], "p": [],
        "h": head, "n": count,
    }
    for w in workers:
        i = index[w["id"]]
        for ch in ledger.changes(w["id"]):
            data["c"].append([i, ch["no"], ch["day"], json.loads(ch["shift"]) if ch["shift"] else None,
                              SIDE[ch["proposer"]], ch["reason"], STATUS[ch["status"]]])
        for row in ledger.q("SELECT * FROM logs WHERE worker_id=? ORDER BY day", (w["id"],)):
            data["l"].append([i, row["day"], _claim(row["worker_claim"]), _claim(row["owner_claim"])])
        for row in ledger.q("SELECT * FROM payslips WHERE worker_id=? ORDER BY month", (w["id"],)):
            data["p"].append([i, row["month"], json.loads(row["data"])])
    code = pack(data)
    if not store["readonly"]:
        ledger.set_mark(store["admin_code"], backup_seq=ledger.last_seq(store["id"]))
    return "\n".join([
        f"[장부 보관] {store['name']}",
        f"- 담은 내용: 직원 {len(workers)}명, 근무 기록 {len(data['l'])}일, 근무 변경 {len(data['c'])}건, 명세서 {len(data['p'])}건",
        f"- 보관 시점의 이력 {count}건, 검증값 {head[:8]}",
        "",
        "보관 코드(아래 한 줄 전체를 그대로 복사해 두세요)",
        code,
        "",
        "이 코드에는 가게의 관리 코드와 초대 코드가 들어 있어요. 사장님만 보관하세요(카카오톡 '나와의 채팅'에 붙여 두면 편해요).",
        "장부가 지워졌거나 관리 코드를 잊었을 때 \"이 보관 코드로 장부 복원해 줘\"라고 하면 그대로 되살리고 관리 코드도 알려 줘요.",
        "보관한 뒤에 바뀐 내용은 이 코드에 없어요. 장부가 바뀌면 사장님 화면에서 다시 보관하라고 알려 드려요.",
    ])


def import_ledger(ledger: Ledger, backup_code) -> str:
    data = unpack(backup_code)
    try:
        name, five_plus, payday, admin_code = data["s"]
        workers, changes, logs, slips = data["w"], data["c"], data["l"], data["p"]
    except (KeyError, ValueError, TypeError):
        raise UserError("보관 코드의 내용을 읽지 못했어요. 알바랑에서 만든 보관 코드인지 확인해 주세요.") from None
    with ledger.tx():
        if ledger.store_by_admin(admin_code) or ledger.worker_by_invite(admin_code):
            raise UserError(
                f"이 가게({name})는 이미 장부가 있어요. 관리 코드 {admin_code}로 그대로 쓰면 돼요. "
                "있는 장부를 덮어쓰지는 않아요."
            )
        for w in workers:
            if ledger.worker_by_invite(w[6]) or ledger.store_by_admin(w[6]):
                raise UserError("보관 코드 안의 초대 코드가 다른 장부와 겹쳐 복원할 수 없어요.")
        sid = ledger.run(
            "INSERT INTO stores (name, five_plus, payday, admin_code, readonly) VALUES (?,?,?,?,0)",
            (name, int(five_plus), int(payday), admin_code),
        )
        ids = []
        for w in workers:
            ids.append(ledger.run(
                "INSERT INTO workers (store_id, name, wage, pattern, start_date, end_date, duty, invite_code, confirmed)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (sid, w[0], int(w[1]), json.dumps(w[2]), w[3], w[4], w[5] or "", w[6], int(w[7])),
            ))
        for c in changes:
            ledger.run(
                "INSERT INTO changes (worker_id, no, day, shift, proposer, reason, status) VALUES (?,?,?,?,?,?,?)",
                (ids[c[0]], int(c[1]), c[2], json.dumps(c[3]) if c[3] else None, SIDE_BACK[c[4]], c[5] or "",
                 STATUS_BACK[c[6]]),
            )
        for row in logs:
            ledger.run("INSERT INTO logs (worker_id, day, worker_claim, owner_claim) VALUES (?,?,?,?)",
                       (ids[row[0]], row[1], _claim_back(row[2]), _claim_back(row[3])))
        for p in slips:
            ledger.run("INSERT INTO payslips (worker_id, month, data) VALUES (?,?,?)",
                       (ids[p[0]], p[1], json.dumps(p[2], ensure_ascii=False)))
        ledger.record(sid, "system", "ledger_restored",
                      {"head": data.get("h", ""), "count": data.get("n", 0), "workers": len(workers),
                       "logs": len(logs), "changes": len(changes), "payslips": len(slips)})
    return "\n".join([
        f"[장부 복원] '{name}' 장부를 되살렸어요.",
        f"- 직원 {len(workers)}명, 근무 기록 {len(logs)}일, 근무 변경 {len(changes)}건, 명세서 {len(slips)}건",
        f"- 관리 코드와 초대 코드는 보관할 때와 같아요(관리 코드 {admin_code}).",
        f"- 복원 전 이력 {data.get('n', 0)}건(검증값 {str(data.get('h', ''))[:8]})은 복원 기록 한 건으로 이어 붙였어요. "
        "이후 변경은 새 이력으로 쌓여요.",
        "",
        "이어서 할 수 있는 말(코드와 함께): \"가게 현황 보여 줘\" · \"이번 달 마감 점검해 줘\"",
    ])
