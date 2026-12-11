"""입력 읽기와 급여 계산. 순수 함수만 둔다(시각·난수·저장소·외부 호출 없음).

시간은 모두 '분' 정수로, 돈은 '원' 정수로 다룬다. 같은 입력이면 항상 같은 결과가 나온다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from . import rules

WEEKDAYS = "월화수목금토일"


class UserError(Exception):
    """이용자에게 그대로 보여 줄 안내. 도구는 이 예외를 글로 바꿔 돌려준다."""


# ----------------------------------------------------------------------------
# 글자 만들기
# ----------------------------------------------------------------------------

def won(n: int) -> str:
    return f"{n:,}원"


def fmt_minutes(m: int) -> str:
    """분 → '4시간 30분'."""
    sign = "-" if m < 0 else ""
    m = abs(m)
    h, r = divmod(m, 60)
    if h and r:
        return f"{sign}{h}시간 {r}분"
    if h:
        return f"{sign}{h}시간"
    return f"{sign}{r}분"


def fmt_clock(m: int) -> str:
    """자정부터의 분 → '09:30'. 다음 날로 넘어가면 '익일 02:00'."""
    prefix = ""
    if m >= 1440:
        prefix = "익일 "
        m -= 1440
    return f"{prefix}{m // 60:02d}:{m % 60:02d}"


def fmt_date(d: date) -> str:
    return f"{d.isoformat()}({WEEKDAYS[d.weekday()]})"


def pay_for(minutes: int, wage: int, rate: Decimal = Decimal(1)) -> int:
    """분 × 시급 × 배율을 원 단위로 반올림."""
    amount = Decimal(minutes) * Decimal(wage) * rate / Decimal(60)
    return int(amount.quantize(Decimal(1), rounding=ROUND_HALF_UP))


# ----------------------------------------------------------------------------
# 입력 읽기
# ----------------------------------------------------------------------------

def parse_date(text, label: str = "날짜") -> date:
    s = str(text or "").strip()
    nums = re.findall(r"\d+", s)
    try:
        if len(nums) == 1 and len(nums[0]) == 8:
            y, m, d = int(nums[0][:4]), int(nums[0][4:6]), int(nums[0][6:])
        elif len(nums) == 3:
            y, m, d = (int(n) for n in nums)
        else:
            raise ValueError
        if y < 100:
            raise ValueError
        return date(y, m, d)
    except ValueError:
        raise UserError(f"{label}를 읽지 못했어요. 2026-11-03처럼 연-월-일로 알려 주세요. (받은 값: '{s}')") from None


def parse_month(text, label: str = "월") -> tuple[int, int]:
    s = str(text or "").strip()
    nums = re.findall(r"\d+", s)
    try:
        if len(nums) == 1 and len(nums[0]) == 6:
            y, m = int(nums[0][:4]), int(nums[0][4:])
        elif len(nums) >= 2:
            y, m = int(nums[0]), int(nums[1])
        else:
            raise ValueError
        if y < 2000 or not 1 <= m <= 12:
            raise ValueError
        return y, m
    except ValueError:
        raise UserError(f"{label}을 읽지 못했어요. 2026-11처럼 연-월로 알려 주세요. (받은 값: '{s}')") from None


_REL_DAYS = (("그저께", -2), ("그제", -2), ("어제", -1), ("오늘", 0), ("내일", 1), ("모레", 2))
_REL_WEEKS = (("다다음주", 2), ("다음주", 1), ("담주", 1), ("지지난주", -2), ("지난주", -1), ("저번주", -1),
              ("이번주", 0), ("금주", 0))


def read_day(text, today: date, label: str = "날짜", prefer: str = "") -> date:
    """이용자가 말한 날짜를 읽는다. 연-월-일뿐 아니라 '어제', '다음 주 금요일', '12월 4일', '4일'도 받는다.

    prefer: 요일만 말했을 때 'past'면 오늘이나 그 전의 가장 가까운 요일, 'future'면 오늘이나 그 뒤의 가장 가까운 요일.
    """
    s = str(text or "").strip()
    compact = s.replace(" ", "")
    if not compact:
        raise UserError(f"{label}를 알려 주세요. 예: 2026-11-03, 어제, 다음 주 금요일")
    for word, offset in _REL_DAYS:
        if compact.startswith(word):
            return today + timedelta(days=offset)
    # '다음 주', '이번 주', '지난주'만 말하면 그 주 월요일로 본다(주간 근무표를 볼 때 쓴다).
    for word, weeks in _REL_WEEKS:
        if re.fullmatch(word + r"(?:에|의|중|중에)?", compact):
            return today - timedelta(days=today.weekday()) + timedelta(days=7 * weeks)
    m = re.search(r"([월화수목금토일])요일", compact) or re.fullmatch(
        r"(?:다다음주|다음주|담주|지지난주|지난주|저번주|이번주|금주)?([월화수목금토일])", compact)
    nums = re.findall(r"\d+", s)
    if m and not nums:
        target = WEEKDAYS.index(m.group(1))
        monday = today - timedelta(days=today.weekday())
        for word, weeks in _REL_WEEKS:
            if word in compact:
                return monday + timedelta(days=7 * weeks + target)
        d = monday + timedelta(days=target)
        if prefer == "past" and d > today:
            d -= timedelta(days=7)
        elif prefer == "future" and d < today:
            d += timedelta(days=7)
        return d
    try:
        if len(nums) == 1 and len(nums[0]) == 8:
            return date(int(nums[0][:4]), int(nums[0][4:6]), int(nums[0][6:]))
        if len(nums) == 3:
            y, mo, d = (int(n) for n in nums)
            if y < 100:
                y += 2000
            return date(y, mo, d)
        if len(nums) == 2:                      # '12월 4일', '12/4': 오늘과 가장 가까운 해로 본다
            mo, d = int(nums[0]), int(nums[1])
            options = []
            for y in (today.year - 1, today.year, today.year + 1):
                try:
                    options.append(date(y, mo, d))
                except ValueError:
                    pass
            if not options:
                raise ValueError
            return min(options, key=lambda x: abs((x - today).days))
        if len(nums) == 1 and len(nums[0]) <= 2 and "일" in compact:      # '4일': 이번 달
            return date(today.year, today.month, int(nums[0]))
        raise ValueError
    except ValueError:
        raise UserError(
            f"{label}를 읽지 못했어요. 2026-11-03, 11월 3일, 어제, 다음 주 금요일처럼 알려 주세요. (받은 값: '{s}')"
        ) from None


def shift_month(year: int, month: int, offset: int) -> tuple[int, int]:
    n = year * 12 + (month - 1) + offset
    return n // 12, n % 12 + 1


def read_month(text, today: date, label: str = "월") -> tuple[int, int]:
    """이용자가 말한 달을 읽는다. 연-월뿐 아니라 '이번 달', '지난달', '11월'도 받는다."""
    s = str(text or "").strip()
    compact = s.replace(" ", "")
    for words, offset in ((("지지난달", "전전달"), -2), (("지난달", "저번달", "전달", "전월"), -1),
                          (("이번달", "이달", "당월", "금월"), 0), (("다음달", "내달", "익월"), 1)):
        if any(w in compact for w in words):
            return shift_month(today.year, today.month, offset)
    nums = re.findall(r"\d+", s)
    try:
        if len(nums) == 1 and len(nums[0]) == 6:
            y, m = int(nums[0][:4]), int(nums[0][4:])
        elif len(nums) == 1 and len(nums[0]) <= 2:          # '11월': 오늘과 가장 가까운 해로 본다
            m = int(nums[0])
            if not 1 <= m <= 12:
                raise ValueError
            base = today.year * 12 + today.month - 1
            y = min((today.year - 1, today.year, today.year + 1), key=lambda yy: abs(yy * 12 + m - 1 - base))
        elif len(nums) >= 2:
            y, m = int(nums[0]), int(nums[1])
            if y < 100:
                y += 2000
        else:
            raise ValueError
        if y < 2000 or not 1 <= m <= 12:
            raise ValueError
        return y, m
    except ValueError:
        raise UserError(f"{label}을 읽지 못했어요. 2026-11, 11월, 지난달처럼 알려 주세요. (받은 값: '{s}')") from None


def parse_clock(text) -> int:
    """'10:00', '1000', '10', '10시', '10시 30분', '오후 2시 반' → 자정부터의 분."""
    s = str(text or "").strip().replace(" ", "")
    pm = "오후" in s
    am = "오전" in s
    s = s.replace("오후", "").replace("오전", "")
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", s)
    if m:
        h, mi = int(m.group(1)), int(m.group(2))
    else:
        m = re.fullmatch(r"(\d{1,2})시(?:(\d{1,2})분|(반))?", s)
        if m:
            h = int(m.group(1))
            mi = int(m.group(2)) if m.group(2) else (30 if m.group(3) else 0)
        elif re.fullmatch(r"\d{3,4}", s):
            h, mi = int(s[:-2]), int(s[-2:])
        elif re.fullmatch(r"\d{1,2}", s):
            h, mi = int(s), 0
        else:
            raise UserError(f"시각을 읽지 못했어요. 10:00처럼 알려 주세요. (받은 값: '{text}')")
    if pm and h < 12:
        h += 12
    if am and h == 12:
        h = 0
    if not (0 <= h <= 24 and 0 <= mi < 60) or (h == 24 and mi):
        raise UserError(f"시각이 범위를 벗어났어요. (받은 값: '{text}')")
    return h * 60 + mi


_BREAK_RES = (
    re.compile(r"(\d+)\s*(시간|분)\s*(?:휴게|휴식|쉼)"),
    re.compile(r"(?:휴게|휴식|쉬는\s*시간)\s*(?:시간)?\s*[:=]?\s*(\d+)(?![\d:])\s*(시간|분)?"),
)


@dataclass(frozen=True)
class Shift:
    """하루 근무. end는 자정을 넘기면 1440보다 크다."""

    start: int
    end: int
    brk: int = 0

    @property
    def span(self) -> int:
        return self.end - self.start

    @property
    def worked(self) -> int:
        return self.span - self.brk

    @property
    def night(self) -> int:
        """22:00~06:00에 걸친 시간(분). 휴게가 어디 있었는지 모르므로 실근로 시간을 넘지 않게만 한다."""
        total = 0
        for a, b in ((0, 360), (1320, 1800), (2760, 3240)):
            total += max(0, min(self.end, b) - max(self.start, a))
        return min(total, self.worked)

    def text(self) -> str:
        s = f"{fmt_clock(self.start)}-{fmt_clock(self.end)}"
        if self.brk:
            s += f" (휴게 {fmt_minutes(self.brk)}, 일한 시간 {fmt_minutes(self.worked)})"
        else:
            s += f" (휴게 없음, 일한 시간 {fmt_minutes(self.worked)})"
        return s

    def to_json(self) -> dict:
        return {"start": self.start, "end": self.end, "brk": self.brk}

    @staticmethod
    def from_json(d: dict | None) -> "Shift | None":
        if not d:
            return None
        return Shift(int(d["start"]), int(d["end"]), int(d.get("brk", 0)))


def parse_shift(text) -> Shift:
    """'10:00-15:00 휴게30' → Shift. 끝 시각이 시작보다 이르면 다음 날로 본다."""
    s = str(text or "").strip()
    brk = 0
    for rx in _BREAK_RES:
        m = rx.search(s)
        if m:
            brk = int(m.group(1)) * (60 if m.group(2) == "시간" else 1)
            s = s[: m.start()] + " " + s[m.end():]
            break
    else:
        s = re.sub(r"(?:휴게|휴식|쉬는\s*시간)\s*(?:시간)?\s*(?:없음|없이|X|x)", " ", s)
    s = s.replace("까지", " ").strip(" ()[],.")
    parts = [p for p in re.split(r"\s*(?:~|–|—|-|부터)\s*", s) if p.strip()]
    if len(parts) != 2:
        raise UserError(
            f"근무 시간을 읽지 못했어요. '10:00-15:00 휴게30'처럼 시작-끝과 휴게 시간(분)을 알려 주세요. (받은 값: '{text}')"
        )
    start, end = parse_clock(parts[0]), parse_clock(parts[1])
    if end <= start:
        end += 1440
    shift = Shift(start, end, brk)
    if shift.span > 1440:
        raise UserError("하루 근무는 24시간을 넘을 수 없어요.")
    if shift.worked <= 0:
        raise UserError("휴게 시간이 근무 시간보다 길거나 같아요. 다시 확인해 주세요.")
    return shift


_DAY_WORDS = (("매일", range(7)), ("평일", range(5)), ("주중", range(5)), ("주말", (5, 6)))


def _days_in(prefix: str) -> list[int]:
    p = prefix.replace("요일", "")
    days: set[int] = set()
    for word, idxs in _DAY_WORDS:
        if word in p:
            days.update(idxs)
            p = p.replace(word, "")
    for m in re.finditer(r"([월화수목금토일])\s*[~\-–]\s*([월화수목금토일])", p):
        a, b = WEEKDAYS.index(m.group(1)), WEEKDAYS.index(m.group(2))
        if a <= b:
            days.update(range(a, b + 1))
        else:
            days.update(list(range(a, 7)) + list(range(0, b + 1)))
    p = re.sub(r"([월화수목금토일])\s*[~\-–]\s*([월화수목금토일])", "", p)
    days.update(WEEKDAYS.index(c) for c in p if c in WEEKDAYS)
    return sorted(days)


def parse_pattern(text) -> dict[int, Shift]:
    """'월수금 10:00-15:00 휴게30, 토 12:00-18:00 휴게30' → {요일번호: Shift}."""
    s = str(text or "").strip()
    if not s:
        raise UserError("근무 요일과 시간을 알려 주세요. 예: '월수금 10:00-15:00 휴게30'")
    pattern: dict[int, Shift] = {}
    pending: list[int] = []
    for seg in re.split(r"[,;\n/]+", s):
        seg = seg.strip()
        if not seg:
            continue
        m = re.search(r"\d|오전|오후", seg)
        if not m:
            pending += _days_in(seg)
            continue
        days = pending + _days_in(seg[: m.start()])
        pending = []
        if not days:
            raise UserError(f"요일을 읽지 못했어요. '월수금 10:00-15:00 휴게30'처럼 알려 주세요. (받은 값: '{seg}')")
        shift = parse_shift(seg[m.start():])
        for d in days:
            pattern[d] = shift
    if pending or not pattern:
        raise UserError(f"근무 시간을 읽지 못했어요. '월수금 10:00-15:00 휴게30'처럼 알려 주세요. (받은 값: '{s}')")
    return dict(sorted(pattern.items()))


def pattern_text(pattern: dict[int, Shift]) -> str:
    groups: dict[Shift, list[int]] = {}
    for d, sh in pattern.items():
        groups.setdefault(sh, []).append(d)
    parts = []
    for sh, days in groups.items():
        parts.append("".join(WEEKDAYS[d] for d in days) + " " + sh.text())
    return ", ".join(parts)


def pattern_minutes(pattern: dict[int, Shift]) -> int:
    return sum(sh.worked for sh in pattern.values())


# ----------------------------------------------------------------------------
# 판정
# ----------------------------------------------------------------------------

def holiday_minutes(weekly_minutes: int) -> int:
    """주휴시간(분). 주 15시간 미만이면 0. 주 40시간 비례, 8시간 상한."""
    if weekly_minutes < rules.WEEKLY_HOLIDAY_MIN_MINUTES:
        return 0
    proportional = (Decimal(weekly_minutes) * 8 / 40).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return min(int(proportional), 480)


def break_issue(shift: Shift) -> str | None:
    """휴게시간이 법정 기준에 못 미치면 안내 문장."""
    brk = fmt_minutes(shift.brk) if shift.brk else "없음"
    if shift.worked >= 480 and shift.brk < 60:
        return f"일한 시간 {fmt_minutes(shift.worked)}에 휴게 {brk}: 8시간 이상이면 휴게 1시간 이상이 필요해요"
    if shift.worked >= 240 and shift.brk < 30:
        return (f"일한 시간 {fmt_minutes(shift.worked)}에 휴게 {brk}: 4시간 이상이면 휴게 30분 이상이 필요해요"
                "(근로시간이 4시간인 근무에서 근로자가 쉬지 않겠다고 명시적으로 요청한 경우는 예외, 2026-12-10 시행)")
    return None


def wage_issue(wage: int, year: int) -> str | None:
    mw = rules.min_wage(year)
    if mw is None or wage >= mw:
        return None
    msg = f"시급 {won(wage)}은 {year}년 최저임금 {won(mw)}보다 낮아요."
    reduced = int((Decimal(mw) * rules.PROBATION_RATE).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    if wage >= reduced:
        msg += (
            f" 수습 감액({won(reduced)}까지)은 1년 이상 계약한 근로자의 수습 3개월 이내에만 가능하고,"
            " 단순노무 업무에는 적용할 수 없어요."
        )
    return msg


@dataclass
class Estimate:
    """근무 요일·시간만으로 계산한 한 주 예상(가게 없이 쓰는 바로 계산)."""

    wage: int
    pattern: dict[int, Shift]
    five_plus: bool
    weekly_minutes: int = 0
    base: int = 0
    holiday_min: int = 0
    holiday_pay: int = 0
    night_min: int = 0
    night_pay: int = 0
    over_min: int = 0
    over_pay: int = 0
    weekly_total: int = 0
    monthly_total: int = 0
    notes: list[str] = field(default_factory=list)


def estimate(wage: int, pattern: dict[int, Shift], five_plus: bool, year: int, generic: bool = False,
             anyday: bool = False) -> Estimate:
    """generic=True면 요일·시각 없이 시간 수만 받은 것이라 연장·야간·휴게는 보지 않는다.
    anyday=True면 시각은 받았지만 요일은 받지 않은 것('주 4일 17:00-22:00')이라 요일 이름을 붙이지 않는다."""
    e = Estimate(wage, pattern, five_plus)
    e.weekly_minutes = pattern_minutes(pattern)
    e.base = pay_for(e.weekly_minutes, wage)
    e.holiday_min = holiday_minutes(e.weekly_minutes)
    e.holiday_pay = pay_for(e.holiday_min, wage)
    if generic:
        e.weekly_total = e.base + e.holiday_pay
        e.monthly_total = int(
            (Decimal(e.weekly_total) * rules.WEEKS_PER_MONTH).quantize(Decimal(1), rounding=ROUND_HALF_UP)
        )
        w = wage_issue(wage, year)
        if w:
            e.notes.append(w)
        e.notes.append("요일과 시각을 받지 않아 휴게시간, 연장·야간 가산은 보지 않았어요.")
        return e
    # 법정 연장: 하루 8시간 초과분, 주 40시간 초과분
    daily_over = sum(max(sh.worked - 480, 0) for sh in pattern.values())
    regular = e.weekly_minutes - daily_over
    e.over_min = daily_over + max(regular - 2400, 0)
    e.night_min = sum(sh.night for sh in pattern.values())
    if five_plus:
        e.over_pay = pay_for(e.over_min, wage, rules.PREMIUM_RATE)
        e.night_pay = pay_for(e.night_min, wage, rules.PREMIUM_RATE)
    e.weekly_total = e.base + e.holiday_pay + e.over_pay + e.night_pay
    e.monthly_total = int(
        (Decimal(e.weekly_total) * rules.WEEKS_PER_MONTH).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    )
    w = wage_issue(wage, year)
    if w:
        e.notes.append(w)
    if anyday:
        b = break_issue(next(iter(pattern.values())))
        if b:
            e.notes.append(b)
        e.notes.append(f"요일은 받지 않아 주 {len(pattern)}일로만 계산했어요.")
    else:
        for d, sh in pattern.items():
            b = break_issue(sh)
            if b:
                e.notes.append(f"{WEEKDAYS[d]}요일 {b}")
    if not five_plus and (e.over_min or e.night_min):
        e.notes.append(
            "상시 5인 미만 사업장은 연장·야간 가산수당 규정이 적용되지 않아 가산 없이 계산했어요(일한 시간만큼의 시급은 포함)."
        )
    return e


# ----------------------------------------------------------------------------
# 장부 기반 월 급여
# ----------------------------------------------------------------------------

@dataclass
class Day:
    d: date
    planned: Shift | None        # 소정근로(계약 또는 합의한 변경). None이면 쉬는 날
    status: str                  # work(확정 근무) / absent(확정 결근) / pending(상대 확인 대기) / dispute(이견) / none(기록 없음)
    actual: Shift | None = None  # status == work일 때의 확정 근무
    employed: bool = True        # 계약 기간 안인가
    over: int = 0                # 초과근로(분): 합의한 시간을 넘겨 일한 시간 + 법정 연장
    worker_claim: "Shift | str | None" = None   # 알바가 남긴 기록(Shift, 'absent', None)
    owner_claim: "Shift | str | None" = None    # 사장이 남긴 기록
    changed: bool = False        # 합의한 변경으로 계약과 달라진 날


@dataclass
class WeekResult:
    monday: date
    sunday: date
    state: str          # earned / none / hold
    reason: str
    minutes: int = 0
    pay: int = 0


@dataclass
class PayResult:
    year: int
    month: int
    wage: int
    five_plus: bool
    weekly_minutes: int
    work_days: int = 0
    worked_min: int = 0
    base: int = 0
    weeks: list[WeekResult] = field(default_factory=list)
    holiday_min: int = 0
    holiday_pay: int = 0
    over_min: int = 0
    over_pay: int = 0
    night_min: int = 0
    night_pay: int = 0
    total: int = 0
    open_days: list[Day] = field(default_factory=list)   # 확정되지 않은 날
    notes: list[str] = field(default_factory=list)

    @property
    def settled(self) -> bool:
        return not self.open_days


def week_bounds(d: date) -> tuple[date, date]:
    monday = d - timedelta(days=d.weekday())
    return monday, monday + timedelta(days=6)


def month_bounds(year: int, month: int) -> tuple[date, date]:
    first = date(year, month, 1)
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    return first, nxt - timedelta(days=1)


def calc_range(year: int, month: int) -> tuple[date, date]:
    """그 달 급여 계산에 필요한 날짜 범위. 일요일이 그 달에 드는 주는 월요일부터 본다."""
    first, last = month_bounds(year, month)
    return week_bounds(first)[0], last


def mark_overtime(days: dict[date, Day]) -> None:
    """확정 근무일마다 초과근로 시간을 채운다(주 단위로 40시간 초과도 본다)."""
    by_week: dict[date, list[Day]] = {}
    for day in days.values():
        by_week.setdefault(week_bounds(day.d)[0], []).append(day)
    for week_days in by_week.values():
        regular_sum = 0
        for day in sorted(week_days, key=lambda x: x.d):
            day.over = 0
            if day.status != "work" or not day.actual:
                continue
            planned = min(day.planned.worked, 480) if day.planned else 0
            over = max(day.actual.worked - planned, 0)
            regular = day.actual.worked - over
            if regular_sum + regular > 2400:
                extra = regular_sum + regular - 2400
                over += extra
                regular -= extra
            regular_sum += regular
            day.over = over


def month_pay(
    year: int,
    month: int,
    wage: int,
    five_plus: bool,
    weekly_minutes: int,
    days: dict[date, Day],
    end_date: date | None = None,
) -> PayResult:
    """확정된 기록으로 한 달 급여를 계산한다.

    - 기본급·가산은 그 달에 일한 날 기준
    - 주휴수당은 그 주의 일요일이 드는 달에 넣는다
    """
    r = PayResult(year, month, wage, five_plus, weekly_minutes)
    first, last = month_bounds(year, month)
    mark_overtime(days)

    for d in sorted(days):
        day = days[d]
        if not (first <= d <= last):
            continue
        if day.status == "work" and day.actual:
            r.work_days += 1
            r.worked_min += day.actual.worked
            r.over_min += day.over
            r.night_min += day.actual.night
        elif day.status in ("pending", "dispute") or (day.status == "none" and day.planned and day.employed):
            r.open_days.append(day)

    r.base = pay_for(r.worked_min, wage)
    if five_plus:
        r.over_pay = pay_for(r.over_min, wage, rules.PREMIUM_RATE)
        r.night_pay = pay_for(r.night_min, wage, rules.PREMIUM_RATE)

    # 주휴: 일요일이 이 달에 드는 주
    monday = week_bounds(first)[0]
    while True:
        sunday = monday + timedelta(days=6)
        if sunday > last:
            break
        if sunday >= first:
            week_days = [days[monday + timedelta(days=i)] for i in range(7) if monday + timedelta(days=i) in days]
            w = week_holiday(monday, weekly_minutes, week_days, end_date)
            if w.state == "earned":
                w.pay = pay_for(w.minutes, wage)
                r.holiday_min += w.minutes
                r.holiday_pay += w.pay
            elif w.state == "hold":
                for day in week_days:
                    if day.d < first and (
                        day.status in ("pending", "dispute") or (day.status == "none" and day.planned and day.employed)
                    ):
                        r.open_days.append(day)
            r.weeks.append(w)
        monday += timedelta(days=7)

    r.open_days.sort(key=lambda x: x.d)
    r.total = r.base + r.holiday_pay + r.over_pay + r.night_pay
    if not five_plus and (r.over_min or r.night_min):
        r.notes.append(
            "상시 5인 미만 사업장은 연장·야간 가산수당 규정이 적용되지 않아 가산 없이 계산했어요(일한 시간만큼의 시급은 기본급에 포함)."
        )
    if five_plus:
        r.notes.append("공휴일·약정휴일에 일한 날의 휴일근로 가산은 자동으로 판단하지 않아 포함하지 않았어요.")
    years = {d.year for d, day in days.items() if first <= d <= last and day.status == "work"}
    for y in sorted(years):
        w = wage_issue(wage, y)
        if w:
            r.notes.append(w)
    return r


def week_holiday(monday: date, weekly_minutes: int, week_days: list[Day], end_date: date | None) -> WeekResult:
    sunday = monday + timedelta(days=6)
    w = WeekResult(monday, sunday, "none", "")
    if weekly_minutes < rules.WEEKLY_HOLIDAY_MIN_MINUTES:
        w.reason = f"일하기로 한 시간이 주 {fmt_minutes(weekly_minutes)}으로 15시간 미만"
        return w
    planned = [d for d in week_days if d.planned and d.employed]
    if not planned:
        w.reason = "이 주에 일하기로 한 날이 없음"
        return w
    if end_date and end_date < sunday:
        w.reason = "이 주 일요일 전에 근로관계가 끝남"
        return w
    absent = [d for d in planned if d.status == "absent"]
    if absent:
        w.reason = "결근: " + ", ".join(fmt_date(d.d) for d in absent)
        return w
    open_days = [d for d in planned if d.status != "work"]
    if open_days:
        w.state = "hold"
        w.reason = "확정되지 않은 날: " + ", ".join(fmt_date(d.d) for d in open_days)
        return w
    w.state = "earned"
    w.minutes = holiday_minutes(weekly_minutes)
    w.reason = "개근: 일하기로 한 날을 모두 근무"
    return w


# ----------------------------------------------------------------------------
# 퇴직금(계약 기준 예상)
# ----------------------------------------------------------------------------

def add_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:
        return d.replace(year=d.year + years, day=28)


@dataclass
class Severance:
    days: int
    eligible: bool
    reason: str
    daily_avg: int = 0
    amount: int = 0
    due: date | None = None


def severance(wage: int, pattern: dict[int, Shift], start: date, last: date) -> Severance:
    """last는 마지막 근무일(재직 마지막 날)."""
    if last < start:
        raise UserError("퇴사일이 입사일보다 빨라요. 날짜를 확인해 주세요.")
    days = (last - start).days + 1
    weekly = pattern_minutes(pattern)
    due = last + timedelta(days=14)
    if weekly < rules.WEEKLY_HOLIDAY_MIN_MINUTES:
        return Severance(days, False, f"일하기로 한 시간이 주 {fmt_minutes(weekly)}으로 15시간 미만", due=due)
    if last < add_years(start, 1) - timedelta(days=1):
        return Severance(days, False, f"계속근로 {days}일로 1년 미만", due=due)
    weekly_pay = pay_for(weekly + holiday_minutes(weekly), wage)
    daily = (Decimal(weekly_pay) / Decimal(7)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    amount = (daily * 30 * Decimal(days) / Decimal(365)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return Severance(
        days, True, "계속근로 1년 이상, 주 15시간 이상", daily_avg=int(daily), amount=int(amount), due=due,
    )


# ----------------------------------------------------------------------------
# 실제 받는 돈 예상(4대보험, 3.3%)
# ----------------------------------------------------------------------------

@dataclass
class TakeHome:
    pay: int
    year: int
    has_rates: bool = False       # 그 해 4대보험 요율이 있는가
    over60: bool = False          # 한 달 60시간 이상(국민연금·건강보험 기준)
    employ_on: bool = False       # 고용보험 기준
    monthly_hours: Decimal = Decimal(0)
    pension: int = 0
    health: int = 0
    care: int = 0
    employ: int = 0
    income_tax: int = 0           # 3.3% 가운데 소득세 3%
    local_tax: int = 0            # 3.3% 가운데 지방소득세 0.3%

    @property
    def insurance_total(self) -> int:
        return self.pension + self.health + self.care + self.employ

    @property
    def tax_total(self) -> int:
        return self.income_tax + self.local_tax


def _floor_won(amount: Decimal, unit: int = 1) -> int:
    return int(amount // unit) * unit


def take_home(pay: int, weekly_minutes: int, year: int) -> TakeHome:
    """한 달 임금에서 4대보험 근로자 부담분, 또는 3.3%(사업소득 원천징수)를 뗄 때의 금액."""
    t = TakeHome(pay, year)
    monthly_min = Decimal(weekly_minutes) * rules.WEEKS_PER_MONTH
    t.monthly_hours = (monthly_min / 60).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    t.over60 = monthly_min >= rules.MONTHLY_INSURANCE_MINUTES
    t.employ_on = t.over60 and weekly_minutes >= rules.WEEKLY_HOLIDAY_MIN_MINUTES
    rate = rules.insurance(year)
    if rate is not None:
        t.has_rates = True
        if t.over60:
            t.pension = _floor_won(Decimal(pay) * rate["pension"])
            t.health = _floor_won(Decimal(pay) * rate["health"])
            t.care = _floor_won(Decimal(t.health) * rate["care_ratio"])
        if t.employ_on:
            t.employ = _floor_won(Decimal(pay) * rate["employment"])
    # 원천징수 세액은 10원 미만을 버린다.
    t.income_tax = _floor_won(Decimal(pay) * rules.BUSINESS_INCOME_TAX_RATE, 10)
    t.local_tax = _floor_won(Decimal(t.income_tax) * rules.LOCAL_INCOME_TAX_RATIO, 10)
    return t
