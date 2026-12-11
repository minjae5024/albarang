"""떠 있는 알바랑 MCP 서버를 실제 MCP 클라이언트로 점검한다.

사용: python scripts/e2e_check.py http://127.0.0.1:8000
- 도구 목록과 설명이 내려오는지
- 읽기 전용 데모 시나리오를 5번씩 불러 글자 하나까지 같은지, 기대 금액이 들어 있는지
- 프록시 뒤에서처럼 Host 헤더가 달라도 받는지
"""
import asyncio
import sys

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

sys.stdout.reconfigure(encoding="utf-8")
BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")

SCENARIOS = [
    ("quick_calc", {"hourly_wage": 10320, "schedule": "주3일 5시간", "year": 2026}, "185,760원"),
    ("compare_plans", {"hourly_wage": 10320, "schedule_a": "주 15시간", "schedule_b": "주 14시간", "year": 2026},
     "-41,280원"),
    ("check_eligibility", {"schedule": "주 14시간"}, "대상 아님"),
    ("show_basis", {"topic": "범위"}, "1350"),
    ("calc_severance", {"hourly_wage": 10320, "schedule": "주 20시간", "start_date": "2025-10-01",
                        "last_date": "2026-12-10"}, "1,267,972원"),
    ("my_page", {"code": "G-DEMO26"}, "이견 1건"),
    ("my_page", {"code": "A-MINJI26"}, "31,500원"),
    ("review_logs", {"code": "G-DEMO26", "month": "2026-11", "worker": "민지"}, "차이 30분"),
    ("calc_pay", {"code": "G-DEMO26", "month": "2026-11", "worker": "민지"}, "666,750원"),
    ("calc_pay", {"code": "A-JUNHO26", "month": "2026-11"}, "1,039,500원"),
    ("view_payslip", {"code": "A-JUNHO26", "month": "2026-11"}, "실지급액: 1,039,500원"),
    ("check_received", {"invite_code": "A-JUNHO26", "month": "2026-11", "received_amount": 1000000},
     "39,500원 적게"),
    ("view_week", {"code": "A-MINJI26", "date": "2026-11-18"}, "[합의한 변경]"),
    ("draft_contract", {"code": "G-DEMO26", "worker": "민지"}, "근로일별 근로시간"),
    ("log_work", {"code": "A-MINJI26", "date": "2026-12-02", "time": "10:00-15:30 휴게30"}, "읽기 전용"),
    ("calc_pay", {"code": "G-XXXXXX", "month": "2026-11"}, "찾지 못했어요"),
    ("quick_calc", {"hourly_wage": 10320, "schedule": "아무 때나"}, "[안내]"),
    # v1.1
    ("view_history", {"code": "A-MINJI26", "date": "2026-11-25"}, "[86d1f5f9]"),
    ("verify_ledger", {"code": "G-DEMO26"}, "마지막 검증값: dc0aa3f9"),
    ("verify_payslip", {"code": "A-JUNHO26", "month": "2026-11", "seal": "dc0aa3f9"}, "결과: 통과"),
    ("store_summary", {"admin_code": "G-DEMO26", "month": "2026-11"}, "합계(세전): 1,706,250원"),
    ("month_close", {"admin_code": "G-DEMO26", "month": "2026-11"}, "마감 완료 1명 / 전체 2명"),
    ("estimate_deductions", {"monthly_pay": 779625, "schedule": "월수금 10:00-15:30 휴게30", "year": 2026},
     "75,757원"),
    ("export_ledger", {"admin_code": "G-DEMO26"}, "ALB1."),
    # v1.4
    ("todo", {"code": "G-DEMO26"}, "지금 챙길 일이 3건"),
    ("todo", {"code": "A-MINJI26"}, "사장님의 답을 기다리는 일"),
    ("day_status", {"code": "A-MINJI26", "date": "2026-12-04"}, "사장님이 아직 답하지 않았어요"),
    ("day_status", {"code": "G-DEMO26", "date": "2026년 11월 25일", "worker": "민지"}, "차이 30분"),
    ("check_eligibility", {"ask": "주휴수당"}, "[받을 수 있는 기준]"),
    ("check_eligibility", {"schedule": "주 20시간", "ask": "퇴직금"}, "물어본 것: 퇴직금: 1년 이상 일하면 대상"),
    ("next_steps", {"situation": "사장이 주휴수당 안 준대 어떡해"}, "알바랑에서 지금 할 수 있는 일"),
    ("show_basis", {"topic": "3.3%"}, "사업소득 원천징수"),
    ("quick_calc", {"hourly_wage": 10000, "schedule": "주말만 8시간씩", "year": 2026}, "3.3%를 떼는 경우: 834,240원 − 27,520원 = 806,720원"),
    # v1.7: 요일 없이 일수와 시각만 말한 근무, 그 문장만으로 통하는 '이어서 할 말'
    ("quick_calc", {"hourly_wage": 10030, "schedule": "주4일 17:00-22:00", "year": 2026}, "한 주 240,720원"),
    ("quick_calc", {"hourly_wage": 11000, "schedule": "주3일 22:00-06:00", "five_or_more": True, "year": 2026},
     "야간근로 가산: 24시간 × 11,000원 × 50% = 132,000원"),
    ("quick_calc", {"hourly_wage": 12000, "schedule": "주 15시간", "year": 2026},
     "\"시급 12,000원인데 주 15시간에서 주 14시간으로 줄이면 어떻게 돼?\""),
    ("estimate_deductions", {"monthly_pay": 938520, "schedule": "주 15시간", "year": 2026}, "3.3%를 떼면 907,560원"),
    ("calc_pay", {"code": "A-JUNHO26", "month": "2026년 11월"}, "한 줄로: 준호 님 11월 급여는 1,039,500원이에요(세전, 확정)."),
    ("view_week", {"code": "A-MINJI26", "date": "2026-11-18"}, "2026-11-16(월)부터"),
]


