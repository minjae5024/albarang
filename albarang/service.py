"""도구 본체. 저장소(Ledger)를 받아 글을 돌려준다.

금액·시간·판정은 모두 core의 계산 결과를 옮겨 적는다. 답 끝의 다음 제안까지 여기서 만들어,
에이전트가 덧붙일 말이 없게 한다.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from . import core, rules
from .core import Day, Shift, UserError, fmt_date, fmt_minutes, won
from .db import Ledger, claim_from, normalize_code, worker_pattern

KST = timezone(timedelta(hours=9))


def today() -> date:
    """한국 시간 오늘. 테스트에서 바꿔 끼운다."""
    return datetime.now(KST).date()


DEMO_HINT = "가게가 아직 없으면 '연습용 가게 만들어 줘'라고 하거나, 사장님이 가게를 먼저 만들어 주세요."
RESTORE_HINT = ("전에 쓰던 코드라면 서버가 다시 시작되며 장부가 지워졌을 수 있어요. "
                "보관 코드(ALB1.으로 시작)가 있으면 붙여 넣어 되살릴 수 있어요.")
NO_MEMORY = "알바랑은 앞에서 한 말을 기억하지 못해요. 말할 때마다 코드를 함께 적어 주세요."


def read_date(text, label: str = "날짜", prefer: str = "") -> date:
    """'어제', '다음 주 금요일', '12월 4일'도 받는다. 오늘은 한국 시간 기준."""
    return core.read_day(text, today(), label, prefer)


def read_month(text, label: str = "월") -> tuple[int, int]:
    """'이번 달', '지난달', '11월'도 받는다. 비우면 이번 달."""
    if not str(text or "").strip():
        t = today()
        return t.year, t.month
    return core.read_month(text, today(), label)


def month_key(y: int, m: int) -> str:
    return f"{y:04d}-{m:02d}"


# ----------------------------------------------------------------------------
# 공통
# ----------------------------------------------------------------------------

@dataclass
class Ctx:
    role: str                       # owner / worker
    store: sqlite3.Row
    worker: sqlite3.Row | None

    @property
    def me(self) -> str:
        return "사장님" if self.role == "owner" else "알바"

    @property
    def other(self) -> str:
        return "알바" if self.role == "owner" else "사장님"

    @property
    def me_subj(self) -> str:
        return "사장님이" if self.role == "owner" else "알바가"

    @property
    def other_subj(self) -> str:
        return "알바가" if self.role == "owner" else "사장님이"


def resolve(ledger: Ledger, code, worker_name: str = "", need_worker: bool = True) -> Ctx:
    c = normalize_code(code)
    if not c:
        raise UserError("코드를 알려 주세요. 사장님은 관리 코드(G-로 시작), 알바는 초대 코드(A-로 시작)예요. " + DEMO_HINT)
    store = ledger.store_by_admin(c)
    if store:
        workers = ledger.workers(store["id"])
        worker = None
        name = (worker_name or "").strip()
        if name:
            exact = [w for w in workers if w["name"] == name]
            partial = [w for w in workers if name in w["name"] or w["name"] in name]
            found = exact or partial
            if len(found) != 1:
                names = ", ".join(w["name"] for w in workers) or "없음"
                raise UserError(f"'{name}' 직원을 찾지 못했어요. 등록된 직원: {names}")
            worker = found[0]
        elif len(workers) == 1:
            worker = workers[0]
        elif need_worker:
            if not workers:
                raise UserError("아직 등록된 직원이 없어요. 먼저 직원을 등록해 주세요.")
            raise UserError("어느 직원인지 이름을 알려 주세요. 등록된 직원: " + ", ".join(w["name"] for w in workers))
        return Ctx("owner", store, worker)
    worker = ledger.worker_by_invite(c)
    if worker:
        return Ctx("worker", ledger.store(worker["store_id"]), worker)
    raise UserError(f"코드 '{c}'에 해당하는 가게나 직원을 찾지 못했어요. 코드를 다시 확인해 주세요. "
                    + RESTORE_HINT + " " + DEMO_HINT)


def writable(ctx: Ctx) -> None:
    if ctx.store["readonly"]:
        raise UserError(
            "이 가게는 읽기 전용 데모 가게라 내용을 바꿀 수 없어요. "
            "'연습용 가게 만들어 줘'라고 하면 같은 내용이 든 가게를 새로 만들어 직접 바꿔 볼 수 있어요."
        )


def as_date(text: str | None) -> date | None:
    return date.fromisoformat(text) if text else None


def subj(who: str) -> str:
    """'사장님' → '사장님이', '알바' → '알바가'."""
    return "사장님이" if who == "사장님" else "알바가"


def claim_text(claim) -> str:
    if claim is None:
        return "기록 없음"
    if claim == "absent":
        return "결근"
    return claim.text()


def size_text(store) -> str:
    return "상시 5인 이상" if store["five_plus"] else "상시 5인 미만"


class Plan(tuple):
    """(요일별 근무, 시간 수만 받았는지, 보여 줄 말). anyday는 시각만 받고 요일은 받지 않은 경우."""

    anyday = False


def read_plan(text) -> Plan:
    """근무 계획 읽기. 요일·시각이 있으면 그대로, '주3일 5시간'이나 '주 15시간'이면 시간 수만 쓴다.
    '주 4일 17:00-22:00'처럼 요일 없이 일수와 시각만 있으면 그 시각으로 주 N일 일하는 것으로 본다."""
    s = str(text or "").strip()
    m = re.search(r"(?:1?\s*주(?:일)?(?:에)?)\s*(\d)\s*(?:일|회|번)\s*씩?", s)
    if m:
        n = int(m.group(1))
        rest = (s[: m.start()] + " " + s[m.end():]).strip(" ,·")
        rest = re.sub(r"^(?:하루에|하루|매일)\s*", "", rest)
        timed = re.search(r"\d\s*(?:시|:\d\d)?\s*(?:\d*\s*분|반)?\s*(?:~|–|—|-|부터)", rest)
        m2 = re.search(r"\d|오전|오후", rest)
        days = core._days_in(rest[: m2.start()]) if m2 else []
        if timed and len(days) == n:
            s = rest                      # '주 5일 월~금 9:00-18:00': 요일이 있으면 그 요일대로
        elif timed:                       # '주 4일 17:00-22:00', '평일 주 4일 17:00-22:00': 요일은 정하지 않음
            if not 1 <= n <= 7:
                raise UserError("근무 일수를 다시 확인해 주세요. 예: '주 4일 17:00-22:00'")
            shift = core.parse_shift(rest[m2.start():])
            plan = Plan(({i: shift for i in range(n)}, False, f"주 {n}일 × {shift.text()}"))
            plan.anyday = True
            return plan
    m = re.search(r"주\s*(\d)\s*(?:일|회|번)[^\d]*(\d+(?:\.\d+)?)\s*시간(?:\s*(\d+)\s*분)?", s)
    if m:
        n = int(m.group(1))
        minutes = round(float(m.group(2)) * 60) + int(m.group(3) or 0)
        if not 1 <= n <= 7 or not 0 < minutes <= 1440:
            raise UserError("근무 일수와 시간을 다시 확인해 주세요. 예: '주3일 5시간'")
        return Plan(({i: Shift(0, minutes) for i in range(n)}, True, f"주 {n}일 × 하루 {fmt_minutes(minutes)}"))
    m = re.fullmatch(r"(?:1?\s*주(?:일)?(?:에)?)\s*(\d+(?:\.\d+)?)\s*시간(?:\s*(\d+)\s*분)?", s)
    if m:
        minutes = round(float(m.group(1)) * 60) + int(m.group(2) or 0)
        if not 0 < minutes <= 7 * 1440:
            raise UserError("주 근무 시간을 다시 확인해 주세요. 예: '주 15시간'")
        return Plan(({0: Shift(0, minutes)}, True, f"주 {fmt_minutes(minutes)}"))
    # '토일 8시간', '주말 8시간씩', '월수금 하루 5시간': 요일과 하루 시간 수만 말한 경우
    m = re.fullmatch(r"(.*?[월화수목금토일말일중])(?:요일)?(?:마다|에|만)?\s*(?:하루|각)?\s*(\d+(?:\.\d+)?)\s*시간(?:\s*(\d+)\s*분)?\s*씩?", s)
    if m and not re.search(r"\d", m.group(1)):
        days = core._days_in(m.group(1))
        minutes = round(float(m.group(2)) * 60) + int(m.group(3) or 0)
        if days and 0 < minutes <= 1440:
            names = "".join(core.WEEKDAYS[d] for d in days)
            return Plan(({d: Shift(0, minutes) for d in days}, True, f"{names} 주 {len(days)}일 × 하루 {fmt_minutes(minutes)}"))
    pattern = core.parse_pattern(s)
    return Plan((pattern, False, core.pattern_text(pattern)))


def plan_words(weekly_minutes: int) -> str:
    """이어서 할 말에 넣는 근무 시간. 앞 대화를 기억하지 못하므로 문장만 보고도 계산할 수 있어야 한다."""
    return f"주 {fmt_minutes(weekly_minutes)}"


def check_wage(wage) -> int:
    try:
        w = int(str(wage).replace(",", "").replace("원", "").strip())
    except ValueError:
        raise UserError(f"시급을 숫자로 알려 주세요. 예: 10320 (받은 값: '{wage}')") from None
    if not 1000 <= w <= 1_000_000:
        raise UserError(f"시급 {w:,}원은 범위를 벗어났어요. 시간당 금액(원)을 알려 주세요.")
    return w


def year_or_today(year) -> int:
    y = int(year or 0)
    return y if y else today().year


# ----------------------------------------------------------------------------
# 장부 읽기
# ----------------------------------------------------------------------------

def accepted_changes(ledger: Ledger, worker_id: int, start: date, end: date) -> dict[date, Shift | None]:
    out: dict[date, Shift | None] = {}
    for ch in ledger.changes(worker_id, start, end, "accepted"):
        out[date.fromisoformat(ch["day"])] = claim_shift(ch["shift"])
    return out


def claim_shift(text: str | None) -> Shift | None:
    c = claim_from(text)
    return c if isinstance(c, Shift) else None


def build_days(ledger: Ledger, worker: sqlite3.Row, start: date, end: date) -> dict[date, Day]:
    pattern = worker_pattern(worker)
    w_start, w_end = as_date(worker["start_date"]), as_date(worker["end_date"])
    changes = accepted_changes(ledger, worker["id"], start, end)
    logs = {date.fromisoformat(r["day"]): r for r in ledger.logs(worker["id"], start, end)}
    days: dict[date, Day] = {}
    d = start
    while d <= end:
        employed = d >= w_start and (w_end is None or d <= w_end)
        changed = d in changes
        planned = None
        if employed:
            planned = changes[d] if changed else pattern.get(d.weekday())
        day = Day(d, planned, "none", employed=employed, changed=changed)
        row = logs.get(d)
        if row:
            wc, oc = claim_from(row["worker_claim"]), claim_from(row["owner_claim"])
            day.worker_claim, day.owner_claim = wc, oc
            if wc is None and oc is None:
                day.status = "none"
            elif wc is None or oc is None:
                day.status = "pending"
            elif wc == oc:
                day.status = "absent" if wc == "absent" else "work"
                day.actual = wc if isinstance(wc, Shift) else None
            else:
                day.status = "dispute"
        days[d] = day
        d += timedelta(days=1)
    return days


def month_result(ledger: Ledger, store, worker, year: int, month: int) -> tuple[core.PayResult, dict[date, Day]]:
    start, end = core.calc_range(year, month)
    days = build_days(ledger, worker, start, end)
    weekly = core.pattern_minutes(worker_pattern(worker))
    r = core.month_pay(year, month, worker["wage"], bool(store["five_plus"]), weekly, days,
                       as_date(worker["end_date"]))
    return r, days


def open_day_line(day: Day) -> str:
    if day.status == "dispute":
        line = f"- {fmt_date(day.d)} 이견: 알바 기록 {claim_text(day.worker_claim)} / 사장님 기록 {claim_text(day.owner_claim)}"
        return line
    if day.status == "pending":
        who = "알바" if day.worker_claim is not None else "사장님"
        claim = day.worker_claim if day.worker_claim is not None else day.owner_claim
        waiting = "사장님" if who == "알바" else "알바"
        return f"- {fmt_date(day.d)} 확인 대기: {who} 기록 {claim_text(claim)} → {waiting} 확인 필요"
    return f"- {fmt_date(day.d)} 기록 없음: 예정 {day.planned.text() if day.planned else '없음'}"


def dispute_impact(day: Day, wage: int) -> str:
    a, b = day.worker_claim, day.owner_claim
    if isinstance(a, Shift) and isinstance(b, Shift):
        diff = abs(a.worked - b.worked)
        if diff == 0:
            return "  일한 시간은 같고 시각만 달라요."
        return f"  차이 {fmt_minutes(diff)}, 기본급으로 {won(core.pay_for(diff, wage))} 차이예요."
    work = a if isinstance(a, Shift) else b
    if isinstance(work, Shift):
        return (f"  한쪽은 근무({fmt_minutes(work.worked)}, 기본급 {won(core.pay_for(work.worked, wage))}), "
                "한쪽은 결근으로 적었어요. 결근이면 그 주 주휴수당도 달라져요.")
    return ""


def pay_block(r: core.PayResult) -> list[str]:
    lines = [f"- 기본급: {fmt_minutes(r.worked_min)} × {won(r.wage)} = {won(r.base)} (근무 {r.work_days}일)"]
    if r.holiday_min:
        lines.append(f"- 주휴수당: {fmt_minutes(r.holiday_min)} × {won(r.wage)} = {won(r.holiday_pay)}")
    else:
        lines.append("- 주휴수당: 0원")
    if r.five_plus:
        lines.append(f"- 초과·연장근로 가산: {fmt_minutes(r.over_min)} × {won(r.wage)} × 50% = {won(r.over_pay)}")
        lines.append(f"- 야간근로 가산: {fmt_minutes(r.night_min)} × {won(r.wage)} × 50% = {won(r.night_pay)}")
    lines.append(f"- 합계(세전, 세금·보험을 빼기 전): {won(r.total)}")
    return lines


def week_block(r: core.PayResult) -> list[str]:
    lines = []
    for w in r.weeks:
        span = f"{w.monday.month}/{w.monday.day}-{w.sunday.month}/{w.sunday.day}"
        if w.state == "earned":
            lines.append(f"- {span}: 발생 {fmt_minutes(w.minutes)} ({w.reason})")
        elif w.state == "hold":
            lines.append(f"- {span}: 보류 ({w.reason})")
        else:
            lines.append(f"- {span}: 없음 ({w.reason})")
    return lines


# ----------------------------------------------------------------------------
# 1. 바로 계산 (가게 없이)
# ----------------------------------------------------------------------------

def estimate_lines(e: core.Estimate, label: str) -> list[str]:
    lines = [
        f"- 기본급: {fmt_minutes(e.weekly_minutes)} × {won(e.wage)} = {won(e.base)}",
    ]
    if e.holiday_min:
        lines.append(
            f"- 주휴수당: {fmt_minutes(e.holiday_min)} × {won(e.wage)} = {won(e.holiday_pay)}"
            f" (주 {fmt_minutes(e.weekly_minutes)} ÷ 40시간 × 8시간)"
        )
    else:
        lines.append(f"- 주휴수당: 0원 (주 {fmt_minutes(e.weekly_minutes)}으로 15시간 미만)")
    if e.over_pay:
        lines.append(f"- 연장근로 가산: {fmt_minutes(e.over_min)} × {won(e.wage)} × 50% = {won(e.over_pay)}")
    if e.night_pay:
        lines.append(f"- 야간근로 가산: {fmt_minutes(e.night_min)} × {won(e.wage)} × 50% = {won(e.night_pay)}")
    lines.append(f"- 한 주 합계(세전, 세금·보험을 빼기 전): {won(e.weekly_total)}")
    lines.append(f"- 한 달 환산(4.345주, 세전): {won(e.monthly_total)}")
    return lines


def net_lines(pay: int, weekly_minutes: int, year: int, title: str = "실제 받는 돈 예상") -> list[str]:
    """세전 금액에서 떼는 방식별로 실제 받는 돈을 보여 준다. 어느 방식이 맞는지는 정하지 않는다."""
    if pay <= 0:
        return []
    t = core.take_home(pay, weekly_minutes, year)
    lines = [f"{title} (가게가 떼는 방식에 따라 달라요)"]
    if not t.has_rates:
        lines.append(f"- 4대보험에 가입한 경우: {year}년 보험료율이 알바랑에 없어 계산하지 않았어요.")
    elif t.insurance_total:
        lines.append(f"- 4대보험에 가입한 경우: {won(pay)} − {won(t.insurance_total)} = {won(pay - t.insurance_total)} (소득세는 따로)")
    else:
        lines.append(f"- 4대보험에 가입한 경우: 떼는 보험료가 없어요 (한 달 약 {t.monthly_hours}시간으로 60시간 미만이라 가입 대상이 아니에요)")
    lines.append(f"- 3.3%를 떼는 경우: {won(pay)} − {won(t.tax_total)} = {won(pay - t.tax_total)}")
    lines.append(f"- 아무것도 떼지 않는 경우: {won(pay)}")
    return lines


def quick_calc(hourly_wage, schedule, five_or_more: bool = False, year: int = 0) -> str:
    wage = check_wage(hourly_wage)
    plan = read_plan(schedule)
    pattern, generic, label = plan
    y = year_or_today(year)
    e = core.estimate(wage, pattern, bool(five_or_more), y, generic, plan.anyday)
    over15 = e.weekly_minutes >= rules.WEEKLY_HOLIDAY_MIN_MINUTES
    change = "주 14시간으로 줄이면" if over15 else "주 15시간으로 늘리면"
    out = [
        "[바로 계산]",
        f"한 줄로: 한 주 {won(e.weekly_total)}, 한 달 약 {won(e.monthly_total)}이에요(세전). "
        + (f"주휴수당 {won(e.holiday_pay)}이 들어 있어요." if e.holiday_min else "주 15시간 미만이라 주휴수당은 없어요."),
        f"조건: 시급 {won(wage)} · {label} · {'상시 5인 이상' if five_or_more else '상시 5인 미만'} 사업장 · {y}년 기준",
        "",
        *estimate_lines(e, label),
    ]
    if e.notes:
        out += ["", "확인할 점", *[f"- {n}" for n in e.notes]]
    out += ["", *net_lines(e.monthly_total, e.weekly_minutes, y, "한 달에 실제 받는 돈 예상")]
    out += [
        "",
        "근거: 근로기준법 제55조(주휴), 제56조(가산), 제54조(휴게), 최저임금법",
        "주휴수당은 그 주에 일하기로 한 날을 모두 나왔을 때(개근) 생겨요.",
        "",
        "이어서 할 수 있는 말(이 문장 그대로): "
        f"\"시급 {won(wage)}인데 {plan_words(e.weekly_minutes)}에서 {change} 어떻게 돼?\" · "
        f"\"월급 {won(e.monthly_total)}이고 {plan_words(e.weekly_minutes)} 일해. 4대보험으로 얼마나 빠져?\" · "
        "\"우리 가게 장부 만들어 줘\"",
    ]
    return "\n".join(out)


def compare_plans(hourly_wage, schedule_a, schedule_b, five_or_more: bool = False, year: int = 0) -> str:
    wage = check_wage(hourly_wage)
    y = year_or_today(year)
    plan_a, plan_b = read_plan(schedule_a), read_plan(schedule_b)
    (pa, ga, la), (pb, gb, lb) = plan_a, plan_b
    ea = core.estimate(wage, pa, bool(five_or_more), y, ga, plan_a.anyday)
    eb = core.estimate(wage, pb, bool(five_or_more), y, gb, plan_b.anyday)
    diff_w, diff_m = eb.weekly_total - ea.weekly_total, eb.monthly_total - ea.monthly_total

    def signed(n: int) -> str:
        return ("+" if n > 0 else "") + won(n)

    out = [
        "[근무 계획 비교]",
        f"조건: 시급 {won(wage)} · {'상시 5인 이상' if five_or_more else '상시 5인 미만'} 사업장 · {y}년 기준",
        "",
        f"A안: {la}",
        *estimate_lines(ea, la),
        "",
        f"B안: {lb}",
        *estimate_lines(eb, lb),
        "",
        "차이(B안 − A안)",
        f"- 한 주: {signed(diff_w)}",
        f"- 한 달 환산: {signed(diff_m)}",
    ]
    ha, hb = bool(ea.holiday_min), bool(eb.holiday_min)
    if ha != hb:
        lost = "B안" if ha else "A안"
        out.append(
            f"- {lost}은 주 15시간 미만이라 주휴수당이 생기지 않아요. 주 15시간 미만이면 퇴직금과 연차 유급휴가도 적용되지 않아요."
        )
    notes = [f"A안: {n}" for n in ea.notes] + [f"B안: {n}" for n in eb.notes]
    if notes:
        out += ["", "확인할 점", *[f"- {n}" for n in notes]]
    out += [
        "",
        "근거: 근로기준법 제18조 제3항, 제55조, 제56조",
        "같은 숫자를 사장님은 인건비로, 알바는 받을 돈으로 보면 돼요. 세금과 4대보험을 빼기 전 금액이에요.",
        "",
        f"이어서 할 수 있는 말(이 문장 그대로): \"{plan_words(eb.weekly_minutes)} 일하면 주휴수당·퇴직금 대상이야?\" · \"우리 가게 장부 만들어 줘\"",
    ]
    return "\n".join(out)


ASK_KEYS = (
    ("주휴", "주휴"), ("퇴직", "퇴직금"), ("가산", "가산"), ("연장", "가산"), ("야간", "가산"), ("연차", "연차"),
    ("고용보험", "고용보험"), ("실업급여", "고용보험"), ("건강보험", "건강보험"), ("국민연금", "국민연금"),
    ("연금", "국민연금"), ("산재", "산재"), ("4대보험", "4대보험"), ("보험", "4대보험"),
)

CRITERIA = {
    "주휴": "주휴수당은 일주일에 15시간 이상 일하기로 했고, 그 주에 일하기로 한 날을 모두 나오면(개근) 받아요. 직원 5명 미만 가게도 똑같아요.",
    "퇴직금": "퇴직금은 일주일에 15시간 이상 일하기로 하고 1년 이상 계속 일하면 받아요. 직원 5명 미만 가게도 똑같아요.",
    "가산": "연장·야간 가산수당(50% 더)은 상시 근로자 5명 이상인 가게에서만 적용돼요. 5명 미만 가게는 일한 시간만큼의 시급만 받아요.",
    "연차": "연차 유급휴가는 상시 근로자 5명 이상인 가게에서 일주일에 15시간 이상 일하기로 한 경우에 생겨요.",
    "고용보험": "고용보험은 한 달 60시간(주 15시간) 이상 일하기로 하면 대상이에요. 그보다 적어도 3개월 이상 계속 일하면 대상이에요.",
    "건강보험": "건강보험(직장가입자)은 한 달 60시간 이상 일하기로 하고 1개월 이상 일하면 대상이에요.",
    "국민연금": "국민연금(사업장가입자)은 18세 이상 60세 미만이 한 달 60시간 이상 일하기로 하면 대상이에요.",
    "산재": "산재보험은 근무 시간과 관계없이 모든 근로자에게 적용되고, 보험료는 사장님이 모두 내요.",
}


def ask_key(ask) -> str:
    t = str(ask or "").replace(" ", "")
    for word, key in ASK_KEYS:
        if word in t:
            return key
    return ""


def check_eligibility(schedule="", five_or_more: bool = False, ask: str = "") -> str:
    key = ask_key(ask)
    if not str(schedule or "").strip():
        keys = [key] if key and key != "4대보험" else (
            ["고용보험", "건강보험", "국민연금", "산재"] if key == "4대보험" else ["주휴", "퇴직금", "가산", "고용보험"])
        return "\n".join([
            "[받을 수 있는 기준]",
            *[f"- {CRITERIA[k]}" for k in keys],
            "",
            "근무 시간(예: '주 3일 5시간', '월수금 10:00-15:30')을 알려 주면 대상인지 바로 판정하고, 시급까지 알려 주면 금액도 계산해 드려요.",
            "근거: 근로기준법 제18조 제3항·제55조·제56조·제60조, 근로자퇴직급여 보장법 제4조, 고용보험법 제10조",
        ])
    pattern, generic, label = read_plan(schedule)
    weekly = core.pattern_minutes(pattern)
    over15 = weekly >= rules.WEEKLY_HOLIDAY_MIN_MINUTES
    five = bool(five_or_more)
    yes, no = "대상", "대상 아님"
    monthly = Decimal(weekly) * rules.WEEKS_PER_MONTH / 60
    over60 = monthly >= 60
    monthly_hours = monthly.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    items = {
        "주휴": f"주휴수당: {yes if over15 else no} ({'주 15시간 이상. 그 주에 일하기로 한 날을 모두 나오면 받아요' if over15 else '주 15시간 미만'})",
        "퇴직금": f"퇴직금: {'1년 이상 일하면 ' + yes if over15 else no + ' (주 15시간 미만)'}",
        "가산": f"연장·야간 가산수당: {yes if five else no + ' (상시 5인 미만 사업장)'}",
        "연차": f"연차 유급휴가: {yes if (five and over15) else no + (' (상시 5인 미만 사업장)' if not five else ' (주 15시간 미만)')}",
        "기본": "최저임금, 휴게시간, 근로계약서 서면 교부, 임금명세서 교부: 근무 시간·사업장 규모와 관계없이 적용",
        "산재": "산재보험: 근무 시간과 관계없이 적용 (보험료는 사업주 부담)",
        "고용보험": f"고용보험: {('원칙적으로 ' + yes) if over60 and over15 else no + ' (월 60시간 미만 또는 주 15시간 미만). 다만 3개월 이상 계속 일하면 ' + yes}"
                    ". 2027년 1월 1일부터는 기준이 근로시간에서 보수로 바뀌어요.",
        "건강보험": f"건강보험(직장가입자): {('원칙적으로 ' + yes + ' (1개월 이상 고용)') if over60 else no + ' (한 달 60시간 미만)'}",
        "국민연금": f"국민연금(사업장가입자): {('원칙적으로 ' + yes + ' (18세 이상 60세 미만)') if over60 else no + ' (한 달 60시간 미만). 다만 3개월 이상 계속 일하면서 본인이 원하고 사장님이 동의하거나, 월 소득이 고시 금액 이상이면 ' + yes}",
    }
    out = ["[적용 대상 판정]"]
    asked = ["고용보험", "건강보험", "국민연금", "산재"] if key == "4대보험" else ([key] if key else [])
    if asked:
        out += [f"물어본 것: {items[k]}" for k in asked]
    out += [
        f"조건: {label} (일하기로 한 시간 주 {fmt_minutes(weekly)}) · {'상시 5인 이상' if five else '상시 5인 미만'} 사업장",
        "",
        *[f"- {v}" for v in items.values()],
        f"  (한 달 근무 시간은 주 {fmt_minutes(weekly)} × 4.345주 = 약 {monthly_hours}시간으로 봤어요. 보험 가입 여부는 각 공단에서 최종 확인하세요.)",
        "",
        "근거: 근로기준법 제11조·제18조 제3항·제55조·제56조·제60조, 근로자퇴직급여 보장법 제4조, "
        "고용보험법 제10조, 국민건강보험법 시행령 제9조, 국민연금법 시행령 제2조",
        "법은 4주를 평균한 주 근무 시간(소정근로시간)으로 판단해요. 여기서는 알려 준 한 주 시간을 그대로 썼어요.",
        "",
        f"이어서 할 수 있는 말(이 문장 그대로): \"시급 {won(rules.min_wage(today().year) or 10_320)}에 {plan_words(weekly)} 일하면 주급 얼마야?\" · \"퇴직금 근거 알려 줘\"",
    ]
    return "\n".join(out)


def show_basis(topic: str = "") -> str:
    key = rules.find_basis(topic)
    if not key:
        names = ", ".join(v[0] for v in rules.BASIS.values())
        return "\n".join([
            "[근거 안내]",
            f"볼 수 있는 주제: {names}",
            "",
            "이어서 할 수 있는 말: \"주휴수당 근거 알려 줘\" · \"3.3% 떼는 게 뭐야?\" · \"알바랑이 하지 않는 일 알려 줘\"",
        ])
    title, lines, law = rules.BASIS[key]
    return "\n".join([f"[근거 안내] {title}", *[f"- {line}" for line in lines], "", f"근거: {law}"])


def next_steps(situation: str = "") -> str:
    """곤란한 상황에서 기준 한 줄, 알바랑에서 지금 할 수 있는 일, 상대에게 보낼 말을 알려 준다."""
    key = rules.find_step(situation)
    if not key:
        return "\n".join([
            "[곤란할 때 할 일]",
            "어떤 상황인지 알려 주세요: " + ", ".join(v[0] for v in rules.STEPS.values()),
            "",
            "알바랑은 누가 옳은지 판정하지 않아요. 기준과 지금 할 수 있는 일을 알려 줘요. 상담은 고용노동부 고객상담센터(국번 없이 1350)에서 받을 수 있어요.",
        ])
    title, basis, steps, message, law = rules.STEPS[key]
    return "\n".join([
        f"[곤란할 때 할 일] {title}",
        *[f"기준: {b}" for b in basis],
        "",
        "알바랑에서 지금 할 수 있는 일",
        *[f"{i}. {t}" for i, t in enumerate(steps, start=1)],
        "",
        f"상대에게 보낼 말: \"{message}\"",
        "",
        "알바랑은 누가 옳은지, 신고해야 하는지 판정하지 않아요. 서로 확인해도 해결되지 않으면 고용노동부 고객상담센터(국번 없이 1350)에서 상담받을 수 있어요.",
        f"근거: {law}",
    ])


def calc_severance(hourly_wage, schedule, start_date, last_date) -> str:
    wage = check_wage(hourly_wage)
    pattern, generic, label = read_plan(schedule)
    start, last = read_date(start_date, "입사일"), read_date(last_date, "마지막 근무일")
    s = core.severance(wage, pattern, start, last)
    weekly = core.pattern_minutes(pattern)
    out = [
        "[퇴직금 예상]",
        f"조건: 시급 {won(wage)} · {label} · {start.isoformat()} 입사 · {last.isoformat()} 마지막 근무 (계속근로 {s.days}일)",
        "",
    ]
    if s.eligible:
        weekly_pay = core.pay_for(weekly + core.holiday_minutes(weekly), wage)
        out += [
            f"- 대상 여부: 대상 ({s.reason})",
            f"- 1일 평균임금(계약 기준): 주급 {won(weekly_pay)}(주휴 포함) ÷ 7일 = {won(s.daily_avg)}",
            f"- 예상 퇴직금: 1일 평균임금 × 30일 × {s.days}일 ÷ 365일 = {won(s.amount)}",
        ]
        out.append(f"- 지급 기한: {fmt_date(s.due)}까지 (마지막 근무일부터 14일로 계산, 남은 임금도 같아요)")
    else:
        out.append(f"- 대상 여부: 대상 아님 ({s.reason})")
        out.append(f"- 남은 임금 지급 기한: {fmt_date(s.due)}까지 (마지막 근무일부터 14일로 계산)")
    out += [
        "",
        "계약 조건으로 계산한 예상액이에요. 실제 퇴직금은 퇴직 전 3개월 동안 받은 임금 총액으로 계산한 평균임금으로 정해져요.",
        "근거: 근로자퇴직급여 보장법 제4조·제8조·제9조, 근로기준법 제36조. 상시 5인 미만 사업장에도 적용돼요.",
    ]
    return "\n".join(out)


# ----------------------------------------------------------------------------
# 2. 가게와 직원
# ----------------------------------------------------------------------------

def create_store(ledger: Ledger, store_name, five_or_more: bool = False, payday: int = 10) -> str:
    name = str(store_name or "").strip()
    if not 1 <= len(name) <= 30:
        raise UserError("가게 이름을 30자 안으로 알려 주세요.")
    pd = int(payday or 10)
    if not 1 <= pd <= 31:
        raise UserError("임금 지급일은 1일부터 31일 사이 날짜로 알려 주세요.")
    store = ledger.create_store(name, bool(five_or_more), pd)
    return "\n".join([
        f"[가게 만들기] '{name}' 장부를 만들었어요.",
        f"- 관리 코드(사장님용): {store['admin_code']}",
        f"- 규모: {size_text(store)} 사업장",
        f"- 임금 지급일: 매월 {pd}일",
        "",
        "관리 코드는 사장님만 보관하세요. 이 코드를 말하면 사장님 화면으로 볼 수 있어요.",
        "주민등록번호, 계좌번호, 연락처는 받지 않아요.",
        "",
        "서버가 다시 시작되면 기록이 지워질 수 있어요. 기록이 쌓이면 \"장부 보관해 줘\"로 보관 코드를 받아 두세요. 관리 코드를 잊어도 보관 코드로 되찾을 수 있어요.",
        "",
        "이어서 할 수 있는 말(코드와 함께): \"직원 등록해 줘. 민지, 시급 10,500원, 월수금 10:00-15:30 휴게30, 오늘부터\"",
    ])


def worker_summary(store, worker) -> list[str]:
    pattern = worker_pattern(worker)
    weekly = core.pattern_minutes(pattern)
    hol = core.holiday_minutes(weekly)
    period = worker["start_date"] + "부터 " + ((worker["end_date"] + "까지") if worker["end_date"] else "(기간을 정하지 않음)")
    lines = [
        f"- 이름: {worker['name']}",
        f"- 시급: {won(worker['wage'])}",
        f"- 근무: {core.pattern_text(pattern)}",
        f"- 일하기로 한 시간: 주 {fmt_minutes(weekly)}",
        f"- 계약 기간: {period}",
    ]
    if worker["duty"]:
        lines.append(f"- 업무: {worker['duty']}")
    if hol:
        lines.append(
            f"- 주휴수당: 대상. 일하기로 한 날을 모두 나온 주마다 {fmt_minutes(hol)} × {won(worker['wage'])} = "
            f"{won(core.pay_for(hol, worker['wage']))}"
        )
    else:
        lines.append("- 주휴수당: 대상 아님 (주 15시간 미만)")
    lines.append(
        "- 연장·야간 가산: " + ("대상 (상시 5인 이상)" if store["five_plus"] else "대상 아님 (상시 5인 미만)")
    )
    e = core.estimate(worker["wage"], pattern, bool(store["five_plus"]), as_date(worker["start_date"]).year)
    lines.append(f"- 개근 시 한 주 예상(세전): {won(e.weekly_total)}")
    return lines


def contract_notes(store, worker) -> list[str]:
    pattern = worker_pattern(worker)
    notes = []
    start = as_date(worker["start_date"])
    w = core.wage_issue(worker["wage"], start.year)
    if w:
        notes.append(w)
    for d, sh in pattern.items():
        b = core.break_issue(sh)
        if b:
            notes.append(f"{core.WEEKDAYS[d]}요일 {b}")
        if sh.worked > 480:
            notes.append(f"{core.WEEKDAYS[d]}요일 일한 시간 {fmt_minutes(sh.worked)}: 하루 8시간을 넘는 부분은 연장근로예요.")
    if core.pattern_minutes(pattern) > 2400:
        notes.append("주 40시간을 넘는 부분은 연장근로예요.")
    return notes


def resend(code, sentence: str) -> list[str]:
    """빠진 값을 되물을 때 쓴다. 앞 대화를 기억하지 못하므로, 받은 값을 채운 문장을 통째로 다시 보내게 한다."""
    return [
        "",
        "알바랑은 앞에서 한 말을 기억하지 못해요. 빠진 것만 따로 보내면 이어지지 않으니, "
        "아래 문장의 ○ 자리를 채워 통째로 다시 보내 주세요.",
        f"\"{str(code or '').strip().upper()} {sentence}\"",
    ]


def add_worker(ledger: Ledger, admin_code, name="", hourly_wage=0, schedule="", start_date="",
               end_date: str = "", duty: str = "") -> str:
    ctx = resolve(ledger, admin_code, need_worker=False)
    if ctx.role != "owner":
        raise UserError("직원 등록은 사장님의 관리 코드(G-로 시작)로만 할 수 있어요.")
    writable(ctx)
    nm = str(name or "").strip()
    wage_txt = str(hourly_wage if hourly_wage is not None else "").strip()
    sch, st = str(schedule or "").strip(), str(start_date or "").strip()
    if nm and len(nm) > 20:
        raise UserError("직원 이름(별칭 가능)을 20자 안으로 알려 주세요.")
    wage = check_wage(hourly_wage) if wage_txt not in ("", "0") else None
    pattern = core.parse_pattern(sch) if sch else None
    start = read_date(st, "근무 시작일") if st else None
    missing = [label for label, got in (("직원 이름", nm), ("시급", wage), ("근무 요일과 시각", pattern), ("근무 시작일", start)) if not got]
    if missing:
        got = [text for text in (
            f"이름 {nm}" if nm else "", f"시급 {wage:,}원" if wage else "",
            f"근무 {sch}" if pattern else "", f"시작일 {fmt_date(start)}" if start else "") if text]
        out = [f"[직원 등록] 아직 등록하지 않았어요. {', '.join(missing)}이 빠졌어요."]
        if got:
            out.append(f"- 받은 것: {' · '.join(got)}")
        out += resend(admin_code, "직원 등록해 줘. " + ", ".join([
            nm or "○○(이름)", f"시급 {wage:,}원" if wage else "시급 ○○원",
            sch if pattern else "○요일 ○시-○시(근무 요일과 시각)",
            f"{start.isoformat()}부터" if start else "○월 ○일부터"]))
        out.append("쉬는 시간이 있으면 근무 시각 뒤에 '휴게30'처럼 적고, 계약이 끝나는 날이 정해져 있으면 '○월 ○일까지'를 붙여 주세요.")
        return "\n".join(out)
    end = read_date(end_date, "계약 종료일") if str(end_date or "").strip() else None
    if end and end < start:
        raise UserError("계약 종료일이 시작일보다 빨라요.")
    if len(ledger.workers(ctx.store["id"])) >= 30:
        raise UserError("한 가게에 직원은 30명까지 등록할 수 있어요.")
    worker = ledger.add_worker(ctx.store["id"], nm, wage, pattern, start, end, str(duty or "").strip()[:50])
    notes = contract_notes(ctx.store, worker)
    out = [
        f"[직원 등록] '{ctx.store['name']}'에 {nm} 님을 등록했어요.",
        f"- 초대 코드({nm} 님용): {worker['invite_code']}",
        "",
        "등록한 근무 조건",
        *worker_summary(ctx.store, worker),
    ]
    if notes:
        out += ["", "확인할 점", *[f"- {n}" for n in notes]]
    out += [
        "",
        f"{nm} 님에게 보낼 말(카톡에 붙여 넣으세요)",
        f"\"{nm} 님, '{ctx.store['name']}' 근무 장부 초대 코드는 {worker['invite_code']}예요. "
        "알바랑 에이전트에 이 코드를 말하면 근무 조건을 확인하고 근무 기록을 같이 남길 수 있어요.\"",
        "",
        "근로계약서는 서면으로 써서 한 부씩 나눠 가져야 해요.",
        f"이어서 할 수 있는 말(코드와 함께): \"{nm} 근로계약서 초안 만들어 줘\" · \"가게 현황 보여 줘\"",
    ]
    return "\n".join(out)


def news(ledger: Ledger, ctx: Ctx, code: str, keep: bool = False) -> list[str]:
    """상대가 한 일. 알바랑은 먼저 알림을 보내지 못하므로, 들어왔을 때 지난번 확인 뒤의 일을 보여 준다.

    읽기 전용 데모는 여러 사람이 같은 코드를 쓰므로 어디까지 봤는지 적지 않고 최근 3건을 보여 준다.
    """
    from . import audit           # audit가 service를 쓰므로 여기서 불러온다

    store = ctx.store
    other = "worker" if ctx.role == "owner" else "owner"
    events = [e for e in ledger.events(store["id"]) if e["actor"] == other]
    if ctx.role == "worker":
        events = [e for e in events if e["worker"] == ctx.worker["name"]]

    def line(e) -> str:
        return f"- {e['at'][5:16].replace('-', '/')} {audit.describe(e)}"

    if store["readonly"]:
        recent = events[-3:]
        if not recent:
            return []
        return [f"최근 소식 ({ctx.other_subj} 한 일, 최근 {len(recent)}건)", *[line(e) for e in recent]]
    key = normalize_code(code)
    seen = ledger.mark(key)["seen_seq"]
    fresh = [e for e in events if e["seq"] > seen]
    if not keep:
        ledger.set_mark(key, seen_seq=ledger.last_seq(store["id"]))
    if not fresh:
        return [f"새 소식: 지난번 확인한 뒤로 {ctx.other_subj} 한 일이 없어요."]
    out = [f"새 소식 (지난번 확인한 뒤로 {ctx.other_subj} 한 일 {len(fresh)}건)", *[line(e) for e in fresh[-8:]]]
    if len(fresh) > 8:
        out.append(f"- 그 앞의 {len(fresh) - 8}건은 \"변경 이력 보여 줘\"로 볼 수 있어요.")
    return out


def backup_nudge(ledger: Ledger, store) -> list[str]:
    """보관한 뒤로 바뀐 내용이 쌓였으면 다시 보관하라고 알린다."""
    if store["readonly"]:
        return []
    last = ledger.last_seq(store["id"])
    backed = ledger.mark(store["admin_code"])["backup_seq"]
    if last - backed < 5:
        return []
    if backed:
        return [f"보관: 마지막으로 보관한 뒤 장부가 {last - backed}번 바뀌었어요. \"장부 보관해 줘\"로 새 보관 코드를 받아 두세요."]
    return [f"보관: 아직 보관 코드를 만든 적이 없어요(장부 변경 {last}건). 서버가 다시 시작되면 기록이 지워질 수 있으니 "
            "\"장부 보관해 줘\"로 보관 코드를 받아 두세요."]


def my_page(ledger: Ledger, code) -> str:
    ctx = resolve(ledger, code, need_worker=False)
    store = ctx.store
    if ctx.role == "owner":
        workers = ledger.workers(store["id"])
        todo, waiting = [], []
        for w in workers:
            mine, theirs = pending_items(ledger, w, "owner")
            todo += mine
            waiting += theirs
        out = [
            f"[사장님 화면] {store['name']}" + (" (읽기 전용 데모)" if store["readonly"] else ""),
            f"- 규모: {size_text(store)} 사업장 · 임금 지급일: 매월 {store['payday']}일",
            "",
            "지금 챙길 일",
            *([f"- {t}" for t in todo] or ["- 없어요."]),
        ]
        if waiting:
            out += ["", "알바의 답을 기다리는 일", *[f"- {t}" for t in waiting]]
        out += ["", *news(ledger, ctx, code)]
        out += ["", f"직원 {len(workers)}명"]
        for w in workers:
            pattern = worker_pattern(w)
            state = "조건 확인함" if w["confirmed"] else "조건 확인 전"
            out.append(f"- {w['name']}: 시급 {won(w['wage'])}, {core.pattern_text(pattern)} "
                       f"/ 초대 코드 {w['invite_code']} / {state}")
        nudge = backup_nudge(ledger, store)
        if nudge:
            out += ["", *nudge]
        out += ["", "이어서 할 수 있는 말(코드와 함께): \"지난달 근무 기록 보여 줘\" · \"민지 지난달 급여 계산해 줘\" · \"이번 달 마감 점검해 줘\""]
        return "\n".join(out)
    w = ctx.worker
    mine, theirs = pending_items(ledger, w, "worker")
    out = [
        f"[알바 화면] {store['name']}의 {w['name']} 님" + (" (읽기 전용 데모)" if store["readonly"] else ""),
        f"- 가게 규모: {size_text(store)} 사업장 · 임금 지급일: 매월 {store['payday']}일",
        "",
        "지금 챙길 일",
        *([f"- {t}" for t in mine] or ["- 없어요."]),
    ]
    if theirs:
        out += ["", "사장님의 답을 기다리는 일", *[f"- {t}" for t in theirs]]
    out += ["", *news(ledger, ctx, code)]
    out += [
        "",
        "사장님이 등록한 근무 조건",
        *worker_summary(store, w),
        "",
        "근무 조건 확인: " + ("확인했어요." if w["confirmed"] else "아직 확인하지 않았어요. 맞으면 \"조건 확인했어\"라고 말해 주세요."),
        "",
        "알아 둘 권리",
        "- 근로계약서를 서면으로 받아야 해요.",
        "- 임금을 받을 때 임금명세서를 받아야 해요.",
        "- 4시간 일하면 30분, 8시간 일하면 1시간 이상 쉬는 시간이 있어야 해요.",
    ]
    out += ["", "이어서 할 수 있는 말(코드와 함께): \"오늘 10:00-15:30 일했어, 휴게 30분\" · \"지난달 급여 계산해 줘\" · \"다음 주 금요일 쉬고 싶어\""]
    return "\n".join(out)


def pending_items(ledger: Ledger, worker, side: str) -> tuple[list[str], list[str]]:
    """(side가 처리해야 할 일, side가 상대의 답을 기다리는 일). 줄마다 이어서 할 말을 붙인다."""
    mine_items, wait_items = [], []
    who = f"{worker['name']} " if side == "owner" else ""
    name = worker["name"] if side == "owner" else "내"
    other = "알바가" if side == "owner" else "사장님이"
    for ch in ledger.changes(worker["id"], status="pending"):
        what = claim_text(claim_shift(ch["shift"])) if ch["shift"] else "휴무"
        day = fmt_date(date.fromisoformat(ch["day"]))
        reason = f", 사유: {ch['reason']}" if ch["reason"] else ""
        if ch["proposer"] != side:
            mine_items.append(f"{name} 근무 변경 요청 {ch['no']}번: {day} → {what}{reason} (답할 차례). "
                              f"말하기: \"{who}변경 요청 {ch['no']}번 수락할게\" 또는 \"… 거절할게\"")
        else:
            wait_items.append(f"{name} 근무 변경 요청 {ch['no']}번: {day} → {what}. {other} 아직 답하지 않았어요.")
    mine = "owner_claim" if side == "owner" else "worker_claim"
    theirs = "worker_claim" if side == "owner" else "owner_claim"
    waiting, disputes, sent = [], [], []
    for row in ledger.q("SELECT * FROM logs WHERE worker_id=? ORDER BY day", (worker["id"],)):
        a, b = claim_from(row[mine]), claim_from(row[theirs])
        d = date.fromisoformat(row["day"])
        if a is None and b is not None:
            waiting.append(fmt_date(d))
        elif a is not None and b is None:
            sent.append(fmt_date(d))
        elif a is not None and b is not None and a != b:
            disputes.append(fmt_date(d))
    if waiting:
        mine_items.append(f"{name} 근무 기록 확인 대기 {len(waiting)}건: " + ", ".join(waiting)
                          + f". 맞으면 말하기: \"{who}확인 대기 기록 모두 확인할게\"")
    if disputes:
        mine_items.append(f"{name} 근무 기록 이견 {len(disputes)}건: " + ", ".join(disputes)
                          + f". 말하기: \"{who}{disputes[0][:10]} 기록 어떻게 달라?\"")
    if sent:
        wait_items.append(f"{name} 근무 기록 {len(sent)}건: " + ", ".join(sent) + f". {other} 아직 확인하지 않았어요.")
    if side == "worker" and not worker["confirmed"]:
        mine_items.append("근무 조건 확인. 맞으면 말하기: \"조건 확인했어\"")
    return mine_items, wait_items


def todo(ledger: Ledger, code) -> str:
    """처리할 일과 새 소식만 짧게."""
    ctx = resolve(ledger, code, need_worker=False)
    store = ctx.store
    workers = ledger.workers(store["id"]) if ctx.role == "owner" else [ctx.worker]
    mine, waiting = [], []
    for w in workers:
        a, b = pending_items(ledger, w, ctx.role)
        mine += a
        waiting += b
    title = f"[할 일] {store['name']}" + ("" if ctx.role == "owner" else f" · {ctx.worker['name']}")
    out = [
        title,
        f"한 줄로: 지금 챙길 일이 {len(mine)}건, {ctx.other}의 답을 기다리는 일이 {len(waiting)}건이에요.",
        "",
        "지금 챙길 일",
        *([f"{i}. {t}" for i, t in enumerate(mine, start=1)] or ["- 없어요."]),
    ]
    if waiting:
        out += ["", f"{ctx.other}의 답을 기다리는 일", *[f"- {t}" for t in waiting]]
    out += ["", *news(ledger, ctx, code)]
    if ctx.role == "owner":
        nudge = backup_nudge(ledger, store)
        if nudge:
            out += ["", *nudge]
    out += ["", "알바랑은 먼저 알림을 보내지 못해요. 상대가 한 일은 이 화면의 새 소식에서 확인해 주세요. " + NO_MEMORY]
    return "\n".join(out)


def day_status(ledger: Ledger, code, date_text, worker: str = "") -> str:
    """하루의 예정, 근무 기록, 변경 요청이 어떻게 됐는지 그날 것만 짧게."""
    ctx = resolve(ledger, code, worker)
    w, store = ctx.worker, ctx.store
    d = read_date(date_text)
    day = build_days(ledger, w, d, d)[d]
    changes = ledger.changes(w["id"], d, d)
    lines, head = [], []
    if not day.employed:
        lines.append("- 계약 기간 밖인 날이에요.")
    else:
        lines.append("- 예정: " + (day.planned.text() if day.planned else "쉬는 날") + (" [합의한 변경]" if day.changed else ""))
    for ch in changes:
        what = claim_text(claim_shift(ch["shift"])) if ch["shift"] else "휴무"
        who = "사장님" if ch["proposer"] == "owner" else "알바"
        answerer = "알바" if ch["proposer"] == "owner" else "사장님"
        reason = f", 사유: {ch['reason']}" if ch["reason"] else ""
        if ch["status"] == "pending":
            lines.append(f"- 변경 요청 {ch['no']}번({subj(who)} 요청: {what}{reason}): {subj(answerer)} 아직 답하지 않았어요.")
            head.append(f"{subj(who)} 올린 변경 요청 {ch['no']}번({what if not ch['shift'] else '시간 변경'})은 {subj(answerer)} 아직 답하지 않았어요. 답이 올 때까지는 원래 예정대로예요.")
        elif ch["status"] == "accepted":
            lines.append(f"- 변경 요청 {ch['no']}번({subj(who)} 요청: {what}{reason}): 수락돼 확정됐어요.")
            head.append(f"변경 요청 {ch['no']}번({what if not ch['shift'] else '시간 변경'})은 수락됐어요.")
        else:
            lines.append(f"- 변경 요청 {ch['no']}번({subj(who)} 요청: {what}{reason}): 거절됐어요.")
            head.append(f"변경 요청 {ch['no']}번({what if not ch['shift'] else '시간 변경'})은 거절됐어요.")
    if day.status == "work":
        lines.append(f"- 근무 기록: 확정 {day.actual.text()}")
        head.append("근무 기록은 양쪽이 확인해 확정됐어요.")
    elif day.status == "absent":
        lines.append("- 근무 기록: 확정 결근")
        head.append("결근으로 확정됐어요.")
    elif day.status == "pending":
        who = "알바" if day.worker_claim is not None else "사장님"
        waiting = "사장님" if who == "알바" else "알바"
        claim = day.worker_claim if who == "알바" else day.owner_claim
        lines.append(f"- 근무 기록: {who} 기록 {claim_text(claim)}. {subj(waiting)} 아직 확인하지 않았어요.")
        head.append(f"근무 기록은 {who}만 남겼고 {waiting}의 확인을 기다려요.")
    elif day.status == "dispute":
        lines.append(f"- 근무 기록: 이견. 알바 {claim_text(day.worker_claim)} / 사장님 {claim_text(day.owner_claim)}")
        impact = dispute_impact(day, w["wage"]).strip()
        if impact:
            lines.append("  " + impact)
        head.append("근무 기록이 서로 달라요(이견). 누가 맞는지는 알바랑이 정하지 않아요.")
    else:
        lines.append("- 근무 기록: 아직 없어요.")
        if day.employed and day.planned and d <= today() and not head:
            head.append("근무 기록이 아직 없어요.")
    if not head:
        head.append("이 날은 " + ("쉬는 날이에요." if not day.planned else "예정대로 근무하는 날이고, 올라온 변경 요청이 없어요."))
    out = [f"[하루 상태] {store['name']} · {w['name']} · {fmt_date(d)}", "한 줄로: " + " ".join(head), *lines]
    say = []
    for ch in changes:
        if ch["status"] == "pending" and ch["proposer"] != ctx.role:
            say.append(f"\"변경 요청 {ch['no']}번 수락할게\"")
    if day.status == "pending" and (day.owner_claim if ctx.role == "owner" else day.worker_claim) is None:
        say.append(f"\"{d.isoformat()} 기록 확인할게\"")
    if day.status == "dispute":
        say.append(f"\"{d.isoformat()} 기록은 상대 기록으로 맞출게\"")
    if say:
        out += ["", "이어서 할 수 있는 말(코드와 함께): " + " · ".join(say)]
    return "\n".join(out)


def reissue_code(ledger: Ledger, admin_code, who) -> str:
    """코드가 새어 나갔거나 잃어버렸을 때 사장이 새 코드로 바꾼다. 이전 코드는 쓸 수 없게 된다."""
    target = str(who or "").strip()
    if not target:
        raise UserError("누구의 코드를 바꿀지 알려 주세요. 사장님 관리 코드는 '관리 코드', 알바 초대 코드는 그 직원 이름으로 말해 주세요.")
    own = target.replace(" ", "") in ("관리코드", "관리", "사장", "사장님", "내코드", "나")
    ctx = resolve(ledger, admin_code, "" if own else target, need_worker=False)
    if ctx.role != "owner":
        raise UserError("코드는 사장님의 관리 코드(G-로 시작)로만 새로 만들 수 있어요. 초대 코드를 잃어버렸거나 남이 알게 됐으면 사장님께 새 코드를 부탁하세요.")
    writable(ctx)
    if own:
        code = ledger.reissue_admin(ctx.store["id"])
        return "\n".join([
            f"[코드 새로 만들기] '{ctx.store['name']}' 관리 코드를 바꿨어요.",
            f"- 새 관리 코드(사장님용): {code}",
            "- 이전 관리 코드는 이제 쓸 수 없어요. 알바의 초대 코드는 그대로예요.",
            "",
            "전에 만든 보관 코드에는 이전 관리 코드가 들어 있어요. \"장부 보관해 줘\"로 새 보관 코드를 받아 두세요.",
        ])
    w = ctx.worker
    code = ledger.reissue_invite(w["id"])
    return "\n".join([
        f"[코드 새로 만들기] {w['name']} 님의 초대 코드를 바꿨어요.",
        f"- 새 초대 코드({w['name']} 님용): {code}",
        "- 이전 초대 코드는 이제 쓸 수 없어요. 근무 기록은 그대로예요.",
        "",
        f"{w['name']} 님에게 보낼 말: \"알바랑 초대 코드가 {code}로 바뀌었어요. 앞으로 이 코드를 써 주세요.\"",
    ])


def confirm_contract(ledger: Ledger, invite_code) -> str:
    ctx = resolve(ledger, invite_code)
    if ctx.role != "worker":
        raise UserError("근무 조건 확인은 알바의 초대 코드(A-로 시작)로 해요.")
    w = ctx.worker
    if w["confirmed"]:
        return "\n".join([f"[근무 조건 확인] {w['name']} 님은 이미 조건을 확인했어요.", "", *worker_summary(ctx.store, w)])
    writable(ctx)
    ledger.set_confirmed(w["id"])
    return "\n".join([
        f"[근무 조건 확인] {w['name']} 님이 아래 조건을 확인했어요. 사장님 화면에도 '조건 확인함'으로 보여요.",
        "",
        *worker_summary(ctx.store, w),
        "",
        "조건이 실제와 다르면 확인하지 말고 사장님께 고쳐 달라고 말해 주세요. 근로계약서는 서면으로 받아야 해요.",
        "이어서 할 수 있는 말(코드와 함께): \"오늘 10:00-15:30 일했어, 휴게 30분\" · \"이번 주 근무표 보여 줘\"",
    ])


def draft_contract(ledger: Ledger, code, worker: str = "") -> str:
    ctx = resolve(ledger, code, worker)
    store, w = ctx.store, ctx.worker
    pattern = worker_pattern(w)
    weekly = core.pattern_minutes(pattern)
    hol = core.holiday_minutes(weekly)
    five = bool(store["five_plus"])
    out = [
        "[근로계약서 초안] 단시간 근로자용",
        "아래 글을 옮겨 적고 빈칸을 채운 뒤, 서명해서 한 부씩 나눠 가지세요.",
        "",
        f"{store['name']}(대표: ________, 이하 '사업주')와 {w['name']}(이하 '근로자')는 다음과 같이 근로계약을 맺는다.",
        "",
        f"1. 근로계약기간: {w['start_date']}부터 " + (f"{w['end_date']}까지" if w["end_date"] else "기간을 정하지 않음"),
        "2. 근무 장소: ________",
        f"3. 업무 내용: {w['duty'] or '________'}",
        "4. 근로일과 근로일별 근로시간",
    ]
    for d, sh in pattern.items():
        out.append(f"   - {core.WEEKDAYS[d]}요일: {core.fmt_clock(sh.start)}-{core.fmt_clock(sh.end)}, "
                   f"휴게 {fmt_minutes(sh.brk) if sh.brk else '없음'}, 실제 근로시간 {fmt_minutes(sh.worked)}")
    out += [
        f"   - 주 소정근로시간: {fmt_minutes(weekly)}",
        "5. 휴일: 주휴일 매주 ___요일" + (" (그 주 소정근로일을 개근하면 유급)" if hol else " (주 15시간 미만으로 유급 주휴 적용 제외)"),
        "6. 임금",
        f"   - 시급: {won(w['wage'])}",
        "   - 주휴수당: " + (f"소정근로일을 개근한 주마다 주휴시간 {fmt_minutes(hol)}의 임금({won(core.pay_for(hol, w['wage']))})" if hol
                         else "해당 없음(주 15시간 미만)"),
        "   - 가산수당: " + ("연장·야간·휴일근로와 소정근로시간을 넘는 근로에 통상임금의 50% 가산" if five
                         else "상시 5인 미만 사업장으로 가산수당 규정 적용 제외"),
        f"   - 임금 지급일: 매월 {store['payday']}일 (휴일이면 그 전날)",
        "   - 지급 방법: 근로자 명의 계좌로 입금",
        "7. 연차 유급휴가: " + ("근로기준법에서 정한 대로 줌(단시간 근로자는 근로시간에 비례)" if (five and hol)
                           else "해당 없음(" + ("상시 5인 미만 사업장" if not five else "주 15시간 미만") + ")"),
        "8. 사회보험 적용: □ 고용보험 □ 산재보험 □ 국민연금 □ 건강보험 (해당하는 것에 표시)",
        "9. 근로계약서 교부: 사업주는 이 계약서를 근로자에게 한 부 준다.",
        "10. 그 밖의 사항은 근로기준법 등 노동 관계 법령에 따른다.",
        "",
        "____년 __월 __일",
        f"사업주: {store['name']} 대표 ________ (서명)   주소: ________   연락처: ________",
        f"근로자: {w['name']} (서명)   주소: ________   연락처: ________",
    ]
    notes = contract_notes(store, w)
    if notes:
        out += ["", "서명 전에 확인할 점", *[f"- {n}" for n in notes]]
    out += [
        "",
        "근거: 근로기준법 제17조, 기간제 및 단시간근로자 보호 등에 관한 법률 제17조",
        "주소와 연락처는 종이에 직접 적으세요. 알바랑은 그 정보를 받지 않아요.",
    ]
    return "\n".join(out)


# ----------------------------------------------------------------------------
# 3. 근무표와 변경
# ----------------------------------------------------------------------------

def view_week(ledger: Ledger, code, date_text: str = "", worker: str = "") -> str:
    ctx = resolve(ledger, code, worker)
    w, store = ctx.worker, ctx.store
    base = read_date(date_text) if str(date_text or "").strip() else today()
    monday, sunday = core.week_bounds(base)
    days = build_days(ledger, w, monday, sunday)
    core.mark_overtime(days)
    pending = {}
    for ch in ledger.changes(w["id"], monday, sunday, "pending"):
        pending.setdefault(date.fromisoformat(ch["day"]), []).append(ch)
    out = [
        f"[주간 근무표] {store['name']} · {w['name']} · {monday.isoformat()}(월)부터 {sunday.isoformat()}(일)까지",
    ]
    planned_min = 0
    for d in sorted(days):
        day = days[d]
        if not day.employed:
            line = f"- {fmt_date(d)}: 계약 기간 밖"
        elif day.planned:
            planned_min += day.planned.worked
            line = f"- {fmt_date(d)}: 예정 {day.planned.text()}" + (" [합의한 변경]" if day.changed else "")
        else:
            line = f"- {fmt_date(d)}: 쉬는 날" + (" [합의한 변경]" if day.changed else "")
        if day.status == "work":
            line += f" / 확정 근무 {day.actual.text()}"
            if day.over:
                line += f" (예정보다 {fmt_minutes(day.over)} 더 근무)"
        elif day.status == "absent":
            line += " / 확정 결근"
        elif day.status == "pending":
            who = "알바" if day.worker_claim is not None else "사장님"
            line += f" / {who} 기록 {claim_text(day.worker_claim if who == '알바' else day.owner_claim)} (상대 확인 대기)"
        elif day.status == "dispute":
            line += f" / 이견: 알바 {claim_text(day.worker_claim)} vs 사장님 {claim_text(day.owner_claim)}"
        for ch in pending.get(d, []):
            what = claim_text(claim_shift(ch["shift"])) if ch["shift"] else "휴무"
            who = "사장님" if ch["proposer"] == "owner" else "알바"
            line += f" / 변경 요청 {ch['no']}번({who}): {what}"
        out.append(line)
    weekly = core.pattern_minutes(worker_pattern(w))
    hol = core.holiday_minutes(weekly)
    expect = core.pay_for(planned_min, w["wage"]) + (core.pay_for(hol, w["wage"]) if hol and planned_min else 0)
    out += [
        "",
        f"이 주 예정 근로 {fmt_minutes(planned_min)}, 예정대로 개근하면 "
        f"기본급 {won(core.pay_for(planned_min, w['wage']))}"
        + (f" + 주휴수당 {won(core.pay_for(hol, w['wage']))}" if hol and planned_min else "")
        + f" = {won(expect)} (세전, 가산 제외)",
        "",
        "이어서 할 수 있는 말(코드와 함께): \"수요일 10:00-15:30 일했어, 휴게 30분\" · \"금요일 쉬고 싶어\""
        + "".join(f" · \"변경 요청 {ch['no']}번 수락할게\"" for chs in pending.values() for ch in chs
                  if ch["proposer"] != ctx.role),
    ]
    return "\n".join(out)


def propose_change(ledger: Ledger, code, date_text, change, worker: str = "", reason: str = "") -> str:
    ctx = resolve(ledger, code, worker)
    writable(ctx)
    w = ctx.worker
    d = read_date(date_text, prefer="future")
    ch_text = str(change or "").strip()
    off = ch_text.replace(" ", "") in ("휴무", "쉼", "쉬는날", "휴일", "없음", "취소", "off", "OFF")
    shift = None if off else core.parse_shift(ch_text)
    day = build_days(ledger, w, d, d)[d]
    if not day.employed:
        raise UserError(f"{fmt_date(d)}은 계약 기간({w['start_date']}부터 {(w['end_date'] + '까지') if w['end_date'] else '기간 정함 없음'}) 밖이에요.")
    if day.planned == shift:
        return f"[근무 변경] {fmt_date(d)}은 이미 {'쉬는 날' if shift is None else shift.text()}이에요. 바꿀 것이 없어요."
    for ch in ledger.changes(w["id"], d, d, "pending"):
        if claim_shift(ch["shift"]) == shift and ch["proposer"] == ctx.role:
            return f"[근무 변경] 같은 요청이 이미 {ch['no']}번으로 올라가 있어요. {ctx.other_subj} 답할 차례예요."
    ch = ledger.add_change(w["id"], d, shift, ctx.role, str(reason or "").strip()[:100])
    before = day.planned.worked if day.planned else 0
    after = shift.worked if shift else 0
    diff = after - before
    out = [
        f"[근무 변경 요청 {ch['no']}번] {w['name']} · {fmt_date(d)}",
        f"- 지금: {day.planned.text() if day.planned else '쉬는 날'}",
        f"- 바꾸면: {shift.text() if shift else '휴무(쉬는 날)'}",
    ]
    if ch["reason"]:
        out.append(f"- 사유: {ch['reason']}")
    if diff:
        out.append(f"- 그날 예정 근로 {'+' if diff > 0 else '-'}{fmt_minutes(abs(diff))}, 기본급으로 "
                   f"{'+' if diff > 0 else '-'}{won(core.pay_for(abs(diff), w['wage']))}")
    if shift:
        b = core.break_issue(shift)
        if b:
            out.append(f"- 확인할 점: {b}")
    out += [
        "",
        f"{ctx.other_subj} 수락해야 확정돼요. 미리 합의한 변경은 원래 약속한 근무로 보고, 쉬기로 합의한 날은 결근이 아니에요.",
        f"{ctx.other}에게 보낼 말: \"{fmt_date(d)} 근무 변경을 요청했어요({'휴무' if shift is None else shift.text()}). "
        f"알바랑에서 변경 요청 {ch['no']}번을 확인해 주세요.\"",
    ]
    return "\n".join(out)


def answer_change(ledger: Ledger, code, number, accept: bool = True, worker: str = "") -> str:
    ctx = resolve(ledger, code, worker, need_worker=False)
    writable(ctx)
    digits = re.sub(r"\D", "", str(number or ""))
    has_no = bool(digits) and int(digits) != 0
    if ctx.worker is None:
        # 사장이 직원 이름 없이 말했다. 번호는 직원마다 따로 매기므로, 번호가 없을 때만 답할 요청을 찾아 준다.
        workers = ledger.workers(ctx.store["id"])
        if not workers:
            raise UserError("아직 등록된 직원이 없어요. 먼저 직원을 등록해 주세요.")
        if has_no:
            raise UserError("어느 직원의 변경 요청인지 이름을 알려 주세요. 등록된 직원: " + ", ".join(x["name"] for x in workers))
        found = [(x, c) for x in workers for c in ledger.changes(x["id"], status="pending") if c["proposer"] != ctx.role]
        if not found:
            return f"[근무 변경] {ctx.me_subj} 답할 변경 요청이 없어요."
        if len(found) > 1:
            lines = [f"[근무 변경] {ctx.me_subj} 답할 요청이 {len(found)}건이에요. 직원 이름과 번호를 짚어 말해 주세요."]
            for x, c in found:
                what = claim_text(claim_shift(c["shift"])) if c["shift"] else "휴무"
                lines.append(f"- {x['name']} {c['no']}번: {fmt_date(date.fromisoformat(c['day']))} → {what}")
            lines += ["", f"말하기(코드와 함께): \"{found[0][0]['name']} 변경 요청 {found[0][1]['no']}번 수락할게\""]
            return "\n".join(lines)
        ctx.worker, digits, has_no = found[0][0], str(found[0][1]["no"]), True
    w = ctx.worker
    if not has_no:
        # 번호를 말하지 않았으면 내가 답할 요청이 하나뿐일 때 그 요청으로 본다.
        waiting = [c for c in ledger.changes(w["id"], status="pending") if c["proposer"] != ctx.role]
        if not waiting:
            return f"[근무 변경] {w['name']} 님 앞으로 {ctx.me_subj} 답할 변경 요청이 없어요."
        if len(waiting) > 1:
            lines = [f"[근무 변경] {ctx.me_subj} 답할 요청이 {len(waiting)}건이에요. 번호를 짚어 말해 주세요."]
            for c in waiting:
                what = claim_text(claim_shift(c["shift"])) if c["shift"] else "휴무"
                lines.append(f"- {c['no']}번: {fmt_date(date.fromisoformat(c['day']))} → {what}")
            lines += ["", "말하기(코드와 함께): \"변경 요청 " + str(waiting[0]["no"]) + "번 수락할게\""]
            return "\n".join(lines)
        digits = str(waiting[0]["no"])
    no = int(digits)
    ch = ledger.change(w["id"], no)
    if not ch:
        raise UserError(f"{w['name']} 님의 변경 요청 {no}번을 찾지 못했어요.")
    d = date.fromisoformat(ch["day"])
    what = claim_text(claim_shift(ch["shift"])) if ch["shift"] else "휴무(쉬는 날)"
    if ch["status"] != "pending":
        state = "수락" if ch["status"] == "accepted" else "거절"
        return f"[근무 변경] 요청 {no}번({fmt_date(d)} → {what})은 이미 {state}된 요청이에요."
    if ch["proposer"] == ctx.role:
        raise UserError(f"요청 {no}번은 {ctx.me_subj} 올린 요청이라 {ctx.other_subj} 답해야 해요.")
    if accept:
        ledger.set_change_status(ch["id"], "accepted", ctx.role)
        for other in ledger.changes(w["id"], d, d, "pending"):
            if other["id"] != ch["id"]:
                ledger.set_change_status(other["id"], "rejected", ctx.role)
        return "\n".join([
            f"[근무 변경 확정] {w['name']} · {fmt_date(d)} → {what}",
            "양쪽이 합의한 변경이라 이 날의 약속한 근무로 계산해요." if ch["shift"]
            else "양쪽이 합의한 휴무라 결근이 아니에요. 그 주의 나머지 근무일을 모두 나오면 주휴수당은 그대로 생겨요.",
            "",
            f"{ctx.other}에게 보낼 말: \"{fmt_date(d)} 근무 변경 요청 {no}번({what})을 수락했어요.\"",
            f"이어서 할 수 있는 말(코드와 함께): \"{d.isoformat()} 주 근무표 보여 줘\"",
        ])
    ledger.set_change_status(ch["id"], "rejected", ctx.role)
    return "\n".join([
        f"[근무 변경 거절] {w['name']} · {fmt_date(d)} → {what} 요청을 거절했어요. 근무표는 그대로예요.",
        "",
        f"{ctx.other}에게 보낼 말: \"{fmt_date(d)} 근무 변경 요청 {no}번({what})은 어려워요. 원래 예정대로 부탁해요.\"",
    ])


# ----------------------------------------------------------------------------
# 4. 근무 기록
# ----------------------------------------------------------------------------

def log_work(ledger: Ledger, code, date_text="", time_text="", worker: str = "") -> str:
    ctx = resolve(ledger, code, worker)
    writable(ctx)
    w = ctx.worker
    d = read_date(date_text, prefer="past") if str(date_text or "").strip() else today()
    if d > today():
        raise UserError(f"{fmt_date(d)}은 아직 오지 않은 날이에요. 근무한 뒤에 기록해 주세요. 미리 바꿀 근무는 '근무 변경 요청'으로 해요.")
    t = str(time_text or "").strip()
    if not t:
        who = f"{w['name']} " if ctx.role == "owner" else ""
        return "\n".join([
            f"[근무 기록] 아직 기록하지 않았어요. {w['name']} 님의 {fmt_date(d)} 근무 시각이 빠졌어요.",
            *resend(code, f"{who}{d.isoformat()}에 ○시부터 ○시까지 일했어"),
            "쉬는 시간이 있었으면 '휴게 30분'을 붙이고, 나오지 않은 날이면 시각 대신 '결근했어'라고 해 주세요.",
        ])
    claim: Shift | str = "absent" if t.replace(" ", "") in ("결근", "안나옴", "무단결근", "안나감") else core.parse_shift(t)
    day = build_days(ledger, w, d, d)[d]
    if not day.employed:
        raise UserError(f"{fmt_date(d)}은 계약 기간({w['start_date']}부터 {(w['end_date'] + '까지') if w['end_date'] else '기간 정함 없음'}) 밖이에요.")
    mine_before = day.owner_claim if ctx.role == "owner" else day.worker_claim
    theirs = day.worker_claim if ctx.role == "owner" else day.owner_claim
    ledger.set_claim(w["id"], d, ctx.role, claim)
    out = [f"[근무 기록] {w['name']} · {fmt_date(d)}"]
    if mine_before == claim:
        out.append(f"- {ctx.me} 기록: {claim_text(claim)} (이미 같은 내용으로 남아 있어요)")
    elif mine_before is not None:
        out.append(f"- {ctx.me} 기록을 고쳤어요: {claim_text(mine_before)} → {claim_text(claim)}")
    else:
        out.append(f"- {ctx.me} 기록: {claim_text(claim)}")
    out.append(f"- 예정: {day.planned.text() if day.planned else '쉬는 날'}" + (" [합의한 변경]" if day.changed else ""))
    if isinstance(claim, Shift):
        planned = day.planned.worked if day.planned else 0
        diff = claim.worked - planned
        if diff > 0:
            out.append(f"- 예정보다 {fmt_minutes(diff)} 더 일했어요."
                       + (" 상시 5인 이상 사업장이라 초과근로 가산 50%가 붙어요." if ctx.store["five_plus"] else ""))
        elif diff < 0:
            out.append(f"- 예정보다 {fmt_minutes(-diff)} 덜 일했어요.")
        b = core.break_issue(claim)
        if b:
            out.append(f"- 확인할 점: {b}")
    elif day.planned:
        out.append("- 일하기로 한 날의 결근으로 확정되면 그 주 주휴수당이 생기지 않아요.")
    out.append("")
    send = ""
    if theirs is None:
        out.append(f"상태: {ctx.other} 확인 대기. {ctx.other_subj} 같은 내용으로 확인하면 확정돼요.")
        send = f"{fmt_date(d)} 근무 기록을 남겼어요({claim_text(claim)}). 알바랑에서 확인해 주세요."
    elif theirs == claim:
        out.append("상태: 확정. 양쪽 기록이 같아요.")
    else:
        tmp = Day(d, day.planned, "dispute",
                  worker_claim=claim if ctx.role == "worker" else theirs,
                  owner_claim=claim if ctx.role == "owner" else theirs)
        out.append(f"상태: 이견. {ctx.other} 기록은 {claim_text(theirs)}예요.")
        impact = dispute_impact(tmp, w["wage"]).strip()
        if impact:
            out.append(impact)
        out.append("누가 맞는지는 알바랑이 정하지 않아요. 서로 확인한 뒤 한쪽이 상대 기록을 받아들이거나 기록을 고치면 확정돼요.")
        send = (f"{fmt_date(d)} 근무 기록이 서로 달라요. 제 기록은 {claim_text(claim)}이에요. "
                "알바랑에서 같이 확인해 주세요.")
    if send:
        out += ["", f"{ctx.other}에게 보낼 말(알바랑은 먼저 알림을 보내지 못해요): \"{send}\""]
    out += ["", f"이어서 할 수 있는 말(코드와 함께): \"{d.month}월 근무 기록 보여 줘\""
            + (f" · \"{d.isoformat()} 기록은 상대 기록으로 맞출게\"" if theirs is not None and theirs != claim else "")]
    return "\n".join(out)


def review_logs(ledger: Ledger, code, month, worker: str = "") -> str:
    y, m = read_month(month)
    ctx = resolve(ledger, code, worker, need_worker=False)
    if ctx.worker is None:
        workers = ledger.workers(ctx.store["id"])
        if not workers:
            raise UserError("아직 등록된 직원이 없어요. 먼저 직원을 등록해 주세요.")
        out = [f"[근무 기록 요약] {ctx.store['name']} · {y}년 {m}월"]
        for w in workers:
            r, _ = month_result(ledger, ctx.store, w, y, m)
            n_d = sum(1 for x in r.open_days if x.status == "dispute")
            n_p = sum(1 for x in r.open_days if x.status == "pending")
            n_n = sum(1 for x in r.open_days if x.status == "none")
            out.append(f"- {w['name']}: 확정 근무 {r.work_days}일({fmt_minutes(r.worked_min)}), "
                       f"확인 대기 {n_p}건, 이견 {n_d}건, 기록 없음 {n_n}건")
        out += ["", "직원 이름을 말하면 날짜별로 보여 줘요. 예: \"민지 11월 근무 기록 보여 줘\""]
        return "\n".join(out)
    w = ctx.worker
    first, last = core.month_bounds(y, m)
    start, _ = core.calc_range(y, m)
    days = build_days(ledger, w, start, last)
    core.mark_overtime(days)
    out = [f"[근무 기록] {ctx.store['name']} · {w['name']} · {y}년 {m}월"]
    counts = {"work": 0, "absent": 0, "pending": 0, "dispute": 0, "none": 0}
    for d in sorted(days):
        day = days[d]
        if d < first:
            continue
        has_log = day.status != "none"
        if not has_log and not (day.planned and day.employed):
            continue
        plan = (day.planned.text() if day.planned else "쉬는 날") + (" [합의한 변경]" if day.changed else "")
        if day.status == "work":
            counts["work"] += 1
            line = f"- {fmt_date(d)} 확정: {day.actual.text()}"
            if day.planned != day.actual:
                line += f" / 예정 {plan}"
            if day.over:
                line += f" / 예정보다 {fmt_minutes(day.over)} 더 근무"
            if day.actual.night:
                line += f" / 야간 {fmt_minutes(day.actual.night)}"
        elif day.status == "absent":
            counts["absent"] += 1
            line = f"- {fmt_date(d)} 확정 결근 / 예정 {plan}"
        elif day.status == "dispute":
            counts["dispute"] += 1
            line = open_day_line(day) + "\n" + dispute_impact(day, w["wage"])
        elif day.status == "pending":
            counts["pending"] += 1
            line = open_day_line(day)
        else:
            if d > today():
                continue
            counts["none"] += 1
            line = open_day_line(day)
        out.append(line)
    out += [
        "",
        f"요약: 확정 근무 {counts['work']}일, 확정 결근 {counts['absent']}일, 확인 대기 {counts['pending']}건, "
        f"이견 {counts['dispute']}건, 기록 없음 {counts['none']}건",
    ]
    if counts["pending"] or counts["dispute"] or counts["none"]:
        out.append("확정되지 않은 날이 있으면 급여는 임시 금액으로 계산돼요(그 날은 빼고 계산). 이견은 알바랑이 판정하지 않아요.")
    who = f"{w['name']} " if ctx.role == "owner" else ""
    say = []
    if counts["pending"]:
        say.append(f"\"{who}확인 대기 기록 모두 확인할게\"")
    first_dispute = next((d for d in sorted(days) if d >= first and days[d].status == "dispute"), None)
    if first_dispute:
        say.append(f"\"{who}{first_dispute.isoformat()} 기록은 상대 기록으로 맞출게\"")
    say.append(f"\"{who}{m}월 급여 계산해 줘\"")
    out += ["", "이어서 할 수 있는 말(코드와 함께): " + " · ".join(say)]
    return "\n".join(out)


def accept_logs(ledger: Ledger, code, date_text: str = "", month: str = "", worker: str = "") -> str:
    ctx = resolve(ledger, code, worker)
    writable(ctx)
    w = ctx.worker
    has_date = bool(str(date_text or "").strip())
    if has_date:
        d = read_date(date_text, prefer="past")
        targets = [d]
        rows = {date.fromisoformat(r["day"]): r for r in ledger.logs(w["id"], d, d)}
    elif str(month or "").strip():
        y, m = read_month(month)
        first, last = core.month_bounds(y, m)
        targets = [first + timedelta(days=i) for i in range((last - first).days + 1)]
        rows = {date.fromisoformat(r["day"]): r for r in ledger.logs(w["id"], targets[0], targets[-1])}
    else:
        # 날짜도 달도 말하지 않았으면 확인 대기 중인 기록 전체를 본다.
        rows = {date.fromisoformat(r["day"]): r
                for r in ledger.q("SELECT * FROM logs WHERE worker_id=? ORDER BY day", (w["id"],))}
        targets = sorted(rows) or [today()]
    mine_col = "owner_claim" if ctx.role == "owner" else "worker_claim"
    their_col = "worker_claim" if ctx.role == "owner" else "owner_claim"
    done, skipped = [], []
    for d in targets:
        row = rows.get(d)
        if not row:
            continue
        mine, theirs = claim_from(row[mine_col]), claim_from(row[their_col])
        if theirs is None or mine == theirs:
            continue
        if mine is not None and not has_date:
            skipped.append(d)          # 이견은 날짜를 짚어서만 맞춘다
            continue
        ledger.set_claim(w["id"], d, ctx.role, theirs, accepted=True)
        done.append((d, theirs, mine))
    title = f"[근무 기록 확인] {w['name']}"
    if not done and not skipped:
        if has_date and rows.get(targets[0]) is None:
            return f"{title} · {fmt_date(targets[0])}에는 {ctx.other_subj} 남긴 기록이 없어요."
        return f"{title} · 확인할 {ctx.other} 기록이 없어요. 이미 모두 확정됐거나 {ctx.other} 기록이 없어요."
    out = [title]
    for d, theirs, mine in done:
        if mine is None:
            out.append(f"- {fmt_date(d)} 확정: {claim_text(theirs)}")
        else:
            out.append(f"- {fmt_date(d)} 확정: {ctx.other} 기록에 맞췄어요. {claim_text(theirs)} (고치기 전 내 기록: {claim_text(mine)})")
    if skipped:
        out.append("")
        out.append("이견이 있는 날은 한꺼번에 맞추지 않았어요: " + ", ".join(fmt_date(d) for d in skipped))
        out.append(f"그날 기록을 상대 것으로 맞추려면 날짜를 짚어 말해 주세요. 예: \"{skipped[0].isoformat()} 기록은 상대 기록으로 맞출게\"")
    ref_days = [d for d, _, _ in done] or skipped or [today()]
    months = sorted({(d.year, d.month) for d in ref_days})
    out += ["", f"이어서 할 수 있는 말(코드와 함께): \"{months[-1][1]}월 급여 계산해 줘\""]
    return "\n".join(out)


# ----------------------------------------------------------------------------
# 5. 정산
# ----------------------------------------------------------------------------

def calc_pay(ledger: Ledger, code, month, worker: str = "") -> str:
    y, m = read_month(month)
    ctx = resolve(ledger, code, worker)
    w, store = ctx.worker, ctx.store
    r, _ = month_result(ledger, store, w, y, m)
    weekly = core.pattern_minutes(worker_pattern(w))
    out = [
        f"[{y}년 {m}월 급여] {store['name']} · {w['name']} · 시급 {won(w['wage'])} · {size_text(store)}",
        f"한 줄로: {w['name']} 님 {m}월 급여는 {won(r.total)}이에요(세전"
        + (", 확정)." if r.settled else f", 임시 금액). 확정되지 않은 {len(r.open_days)}일은 빼고 계산했어요."),
        "상태: " + ("확정 (양쪽이 확인한 기록만으로 계산)" if r.settled else "임시 금액 (확정되지 않은 날은 빼고 계산했어요)"),
        "",
        *pay_block(r),
        "",
        "주별 주휴",
        *(week_block(r) or ["- 이 달에 일요일이 드는 주가 없어요."]),
    ]
    if not r.settled:
        out += ["", "확정되지 않은 날 (아래 날은 금액에 넣지 않았어요)"]
        for day in r.open_days:
            out.append(open_day_line(day))
            if day.status == "dispute":
                imp = dispute_impact(day, w["wage"])
                if imp:
                    out.append(imp)
    if r.notes:
        out += ["", "확인할 점", *[f"- {n}" for n in r.notes]]
    key = month_key(y, m)
    slip = ledger.payslip(w["id"], key)
    if slip and slip["total"] == r.total and r.settled:
        out += ["", f"실제 받는 돈: 발급된 임금명세서 기준 {won(slip['net'])} (임금 총액 {won(slip['total'])} − 공제 {won(slip['deduct_total'])})"]
    else:
        net = net_lines(r.total, weekly, y)
        if net:
            out += ["", *net]
    out += [
        "",
        "계산 기준: 기본급과 가산은 이 달에 일한 날, 주휴수당은 그 주 일요일이 이 달에 드는 주.",
        "사장님과 알바가 각자 코드로 물어도 같은 금액이 나와요.",
        "",
    ]
    if ctx.role == "owner":
        if r.settled:
            out.append("사장님이 챙길 일: 임금을 줄 때 임금명세서를 함께 줘야 해요. "
                       + ("이 달 명세서는 이미 발급했어요." if slip and slip["total"] == r.total
                          else f"말하기(코드와 함께): \"{w['name']} {key} 임금명세서 발급해 줘\" "
                               "(공제가 있으면 '3.3% 떼고' 또는 '4대보험 떼고'를 붙여요)"))
        else:
            out.append("사장님이 챙길 일: 확정되지 않은 날을 알바와 확인해 주세요. 모두 확정돼야 명세서를 발급할 수 있어요. "
                       f"말하기(코드와 함께): \"{w['name']} 확인 대기 기록 모두 확인할게\"")
    else:
        if r.settled:
            out.append(f"받을 돈 확인: 실제 받은 금액을 말하면 대조해 줘요. 말하기(코드와 함께): \"{m}월분으로 70만 원 들어왔어\"")
        else:
            out.append("알바가 챙길 일: 확정되지 않은 날을 사장님과 확인해 주세요. 모두 확정되면 금액이 정해져요. "
                       "말하기(코드와 함께): \"확인 대기 기록 모두 확인할게\"")
    return "\n".join(out)


def parse_deductions(text, pay: int = 0, weekly_minutes: int = 0, year: int = 0) -> list[tuple[str, int]]:
    """공제 항목 읽기. '소득세 3000, 고용보험 5400'처럼 금액을 직접 주거나,
    '3.3%'(소득세 3% + 지방소득세 0.3%) 또는 '4대보험'(요율로 계산한 근로자 부담분)이라고 하면 계산해 넣는다."""
    s = str(text or "").strip()
    if not s or s in ("없음", "없어", "0"):
        return []
    items: list[tuple[str, int]] = []
    s = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", s)      # 3,000 → 3000
    for seg in re.split(r"[,;\n/]+", s):
        seg = seg.strip()
        if not seg:
            continue
        compact = seg.replace(" ", "")
        if re.fullmatch(r"(?:3\.3%?|삼쩜삼|사업소득(?:세)?|프리랜서)(?:공제|떼고|떼기|원천징수)?", compact):
            t = core.take_home(pay, weekly_minutes, year)
            items += [("소득세(3%)", t.income_tax), ("지방소득세(0.3%)", t.local_tax)]
            continue
        if re.fullmatch(r"(?:4대보험|사대보험|보험)(?:료)?(?:공제|떼고|떼기)?", compact):
            t = core.take_home(pay, weekly_minutes, year)
            if not t.has_rates:
                raise UserError(f"{year}년 보험료율은 알바랑에 없어요. 공제 금액을 '고용보험 5400'처럼 직접 알려 주세요.")
            if not t.insurance_total:
                raise UserError(f"이 근무 조건은 한 달 약 {t.monthly_hours}시간으로 60시간 미만이라 4대보험 가입 대상이 아니에요. "
                                "떼는 금액이 있으면 '고용보험 5400'처럼 직접 알려 주세요.")
            items += [(n, a) for n, a in (("국민연금", t.pension), ("건강보험", t.health), ("장기요양보험", t.care),
                                          ("고용보험", t.employ)) if a]
            continue
        m = re.fullmatch(r"(.+?)\s*[:=]?\s*(\d+)\s*원?", seg)
        if not m:
            raise UserError("공제 항목을 읽지 못했어요. '소득세 3000, 고용보험 5400'처럼 금액을 알려 주거나, "
                            f"'3.3%' 또는 '4대보험'이라고 말해 주세요. (받은 값: '{seg}')")
        name, amount = m.group(1).strip(" :="), int(m.group(2).replace(",", ""))
        if not name or amount < 0:
            raise UserError(f"공제 항목을 다시 확인해 주세요. (받은 값: '{seg}')")
        items.append((name[:20], amount))
    return items


def default_pay_date(year: int, month: int, payday: int) -> date:
    ny, nm = (year + 1, 1) if month == 12 else (year, month + 1)
    last = core.month_bounds(ny, nm)[1].day
    return date(ny, nm, min(payday, last))


def payslip_text(store, worker, data: dict) -> list[str]:
    out = [
        f"임금명세서 · {data['year']}년 {data['month']}월분",
        f"- 사업장: {store['name']}",
        f"- 근로자: {worker['name']} (직원 번호 {data.get('worker_no', '-')})",
        f"- 임금 지급일: {data['pay_date']}",
        "",
        "지급 항목과 계산 방법",
    ]
    for name, formula, amount in data["items"]:
        out.append(f"- {name}: {formula} = {won(amount)}")
    out.append(f"- 임금 총액: {won(data['total'])}")
    out += ["", "공제 항목"]
    if data["deductions"]:
        for name, amount in data["deductions"]:
            out.append(f"- {name}: {won(amount)}")
    else:
        out.append("- 없음")
    out += [
        f"- 공제 총액: {won(data['deduct_total'])}",
        "",
        f"실지급액: {won(data['total'])} − {won(data['deduct_total'])} = {won(data['net'])}",
    ]
    if data.get("seal"):
        out += ["", f"검증값: {data['seal']} (발급한 뒤 기록이 바뀌었는지 확인할 때 쓰는 번호예요)"]
    return out


def issue_payslip(ledger: Ledger, admin_code, month, worker: str = "", deductions: str = "", pay_date: str = "") -> str:
    y, m = read_month(month)
    ctx = resolve(ledger, admin_code, worker)
    if ctx.role != "owner":
        raise UserError("임금명세서는 사장님의 관리 코드(G-로 시작)로만 발급할 수 있어요. 알바는 \"명세서 보여 줘\"로 볼 수 있어요.")
    writable(ctx)
    w, store = ctx.worker, ctx.store
    r, _ = month_result(ledger, store, w, y, m)
    if not r.settled:
        out = [
            f"[임금명세서] {w['name']} · {y}년 {m}월분은 아직 발급할 수 없어요.",
            "확정되지 않은 날이 있어요. 양쪽이 확인한 기록으로만 명세서를 만들어요.",
            *[open_day_line(d) for d in r.open_days],
            "",
            f"이어서 할 수 있는 말(코드와 함께): \"{w['name']} 확인 대기 기록 모두 확인할게\" · "
            f"\"{w['name']} {r.open_days[0].d.isoformat()} 기록 어떻게 됐어?\"",
        ]
        return "\n".join(out)
    if r.work_days == 0 and r.total == 0:
        raise UserError(f"{y}년 {m}월에 확정된 근무가 없어 명세서를 만들 수 없어요.")
    deds = parse_deductions(deductions, r.total, core.pattern_minutes(worker_pattern(w)), y)
    computed = bool(deds) and not re.search(r"\d{3,}", str(deductions))
    deduct_total = sum(a for _, a in deds)
    if deduct_total > r.total:
        raise UserError(f"공제 총액 {won(deduct_total)}이 임금 총액 {won(r.total)}보다 커요. 공제 금액을 확인해 주세요.")
    pd = read_date(pay_date, "임금 지급일") if str(pay_date or "").strip() else default_pay_date(y, m, store["payday"])
    items = [["기본급", f"{fmt_minutes(r.worked_min)} × {won(r.wage)}", r.base]]
    if r.holiday_pay:
        items.append(["주휴수당", f"{fmt_minutes(r.holiday_min)} × {won(r.wage)}", r.holiday_pay])
    if r.over_pay:
        items.append(["초과·연장근로 가산", f"{fmt_minutes(r.over_min)} × {won(r.wage)} × 50%", r.over_pay])
    if r.night_pay:
        items.append(["야간근로 가산", f"{fmt_minutes(r.night_min)} × {won(r.wage)} × 50%", r.night_pay])
    data = {
        "year": y, "month": m, "pay_date": fmt_date(pd), "items": items, "total": r.total,
        "deductions": [[n, a] for n, a in deds], "deduct_total": deduct_total, "net": r.total - deduct_total,
        "work_days": r.work_days,
        "worker_no": [x["id"] for x in ledger.workers(store["id"])].index(w["id"]) + 1,
    }
    data = ledger.save_payslip(w["id"], f"{y:04d}-{m:02d}", data)
    out = ["[임금명세서 발급]", *payslip_text(store, w, data)]
    if not str(pay_date or "").strip():
        out += ["", f"임금 지급일은 가게 설정(매월 {store['payday']}일)에 따라 다음 달 날짜로 적었어요. 다르면 지급일을 알려 주세요."]
    if not deds:
        out.append("공제 항목은 받지 않아 '없음'으로 적었어요. 떼는 돈이 있으면 다시 발급하면서 '3.3% 떼고' 또는 '4대보험 떼고'라고 하거나, "
                   "'소득세 3000, 고용보험 5400'처럼 금액을 알려 주세요.")
    elif computed:
        out.append("공제 금액은 알바랑이 요율로 계산한 값이에요. 공단 고지액이나 세무 처리와 다르면 금액을 직접 알려 주고 다시 발급하세요. "
                   "어느 방식으로 떼는 것이 맞는지는 알바랑이 정하지 않아요.")
    if r.notes:
        out += ["", "확인할 점", *[f"- {n}" for n in r.notes]]
    out += [
        "",
        f"이 명세서는 {w['name']} 님도 초대 코드로 볼 수 있어요. 임금을 줄 때 이 내용을 서면이나 메시지로 전해 주세요.",
        f"{w['name']} 님에게 보낼 말: \"{y}년 {m}월분 임금명세서를 발급했어요. 실제 받을 돈은 {won(data['net'])}이에요. "
        f"알바랑에 초대 코드와 함께 '{m}월 명세서 보여 줘'라고 하면 볼 수 있어요.\"",
        "근거: 근로기준법 제48조 제2항, 같은 법 시행령 제27조의2",
    ]
    return "\n".join(out)


def view_payslip(ledger: Ledger, code, month, worker: str = "") -> str:
    y, m = read_month(month)
    ctx = resolve(ledger, code, worker)
    data = ledger.payslip(ctx.worker["id"], f"{y:04d}-{m:02d}")
    if not data:
        return (f"[임금명세서] {ctx.worker['name']} · {y}년 {m}월분 명세서는 아직 발급되지 않았어요. "
                "사장님이 근무 기록을 모두 확정한 뒤 발급할 수 있어요.")
    return "\n".join(["[임금명세서]", *payslip_text(ctx.store, ctx.worker, data)])


def check_received(ledger: Ledger, invite_code, month, received_amount) -> str:
    if str(month or "").strip():
        y, m = read_month(month)
    else:                               # 어느 달분인지 말하지 않았으면 지난달분으로 본다(임금은 다음 달에 들어온다)
        t = today()
        y, m = core.shift_month(t.year, t.month, -1)
    ctx = resolve(ledger, invite_code)
    if ctx.role != "worker":
        raise UserError("받은 금액 대조는 알바의 초대 코드(A-로 시작)로 해요.")
    w, store = ctx.worker, ctx.store
    try:
        got = int(str(received_amount).replace(",", "").replace("원", "").strip())
    except ValueError:
        raise UserError(f"받은 금액을 숫자(원)로 알려 주세요. 예: 700000 (받은 값: '{received_amount}')") from None
    if got < 0:
        raise UserError("받은 금액은 0원 이상이어야 해요.")
    r, _ = month_result(ledger, store, w, y, m)
    slip = ledger.payslip(w["id"], f"{y:04d}-{m:02d}")
    out = [f"[받은 금액 대조] {store['name']} · {w['name']} · {y}년 {m}월분", f"- 받은 금액: {won(got)}"]
    if slip:
        expected, basis = slip["net"], "임금명세서의 실지급액"
        out.append(f"- 임금명세서 실지급액: {won(slip['net'])} (임금 총액 {won(slip['total'])} − 공제 {won(slip['deduct_total'])})")
        if slip["total"] != r.total or not r.settled:
            out.append(f"- 참고: 명세서 발급 뒤 근무 기록이 바뀌었어요. 지금 기록으로 계산한 임금 총액은 {won(r.total)}"
                       + ("(임시)" if not r.settled else "") + "이에요. 사장님께 명세서를 다시 발급해 달라고 하세요.")
    else:
        expected, basis = r.total, "근무 기록으로 계산한 임금 총액(세전)"
        out.append(f"- 근무 기록으로 계산한 임금 총액(세전): {won(r.total)}" + (" (임시)" if not r.settled else ""))
        out.append("- 임금명세서가 아직 발급되지 않아 공제 전 금액과 비교했어요.")
    diff = got - expected
    if diff == 0:
        result = f"한 줄로: {basis}과 같아요."
    elif diff < 0:
        result = f"한 줄로: {basis}보다 {won(-diff)} 적게 들어왔어요."
    else:
        result = f"한 줄로: {basis}보다 {won(diff)} 많이 들어왔어요."
    out.insert(1, result)
    if diff != 0:
        out += ["", "항목별로 확인해 보세요", *pay_block(r)]
        if not slip:
            out.append("- 세금·4대보험 공제가 있었다면 그만큼 적게 들어올 수 있어요. 임금명세서를 요청해 공제 내역을 확인하세요.")
            net = net_lines(r.total, core.pattern_minutes(worker_pattern(w)), y, "떼는 방식별 예상 금액")
            if net:
                out += ["", *net]
        if not r.settled:
            out += ["", "확정되지 않은 날", *[open_day_line(d) for d in r.open_days]]
        if diff < 0:
            out += [
                "",
                "사장님께 보낼 말",
                f"\"{y}년 {m}월분 급여가 {won(got)} 들어왔는데, 알바랑 기록으로는 {won(expected)}이에요. "
                f"{won(-diff)} 차이가 나는데 임금명세서와 함께 확인 부탁드려요.\"",
                "",
                "서로 확인해도 해결되지 않으면 고용노동부 고객상담센터(국번 없이 1350)에서 상담받을 수 있어요.",
            ]
    return "\n".join(out)
