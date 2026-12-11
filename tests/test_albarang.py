"""계산·입력·장부 흐름 검증. 실행: python -m pytest -q"""
import re
from datetime import date

import pytest

from albarang import core, demo, service, summary
from albarang.core import Shift, UserError
from albarang.db import Ledger, normalize_code


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(service, "today", lambda: date(2026, 12, 11))


@pytest.fixture()
def L(tmp_path):
    ledger = Ledger(str(tmp_path / "t.db"))
    demo.ensure_demo(ledger)
    return ledger


def codes(text):
    return re.findall(r"[GA]-[A-Z0-9]{6}", text)


# -- 입력 읽기 -----------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("10:00", 600), ("1000", 600), ("10", 600), ("10시", 600), ("10시 30분", 630),
    ("오후 2시 반", 870), ("오전 12시", 0), ("24:00", 1440), ("9:05", 545),
])
def test_parse_clock(text, expected):
    assert core.parse_clock(text) == expected


@pytest.mark.parametrize("text", ["25:00", "10:70", "abc", ""])
def test_parse_clock_bad(text):
    with pytest.raises(UserError):
        core.parse_clock(text)


def test_parse_shift_forms():
    assert core.parse_shift("10:00-15:30 휴게30") == Shift(600, 930, 30)
    assert core.parse_shift("10시부터 15시 30분까지, 휴게 30분") == Shift(600, 930, 30)
    assert core.parse_shift("14:00~23:00 휴게 1시간") == Shift(840, 1380, 60)
    assert core.parse_shift("22:00-06:00 휴게60") == Shift(1320, 1800, 60)   # 자정을 넘김
    assert core.parse_shift("10:00-15:00") == Shift(600, 900, 0)
    assert core.parse_shift("30분 휴게 10:00-15:00") == Shift(600, 900, 30)


def test_parse_shift_bad():
    for text in ("10:00", "10:00-10:30 휴게60", "언제든"):
        with pytest.raises(UserError):
            core.parse_shift(text)


def test_night_minutes():
    assert Shift(840, 1380, 60).night == 60          # 22~23시
    assert Shift(840, 1440, 60).night == 120         # 22~24시
    assert Shift(1320, 1800, 60).night == 420        # 22~06시 8시간이지만 실근로 7시간을 넘지 않음
    assert Shift(300, 600, 0).night == 60            # 05~06시
    assert Shift(600, 930, 30).night == 0


def test_parse_pattern():
    p = core.parse_pattern("월수금 10:00-15:30 휴게30, 토 12:00-18:00 휴게30")
    assert list(p) == [0, 2, 4, 5]
    assert p[0] == Shift(600, 930, 30) and p[5] == Shift(720, 1080, 30)
    assert list(core.parse_pattern("월요일, 수요일, 금요일 10:00-15:00")) == [0, 2, 4]
    assert list(core.parse_pattern("평일 09:00-18:00 휴게60")) == [0, 1, 2, 3, 4]
    assert list(core.parse_pattern("주말 14:00-23:00 휴게60")) == [5, 6]
    assert list(core.parse_pattern("월~목 10:00-14:00")) == [0, 1, 2, 3]
    assert list(core.parse_pattern("매일 10:00-12:00")) == list(range(7))


def test_parse_dates():
    assert core.parse_date("2026-11-03") == date(2026, 11, 3)
    assert core.parse_date("2026년 11월 3일") == date(2026, 11, 3)
    assert core.parse_date("20261103") == date(2026, 11, 3)
    assert core.parse_month("2026-11") == (2026, 11)
    assert core.parse_month("2026년 11월") == (2026, 11)
    for bad in ("11월 3일", "2026-13-01", "어제"):
        with pytest.raises(UserError):
            core.parse_date(bad)


def test_read_plan():
    p, generic, label = service.read_plan("주3일 5시간")
    assert generic and core.pattern_minutes(p) == 900 and label == "주 3일 × 하루 5시간"
    p, generic, _ = service.read_plan("주 14시간")
    assert generic and core.pattern_minutes(p) == 840
    p, generic, _ = service.read_plan("주말 12:00-18:00 휴게30")
    assert not generic and core.pattern_minutes(p) == 660


def test_read_plan_days_and_clock_without_weekdays():
    """'주 4일 17:00-22:00'처럼 요일 없이 일수와 시각만 말해도 읽는다."""
    plan = service.read_plan("주4일 17:00-22:00")
    p, generic, label = plan
    assert plan.anyday and not generic and len(p) == 4 and core.pattern_minutes(p) == 1200
    assert label == "주 4일 × 17:00-22:00 (휴게 없음, 일한 시간 5시간)"
    plan = service.read_plan("주3일 22:00-06:00")
    assert plan.anyday and core.pattern_minutes(plan[0]) == 1440 and all(sh.night == 480 for sh in plan[0].values())
    assert service.read_plan("17:00-22:00 주 4일").anyday
    assert core.pattern_minutes(service.read_plan("평일 주 4일 17:00-22:00 휴게30")[0]) == 1080
    # 요일이 일수와 맞으면 요일대로, 시간 수만 있으면 예전처럼
    plan = service.read_plan("주 5일 월~금 9:00-18:00 휴게60")
    assert not plan.anyday and sorted(plan[0]) == [0, 1, 2, 3, 4]
    assert not service.read_plan("주3일 5시간").anyday and service.read_plan("주3일 5시간")[1]
    assert not service.read_plan("월수금 10:00-15:30 휴게30").anyday


def test_quick_calc_days_and_clock():
    out = service.quick_calc(11_000, "주3일 22:00-06:00", True, 2026)
    assert "야간근로 가산: 24시간 × 11,000원 × 50% = 132,000원" in out
    assert "한 주 448,800원" in out and "요일은 받지 않아 주 3일로만 계산했어요." in out
    assert "요일 일한 시간" not in out                      # 받지 않은 요일 이름을 붙이지 않는다
    small = service.quick_calc(10_030, "주4일 17:00-22:00", False, 2026)
    assert "한 주 240,720원" in small and "야간근로 가산" not in small


def _said(text: str) -> list[str]:
    last = [ln for ln in text.split("\n") if ln.startswith("이어서 할 수 있는 말")][-1]
    return re.findall(r'"([^"]+)"', last)


