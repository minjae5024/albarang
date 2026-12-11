"""변경 이력 보기와 무결성 검증.

이력은 덧붙이기만 한다. 각 이력은 앞 이력의 해시를 이어 붙인 해시를 가져,
중간을 고치면 그 뒤가 모두 어긋난다.
"""
from __future__ import annotations

import json
from datetime import date

from . import core, service
from .core import Shift, UserError, fmt_date, won
from .db import Ledger

ACTOR = {"owner": "사장님", "worker": "알바", "system": "알바랑"}
MAX_LINES = 60
LOG_KINDS = ("log_recorded", "log_accepted", "change_answered")


def _claim_text(data) -> str:
    if data is None:
        return "기록 없음"
    if data.get("absent"):
        return "결근"
    return Shift.from_json(data).text()


def _day(text: str) -> str:
    return fmt_date(date.fromisoformat(text))


def describe(e) -> str:
    """이력 한 건을 사람이 읽을 글로."""
    d = json.loads(e["detail"])
    name, kind = e["worker"], e["kind"]
    if kind == "store_created":
        size = "상시 5인 이상" if d["five_plus"] else "상시 5인 미만"
        return f"가게 장부 '{d['name']}' 만듦 ({size}, 임금 지급일 매월 {d['payday']}일)"
    if kind == "worker_added":
        pattern = {int(k): Shift.from_json(v) for k, v in d["pattern"].items()}
        return f"{name} 등록: 시급 {won(d['wage'])}, {core.pattern_text(pattern)}, {d['start']}부터"
    if kind == "contract_confirmed":
        return f"{name} 근무 조건 확인"
    if kind == "change_proposed":
        what = Shift.from_json(d["shift"]).text() if d["shift"] else "휴무"
        reason = f" (사유: {d['reason']})" if d.get("reason") else ""
        return f"{name} 근무 변경 요청 {d['no']}번: {_day(d['day'])} → {what}{reason}"
    if kind == "change_answered":
        result = "수락" if d["result"] == "accepted" else "거절"
        return f"{name} 근무 변경 요청 {d['no']}번 {result} ({_day(d['day'])})"
    if kind in ("log_recorded", "log_accepted"):
        head = "상대 기록을 받아들임" if kind == "log_accepted" else "근무 기록"
        before = f" (고치기 전: {_claim_text(d['before'])})" if d.get("before") else ""
        return f"{name} {_day(d['day'])} {head}: {_claim_text(d['after'])}{before}"
    if kind == "payslip_issued":
        return f"{name} {d['month']} 임금명세서 발급: 임금 총액 {won(d['total'])}, 실지급액 {won(d['net'])}"
    if kind == "code_reissued":
        return "관리 코드를 새로 만듦" if d.get("target") == "owner" else f"{name} 초대 코드를 새로 만듦"
    if kind == "ledger_restored":
        return f"보관 코드로 장부 복원 (복원 전 이력 {d.get('count', 0)}건, 복원 전 검증값 {str(d.get('head', ''))[:8]})"
    return kind


def event_line(e) -> str:
    return f"- #{e['seq']} {e['at'][:16]} {ACTOR.get(e['actor'], e['actor'])}: {describe(e)} [{e['hash'][:8]}]"


def _subject(e) -> str:
    """이력이 다루는 날짜(없으면 이력이 남은 날)."""
    d = json.loads(e["detail"])
    if d.get("day"):
        return d["day"]
    if d.get("month"):
        return d["month"] + "-00"
    return e["at"][:10]


def _read_month(month):
    return service.read_month(month)


def view_history(ledger: Ledger, code, month: str = "", date_text: str = "", worker: str = "") -> str:
    ctx = service.resolve(ledger, code, worker, need_worker=False)
    events = ledger.events(ctx.store["id"])
    total = len(events)
    title = f"[변경 이력] {ctx.store['name']}"
    if ctx.role == "worker":
        events = [e for e in events if e["worker"] == ctx.worker["name"]]
        title += f" · {ctx.worker['name']}"
    elif str(worker or "").strip():
        events = [e for e in events if e["worker"] == ctx.worker["name"]]
        title += f" · {ctx.worker['name']}"
    has_date = bool(str(date_text or "").strip())
    has_month = bool(str(month or "").strip())
    if has_date:
        d = service.read_date(date_text, prefer="past").isoformat()
        events = [e for e in events if _subject(e) == d]
        title += f" · {d}"
    elif has_month:
        y, m = _read_month(month)
        prefix = f"{y:04d}-{m:02d}"
        events = [e for e in events if _subject(e).startswith(prefix)]
        title += f" · {y}년 {m}월"
    shown = events
    note = ""
    if not has_date and not has_month and len(events) > 30:
        shown = events[-30:]
        note = f"최근 30건만 보여 줘요(해당 {len(events)}건). 달이나 날짜를 말하면 그때 이력만 볼 수 있어요."
    elif len(events) > MAX_LINES:
        shown = events[-MAX_LINES:]
        note = f"최근 {MAX_LINES}건만 보여 줘요(해당 {len(events)}건). 날짜를 짚으면 그날 이력만 볼 수 있어요."
    ok, count, head, broken = ledger.verify(ctx.store["id"])
    out = [title]
    out += [event_line(e) for e in shown] or ["- 해당하는 이력이 없어요."]
    if note:
        out += ["", note]
    out += [
        "",
        f"가게 전체 이력 {total}건 · 마지막 검증값 {head[:8]}"
        + (" · 이력 검증 통과" if ok else f" · 경고: #{broken}번 이력부터 검증값이 맞지 않아요"),
        "이력은 지우거나 고칠 수 없고 덧붙이기만 돼요. 줄 끝의 [ ]는 그 줄까지의 검증값이에요. 중간을 고치면 그 뒤 검증값이 모두 달라져요.",
        "",
        "이어서 할 수 있는 말(코드와 함께): \"장부 이력 검증해 줘\" · \"지난달 명세서 검증해 줘\"",
    ]
    return "\n".join(out)