def text_of(result) -> str:
    return "\n".join(c.text for c in result.content if getattr(c, "text", None))


async def main() -> int:
    failures = 0
    headers = {"Host": "albarang-test.example.internal"}
    async with streamablehttp_client(BASE + "/mcp", headers=headers) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            print(f"도구 {len(tools)}개: " + ", ".join(t.name for t in tools))
            for t in tools:
                if not t.description or len(t.description) < 20:
                    print(f"  ✗ 설명이 짧음: {t.name}")
                    failures += 1
            for name, args, expect in SCENARIOS:
                outs = [text_of(await session.call_tool(name, args)) for _ in range(5)]
                same = all(o == outs[0] for o in outs)
                ok = same and expect in outs[0]
                failures += not ok
                print(f"  {'✓' if ok else '✗'} {name} {args} → '{expect}' "
                      f"{'포함' if expect in outs[0] else '없음'}, 5회 {'일치' if same else '불일치'}")
                if not ok:
                    print(outs[0])
            # 쓰기 흐름: 연습용 가게
            import re
            out = text_of(await session.call_tool("practice_store", {}))
            a, m, _j = re.findall(r"[GA]-[A-Z0-9]{6}", out)[:3]
            steps = [
                ("month_close", {"admin_code": a, "month": "2026-11", "confirm": True}, "- 민지 2026-11-30(월) 확정"),
                ("accept_logs", {"code": a, "month": "2026-11", "worker": "민지"}, "이견이 있는 날은 한꺼번에 맞추지 않았어요"),
                ("accept_logs", {"code": a, "date": "2026-11-25", "worker": "민지"}, "알바 기록에 맞췄어요"),
                ("calc_pay", {"code": m, "month": "2026-11"}, "779,625원"),
                ("issue_payslip", {"admin_code": a, "month": "2026-11", "worker": "민지",
                                   "deductions": "고용보험 6120"}, "773,505원"),
                ("check_received", {"invite_code": m, "month": "2026-11", "received_amount": 773505}, "같아요"),
                ("month_close", {"admin_code": a, "month": "2026-11"}, "마감 완료 2명 / 전체 2명"),
                ("verify_payslip", {"code": m, "month": "2026-11"}, "결과: 통과"),
                ("verify_ledger", {"code": m}, "결과: 통과"),
                ("issue_payslip", {"admin_code": a, "month": "2026-11", "worker": "민지", "deductions": "3.3%"},
                 "= 753,915원"),
                ("todo", {"code": m}, "민지 2026-11 임금명세서 발급"),
                ("todo", {"code": m}, "한 일이 없어요"),
                ("answer_change", {"code": a, "worker": "민지"}, "[근무 변경 확정] 민지 · 2026-12-04(금) → 휴무"),
                ("reissue_code", {"admin_code": a, "who": "준호"}, "새 초대 코드"),
                ("my_page", {"code": _j}, "찾지 못했어요"),
                # v1.8: 값이 빠지면 등록·기록하지 않고 통째로 다시 보낼 문장을 준다
                ("add_worker", {"admin_code": a, "name": "지수", "hourly_wage": 11000, "schedule": "수목금 14:00-19:00"},
                 "지수, 시급 11,000원, 수목금 14:00-19:00, ○월 ○일부터"),
                ("add_worker", {"admin_code": a, "start_date": "2026-12-14"}, "직원 이름, 시급, 근무 요일과 시각이 빠졌어요"),
                ("log_work", {"code": m, "date": "2026-11-18"}, "2026-11-18에 ○시부터 ○시까지 일했어"),
                ("my_page", {"code": a}, "직원 2명"),
            ]
            for name, args, expect in steps:
                o = text_of(await session.call_tool(name, args))
                ok = expect in o
                failures += not ok
                print(f"  {'✓' if ok else '✗'} [연습용] {name} → '{expect}'")
                if not ok:
                    print(o)
    print("모두 통과" if not failures else f"실패 {failures}건")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