def test_next_words_work_without_memory():
    """코드 없는 계산의 '이어서 할 말'은 앞 대화 없이 그 문장만으로 계산할 수 있어야 한다."""
    said = _said(service.quick_calc(12_000, "주 15시간", False, 2026))
    assert said[0] == "시급 12,000원인데 주 15시간에서 주 14시간으로 줄이면 어떻게 돼?"
    assert said[1] == "월급 938,520원이고 주 15시간 일해. 4대보험으로 얼마나 빠져?"
    assert "주휴수당: 0원" in service.compare_plans(12_000, "주 15시간", "주 14시간", False, 2026)
    assert "938,520원" in summary.estimate_deductions(938_520, "주 15시간", 2026)
    assert "주 15시간으로 늘리면" in _said(service.quick_calc(12_000, "주 14시간", False, 2026))[0]
    for text in (service.compare_plans(10_320, "주 15시간", "주 14시간", False, 2026), service.check_eligibility("주3일 5시간")):
        for phrase in _said(text):
            assert "이 조건" not in phrase


def test_normalize_code():
    assert normalize_code(" g-demo26 ") == "G-DEMO26"
    assert normalize_code("aminji26") == "A-MINJI26"
    assert normalize_code("") == ""


# -- 계산 ----------------------------------------------------------------------

def test_holiday_minutes():
    assert core.holiday_minutes(14 * 60) == 0
    assert core.holiday_minutes(15 * 60) == 180
    assert core.holiday_minutes(16 * 60) == 192
    assert core.holiday_minutes(20 * 60) == 240
    assert core.holiday_minutes(40 * 60) == 480
    assert core.holiday_minutes(45 * 60) == 480      # 8시간 상한


def test_estimate_basic():
    p, generic, _ = service.read_plan("주3일 5시간")
    e = core.estimate(10_320, p, False, 2026, generic)
    assert (e.base, e.holiday_pay, e.weekly_total, e.monthly_total) == (154_800, 30_960, 185_760, 807_127)
    p, generic, _ = service.read_plan("주 14시간")
    e = core.estimate(10_320, p, False, 2026, generic)
    assert (e.base, e.holiday_pay, e.weekly_total) == (144_480, 0, 144_480)


def test_estimate_premiums_only_five_plus():
    p = core.parse_pattern("토일 14:00-23:30 휴게30")     # 하루 9시간, 야간 1.5시간
    small = core.estimate(11_000, p, False, 2026)
    big = core.estimate(11_000, p, True, 2026)
    assert small.over_pay == 0 and small.night_pay == 0
    assert big.over_min == 120 and big.over_pay == 11_000
    assert big.night_min == 180 and big.night_pay == 16_500
    assert big.weekly_total - small.weekly_total == 27_500


def test_wage_issue():
    assert core.wage_issue(10_320, 2026) is None
    assert "최저임금" in core.wage_issue(10_319, 2026)
    assert "수습" in core.wage_issue(9_300, 2026)
    assert "수습" not in core.wage_issue(9_000, 2026)
    assert core.wage_issue(10_320, 2027) is not None      # 2027년 10,700원
    assert core.wage_issue(10_700, 2027) is None


def test_break_issue():
    assert core.break_issue(Shift(600, 900, 30)) is None
    assert "30분" in core.break_issue(Shift(600, 900, 0))
    assert "1시간" in core.break_issue(Shift(540, 1080, 30))
    assert core.break_issue(Shift(540, 1080, 60)) is None
    assert core.break_issue(Shift(600, 780, 0)) is None     # 3시간


def test_severance():
    p, _, _ = service.read_plan("주 20시간")
    s = core.severance(10_320, p, date(2025, 10, 1), date(2026, 12, 10))
    assert s.eligible and s.days == 436 and s.daily_avg == 35_383
    assert s.amount == round(35_383 * 30 * 436 / 365)
    assert s.due == date(2026, 12, 24)
    assert not core.severance(10_320, p, date(2026, 3, 1), date(2026, 12, 10)).eligible
    assert core.severance(10_320, p, date(2025, 12, 11), date(2026, 12, 10)).eligible      # 딱 1년
    assert not core.severance(10_320, p, date(2025, 12, 12), date(2026, 12, 10)).eligible
    short, _, _ = service.read_plan("주 14시간")
    assert not core.severance(10_320, short, date(2024, 1, 1), date(2026, 12, 10)).eligible


# -- 데모 가게(고정 데이터) ------------------------------------------------------

def test_demo_minji_provisional(L):
    store = L.store_by_admin(demo.DEMO_ADMIN)
    minji = L.worker_by_invite(demo.DEMO_MINJI)
    r, _ = service.month_result(L, store, minji, 2026, 11)
    assert (r.work_days, r.worked_min) == (10, 51 * 60)
    assert (r.base, r.holiday_pay, r.over_pay, r.night_pay, r.total) == (535_500, 126_000, 5_250, 0, 666_750)
    assert [w.state for w in r.weeks] == ["earned", "earned", "earned", "earned", "none"]
    assert [d.d.day for d in r.open_days] == [25, 30]
    assert not r.settled


def test_demo_junho_settled(L):
    store = L.store_by_admin(demo.DEMO_ADMIN)
    junho = L.worker_by_invite(demo.DEMO_JUNHO)
    r, _ = service.month_result(L, store, junho, 2026, 11)
    assert r.settled and (r.work_days, r.worked_min) == (9, 73 * 60)
    assert (r.base, r.holiday_pay, r.over_pay, r.night_pay, r.total) == (803_000, 176_000, 5_500, 55_000, 1_039_500)
    slip = L.payslip(junho["id"], "2026-11")
    assert slip["net"] == 1_039_500 and slip["worker_no"] == 2


def test_same_amount_for_both_sides(L):
    owner = service.calc_pay(L, demo.DEMO_ADMIN, "2026-11", "준호")
    worker = service.calc_pay(L, demo.DEMO_JUNHO, "2026-11")
    line = "합계(세전, 세금·보험을 빼기 전): 1,039,500원"
    assert line in owner and line in worker
    assert owner.split("\n\n")[1] == worker.split("\n\n")[1]       # 금액 부분이 글자까지 같음


def test_read_only_tools_repeat_exactly(L):
    calls = [
        lambda: service.calc_pay(L, demo.DEMO_ADMIN, "2026-11", "민지"),
        lambda: service.review_logs(L, demo.DEMO_MINJI, "2026-11"),
        lambda: service.view_week(L, demo.DEMO_MINJI, "2026-11-18"),
        lambda: service.my_page(L, demo.DEMO_ADMIN),
        lambda: service.check_received(L, demo.DEMO_JUNHO, "2026-11", 1_000_000),
        lambda: service.quick_calc(10_320, "주3일 5시간", False, 2026),
        lambda: service.draft_contract(L, demo.DEMO_MINJI),
    ]
    for call in calls:
        first = call()
        assert all(call() == first for _ in range(4))


