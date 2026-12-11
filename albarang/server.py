"""알바랑 MCP 서버 (Streamable HTTP, 경로 /mcp, 상태 없음, JSON 응답).

실행: python -m albarang.server            → http://0.0.0.0:8000/mcp
      python -m albarang.server --stdio    → 로컬 MCP 클라이언트용
환경 변수: ALBARANG_PORT(기본 8000), ALBARANG_HOST(기본 0.0.0.0), ALBARANG_DB(장부 파일 경로)
"""
from __future__ import annotations

import functools
import os
import sys
import traceback

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import archive, audit, demo, service, summary
from .core import UserError
from .db import Ledger

INSTRUCTIONS = (
    "알바랑: 사장과 알바가 같은 근무 기록에 합의하고 그 기록으로 급여를 계산하는 근무 장부. "
    "금액·시간·판정은 도구 결과를 그대로 전달한다. 관리 코드(G-)는 사장, 초대 코드(A-)는 알바다. "
    "코드 없이 물으면 quick_calc, compare_plans, check_eligibility, estimate_deductions, calc_severance, show_basis, next_steps를 쓴다. "
    "날짜와 달은 이용자가 말한 그대로('어제', '다음 주 금요일', '12월 4일', '지난달') 넣어도 된다. "
    "서버는 앞 대화를 기억하지 않으므로 장부 도구에는 매번 코드를 넣는다."
)

mcp = FastMCP(
    "albarang",
    instructions=INSTRUCTIONS,
    host=os.environ.get("ALBARANG_HOST", "0.0.0.0"),
    port=int(os.environ.get("ALBARANG_PORT", "8000")),
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)

_ledger: Ledger | None = None


def ledger() -> Ledger:
    global _ledger
    if _ledger is None:
        _ledger = Ledger()
        demo.ensure_demo(_ledger)
    return _ledger


def tool(title: str, read_only: bool = False):
    """도구 등록. 안내 문구(UserError)는 글로 돌려주고, 뜻밖의 오류는 내용을 드러내지 않는다."""

    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs) -> str:
            try:
                return fn(*args, **kwargs)
            except UserError as e:
                return f"[안내] {e}"
            except Exception:  # noqa: BLE001
                traceback.print_exc(file=sys.stderr)
                return "[안내] 처리하는 중에 문제가 생겼어요. 입력을 확인하고 다시 말해 주세요."

        annotations = ToolAnnotations(readOnlyHint=read_only, openWorldHint=False)
        return mcp.tool(title=title, annotations=annotations, structured_output=False)(wrapper)

    return deco


CODE = "관리 코드(사장, G-로 시작) 또는 초대 코드(알바, A-로 시작)"
WORKER = "직원 이름. 관리 코드로 부를 때 직원이 둘 이상이면 넣는다. 초대 코드면 비운다."
DATE = "날짜. YYYY-MM-DD 또는 이용자가 말한 그대로('오늘', '어제', '다음 주 금요일', '12월 4일')"
MONTH = "달. YYYY-MM 또는 이용자가 말한 그대로('이번 달', '지난달', '11월'). 비우면 이번 달"
SCHEDULE = (
    "근무 요일과 시각. 형식 '월수금 10:00-15:00 휴게30, 토 12:00-18:00 휴게30' (휴게는 분). "
    "요일·시각을 모르면 '주3일 5시간' 또는 '주 15시간'처럼 시간 수만 넣는다."
)


# -- 바로 계산 (코드 없이) --------------------------------------------------------

@tool("바로 계산: 주급·주휴수당", read_only=True)
def quick_calc(hourly_wage: int, schedule: str, five_or_more: bool = False, year: int = 0) -> str:
    """가게 장부 없이 시급과 근무 시간만으로 한 주 급여(기본급, 주휴수당, 연장·야간 가산)와 한 달 환산액을 계산한다.
    '시급 얼마에 주 며칠 몇 시간 일하면 얼마야?', '주휴수당 얼마야?' 같은 질문에 쓴다.

    hourly_wage: 시급(원). schedule: 근무 요일과 시각 '월수금 10:00-15:00 휴게30'. 요일 없이 일수와 시각만 알면 '주4일 17:00-22:00',
    시각을 모르면 '주3일 5시간' 또는 '주 15시간'.
    five_or_more: 상시 근로자 5인 이상 사업장이면 true(가산수당 적용). 모르면 false.
    year: 기준 연도(최저임금 비교용). 비우면 올해.
    """
    return service.quick_calc(hourly_wage, schedule, five_or_more, year)


