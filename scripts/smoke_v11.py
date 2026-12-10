"""v1.1에서 더한 도구(이력·검증, 보관·복원, 종합)를 차례로 불러 결과 글을 확인한다."""
import os
import re
import sys
import tempfile
from datetime import date

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from albarang import archive, audit, demo, service, summary  # noqa: E402
from albarang.db import Ledger  # noqa: E402

service.today = lambda: date(2026, 12, 11)
L = Ledger(os.path.join(tempfile.mkdtemp(), "smoke.db"))
demo.ensure_demo(L)
A, M, J = demo.DEMO_ADMIN, demo.DEMO_MINJI, demo.DEMO_JUNHO


def show(title, text):
    print("=" * 8, title, "=" * 8)
    print(text)
    print()


show("history minji 11-25", audit.view_history(L, M, "", "2026-11-25"))
show("history owner recent", audit.view_history(L, A))
show("verify", audit.verify_ledger(L, A))
show("verify slip junho", audit.verify_payslip(L, J, "2026-11"))
show("slip junho", service.view_payslip(L, J, "2026-11"))
show("summary", summary.store_summary(L, A, "2026-11"))
show("close", summary.month_close(L, A, "2026-11"))
show("deduct", summary.estimate_deductions(779625, "월수금 10:00-15:30 휴게30", 2026))
show("deduct short", summary.estimate_deductions(450000, "주 10시간", 2026))
exp = archive.export_ledger(L, A)
show("export", exp[:600] + " ...")
code = re.search(r"ALB1\.\S+", exp).group(0)
print("backup code length:", len(code))
L2 = Ledger(os.path.join(tempfile.mkdtemp(), "restore.db"))
show("import", archive.import_ledger(L2, code))
show("restored pay", service.calc_pay(L2, J, "2026-11")[:330])
show("restored verify slip", audit.verify_payslip(L2, J, "2026-11"))
