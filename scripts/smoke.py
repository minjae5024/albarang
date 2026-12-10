"""도구를 차례로 불러 결과 글을 눈으로 확인한다(임시 장부 파일 사용)."""
import os
import sys
import tempfile
from datetime import date

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from albarang import demo, service  # noqa: E402
from albarang.db import Ledger  # noqa: E402

service.today = lambda: date(2026, 12, 11)
path = os.path.join(tempfile.mkdtemp(), "smoke.db")
L = Ledger(path)
demo.ensure_demo(L)


def show(title, text):
    print("=" * 8, title, "=" * 8)
    print(text)
    print()


which = sys.argv[1] if len(sys.argv) > 1 else "all"

if which in ("all", "calc"):
    show("quick 1", service.quick_calc(10320, "주3일 5시간"))
    show("quick 2", service.quick_calc(10320, "월수금 10:00-15:00", True))
    show("quick 3", service.quick_calc(9500, "토일 14:00-23:30 휴게30", True, 2026))
    show("compare", service.compare_plans(10320, "주 15시간", "주 14시간"))
    show("elig", service.check_eligibility("주 14시간", False))
    show("basis", service.show_basis("주휴수당 근거"))
    show("basis none", service.show_basis(""))
    show("sev", service.calc_severance(10320, "주 20시간", "2025-10-01", "2026-12-10"))
    show("sev no", service.calc_severance(10320, "주 20시간", "2026-03-01", "2026-12-10"))

if which in ("all", "demo"):
    A, M, J = demo.DEMO_ADMIN, demo.DEMO_MINJI, demo.DEMO_JUNHO
    show("owner page", service.my_page(L, A))
    show("minji page", service.my_page(L, M))
    show("review all", service.review_logs(L, A, "2026-11"))
    show("review minji", service.review_logs(L, A, "2026-11", "민지"))
    show("pay minji owner", service.calc_pay(L, A, "2026-11", "민지"))
    show("pay minji worker", service.calc_pay(L, M, "2026-11"))
    show("pay junho", service.calc_pay(L, J, "2026-11"))
    show("slip junho", service.view_payslip(L, J, "2026-11"))
    show("recv junho", service.check_received(L, J, "2026-11", 1000000))
    show("week", service.view_week(L, M, "2026-11-18"))
    show("week dec", service.view_week(L, A, "2026-12-04", "민지"))
    show("contract", service.draft_contract(L, A, "민지"))
    try:
        show("readonly", service.log_work(L, M, "2026-12-02", "10:00-15:30 휴게30"))
    except Exception as e:  # noqa: BLE001
        show("readonly", f"{type(e).__name__}: {e}")

if which in ("all", "flow"):
    out = demo.practice_store(L)
    show("practice", out)
    import re
    codes = re.findall(r"[GA]-[A-Z0-9]{6}", out)
    A, M, J = codes[0], codes[1], codes[2]
    show("accept month", service.accept_logs(L, A, "", "2026-11", "민지"))
    show("issue blocked", service.issue_payslip(L, A, "2026-11", "민지"))
    show("accept day", service.accept_logs(L, A, "2026-11-25", "", "민지"))
    show("pay settled", service.calc_pay(L, M, "2026-11"))
    show("issue", service.issue_payslip(L, A, "2026-11", "민지", "소득세 0, 고용보험 6120"))
    show("recv", service.check_received(L, M, "2026-11", 700000))
    show("answer", service.answer_change(L, A, 3, True, "민지"))
    show("propose", service.propose_change(L, A, "2026-12-09", "10:00-17:30 휴게30", "민지", "단체 예약"))
    show("answer2", service.answer_change(L, M, 4, True))
    show("log", service.log_work(L, M, "2026-12-09", "10:00-18:00 휴게30"))
    show("log owner", service.log_work(L, A, "2026-12-09", "10:00-17:30 휴게30", "민지"))
    show("new store", service.create_store(L, "편의점 달", False, 5))