@tool("근무 계획 비교", read_only=True)
def compare_plans(hourly_wage: int, schedule_a: str, schedule_b: str, five_or_more: bool = False, year: int = 0) -> str:
    """두 근무 계획의 급여와 주휴수당 발생 여부를 비교한다.
    '주 14시간으로 줄이면 어떻게 돼?', '하루 더 일하면 얼마 더 받아?' 같은 질문에 쓴다. 저장하지 않는다.

    schedule_a: 지금 계획. schedule_b: 바꿀 계획. 둘 다 '월수금 10:00-15:00 휴게30', '주4일 17:00-22:00', '주3일 5시간', '주 14시간' 형식.
    """
    return service.compare_plans(hourly_wage, schedule_a, schedule_b, five_or_more, year)


@tool("적용 대상 판정", read_only=True)
def check_eligibility(schedule: str = "", five_or_more: bool = False, ask: str = "") -> str:
    """근무 시간과 사업장 규모로 주휴수당, 퇴직금, 가산수당, 연차, 4대보험 적용 대상인지 알려 준다.
    '주휴수당 받을 수 있어?', '4대보험 들어야 해?', '퇴직금 대상이야?' 같은 질문에 쓴다.
    근무 시간을 말하지 않았어도 schedule을 비우고 부른다. 그러면 받을 수 있는 기준을 먼저 알려 준다.

    schedule: '월수금 10:00-15:00 휴게30', '주4일 17:00-22:00', '주3일 5시간', '주 15시간' 형식. 모르면 비운다.
    ask: 이용자가 물어본 것. 주휴, 퇴직금, 가산, 연차, 고용보험, 건강보험, 국민연금, 4대보험 중 하나. 그 답을 맨 위에 보여 준다.
    """
    return service.check_eligibility(schedule, five_or_more, ask)


@tool("근거와 이용 안내", read_only=True)
def show_basis(topic: str = "") -> str:
    """계산 근거(법 조문), 낱말 뜻, 알바랑이 하는 일·하지 않는 일을 알려 준다.
    근거를 묻거나 '3.3%가 뭐야?', '세전이 뭐야?', '검증값이 뭐야?'처럼 뜻을 물을 때 쓴다.
    세금 신고 대행, 해고·분쟁 판정처럼 알바랑 범위 밖의 질문을 받으면 topic='범위'로 부른다.

    topic: 주휴, 가산, 최저임금, 휴게, 계약서, 명세서, 퇴직금, 공제(4대보험·3.3%·실수령), 용어(낱말 뜻), 범위 중 하나. 비우면 주제 목록.
    """
    return service.show_basis(topic)


@tool("곤란할 때 할 일", read_only=True)
def next_steps(situation: str) -> str:
    """돈을 못 받았거나 사장·알바 사이에 곤란한 일이 생겼을 때, 기준 한 줄과 알바랑에서 지금 할 수 있는 일, 상대에게 보낼 말을 알려 준다.
    '사장이 주휴수당 안 준대 어떡해', '월급이 덜 들어왔어', '계약서를 안 써 줘', '갑자기 나오지 말래'에 쓴다. 누가 옳은지는 판정하지 않는다.

    situation: 이용자가 말한 상황 그대로. (주휴수당 미지급, 월급 체불, 기록 이견, 계약서, 명세서, 최저임금, 퇴직금, 해고, 3.3%·보험 공제)
    """
    return service.next_steps(situation)


@tool("퇴직금 예상", read_only=True)
def calc_severance(hourly_wage: int, schedule: str, start_date: str, last_date: str) -> str:
    """퇴직금 대상인지와 계약 조건 기준 예상 금액, 지급 기한을 계산한다.

    schedule: '월수금 10:00-15:00 휴게30' 또는 '주 20시간' 형식. start_date: 입사일(YYYY-MM-DD).
    last_date: 마지막 근무일(YYYY-MM-DD, '오늘'도 된다).
    """
    return service.calc_severance(hourly_wage, schedule, start_date, last_date)


