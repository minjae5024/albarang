"""사장용 종합: 가게 전체 인건비, 월말 마감 점검, 4대보험 예상 공제."""
from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from . import core, rules, service
from .core import UserError, fmt_date, fmt_minutes, won
from .db import Ledger


def _owner(ledger: Ledger, admin_code, what: str):
    ctx = service.resolve(ledger, admin_code, need_worker=False)
    if ctx.role != "owner":
        raise UserError(f"{what}은 사장님의 관리 코드(G-로 시작)로만 볼 수 있어요. 알바는 자기 급여를 \"급여 계산해 줘\"로 볼 수 있어요.")
    workers = ledger.workers(ctx.store["id"])
    if not workers:
        raise UserError("아직 등록된 직원이 없어요. 먼저 직원을 등록해 주세요.")
    return ctx.store, workers


def _counts(r: core.PayResult) -> tuple[int, int, int]:
    pending = sum(1 for d in r.open_days if d.status == "pending")
    dispute = sum(1 for d in r.open_days if d.status == "dispute")
    missing = sum(1 for d in r.open_days if d.status == "none")
    return pending, dispute, missing


def store_summary(ledger: Ledger, admin_code, month) -> str:
    y, m = service.read_month(month)
    store, workers = _owner(ledger, admin_code, "가게 전체 인건비")
    five = bool(store["five_plus"])
    out = [f"[가게 인건비 요약] {store['name']} · {y}년 {m}월 · {service.size_text(store)}", ""]
    head_at = 1
    tot = {"min": 0, "base": 0, "holiday": 0, "over": 0, "night": 0, "total": 0}
    open_total = 0
    for w in workers:
        r, _ = service.month_result(ledger, store, w, y, m)
        pending, dispute, missing = _counts(r)
        open_n = pending + dispute + missing
        open_total += open_n
        parts = [f"기본급 {won(r.base)}", f"주휴 {won(r.holiday_pay)}"]
        if five:
            parts.append(f"가산 {won(r.over_pay + r.night_pay)}")
        state = "확정" if r.settled else f"임시(미확정 {open_n}일)"
        out.append(f"- {w['name']}: {won(r.total)} = " + " + ".join(parts)
                   + f" · 근무 {r.work_days}일 {fmt_minutes(r.worked_min)} · {state}")
        tot["min"] += r.worked_min
        tot["base"] += r.base
        tot["holiday"] += r.holiday_pay
        tot["over"] += r.over_pay
        tot["night"] += r.night_pay
        tot["total"] += r.total
    out[head_at] = (f"한 줄로: {m}월 인건비는 {won(tot['total'])}이에요(세전"
                    + (f", 확정되지 않은 {open_total}일은 빼고 계산)." if open_total else ", 모두 확정)."))
    out += [
        "",
        f"합계(세전): {won(tot['total'])}",
        f"- 기본급 {won(tot['base'])} · 주휴수당 {won(tot['holiday'])}"
        + (f" · 초과·연장 가산 {won(tot['over'])} · 야간 가산 {won(tot['night'])}" if five else ""),
        f"- 총 근무 {fmt_minutes(tot['min'])}",
    ]
    if tot["base"]:
        share = (Decimal(tot["holiday"]) * 100 / Decimal(tot["total"])).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        out.append(f"- 주휴수당이 인건비의 {share}%예요.")
    if open_total:
        out.append(f"- 확정되지 않은 날이 {open_total}일 있어 그 날은 금액에 넣지 않았어요. 확정되면 합계가 늘어날 수 있어요.")
    out += [
        "",
        "확정된 근무 기록만으로 계산한 금액이에요. 세금과 4대보험 사업주 부담분은 넣지 않았어요.",
        "",
        f"이어서 할 수 있는 말(코드와 함께): \"{m}월 마감 점검해 줘\" · \"{workers[0]['name']} {m}월 급여 자세히 보여 줘\"",
    ]
    return "\n".join(out)


