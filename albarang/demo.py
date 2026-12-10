"""데모 가게. 고정된 2026년 11월 데이터로, 언제 실행해도 같은 결과가 나온다.

- 읽기 전용 데모: 코드가 고정돼 있고 내용을 바꿀 수 없다(테스트 시나리오의 기대 결과가 변하지 않음).
- 연습용 가게: 같은 내용을 새 코드로 복사한 가게. 기록 확인·이견 맞추기·명세서 발급을 직접 해 볼 수 있다.

변경 이력의 시각도 고정해서 채운다. 그래서 이력 해시와 명세서 검증값도 언제나 같다.
"""
from __future__ import annotations

from datetime import date, timedelta

from . import service
from .core import Shift, parse_pattern
from .db import Ledger

DEMO_ADMIN = "G-DEMO26"
DEMO_MINJI = "A-MINJI26"
DEMO_JUNHO = "A-JUNHO26"

STORE_NAME = "카페 봄"


def seed(ledger: Ledger, readonly: bool) -> dict:
    """데모 내용을 채운 가게를 만든다. readonly면 고정 코드를 쓴다."""
    with ledger.tx():
        if readonly:
            ledger.delete_store(DEMO_ADMIN)
        store = ledger.create_store(
            STORE_NAME if readonly else STORE_NAME + " (연습용)", True, 10,
            admin_code=DEMO_ADMIN if readonly else None, at="2026-09-01 09:00:00",
        )
        usual = Shift(600, 930, 30)       # 민지: 10:00~15:30, 휴게 30분
        weekend = Shift(840, 1380, 60)    # 준호: 14:00~23:00, 휴게 1시간
        minji = ledger.add_worker(
            store["id"], "민지", 10_500, parse_pattern("월수금 10:00-15:30 휴게30"), date(2026, 9, 1), None,
            "홀 서빙과 음료 제조", invite_code=DEMO_MINJI if readonly else None, at="2026-09-01 09:10:00",
        )
        ledger.set_confirmed(minji["id"], at="2026-09-01 12:30:00")
        junho = ledger.add_worker(
            store["id"], "준호", 11_000, parse_pattern("토일 14:00-23:00 휴게60"), date(2026, 10, 3), None,
            "주말 마감", invite_code=DEMO_JUNHO if readonly else None, at="2026-10-02 18:00:00",
        )
        ledger.set_confirmed(junho["id"], at="2026-10-02 20:15:00")

        # 시각 순서대로 쌓이도록 (시각, 할 일)을 모아 정렬한 뒤 실행한다.
        steps: list[tuple[str, object]] = []

        def claim(worker, day: date, side: str, value, hh: int, mm: int, next_day: bool = False) -> None:
            stamp_day = day + timedelta(days=1) if next_day else day
            at = f"{stamp_day.isoformat()} {hh:02d}:{mm:02d}:00"
            steps.append((at, lambda: ledger.set_claim(worker["id"], day, side, value, at=at)))

        def both(worker, day: date, value, hh: int, mm: int) -> None:
            """알바가 그날 기록하고 사장이 다음 날 아침에 같은 내용으로 기록한다."""
            claim(worker, day, "worker", value, hh, mm)
            claim(worker, day, "owner", value, 9, 30, next_day=True)

        # 민지: 평소 근무
        for d in (date(2026, 10, 26), date(2026, 10, 28), date(2026, 10, 30),
                  date(2026, 11, 2), date(2026, 11, 4), date(2026, 11, 6), date(2026, 11, 9), date(2026, 11, 13),
                  date(2026, 11, 16), date(2026, 11, 20), date(2026, 11, 23)):
            both(minji, d, usual, 15, 40)
        # 11/11: 한 시간 더 일함(양쪽 확인)
        both(minji, date(2026, 11, 11), Shift(600, 990, 30), 16, 40)
        # 11/18 쉬고 11/19에 대신 근무(미리 합의한 변경)
        steps.append(("2026-11-16 16:00:00", lambda: ledger.add_change(
            minji["id"], date(2026, 11, 18), None, "worker", "학교 시험", at="2026-11-16 16:00:00")))
        steps.append(("2026-11-16 16:05:00", lambda: ledger.add_change(
            minji["id"], date(2026, 11, 19), usual, "worker", "18일 대신 근무", at="2026-11-16 16:05:00")))
        steps.append(("2026-11-16 18:00:00", lambda: ledger.set_change_status(
            ledger.change(minji["id"], 1)["id"], "accepted", "owner", at="2026-11-16 18:00:00")))
        steps.append(("2026-11-16 18:01:00", lambda: ledger.set_change_status(
            ledger.change(minji["id"], 2)["id"], "accepted", "owner", at="2026-11-16 18:01:00")))
        both(minji, date(2026, 11, 19), usual, 15, 40)
        # 11/25: 이견(알바는 16:00까지, 사장님은 15:30까지)
        claim(minji, date(2026, 11, 25), "worker", Shift(600, 960, 30), 16, 10)
        claim(minji, date(2026, 11, 25), "owner", usual, 9, 30, next_day=True)
        # 11/27: 결근(양쪽 확인)
        claim(minji, date(2026, 11, 27), "owner", "absent", 16, 0)
        claim(minji, date(2026, 11, 27), "worker", "absent", 19, 20)
        # 11/30: 알바만 기록(사장님 확인 대기)
        claim(minji, date(2026, 11, 30), "worker", usual, 15, 40)
        # 12/4 휴무 요청(사장님이 답할 차례)
        steps.append(("2026-11-30 21:00:00", lambda: ledger.add_change(
            minji["id"], date(2026, 12, 4), None, "worker", "기말시험", at="2026-11-30 21:00:00")))

        # 준호: 주말 마감, 모두 확정
        for d in (date(2026, 10, 31), date(2026, 11, 1), date(2026, 11, 7), date(2026, 11, 8), date(2026, 11, 15),
                  date(2026, 11, 21), date(2026, 11, 22), date(2026, 11, 28), date(2026, 11, 29)):
            both(junho, d, weekend, 23, 10)
        both(junho, date(2026, 11, 14), Shift(840, 1440, 60), 23, 59)   # 자정까지 한 시간 더

        for _, step in sorted(steps, key=lambda x: x[0]):
            step()

        # 준호 11월 명세서 발급(고정 시각)
        clock = ledger.clock
        ledger.clock = lambda: "2026-12-01 10:00:00"
        try:
            service.issue_payslip(ledger, store["admin_code"], "2026-11", "준호")
        finally:
            ledger.clock = clock

        if readonly:
            ledger.run("UPDATE stores SET readonly=1 WHERE id=?", (store["id"],))
    return {"admin": store["admin_code"], "minji": minji["invite_code"], "junho": junho["invite_code"]}