@tool("연습용 가게 만들기")
def practice_store() -> str:
    """미리 채워진 2026년 11월 근무 기록(이견 1건, 확인 대기 1건, 변경 요청 1건 포함)이 든 연습용 가게를 새로 만들고
    사장·알바 코드를 돌려준다. '연습용 가게 만들어 줘', '데모 보여 줘', '어떻게 쓰는지 해 보고 싶어'에 쓴다."""
    return demo.practice_store(ledger())


# -- 가게와 직원 ----------------------------------------------------------------

@tool("가게 장부 만들기")
def create_store(store_name: str, five_or_more: bool = False, payday: int = 10) -> str:
    """사장이 새 가게 장부를 만들고 관리 코드를 받는다. '가게 만들어 줘', '장부 만들어 줘'에 쓴다.

    store_name: 가게 이름. five_or_more: 상시 근로자 5인 이상이면 true. payday: 매월 임금 지급일(1~31).
    """
    return service.create_store(ledger(), store_name, five_or_more, payday)


@tool("직원 등록")
def add_worker(admin_code: str, name: str = "", hourly_wage: int = 0, schedule: str = "", start_date: str = "",
               end_date: str = "", duty: str = "") -> str:
    """사장이 알바의 근무 조건을 등록하고 그 알바에게 줄 초대 코드를 받는다.
    이용자가 말하지 않은 값(이름, 시급, 근무 요일과 시각, 시작일)은 지어내거나 이용자에게 되묻지 말고 비워서(시급은 0) 부른다.
    그러면 등록하지 않고, 빠진 것과 받은 값을 채워 통째로 다시 보낼 문장을 돌려준다. 알바랑은 앞 대화를 기억하지 못하므로
    '다음 주 월요일부터, 휴게 없음'처럼 빠진 값만 보낸 말에도 말한 값만 넣어 부른다. 휴게는 말하지 않았으면 묻지 않는다.

    admin_code: 관리 코드(G-로 시작). name: 직원 이름(별칭 가능). hourly_wage: 시급(원).
    schedule: 근무 요일과 시각 '월수금 10:00-15:00 휴게30, 토 12:00-18:00 휴게30'(요일과 시각이 모두 필요).
    start_date: 근무 시작일(YYYY-MM-DD, '오늘'·'다음 주 월요일'도 된다). end_date: 계약 종료일, 정하지 않았으면 비운다. duty: 맡을 업무.
    """
    return service.add_worker(ledger(), admin_code, name, hourly_wage, schedule, start_date, end_date, duty)


@tool("내 화면 보기")
def my_page(code: str) -> str:
    """코드로 가게 현황 전체를 본다. 사장은 챙길 일, 새 소식, 직원 목록을, 알바는 챙길 일, 새 소식, 자기 근무 조건과 권리를 본다.
    코드만 말했을 때, '가게 현황', '내 조건 보여 줘', '초대 코드로 들어갈게'에 쓴다. 할 일만 물으면 todo를 쓴다.
    (장부는 바꾸지 않고, 새 소식을 어디까지 봤는지만 적어 둔다.)

    code: 관리 코드(사장, G-로 시작) 또는 초대 코드(알바, A-로 시작).
    """
    return service.my_page(ledger(), code)


@tool("할 일과 새 소식")
def todo(code: str) -> str:
    """지금 내가 챙길 일, 상대의 답을 기다리는 일, 지난번 확인한 뒤로 상대가 한 일(새 소식)만 짧게 본다.
    '처리할 일 뭐 있어?', '나 뭐 해야 돼?', '새 소식 있어?', '사장님이 확인했어?', '알바가 뭐 올렸어?'에 쓴다.
    (장부는 바꾸지 않고, 새 소식을 어디까지 봤는지만 적어 둔다.)

    code: 관리 코드 또는 초대 코드.
    """
    return service.todo(ledger(), code)