def test_demo_is_read_only(L):
    for call in (
        lambda: service.log_work(L, demo.DEMO_MINJI, "2026-12-02", "10:00-15:30 휴게30"),
        lambda: service.accept_logs(L, demo.DEMO_ADMIN, "2026-11-25", "", "민지"),
        lambda: service.answer_change(L, demo.DEMO_ADMIN, 3, True, "민지"),
        lambda: service.issue_payslip(L, demo.DEMO_ADMIN, "2026-11", "준호"),
        lambda: service.add_worker(L, demo.DEMO_ADMIN, "새직원", 11000, "월 10:00-15:00", "2026-12-01"),
    ):
        with pytest.raises(UserError, match="읽기 전용"):
            call()


def test_demo_reseed_is_stable(L):
    before = service.calc_pay(L, demo.DEMO_ADMIN, "2026-11", "민지")
    demo.ensure_demo(L)
    assert service.calc_pay(L, demo.DEMO_ADMIN, "2026-11", "민지") == before


# -- 연습용 가게 흐름 ------------------------------------------------------------

def test_practice_flow(L):
    A, M, J = codes(demo.practice_store(L))[:3]
    assert A not in (demo.DEMO_ADMIN,) and M != demo.DEMO_MINJI

    # 확정 전에는 명세서를 내지 않는다
    assert "아직 발급할 수 없어요" in service.issue_payslip(L, A, "2026-11", "민지")

    # 대기 기록은 한꺼번에, 이견은 날짜를 짚어서
    out = service.accept_logs(L, A, "", "2026-11", "민지")
    assert "2026-11-30(월) 확정" in out and "2026-11-25(수)" in out
    assert "이견 1건" in service.review_logs(L, A, "2026-11", "민지")
    service.accept_logs(L, A, "2026-11-25", "", "민지")            # 사장이 알바 기록(16:00)에 맞춤

    store, minji = L.store_by_admin(A), L.worker_by_invite(M)
    r, _ = service.month_result(L, store, minji, 2026, 11)
    assert r.settled and (r.work_days, r.worked_min, r.over_min) == (12, 3690, 90)
    assert (r.base, r.holiday_pay, r.over_pay, r.total) == (645_750, 126_000, 7_875, 779_625)

    slip = service.issue_payslip(L, A, "2026-11", "민지", "소득세 0, 고용보험 6120")
    assert "임금 총액: 779,625원" in slip and "실지급액: 779,625원 − 6,120원 = 773,505원" in slip
    assert "직원 번호 1" in slip
    assert "773,505원" in service.view_payslip(L, M, "2026-11")

    assert "73,505원 적게" in service.check_received(L, M, "2026-11", 700_000)
    assert "같아요" in service.check_received(L, M, "2026-11", 773_505)


def test_dispute_resolved_other_way(L):
    A, M, _ = codes(demo.practice_store(L))[:3]
    service.accept_logs(L, A, "", "2026-11", "민지")
    service.accept_logs(L, M, "2026-11-25")                         # 알바가 사장 기록(15:30)에 맞춤
    r, _ = service.month_result(L, L.store_by_admin(A), L.worker_by_invite(M), 2026, 11)
    assert r.settled and (r.base, r.over_pay, r.total) == (640_500, 5_250, 771_750)


def test_absence_dispute_and_holiday(L):
    A, M, _ = codes(demo.practice_store(L))[:3]
    # 11/27 결근을 알바가 근무로 고치면 이견이 되고, 그 주 주휴는 보류
    service.log_work(L, M, "2026-11-27", "10:00-15:30 휴게30")
    service.accept_logs(L, A, "", "2026-11", "민지")
    service.accept_logs(L, A, "2026-11-25", "", "민지")
    r, _ = service.month_result(L, L.store_by_admin(A), L.worker_by_invite(M), 2026, 11)
    assert r.weeks[-1].state == "hold" and not r.settled
    # 사장이 근무로 받아들이면 그 주 주휴 발생
    service.accept_logs(L, A, "2026-11-27", "", "민지")
    r, _ = service.month_result(L, L.store_by_admin(A), L.worker_by_invite(M), 2026, 11)
    assert r.settled and r.weeks[-1].state == "earned" and r.holiday_pay == 157_500


def test_change_request_flow(L):
    A, M, _ = codes(demo.practice_store(L))[:3]
    # 알바가 올린 요청은 알바가 답할 수 없다
    with pytest.raises(UserError):
        service.answer_change(L, M, 3, True)
    assert "휴무" in service.answer_change(L, A, 3, True, "민지")
    assert "이미 수락" in service.answer_change(L, A, 3, True, "민지")
    week = service.view_week(L, M, "2026-12-04")
    assert "2026-12-04(금): 쉬는 날 [합의한 변경]" in week

    # 사장이 근무 연장을 요청 → 알바 수락 → 합의한 시간은 초과근로가 아님
    out = service.propose_change(L, A, "2026-12-09", "10:00-17:30 휴게30", "민지", "단체 예약")
    assert "변경 요청 4번" in out and "+21,000원" in out
    assert "이미 4번" in service.propose_change(L, A, "2026-12-09", "10:00-17:30 휴게30", "민지")
    service.answer_change(L, M, 4, True)
    service.log_work(L, M, "2026-12-09", "10:00-18:00 휴게30")
    assert "이견" in service.log_work(L, A, "2026-12-09", "10:00-17:30 휴게30", "민지")
    service.accept_logs(L, M, "2026-12-09")
    days = service.build_days(L, L.worker_by_invite(M), date(2026, 12, 7), date(2026, 12, 13))
    core.mark_overtime(days)
    assert days[date(2026, 12, 9)].status == "work" and days[date(2026, 12, 9)].over == 0


def test_log_is_idempotent(L):
    A, M, _ = codes(demo.practice_store(L))[:3]
    first = service.log_work(L, M, "2026-12-02", "10:00-15:30 휴게30")
    again = service.log_work(L, M, "2026-12-02", "10:00-15:30 휴게30")
    assert "확인 대기" in first and "이미 같은 내용" in again
    assert len(L.logs(L.worker_by_invite(M)["id"], date(2026, 12, 2), date(2026, 12, 2))) == 1
    with pytest.raises(UserError, match="아직 오지 않은"):
        service.log_work(L, M, "2026-12-14", "10:00-15:30 휴게30")


# -- 새 가게 -------------------------------------------------------------------