def verify_ledger(ledger: Ledger, code) -> str:
    ctx = service.resolve(ledger, code, need_worker=False)
    ok, count, head, broken = ledger.verify(ctx.store["id"])
    out = [f"[장부 이력 검증] {ctx.store['name']}"]
    if ok:
        out += [
            f"- 결과: 통과. 이력 {count}건을 처음부터 다시 계산했고, 저장된 뒤 고쳐진 곳이 없어요.",
            f"- 마지막 검증값: {head[:8]}",
            "",
            "사장님과 알바가 각자 코드로 검증해 같은 검증값이 나오면 같은 장부를 보고 있는 거예요.",
        ]
    else:
        out += [
            f"- 결과: 불일치. #{broken}번 이력부터 검증값이 맞지 않아요. 그 앞의 {count}건은 맞아요.",
            "- 이력이 저장된 뒤에 바뀌었을 수 있어요. 그 뒤 기록은 서로 다시 확인해 주세요.",
        ]
    return "\n".join(out)


def verify_payslip(ledger: Ledger, code, month, worker: str = "", seal: str = "") -> str:
    y, m = _read_month(month)
    ctx = service.resolve(ledger, code, worker)
    w, store = ctx.worker, ctx.store
    data = ledger.payslip(w["id"], f"{y:04d}-{m:02d}")
    title = f"[임금명세서 검증] {store['name']} · {w['name']} · {y}년 {m}월분"
    if not data:
        return f"{title}\n- 이 달 명세서는 아직 발급되지 않았어요."
    out = [title, f"- 명세서 검증값: {data.get('seal', '없음')} (발급 {data.get('issued_at', '')[:16]})"]
    given = "".join(ch for ch in str(seal or "").lower() if ch.isalnum())
    if given:
        if given == data.get("seal"):
            out.append("- 받은 명세서의 검증값과 같아요. 장부에 저장된 그 명세서가 맞아요.")
        else:
            out.append(f"- 받은 명세서의 검증값({given})과 달라요. 다른 달이거나 다시 발급되기 전의 명세서일 수 있어요.")
    events = ledger.events(store["id"])
    by_seq = {e["seq"]: e for e in events}
    issued = by_seq.get(data.get("seal_seq"))
    ok, _, _, broken = ledger.verify(store["id"])
    r, _ = service.month_result(ledger, store, w, y, m)
    if issued is None or issued["kind"] != "payslip_issued":
        out.append("- 복원된 장부라 발급 당시 이력과 직접 대조할 수 없어요. 지금 기록으로 다시 계산한 금액과 비교했어요.")
        later = []
    else:
        if issued["hash"][:8] != data.get("seal") or (not ok and broken <= issued["seq"]):
            out.append("- 경고: 발급 기록이 명세서 검증값과 맞지 않아요. 발급 뒤 이력이 바뀌었을 수 있어요.")
        else:
            out.append("- 발급 기록과 명세서 검증값이 같아요. 발급할 때까지의 이력은 그대로예요.")
        start, last = core.calc_range(y, m)
        later = []
        for e in events:
            if e["seq"] <= issued["seq"] or e["worker"] != w["name"] or e["kind"] not in LOG_KINDS:
                continue
            day = json.loads(e["detail"]).get("day", "")
            if start.isoformat() <= day <= last.isoformat():
                later.append(e)
    if later:
        out += ["", f"발급 뒤에 바뀐 이 달 기록 {len(later)}건", *[event_line(e) for e in later]]
    if r.total != data["total"] or not r.settled:
        state = "임시" if not r.settled else "확정"
        out += [
            "",
            f"결과: 다시 발급이 필요해요. 명세서의 임금 총액은 {won(data['total'])}인데, "
            f"지금 기록으로 계산하면 {won(r.total)}({state})이에요.",
        ]
    elif later:
        out += ["", "결과: 발급 뒤 기록이 바뀌었지만 임금 총액은 같아요. 명세서를 다시 발급하면 검증값이 새로 붙어요."]
    else:
        out += ["", f"결과: 통과. 발급 뒤 바뀐 기록이 없고, 지금 기록으로 계산한 임금 총액도 {won(r.total)}으로 같아요."]
    return "\n".join(out)