@tool("하루 상태 보기", read_only=True)
def day_status(code: str, date: str, worker: str = "") -> str:
    """어느 하루의 예정 근무, 근무 기록 상태, 그날의 변경 요청이 어떻게 됐는지 그날 것만 짧게 본다.
    '12월 4일 쉬겠다고 한 거 어떻게 됐어?', '어제 기록 확정됐어?', '25일 기록 어떻게 달라?'처럼 어느 날 하나를 물을 때 쓴다.

    code: 관리 코드 또는 초대 코드. date: 날짜. YYYY-MM-DD 또는 이용자가 말한 그대로('어제', '12월 4일'). worker: 직원 이름.
    """
    return service.day_status(ledger(), code, date, worker)


@tool("코드 새로 만들기")
def reissue_code(admin_code: str, who: str) -> str:
    """사장이 코드를 새로 만든다. 코드를 남이 알게 됐거나 알바가 초대 코드를 잃어버렸을 때 쓴다. 이전 코드는 쓸 수 없게 된다.
    '민지 초대 코드 새로 만들어 줘', '관리 코드가 새어 나갔어, 바꿔 줘'에 쓴다.

    admin_code: 관리 코드(G-로 시작). who: 초대 코드를 바꿀 직원 이름, 사장 관리 코드를 바꾸려면 '관리 코드'.
    """
    return service.reissue_code(ledger(), admin_code, who)


@tool("근무 조건 확인")
def confirm_contract(invite_code: str) -> str:
    """알바가 사장이 등록한 근무 조건이 맞다고 확인한다. '조건 확인했어', '조건 맞아'에 쓴다.

    invite_code: 초대 코드(A-로 시작).
    """
    return service.confirm_contract(ledger(), invite_code)


@tool("근로계약서 초안", read_only=True)
def draft_contract(code: str, worker: str = "") -> str:
    """등록한 근무 조건으로 단시간 근로자 근로계약서 초안(필수 기재사항 포함)을 만든다.

    code: 관리 코드 또는 초대 코드. worker: 직원 이름(관리 코드이고 직원이 둘 이상일 때).
    """
    return service.draft_contract(ledger(), code, worker)


# -- 근무표와 변경 ---------------------------------------------------------------

@tool("주간 근무표 보기", read_only=True)
def view_week(code: str, date: str = "", worker: str = "") -> str:
    """한 주(월~일)의 예정 근무, 합의한 변경, 근무 기록 상태, 대기 중인 변경 요청과 예상 주급을 본다.

    code: 관리 코드 또는 초대 코드. date: 그 주에 드는 날짜(YYYY-MM-DD) 또는 '다음 주', '지난주', '12월 4일'처럼 말한 그대로. 비우면 이번 주.
    worker: 직원 이름.
    """
    return service.view_week(ledger(), code, date, worker)


@tool("근무 변경 요청")
def propose_change(code: str, date: str, change: str, worker: str = "", reason: str = "") -> str:
    """사장이나 알바가 특정 날짜의 근무를 바꾸자고 요청한다(시간 변경, 추가 근무, 휴무, 대신 근무).
    상대가 수락해야 확정된다. '금요일 쉬고 싶어', '토요일에 대신 나올게', '목요일 2시간 더 해 줄 수 있어?'에 쓴다.

    code: 관리 코드 또는 초대 코드. date: 바꿀 날짜(YYYY-MM-DD 또는 '금요일', '다음 주 금요일', '12월 4일'처럼 말한 그대로).
    change: 바꿀 근무 '10:00-17:00 휴게60', 쉬는 날로 바꾸려면 '휴무'. worker: 직원 이름. reason: 사유.
    """
    return service.propose_change(ledger(), code, date, change, worker, reason)


@tool("근무 변경 요청에 답하기")
def answer_change(code: str, number: int = 0, accept: bool = True, worker: str = "") -> str:
    """상대가 올린 근무 변경 요청을 수락하거나 거절한다. '수락할게', '변경 요청 2번 거절할게'에 쓴다.

    code: 관리 코드 또는 초대 코드. number: 변경 요청 번호. 번호를 말하지 않았으면 0(답할 요청이 하나면 그 요청에 답한다).
    accept: 수락이면 true, 거절이면 false. worker: 직원 이름.
    """
    return service.answer_change(ledger(), code, number, accept, worker)