def test_new_store_small_shop(L):
    A = codes(service.create_store(L, "편의점 달", False, 5))[0]
    out = service.add_worker(L, A, "서연", 10_320, "화목 18:00-23:00, 토 18:00-24:00 휴게30", "2026-11-02")
    W = codes(out)[0]
    assert "일하기로 한 시간: 주 15시간 30분" in out and "대상 아님 (상시 5인 미만)" in out
    assert "휴게 없음" in out                                    # 5시간 근무에 휴게 없음 → 확인할 점
    with pytest.raises(UserError, match="이미 등록"):
        service.add_worker(L, A, "서연", 10_320, "화 18:00-23:00", "2026-11-02")
    assert "조건을 확인했어요" in service.confirm_contract(L, W)

    for d in ("2026-11-03", "2026-11-05"):
        service.log_work(L, W, d, "18:00-23:00")
    service.log_work(L, W, "2026-11-07", "18:00-24:00 휴게30")
    service.accept_logs(L, A, "", "2026-11")
    r, _ = service.month_result(L, L.store_by_admin(A), L.worker_by_invite(W), 2026, 11)
    # 15.5시간 근무, 야간 4시간이 있지만 5인 미만이라 가산 없음. 주휴 3.1시간
    assert (r.worked_min, r.night_min, r.night_pay, r.over_pay) == (930, 240, 0, 0)
    assert r.base == 159_960 and r.weeks[1].state == "earned" and r.weeks[1].minutes == 186
    assert r.weeks[1].pay == core.pay_for(186, 10_320) == 31_992


def test_exit_week_has_no_holiday(L):
    A = codes(service.create_store(L, "가게", False, 10))[0]
    W = codes(service.add_worker(L, A, "하늘", 11_000, "월수금 10:00-15:30 휴게30", "2026-11-02", "2026-11-13"))[0]
    for d in ("2026-11-02", "2026-11-04", "2026-11-06", "2026-11-09", "2026-11-11", "2026-11-13"):
        service.log_work(L, W, d, "10:00-15:30 휴게30")
    service.accept_logs(L, A, "", "2026-11")
    r, _ = service.month_result(L, L.store_by_admin(A), L.worker_by_invite(W), 2026, 11)
    states = {w.monday.day: w.state for w in r.weeks}
    assert states[2] == "earned" and states[9] == "none"       # 금요일에 계약이 끝난 주는 주휴 없음
    assert r.settled and r.holiday_pay == 33_000


def test_weekly_forty_hours_overflow():
    days = {}
    for i in range(6):                                             # 월~토 하루 8시간(합의한 근무)
        d = date(2026, 11, 2 + i)
        sh = Shift(540, 1080, 60)
        days[d] = core.Day(d, sh, "work", actual=sh)
    core.mark_overtime(days)
    assert [days[d].over for d in sorted(days)] == [0, 0, 0, 0, 0, 480]


def test_codes_and_errors(L):
    with pytest.raises(UserError, match="찾지 못했어요"):
        service.my_page(L, "G-NOPE99")
    with pytest.raises(UserError, match="코드를 알려"):
        service.my_page(L, "")
    with pytest.raises(UserError, match="어느 직원"):
        service.calc_pay(L, demo.DEMO_ADMIN, "2026-11")
    with pytest.raises(UserError, match="관리 코드"):
        service.issue_payslip(L, demo.DEMO_MINJI, "2026-11")
    with pytest.raises(UserError):
        service.quick_calc("만원", "주3일 5시간")
    with pytest.raises(UserError):
        service.parse_deductions("소득세 삼천원")
    assert service.parse_deductions("소득세 3,000원, 고용보험: 5400") == [("소득세", 3000), ("고용보험", 5400)]


def test_no_placeholder_particles(L):
    A, M, J = codes(demo.practice_store(L))[:3]
    texts = [
        service.my_page(L, A), service.my_page(L, M), service.draft_contract(L, A, "준호"),
        service.review_logs(L, A, "2026-11", "민지"), service.calc_pay(L, M, "2026-11"),
        service.propose_change(L, M, "2026-12-11", "휴무", "", "병원"),
        service.show_basis("범위"), service.check_eligibility("주 20시간", True),
    ]
    for t in texts:
        assert "이(가)" not in t and "(으)로" not in t and "None" not in t


# -- v1.1: 변경 이력과 검증 -------------------------------------------------------

from albarang import archive, audit, summary  # noqa: E402


def test_demo_history_is_deterministic(L, tmp_path):
    store = L.store_by_admin(demo.DEMO_ADMIN)
    ok, count, head, broken = L.verify(store["id"])
    assert ok and count == 62 and broken == 0
    other = Ledger(str(tmp_path / "other.db"))
    demo.ensure_demo(other)
    assert other.verify(other.store_by_admin(demo.DEMO_ADMIN)["id"])[2] == head      # 다시 채워도 같은 해시
    slip = L.payslip(L.worker_by_invite(demo.DEMO_JUNHO)["id"], "2026-11")
    assert slip["seal"] == head[:8] and slip["seal_seq"] == 62
    assert f"검증값: {slip['seal']}" in service.view_payslip(L, demo.DEMO_JUNHO, "2026-11")


def test_tampering_is_detected(L):
    store = L.store_by_admin(demo.DEMO_ADMIN)
    assert "결과: 통과" in audit.verify_ledger(L, demo.DEMO_MINJI)
    L.run("UPDATE events SET detail=replace(detail, '960', '930') WHERE store_id=? AND seq=52", (store["id"],))
    ok, count, _, broken = L.verify(store["id"])
    assert not ok and broken == 52 and count == 51
    assert "#52번 이력부터" in audit.verify_ledger(L, demo.DEMO_ADMIN)
    assert "경고" in audit.verify_payslip(L, demo.DEMO_JUNHO, "2026-11")


def test_history_views(L):
    day = audit.view_history(L, demo.DEMO_MINJI, "", "2026-11-25")
    assert "#52" in day and "#53" in day and "알바: 민지" in day and "사장님: 민지" in day
    mine = audit.view_history(L, demo.DEMO_JUNHO, "2026-11")
    assert "민지" not in mine and "임금명세서 발급" in mine
    assert "최근 30건만" in audit.view_history(L, demo.DEMO_ADMIN)
    only = audit.view_history(L, demo.DEMO_ADMIN, "2026-12", "", "민지")
    assert "근무 변경 요청 3번" in only and "준호" not in only


def test_events_follow_actions(L):
    A, M, _ = codes(demo.practice_store(L))[:3]
    store = L.store_by_admin(A)
    before = len(L.events(store["id"]))
    service.log_work(L, M, "2026-12-02", "10:00-15:30 휴게30")
    service.log_work(L, M, "2026-12-02", "10:00-15:30 휴게30")           # 같은 내용은 이력을 늘리지 않음
    service.accept_logs(L, A, "2026-12-02", "", "민지")
    service.answer_change(L, A, 3, False, "민지")
    kinds = [e["kind"] for e in L.events(store["id"])[before:]]
    assert kinds == ["log_recorded", "log_accepted", "change_answered"]
    assert L.verify(store["id"])[0]
    text = audit.view_history(L, A, "", "2026-12-02", "민지")
    assert "상대 기록을 받아들임" in text