def ensure_demo(ledger: Ledger) -> None:
    seed(ledger, readonly=True)


def practice_store(ledger: Ledger) -> str:
    codes = seed(ledger, readonly=False)
    return "\n".join([
        f"[연습용 가게] '{STORE_NAME} (연습용)'을 만들었어요. 2026년 11월 근무 기록이 들어 있어요.",
        f"- 관리 코드(사장님용): {codes['admin']}",
        f"- 민지 초대 코드: {codes['minji']} (월수금 근무, 시급 10,500원)",
        f"- 준호 초대 코드: {codes['junho']} (토일 근무, 시급 11,000원)",
        "",
        "들어 있는 상황",
        "- 민지: 11월 25일 근무 시간에 이견(알바 16:00까지, 사장님 15:30까지), 11월 30일은 사장님 확인 대기, 12월 4일 휴무 요청 대기",
        "- 준호: 11월 기록이 모두 확정됐고 임금명세서가 발급돼 있어요",
        "",
        "해 볼 수 있는 일",
        f"- 사장님으로: \"{codes['admin']} 민지 11월 근무 기록 보여 줘\" → 대기 기록 확인 → 이견 맞추기 → 급여 계산 → 명세서 발급",
        f"- 알바로: \"{codes['minji']} 11월 급여 계산해 줘\" · \"{codes['junho']} 11월분으로 100만 원 들어왔어\"",
        "",
        f"내용이 바뀌지 않는 읽기 전용 데모는 관리 코드 {DEMO_ADMIN}, 민지 {DEMO_MINJI}, 준호 {DEMO_JUNHO}예요.",
    ])