# -- 근무 기록 ------------------------------------------------------------------

@tool("근무 기록 남기기")
def log_work(code: str, date: str = "", time: str = "", worker: str = "") -> str:
    """사장이나 알바가 실제 근무 시간(또는 결근)을 기록한다. 양쪽 기록이 같으면 확정되고, 다르면 이견으로 표시된다.
    같은 날 다시 기록하면 내 기록을 고친다. '오늘 10시부터 3시 반까지 일했어', '민지 25일은 15:30에 끝났어'에 쓴다.
    이용자가 근무 시각을 말하지 않았으면 되묻지 말고 time을 비워서 부른다. 그러면 기록하지 않고 통째로 다시 보낼 문장을 돌려준다.

    code: 관리 코드 또는 초대 코드. date: 근무한 날짜(YYYY-MM-DD 또는 '오늘', '어제', '월요일'처럼 말한 그대로). 말하지 않았으면 비운다(오늘).
    time: 실제 근무 '10:00-15:30 휴게30'(휴게는 분), 결근이면 '결근'. worker: 직원 이름.
    """
    return service.log_work(ledger(), code, date, time, worker)


@tool("근무 기록 보기", read_only=True)
def review_logs(code: str, month: str = "", worker: str = "") -> str:
    """한 달의 날짜별 근무 기록과 상태(확정, 상대 확인 대기, 이견, 기록 없음)를 본다.

    code: 관리 코드 또는 초대 코드. month: 볼 달. YYYY-MM 또는 '이번 달', '지난달', '11월'처럼 말한 그대로. 비우면 이번 달.
    worker: 직원 이름(비우면 관리 코드에서는 직원별 요약).
    """
    return service.review_logs(ledger(), code, month, worker)


@tool("상대 기록 받아들이기")
def accept_logs(code: str, date: str = "", month: str = "", worker: str = "") -> str:
    """상대가 남긴 근무 기록을 내 기록으로 받아들여 확정한다.
    date와 month를 모두 비우면 내가 아직 기록하지 않은 '확인 대기' 날을 모두 확정한다(month를 주면 그 달만).
    이견이 있는 날은 date로 그날을 짚어야 한다. '대기 기록 모두 확인할게', '25일은 알바 기록으로 맞출게'에 쓴다.

    code: 관리 코드 또는 초대 코드. date: 맞출 날짜(YYYY-MM-DD 또는 '어제', '11월 25일'). month: 한꺼번에 확인할 달(YYYY-MM 또는 '지난달').
    worker: 직원 이름.
    """
    return service.accept_logs(ledger(), code, date, month, worker)


# -- 정산 ----------------------------------------------------------------------

@tool("월 급여 계산", read_only=True)
def calc_pay(code: str, month: str = "", worker: str = "") -> str:
    """양쪽이 확정한 근무 기록으로 한 달 급여(기본급, 주휴수당, 가산)를 계산하고, 떼는 방식별로 실제 받는 돈 예상도 보여 준다.
    사장과 알바에게 같은 금액이 나온다. 확정되지 않은 날이 있으면 임시 금액과 그 날짜를 보여 준다.

    code: 관리 코드 또는 초대 코드. month: 계산할 달. YYYY-MM 또는 '이번 달', '지난달', '11월'처럼 말한 그대로. 비우면 이번 달.
    worker: 직원 이름.
    """
    return service.calc_pay(ledger(), code, month, worker)


@tool("임금명세서 발급")
def issue_payslip(admin_code: str, month: str = "", worker: str = "", deductions: str = "", pay_date: str = "") -> str:
    """사장이 확정된 기록으로 임금명세서(법정 기재사항 포함)를 발급한다. 확정되지 않은 날이 있으면 발급하지 않는다.

    admin_code: 관리 코드(G-로 시작). month: 임금을 계산한 달. YYYY-MM 또는 '지난달', '11월'. 비우면 이번 달. worker: 직원 이름.
    deductions: 공제. 금액을 알면 '소득세 3000, 고용보험 5400', 3.3%를 떼면 '3.3%', 4대보험을 떼면 '4대보험'(금액은 알바랑이 계산). 없으면 비운다.
    pay_date: 임금 지급일(YYYY-MM-DD). 비우면 가게 지급일 기준 다음 달 날짜.
    """
    return service.issue_payslip(ledger(), admin_code, month, worker, deductions, pay_date)