def test_payslip_seal_and_later_change(L):
    A, M, _ = codes(demo.practice_store(L))[:3]
    service.accept_logs(L, A, "", "2026-11", "민지")
    service.accept_logs(L, A, "2026-11-25", "", "민지")
    issued = service.issue_payslip(L, A, "2026-11", "민지")
    seal = re.search(r"검증값: ([0-9a-f]{8})", issued).group(1)
    ok = audit.verify_payslip(L, M, "2026-11", "", seal)
    assert "결과: 통과" in ok and "받은 명세서의 검증값과 같아요" in ok
    assert "달라요" in audit.verify_payslip(L, M, "2026-11", "", "deadbeef")
    # 발급 뒤 알바가 기록을 고치면 다시 발급이 필요하다고 알려 준다
    service.log_work(L, M, "2026-11-23", "10:00-16:30 휴게30")
    changed = audit.verify_payslip(L, A, "2026-11", "민지")
    assert "발급 뒤에 바뀐 이 달 기록 1건" in changed and "다시 발급이 필요해요" in changed
    assert "명세서를 다시 발급해야" not in summary.month_close(L, A, "2026-11")      # 이견이라 미확정으로 표시
    assert "미확정" in summary.month_close(L, A, "2026-11")


# -- v1.1: 보관과 복원 ------------------------------------------------------------

def test_export_and_import_round_trip(L, tmp_path):
    A, M, J = codes(demo.practice_store(L))[:3]
    service.accept_logs(L, A, "", "2026-11", "민지")
    out = archive.export_ledger(L, A)
    code = re.search(r"ALB1\.\S+", out).group(0)
    with pytest.raises(UserError, match="이미 장부가"):
        archive.import_ledger(L, code)                                    # 있는 장부는 덮어쓰지 않음
    fresh = Ledger(str(tmp_path / "fresh.db"))
    restored = archive.import_ledger(fresh, "  " + code[:200] + "\n" + code[200:] + " ")   # 줄바꿈·공백이 섞여도 됨
    assert "되살렸어요" in restored and A in restored
    assert service.calc_pay(fresh, M, "2026-11") == service.calc_pay(L, M, "2026-11")
    assert service.review_logs(fresh, A, "2026-11", "민지") == service.review_logs(L, A, "2026-11", "민지")
    assert service.view_payslip(fresh, J, "2026-11") == service.view_payslip(L, J, "2026-11")
    assert service.view_week(fresh, M, "2026-12-04") == service.view_week(L, M, "2026-12-04")
    store = fresh.store_by_admin(A)
    assert fresh.verify(store["id"])[0] and fresh.events(store["id"])[0]["kind"] == "ledger_restored"
    service.log_work(fresh, M, "2026-12-02", "10:00-15:30 휴게30")        # 복원 뒤에도 이어서 쓸 수 있음
    assert fresh.verify(store["id"])[1] == 2


def test_import_rejects_broken_code(L):
    code = re.search(r"ALB1\.\S+", archive.export_ledger(L, demo.DEMO_ADMIN)).group(0)
    broken = code[:50] + ("A" if code[50] != "A" else "B") + code[51:]
    for bad in (broken, code[:-3], "ALB1.abc", "hello", ""):
        with pytest.raises(UserError):
            archive.import_ledger(L, bad)
    with pytest.raises(UserError, match="관리 코드"):
        archive.export_ledger(L, demo.DEMO_MINJI)


# -- v1.1: 사장용 종합 ------------------------------------------------------------

def test_store_summary_and_month_close(L):
    s = summary.store_summary(L, demo.DEMO_ADMIN, "2026-11")
    assert "합계(세전): 1,706,250원" in s and "민지: 666,750원" in s and "준호: 1,039,500원" in s
    assert "주휴수당 302,000원" in s and "임시(미확정 2일)" in s
    assert "한 줄로: 11월 인건비는 1,706,250원이에요" in s
    c = summary.month_close(L, demo.DEMO_ADMIN, "2026-11")
    assert "마감 완료 1명 / 전체 2명" in c and "확인 대기 1건, 이견 1건" in c
    assert "1. 민지 확인 대기 1건 확인" in c and "2. 민지 2026-11-25(수) 이견" in c
    with pytest.raises(UserError, match="관리 코드"):
        summary.store_summary(L, demo.DEMO_MINJI, "2026-11")

    A, M, _ = codes(demo.practice_store(L))[:3]
    service.accept_logs(L, A, "", "2026-11", "민지")
    service.accept_logs(L, M, "2026-11-25")
    c = summary.month_close(L, A, "2026-11")
    assert "기록 확정, 명세서 발급 전 (임금 총액 771,750원)" in c
    service.issue_payslip(L, A, "2026-11", "민지")
    c = summary.month_close(L, A, "2026-11")
    assert "마감 완료 2명 / 전체 2명" in c and "남은 일이 없어요" in c
    assert "합계(세전): 1,811,250원" in summary.store_summary(L, A, "2026-11")


def test_estimate_deductions():
    t = summary.estimate_deductions(779_625, "월수금 10:00-15:30 휴게30", 2026)
    assert "= 37,032원" in t and "= 28,027원" in t and "= 3,682원" in t and "= 7,016원" in t
    assert "근로자 부담 예상 합계: 75,757원" in t and "= 703,868원" in t
    short = summary.estimate_deductions(450_000, "주 10시간", 2026)
    assert short.count("대상 아님") == 4 and "예상 합계: 0원" in short
    y27 = summary.estimate_deductions(1_000_000, "주 20시간", 2027)
    assert "× 5% = 50,000원" in y27 and "확정되지 않아" in y27
    with pytest.raises(UserError):
        summary.estimate_deductions(1_000_000, "주 20시간", 2030)
    with pytest.raises(UserError):
        summary.estimate_deductions("많이", "주 20시간", 2026)


def test_ledger_falls_back_when_path_unwritable(monkeypatch, tmp_path):
    """지정한 장부 경로에 쓸 수 없어도 서버는 일해야 한다."""
    blocked = tmp_path / "없는-폴더" / "더-없는-폴더" / "albarang.db"
    monkeypatch.setenv("ALBARANG_DB", str(blocked))
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    L = Ledger()
    assert L.path == str(tmp_path / "albarang.db")
    demo.ensure_demo(L)
    assert "666,750원" in service.calc_pay(L, demo.DEMO_ADMIN, "2026-11", "민지")

    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path / "여기도-없음"))
    M = Ledger()
    assert M.path == ":memory:"
    demo.ensure_demo(M)
    assert "666,750원" in service.calc_pay(M, demo.DEMO_ADMIN, "2026-11", "민지")

    def no_tmp():
        raise FileNotFoundError("No usable temporary directory found")

    monkeypatch.setattr("tempfile.gettempdir", no_tmp)
    N = Ledger()
    assert N.path == ":memory:"

    with pytest.raises(Exception):
        Ledger(str(blocked))