def month_close(ledger: Ledger, admin_code, month, confirm: bool = False) -> str:
    """confirm이면 사장이 아직 확인하지 않은 알바 기록(확인 대기)을 확정한 뒤 점검한다.
    이견은 대신 맞추지 않고, 명세서도 대신 발급하지 않는다. 무엇을 확정했는지 답 첫머리에 적는다."""
    y, m = service.read_month(month)
    store, workers = _owner(ledger, admin_code, "월말 마감 점검")
    first, last = core.month_bounds(y, m)
    key = f"{y:04d}-{m:02d}"
    confirmed: list[str] = []
    if confirm:
        if store["readonly"]:
            raise UserError(
                "이 가게는 읽기 전용 데모 가게라 기록을 확정할 수 없어요. \"마감 점검해 줘\"로 상태만 보거나, "
                "'연습용 가게 만들어 줘'로 같은 내용이 든 가게를 새로 만들어 해 보세요."
            )
        start, _ = core.calc_range(y, m)          # 주휴 계산에 드는 앞 달 끝 주까지 본다
        with ledger.tx():
            for w in workers:
                for row in ledger.logs(w["id"], start, last):
                    theirs, mine = service.claim_from(row["worker_claim"]), service.claim_from(row["owner_claim"])
                    if mine is None and theirs is not None:
                        d = date.fromisoformat(row["day"])
                        ledger.set_claim(w["id"], d, "owner", theirs, accepted=True)
                        confirmed.append(f"- {w['name']} {fmt_date(d)} 확정: {service.claim_text(theirs)}")
    out = [f"[월말 마감{'' if confirm else ' 점검'}] {store['name']} · {y}년 {m}월"]
    if confirm:
        out += [f"이번에 확정한 기록 {len(confirmed)}건 (알바가 남기고 사장님 확인을 기다리던 기록)",
                *(confirmed or ["- 없어요. 확인을 기다리던 기록이 없었어요."]), "", "지금 상태"]
    todo: list[str] = []
    ready = 0
    for w in workers:
        r, _ = service.month_result(ledger, store, w, y, m)
        pending, dispute, missing = _counts(r)
        slip = ledger.payslip(w["id"], key)
        requests = [ch for ch in ledger.changes(w["id"], first, last, "pending")]
        line = f"- {w['name']}: 확정 근무 {r.work_days}일"
        if pending:
            line += f", 확인 대기 {pending}건"
        if dispute:
            line += f", 이견 {dispute}건"
        if missing:
            line += f", 기록 없음 {missing}건"
        if requests:
            line += f", 답하지 않은 변경 요청 {len(requests)}건"
        if r.settled and slip and slip["total"] == r.total:
            line += f" → 마감 완료 (명세서 발급됨, 임금 총액 {won(r.total)}, 검증값 {slip.get('seal', '-')})"
            ready += 1
        elif r.settled and slip:
            line += f" → 명세서를 다시 발급해야 해요 (명세서 {won(slip['total'])}, 지금 기록 {won(r.total)})"
            todo.append(f"{w['name']} 명세서 다시 발급: \"{w['name']} {key} 임금명세서 발급해 줘\"")
        elif r.settled:
            line += f" → 기록 확정, 명세서 발급 전 (임금 총액 {won(r.total)})"
            todo.append(f"{w['name']} 명세서 발급: \"{w['name']} {key} 임금명세서 발급해 줘\"")
        else:
            line += f" → 미확정 (임시 {won(r.total)})"
        out.append(line)
        pend_days = [d for d in r.open_days if d.status == "pending"]
        mine = [d for d in pend_days if d.owner_claim is None]
        theirs = [d for d in pend_days if d.owner_claim is not None]
        if mine:
            todo.append(f"{w['name']} 확인 대기 {len(mine)}건 확인: \"{w['name']} {key} 확인 대기 기록 모두 확인할게\"")
        if theirs:
            todo.append(f"{w['name']}에게 확인 요청: " + ", ".join(fmt_date(d.d) for d in theirs)
                        + " (사장님 기록만 있어요)")
        for d in r.open_days:
            if d.status == "dispute":
                todo.append(f"{w['name']} {fmt_date(d.d)} 이견: 알바 {service.claim_text(d.worker_claim)} / "
                            f"사장님 {service.claim_text(d.owner_claim)}. {w['name']}와 확인한 뒤 한쪽으로 맞추세요")
            elif d.status == "none":
                todo.append(f"{w['name']} {fmt_date(d.d)} 기록 없음: 근무했으면 시간을, 안 했으면 결근으로 기록하세요")
        for ch in requests:
            todo.append(f"{w['name']} 변경 요청 {ch['no']}번({fmt_date(date.fromisoformat(ch['day']))})에 답하기")
    out += ["", f"마감 완료 {ready}명 / 전체 {len(workers)}명"]
    if todo:
        out += ["", "남은 일", *[f"{i}. {t}" for i, t in enumerate(todo, start=1)]]
    else:
        out += ["", "남은 일이 없어요. 이 달 마감이 끝났어요."]
    out += [
        "",
        f"임금 지급일은 매월 {store['payday']}일이에요. 임금을 줄 때 임금명세서를 함께 줘야 해요.",
        "",
        *service.backup_nudge(ledger, store),
        f"이어서 할 수 있는 말(코드와 함께): \"{m}월 가게 인건비 요약해 줘\" · \"장부 보관해 줘\"",
    ]
    return "\n".join(out)