@tool("임금명세서 보기", read_only=True)
def view_payslip(code: str, month: str = "", worker: str = "") -> str:
    """발급된 임금명세서를 본다. 알바도 초대 코드로 볼 수 있다.

    code: 관리 코드 또는 초대 코드. month: 임금을 계산한 달. YYYY-MM 또는 '지난달', '11월'. 비우면 이번 달. worker: 직원 이름.
    """
    return service.view_payslip(ledger(), code, month, worker)


@tool("받은 금액 대조", read_only=True)
def check_received(invite_code: str, received_amount: int, month: str = "") -> str:
    """알바가 실제 받은 금액을 임금명세서(없으면 근무 기록으로 계산한 금액)와 대조해 차액과 확인할 항목을 알려 준다.
    '70만 원 들어왔는데 맞아?', '명세서보다 적게 들어왔어'에 쓴다.

    invite_code: 초대 코드(A-로 시작). received_amount: 받은 금액(원).
    month: 임금을 계산한 달. YYYY-MM 또는 '지난달', '11월'. 말하지 않았으면 비운다(지난달분으로 본다).
    """
    return service.check_received(ledger(), invite_code, month, received_amount)


# -- 변경 이력과 검증 (v1.1) ------------------------------------------------------

@tool("변경 이력 보기", read_only=True)
def view_history(code: str, month: str = "", date: str = "", worker: str = "") -> str:
    """장부가 언제 누구에 의해 어떻게 바뀌었는지 변경 이력을 본다(근무 기록, 기록 수락, 근무 변경, 명세서 발급 등).
    '누가 언제 고쳤어?', '25일 기록 이력 보여 줘', '11월 변경 이력'에 쓴다. 알바는 자기 이력만 본다.

    code: 관리 코드 또는 초대 코드. month: 볼 달(YYYY-MM 또는 '지난달', '11월'). date: 볼 날짜(YYYY-MM-DD 또는 '어제', '11월 25일'). 둘 다 비우면 최근 이력.
    worker: 직원 이름(관리 코드에서 한 직원만 볼 때).
    """
    return audit.view_history(ledger(), code, month, date, worker)


@tool("장부 이력 검증", read_only=True)
def verify_ledger(code: str) -> str:
    """장부 변경 이력을 처음부터 다시 계산해, 저장된 뒤 고쳐진 이력이 없는지 확인하고 마지막 검증값을 알려 준다.
    '장부 검증해 줘', '기록이 조작되지 않았는지 확인해 줘', '검증값 알려 줘'에 쓴다.

    code: 관리 코드 또는 초대 코드.
    """
    return audit.verify_ledger(ledger(), code)


@tool("임금명세서 검증", read_only=True)
def verify_payslip(code: str, month: str, worker: str = "", seal: str = "") -> str:
    """발급된 임금명세서가 지금 장부와 맞는지 확인한다. 발급 뒤 바뀐 근무 기록이 있으면 보여 주고 다시 발급이 필요한지 알려 준다.
    '명세서 검증해 줘', '명세서 발급하고 나서 기록 바뀐 거 있어?', '이 검증값 맞아?'에 쓴다.

    code: 관리 코드 또는 초대 코드. month: 임금을 계산한 달(YYYY-MM 또는 '지난달', '11월'). worker: 직원 이름.
    seal: 받은 명세서에 적힌 검증값 8자(있으면 대조한다).
    """
    return audit.verify_payslip(ledger(), code, month, worker, seal)


# -- 보관과 복원 (v1.1) -----------------------------------------------------------