def test_outputs_have_no_tilde(tmp_path):
    """물결표 두 개가 한 문단에 있으면 채팅 화면에서 취소선으로 바뀌므로 출력에 쓰지 않는다."""
    L = Ledger(str(tmp_path / "t.db"))
    demo.ensure_demo(L)
    A, M, J = codes(demo.practice_store(L))[:3]
    outs = [
        service.quick_calc(10_320, "월수금 10:00-15:30 휴게30, 토 18:00-24:00 휴게30", True, 2026),
        service.compare_plans(10_320, "주 15시간", "주 14시간", False, 2026),
        service.my_page(L, A), service.my_page(L, M),
        service.draft_contract(L, A, "민지"),
        service.view_week(L, M, "2026-11-18"),
        service.review_logs(L, A, "2026-11", "민지"),
        service.calc_pay(L, A, "2026-11", "민지"),
        service.view_payslip(L, J, "2026-11"),
        service.check_received(L, J, "2026-11", 1_000_000),
        service.show_basis("주휴"), service.show_basis("가산"), service.show_basis("범위"),
        audit.view_history(L, M, "", "2026-11-25"),
        audit.verify_ledger(L, A),
        summary.store_summary(L, A, "2026-11"),
        summary.month_close(L, A, "2026-11"),
        summary.estimate_deductions(779_625, "월수금 10:00-15:30 휴게30", 2026),
        service.accept_logs(L, A, "2026-11-25", "", "민지"),
        service.add_worker(L, A, "서연", 10_320, "화목 18:00-23:00, 토 18:00-24:00 휴게30", "2026-11-02"),
    ]
    for o in outs:
        assert "~" not in o, o


# -- v1.4: 말한 그대로 받는 날짜, 물은 것만 답하기, 새 소식, 실제 받는 돈 ---------------

FRI = date(2026, 12, 11)      # 테스트의 오늘(금요일)


@pytest.mark.parametrize("text,prefer,expected", [
    ("오늘", "", date(2026, 12, 11)), ("어제", "", date(2026, 12, 10)), ("그저께", "", date(2026, 12, 9)),
    ("내일", "", date(2026, 12, 12)), ("모레", "", date(2026, 12, 13)),
    ("월요일", "", date(2026, 12, 7)), ("이번 주 일요일", "", date(2026, 12, 13)),
    ("다음 주 금요일", "", date(2026, 12, 18)), ("지난주 수요일", "", date(2026, 12, 2)),
    ("토요일", "past", date(2026, 12, 5)), ("월요일", "future", date(2026, 12, 14)),
    ("12월 4일", "", date(2026, 12, 4)), ("11/25", "", date(2026, 11, 25)), ("1월 5일", "", date(2027, 1, 5)),
    ("4일", "", date(2026, 12, 4)), ("2026-11-03", "", date(2026, 11, 3)), ("26.11.3", "", date(2026, 11, 3)),
    ("20261103", "", date(2026, 11, 3)), ("12월 4일(금)", "", date(2026, 12, 4)),
    ("다음 주", "", date(2026, 12, 14)), ("이번 주", "", date(2026, 12, 7)), ("지난주", "", date(2026, 11, 30)),
    ("다음주에", "", date(2026, 12, 14)),
])
def test_read_day(text, prefer, expected):
    assert core.read_day(text, FRI, prefer=prefer) == expected


@pytest.mark.parametrize("text", ["", "언젠가", "13월 40일", "매일", "휴일"])
def test_read_day_bad(text):
    with pytest.raises(UserError):
        core.read_day(text, FRI)


@pytest.mark.parametrize("text,expected", [
    ("이번 달", (2026, 12)), ("지난달", (2026, 11)), ("저번 달", (2026, 11)), ("다음 달", (2027, 1)),
    ("11월", (2026, 11)), ("1월", (2027, 1)), ("2026-11", (2026, 11)), ("2026년 11월", (2026, 11)), ("202611", (2026, 11)),
])
def test_read_month(text, expected):
    assert core.read_month(text, FRI) == expected
    assert service.read_month("") == (2026, 12)


def test_tools_take_spoken_dates(L):
    assert service.calc_pay(L, demo.DEMO_MINJI, "지난달") == service.calc_pay(L, demo.DEMO_MINJI, "2026-11")
    assert service.review_logs(L, demo.DEMO_ADMIN, "11월", "민지") == service.review_logs(L, demo.DEMO_ADMIN, "2026-11", "민지")
    assert service.view_week(L, demo.DEMO_MINJI, "12월 4일") == service.view_week(L, demo.DEMO_MINJI, "2026-12-04")
    assert "2026년 12월" in summary.month_close(L, demo.DEMO_ADMIN, "")
    A, M, _ = codes(demo.practice_store(L))[:3]
    out = service.log_work(L, M, "어제", "10:00-15:30 휴게30")        # 12/10(목)은 쉬는 날이지만 기록은 남는다
    assert "2026-12-10(목)" in out
    out = service.propose_change(L, M, "월요일", "휴무")               # 지난 월요일이 아니라 다가오는 월요일
    assert "2026-12-14(월)" in out


def test_day_status_answers_one_day(L):
    out = service.day_status(L, demo.DEMO_MINJI, "12월 4일")
    lines = out.split("\n")
    assert lines[0] == "[하루 상태] 카페 봄 · 민지 · 2026-12-04(금)"
    assert lines[1].startswith("한 줄로: 알바가 올린 변경 요청 3번(휴무)은 사장님이 아직 답하지 않았어요.")
    assert "사유: 기말시험" in out and len(lines) <= 6
    assert "변경 요청 3번 수락할게" in service.day_status(L, demo.DEMO_ADMIN, "2026-12-04", "민지")
    dispute = service.day_status(L, demo.DEMO_ADMIN, "2026-11-25", "민지")
    assert "이견" in dispute and "차이 30분" in dispute and "5,250원" in dispute
    done = service.day_status(L, demo.DEMO_MINJI, "2026-11-18")
    assert "변경 요청 1번" in done and "수락" in done and "쉬는 날" in done
    assert "근무 기록은 양쪽이 확인해 확정됐어요" in service.day_status(L, demo.DEMO_MINJI, "2026-11-02")