def estimate_deductions(monthly_pay, schedule, year: int = 0) -> str:
    try:
        pay = int(str(monthly_pay).replace(",", "").replace("원", "").strip())
    except ValueError:
        raise UserError(f"한 달 임금(세전)을 숫자로 알려 주세요. 예: 800000 (받은 값: '{monthly_pay}')") from None
    if not 0 < pay <= 100_000_000:
        raise UserError("한 달 임금(세전)을 원 단위 숫자로 알려 주세요.")
    pattern, _, label = service.read_plan(schedule)
    y = service.year_or_today(year)
    rate = rules.insurance(y)
    if rate is None:
        raise UserError(f"{y}년 보험료율은 알바랑에 없어요. 2026년이나 2027년으로 물어봐 주세요.")
    weekly = core.pattern_minutes(pattern)
    t = core.take_home(pay, weekly, y)
    over60, employ_on = t.over60, t.employ_on
    pension, health, care, employ, total = t.pension, t.health, t.care, t.employ, t.insurance_total

    def pct(d: Decimal) -> str:
        return f"{(d * 100).normalize():f}%"

    out = [
        "[실제 받는 돈 예상]",
        f"한 줄로: 세전 {won(pay)}에서 4대보험에 가입했으면 {won(pay - total)}, 3.3%를 떼면 {won(pay - t.tax_total)}, "
        f"아무것도 안 떼면 {won(pay)}을 받아요.",
        f"조건: 한 달 임금(세전) {won(pay)} · {label} (한 달 약 {t.monthly_hours}시간) · {y}년 요율",
        "",
        "① 4대보험에 가입한 경우 (근로자 부담분)",
        f"- 국민연금: " + (f"{won(pay)} × {pct(rate['pension'])} = {won(pension)}" if over60
                        else "대상 아님 (한 달 60시간 미만. 3개월 이상 일하며 본인이 원하고 사장님이 동의하면 가입 가능)"),
        f"- 건강보험: " + (f"{won(pay)} × {pct(rate['health'])} = {won(health)}" if over60
                        else "대상 아님 (한 달 60시간 미만)"),
        f"- 장기요양보험: " + (f"건강보험료 {won(health)} × {pct(rate['care_ratio'])} = {won(care)}" if over60
                          else "대상 아님 (건강보험 대상이 아님)"),
        f"- 고용보험: " + (f"{won(pay)} × {pct(rate['employment'])} = {won(employ)}" if employ_on
                        else "대상 아님 (월 60시간 미만 또는 주 15시간 미만). 3개월 이상 계속 일하면 대상이에요"),
        "- 산재보험: 근로자 부담 없음 (사업주가 전액 부담, 근무 시간과 관계없이 적용)",
        f"- 근로자 부담 예상 합계: {won(total)}",
        f"- 예상 수령액(소득세 빼기 전): {won(pay)} − {won(total)} = {won(pay - total)}",
        "",
        "② 3.3%를 떼는 경우 (사업소득으로 처리)",
        f"- 소득세: {won(pay)} × 3% = {won(t.income_tax)} (10원 미만 버림)",
        f"- 지방소득세: 소득세 {won(t.income_tax)} × 10% = {won(t.local_tax)} (10원 미만 버림)",
        f"- 예상 수령액: {won(pay)} − {won(t.tax_total)} = {won(pay - t.tax_total)}",
        "",
        f"③ 아무것도 떼지 않는 경우: {won(pay)}",
        "",
        "예상액이에요. 실제 보험료는 공단이 정한 기준소득월액·보수월액과 상·하한, 비과세 금액에 따라 달라져요.",
        "①의 소득세(근로소득 간이세액표)는 계산하지 않았어요. 가입 여부는 각 공단에서 최종 확인하세요.",
        "3.3%는 프리랜서 같은 사업소득에 쓰는 방식이에요. 알바에게 어느 방식이 맞는지는 알바랑이 정하지 않아요. "
        "궁금하면 국세청(126)이나 고용노동부(1350)에 물어보세요.",
    ]
    if rate["note"]:
        out.append(rate["note"])
    out += [
        "근거: 국민연금법 제88조와 부칙, 국민건강보험법 시행령 제44조, 노인장기요양보험법 시행령 제4조, "
        "고용보험 및 산업재해보상보험의 보험료징수 등에 관한 법률 시행령 제12조, 소득세법 제129조 제1항 제3호, 지방세법 제103조의13",
        "",
        "이어서 할 수 있는 말(사장님, 코드와 함께): \"민지 11월 임금명세서 4대보험 떼고 발급해 줘\" 또는 \"… 3.3% 떼고 발급해 줘\"",
    ]
    return "\n".join(out)