@tool("장부 보관 코드 만들기")
def export_ledger(admin_code: str) -> str:
    """사장이 가게 장부 전체(직원, 근무 변경, 근무 기록, 명세서)를 보관 코드 한 줄로 내보낸다.
    '장부 백업해 줘', '장부 보관해 줘', '보관 코드 만들어 줘'에 쓴다. 돌려받은 보관 코드는 한 글자도 바꾸지 말고 그대로 전달한다.
    (장부는 바꾸지 않고, 어디까지 보관했는지만 적어 둔다.)

    admin_code: 관리 코드(G-로 시작).
    """
    return archive.export_ledger(ledger(), admin_code)


@tool("보관 코드로 장부 복원")
def import_ledger(backup_code: str) -> str:
    """보관 코드로 가게 장부를 되살린다. 관리 코드와 초대 코드는 보관할 때와 같게 복원된다. 이미 있는 장부는 덮어쓰지 않는다.
    '이 보관 코드로 복원해 줘', '장부가 지워졌어', '관리 코드를 잊어버렸어(보관 코드는 있어)'에 쓴다.

    backup_code: 'ALB1.'으로 시작하는 보관 코드 전체. 한 글자도 바꾸지 말고 그대로 넣는다.
    """
    return archive.import_ledger(ledger(), backup_code)


# -- 사장용 종합 (v1.1) -----------------------------------------------------------

@tool("가게 인건비 요약", read_only=True)
def store_summary(admin_code: str, month: str = "") -> str:
    """사장이 한 달의 가게 전체 인건비를 본다. 직원별 금액과 기본급·주휴수당·가산 합계, 미확정 일수를 보여 준다.
    '이번 달 인건비 얼마야?', '가게 전체 급여 합계', '직원별로 비교해 줘'에 쓴다.

    admin_code: 관리 코드(G-로 시작). month: 볼 달. YYYY-MM 또는 '이번 달', '지난달', '11월'. 비우면 이번 달.
    """
    return summary.store_summary(ledger(), admin_code, month)


@tool("월말 마감")
def month_close(admin_code: str, month: str = "", confirm: bool = False) -> str:
    """사장이 한 달 마감을 한 번에 본다. 직원별 확정 여부, 확인 대기·이견·기록 없는 날, 명세서 발급 여부와 남은 일을 순서대로 알려 준다.
    '마감 점검해 줘', '월급 정산 전에 뭐 남았어?'처럼 상태만 물으면 confirm은 false다(장부를 바꾸지 않는다).
    '마감해 줘', '마감 진행해 줘'처럼 마감을 시키면 confirm을 true로 넣는다. 그러면 알바가 남기고 사장 확인을 기다리던 기록을 확정하고,
    무엇을 확정했는지와 남은 일을 함께 알려 준다. 이견은 대신 맞추지 않고 명세서도 대신 발급하지 않는다.

    admin_code: 관리 코드(G-로 시작). month: 마감할 달. YYYY-MM 또는 '이번 달', '지난달', '11월'. 비우면 이번 달.
    confirm: 확인 대기 기록을 확정할지.
    """
    return summary.month_close(ledger(), admin_code, month, confirm)


@tool("실제 받는 돈 예상(4대보험·3.3%)", read_only=True)
def estimate_deductions(monthly_pay: int, schedule: str, year: int = 0) -> str:
    """한 달 임금(세전)에서 실제로 얼마를 받는지 떼는 방식별로 계산한다: 4대보험에 가입한 경우(국민연금, 건강보험, 장기요양, 고용보험 근로자 부담분),
    3.3%를 떼는 경우(소득세 3% + 지방소득세 0.3%), 아무것도 떼지 않는 경우.
    '실제로 얼마 받아?', '실수령액 얼마야?', '3.3% 떼면 얼마야?', '4대보험 얼마 떼?', '공제하면 얼마 받아?'에 쓴다.

    monthly_pay: 한 달 임금(세전, 원). schedule: '월수금 10:00-15:30 휴게30', '주3일 5시간', '주 20시간' 형식.
    year: 요율 기준 연도(2026 또는 2027). 비우면 올해.
    """
    return summary.estimate_deductions(monthly_pay, schedule, year)


@mcp.custom_route("/health", methods=["GET"])
async def health(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


def main() -> None:
    ledger()
    if "--stdio" in sys.argv:
        mcp.run(transport="stdio")
    else:
        mcp.run(transport="streamable-http")


if __name__ == "__main__":
    main()