def test_todo_and_news(L):
    demo_todo = service.todo(L, demo.DEMO_ADMIN)
    assert "한 줄로: 지금 챙길 일이 3건" in demo_todo and "최근 소식" in demo_todo
    assert service.todo(L, demo.DEMO_ADMIN) == demo_todo            # 읽기 전용 데모는 볼 때마다 같다
    assert "사장님의 답을 기다리는 일" in service.todo(L, demo.DEMO_MINJI)
    A, M, _ = codes(demo.practice_store(L))[:3]
    first = service.todo(L, A)
    assert "새 소식 (지난번 확인한 뒤로 알바가 한 일" in first
    assert "한 일이 없어요" in service.todo(L, A)                    # 한 번 본 소식은 다시 나오지 않는다
    service.log_work(L, M, "2026-12-02", "10:00-15:30 휴게30")
    again = service.my_page(L, A)
    assert "한 일 1건" in again and "민지 2026-12-02(수) 근무 기록" in again
    assert "한 일이 없어요" in service.my_page(L, A)
    worker_view = service.todo(L, M)                                # 알바는 자기에 관한 사장님의 일만 본다
    assert "준호" not in worker_view


def test_answer_change_without_number(L):
    A, M, _ = codes(demo.practice_store(L))[:3]
    out = service.answer_change(L, A, 0, True, "민지")               # 답할 요청이 하나뿐이면 그 요청
    assert "[근무 변경 확정] 민지 · 2026-12-04(금) → 휴무" in out and "알바에게 보낼 말" in out
    assert "답할 변경 요청이 없어요" in service.answer_change(L, A, 0, True, "민지")
    service.propose_change(L, A, "2026-12-07", "10:00-17:00 휴게60", "민지")
    service.propose_change(L, A, "2026-12-09", "휴무", "민지")
    many = service.answer_change(L, M, 0, True)
    assert "답할 요청이 2건" in many and "4번" in many and "5번" in many


def test_accept_all_waiting_without_month(L):
    A, M, _ = codes(demo.practice_store(L))[:3]
    out = service.accept_logs(L, A, "", "", "민지")
    assert "2026-11-30(월) 확정" in out and "이견이 있는 날은 한꺼번에 맞추지 않았어요: 2026-11-25(수)" in out
    assert "2026-11-25 기록은 상대 기록으로 맞출게" in out


def test_reissue_code(L):
    A, M, _ = codes(demo.practice_store(L))[:3]
    out = service.reissue_code(L, A, "민지")
    new_m = codes(out)[0]
    assert new_m != M and "이전 초대 코드는 이제 쓸 수 없어요" in out
    with pytest.raises(UserError):
        service.my_page(L, M)
    assert "[알바 화면]" in service.my_page(L, new_m)
    new_a = codes(service.reissue_code(L, A, "관리 코드"))[0]
    with pytest.raises(UserError):
        service.my_page(L, A)
    assert "민지 초대 코드를 새로 만듦" in audit.view_history(L, new_a) and "결과: 통과" in audit.verify_ledger(L, new_a)
    with pytest.raises(UserError):
        service.reissue_code(L, new_m, "민지")                       # 알바 코드로는 못 바꾼다
    with pytest.raises(UserError):
        service.reissue_code(L, demo.DEMO_ADMIN, "민지")              # 읽기 전용 데모


def test_take_home_and_payslip_deductions(L):
    t = core.take_home(779_625, 930, 2026)
    assert (t.income_tax, t.local_tax, t.insurance_total) == (23_380, 2_330, 75_757)
    small = core.take_home(450_000, 600, 2026)
    assert small.insurance_total == 0 and small.tax_total == 14_850
    quick = service.quick_calc(10_320, "주3일 5시간", False, 2026)
    assert quick.split("\n")[1].startswith("한 줄로: 한 주 185,760원, 한 달 약 807,127원이에요(세전).")
    assert "3.3%를 떼는 경우: 807,127원 − 26,630원 = 780,497원" in quick
    A, M, _ = codes(demo.practice_store(L))[:3]
    service.accept_logs(L, A, "", "", "민지")
    service.accept_logs(L, A, "2026-11-25", "", "민지")
    pay = service.calc_pay(L, M, "지난달")
    assert "한 줄로: 민지 님 11월 급여는 779,625원이에요(세전, 확정)." in pay
    assert "4대보험에 가입한 경우: 779,625원 − 75,757원 = 703,868원" in pay
    assert "3.3%를 떼는 경우: 779,625원 − 25,710원 = 753,915원" in pay
    slip = service.issue_payslip(L, A, "2026-11", "민지", "3.3% 떼고")
    assert "소득세(3%): 23,380원" in slip and "지방소득세(0.3%): 2,330원" in slip and "= 753,915원" in slip
    assert "실제 받는 돈: 발급된 임금명세서 기준 753,915원" in service.calc_pay(L, M, "2026-11")
    slip = service.issue_payslip(L, A, "2026-11", "민지", "4대보험")
    assert "국민연금: 37,032원" in slip and "고용보험: 7,016원" in slip and "= 703,868원" in slip
    slip = service.issue_payslip(L, A, "2026-11", "민지", "고용보험 6,120")
    assert "= 773,505원" in slip and "요율로 계산한 값" not in slip


def test_criteria_first_when_hours_unknown():
    out = service.check_eligibility("", False, "주휴수당 받을 수 있나")
    assert out.startswith("[받을 수 있는 기준]") and "15시간 이상" in out and "근무 시간" in out
    assert "퇴직금" not in out.split("\n")[1]
    asked = service.check_eligibility("주 20시간", False, "퇴직금")
    assert asked.split("\n")[1] == "물어본 것: 퇴직금: 1년 이상 일하면 대상"
    assert service.check_eligibility("주 14시간", False, "주휴").split("\n")[1].startswith("물어본 것: 주휴수당: 대상 아님")


def test_next_steps_and_new_topics():
    out = service.next_steps("사장이 주휴수당 안 준대 어떡해")
    assert "주휴수당을 못 받고 있을 때" in out and "알바랑에서 지금 할 수 있는 일" in out and "1350" in out
    assert "상대에게 보낼 말" in out and "판정하지 않아요" in out
    assert "월급이 덜 들어왔거나" in service.next_steps("월급이 덜 들어왔어")
    assert "갑자기 그만두라는" in service.next_steps("내일부터 나오지 말래")
    assert "3.3%나 보험료를" in service.next_steps("월급에서 3.3% 뗐어")
    assert "어떤 상황인지 알려 주세요" in service.next_steps("음")
    assert "사업소득 원천징수" in service.show_basis("3.3%가 뭐야")
    assert "8자리 번호" in service.show_basis("검증값 뜻")
    assert "1350" in service.show_basis("범위") and "기억하지 못해요" in service.show_basis("범위")


def test_backup_nudge(L):
    assert "보관" not in service.my_page(L, demo.DEMO_ADMIN).replace("보관 코드", "")   # 읽기 전용 데모에는 알리지 않는다
    A, _, _ = codes(demo.practice_store(L))[:3]
    assert "아직 보관 코드를 만든 적이 없어요" in service.my_page(L, A)
    archive.export_ledger(L, A)
    assert "보관:" not in service.my_page(L, A)
    for d in ("2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"):
        service.log_work(L, A, d, "결근", "준호") if d >= "2026-12-05" else service.log_work(L, A, d, "10:00-15:30 휴게30", "민지")
    assert "마지막으로 보관한 뒤 장부가 5번 바뀌었어요" in service.todo(L, A)


def test_new_outputs_are_clean(L):
    A, M, J = codes(demo.practice_store(L))[:3]
    outs = [
        service.todo(L, A), service.todo(L, M), service.day_status(L, M, "2026-12-04"),
        service.day_status(L, A, "2026-11-25", "민지"), service.next_steps("주휴수당"), service.next_steps(""),
        service.show_basis("공제"), service.show_basis("용어"), service.check_eligibility("", False, ""),
        service.check_eligibility("주 20시간", True, "4대보험"),
        summary.estimate_deductions(779_625, "월수금 10:00-15:30 휴게30", 2026),
        service.log_work(L, M, "2026-12-02", "10:00-16:00 휴게30"),
        service.log_work(L, A, "2026-12-02", "10:00-15:30 휴게30", "민지"),
        service.answer_change(L, A, 0, False, "민지"),
        service.reissue_code(L, A, "준호"),
        archive.export_ledger(L, A),
    ]
    for o in outs:
        assert "~" not in o and "이(가)" not in o and "None" not in o and "알바이 " not in o and "사장님가 " not in o, o
        for word in ("소정근로일", "실근로", "잠정", "해시"):
            assert word not in o, (word, o)


def test_week_words_and_default_received_month(L):
    assert service.view_week(L, demo.DEMO_MINJI, "다음 주").startswith("[주간 근무표] 카페 봄 · 민지 · 2026-12-14(월)부터")
    assert service.check_received(L, demo.DEMO_JUNHO, "", 1_000_000) == service.check_received(L, demo.DEMO_JUNHO, "2026-11", 1_000_000)


def test_owner_answers_without_name(L):
    A, M, J = codes(demo.practice_store(L))[:3]
    out = service.answer_change(L, A, 0, True)                      # 직원이 둘이어도 답할 요청이 하나면 그 요청
    assert "[근무 변경 확정] 민지 · 2026-12-04(금) → 휴무" in out
    assert "답할 변경 요청이 없어요" in service.answer_change(L, A, 0, True)
    service.propose_change(L, M, "2026-12-09", "휴무")
    service.propose_change(L, J, "2026-12-12", "휴무")
    many = service.answer_change(L, A, 0, True)
    assert "답할 요청이 2건" in many and "민지 4번" in many and "준호 1번" in many
    with pytest.raises(UserError):
        service.answer_change(L, A, 1, True)                        # 번호만으로는 어느 직원인지 알 수 없다
    assert "[근무 변경 확정] 준호" in service.answer_change(L, A, 1, True, "준호")


def test_month_close_confirms_waiting_and_says_so(L):
    with pytest.raises(UserError):
        summary.month_close(L, demo.DEMO_ADMIN, "2026-11", True)        # 읽기 전용 데모는 확정하지 않는다
    A, M, _ = codes(demo.practice_store(L))[:3]
    before = summary.month_close(L, A, "2026-11")
    assert before.startswith("[월말 마감 점검]") and "확인 대기 1건" in before and "임시 666,750원" in before
    out = summary.month_close(L, A, "지난달", True)
    lines = out.split("\n")
    assert lines[0].startswith("[월말 마감] 카페 봄 (연습용) · 2026년 11월")
    assert lines[1].startswith("이번에 확정한 기록 1건") and lines[2].startswith("- 민지 2026-11-30(월) 확정: 10:00-15:30")
    assert "확인 대기" not in out.split("지금 상태")[1].split("남은 일")[0]
    assert "이견 1건" in out and "임시 719,250원" in out and "마감 완료 1명 / 전체 2명" in out
    assert "민지 2026-11-30(월) 상대 기록을 받아들임" in audit.view_history(L, A, "", "2026-11-30")
    again = summary.month_close(L, A, "2026-11", True)
    assert "이번에 확정한 기록 0건" in again and "확인을 기다리던 기록이 없었어요" in again
    service.accept_logs(L, A, "2026-11-25", "", "민지")
    done = summary.month_close(L, A, "2026-11", True)
    assert "민지 명세서 발급" in done and "기록 확정, 명세서 발급 전 (임금 총액 779,625원)" in done


# -- v1.8: 빠진 값을 되물을 때 통째로 다시 보낼 문장을 준다 ---------------------

def test_add_worker_missing_values_gives_full_sentence(L):
    A = codes(service.create_store(L, "달빛카페", False, 10))[0]
    out = service.add_worker(L, A, "지수", 11_000, "수목금 14:00-19:00")
    assert out.startswith("[직원 등록] 아직 등록하지 않았어요. 근무 시작일이 빠졌어요.")
    assert "받은 것: 이름 지수 · 시급 11,000원 · 근무 수목금 14:00-19:00" in out
    assert f'"{A} 직원 등록해 줘. 지수, 시급 11,000원, 수목금 14:00-19:00, ○월 ○일부터"' in out
    assert "직원 0명" in service.my_page(L, A)                    # 등록되지 않았다
    out = service.add_worker(L, A, start_date="2026-12-14")       # 빠진 값만 보낸 말
    assert "직원 이름, 시급, 근무 요일과 시각이 빠졌어요" in out and "2026-12-14부터" in out
    assert "○○(이름), 시급 ○○원" in out
    out = service.add_worker(L, A, "지수", 11_000, "수목금 14:00-19:00", "2026-12-01")
    assert "지수 님을 등록했어요" in out


def test_log_work_missing_time_gives_full_sentence(L):
    A = codes(service.create_store(L, "달빛카페", False, 10))[0]
    W = codes(service.add_worker(L, A, "지수", 11_000, "월화수목금 14:00-19:00", "2026-11-02"))[0]
    out = service.log_work(L, W, "2026-11-03")
    assert "아직 기록하지 않았어요" in out and "근무 시각이 빠졌어요" in out
    assert f'"{W} 2026-11-03에 ○시부터 ○시까지 일했어"' in out
    out = service.log_work(L, A, "2026-11-03", "", "지수")
    assert f'"{A} 지수 2026-11-03에 ○시부터 ○시까지 일했어"' in out
    assert "근무 기록: 아직 없어요" in service.day_status(L, W, "2026-11-03")
    assert "사장님 확인 대기" in service.log_work(L, W, "2026-11-03", "14:00-19:00")
