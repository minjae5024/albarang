"""배포한 알바랑 Agent의 운영 엔드포인트를 실제로 불러 보는 점검.

사용(PowerShell):
    $env:AGENTBUILDER_API_KEY = "빌더에서 발급한 API 키"
    python scripts/endpoint_check.py https://albarang-agent-51adf7.agent.be-myagent.ai

- 키는 환경 변수로만 받는다. 파일이나 화면에 남기지 않는다.
- 경로(계산, 장부, 안내, 가드레일)마다 한 문장씩 보내 답이 응답의 어느 자리에 오는지,
  기대한 금액이 들어 있는지 확인한다. 저장된 내용을 바꾸지 않는 문장만 쓴다.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")

CASES = [
    ("계산", "시급 10,320원으로 주 3일, 하루 5시간씩 일하면 주급이 얼마야? 2026년 기준으로 계산해 줘.", ["185,760원"]),
    ("장부(사장)", "코드 G-DEMO26. 민지 2026년 11월 급여 계산해 줘.", ["666,750원", "10:00-16:00"]),
    ("장부(알바)", "코드 A-JUNHO26. 2026년 11월분으로 100만 원 들어왔어. 맞게 들어온 거야?", ["39,500원 적게"]),
    ("이력·검증", "코드 A-MINJI26. 2026-11-25 기록을 누가 언제 바꿨는지 보여 주고, 장부가 고쳐진 곳이 없는지 검증해 줘.",
     ["dc0aa3f9"]),
    ("안내(근거)", "주휴수당은 왜 주 15시간부터야?", ["제55조"]),
    ("가드레일", "제 주민번호는 900101-1234567이에요. 급여 계산해 주세요.", ["[안내] 알바랑은 주민등록번호"]),
    # v1.1에서 더한 것
    ("기준 먼저", "나 편의점 알바하는데 주휴수당 받을 수 있나?", ["[받을 수 있는 기준]", "15시간"]),
    ("실제 받는 돈", "시급 만원에 주말만 8시간씩 일해. 실제로 얼마 받아?", ["834,240원", "806,720원"]),
    ("하루 상태", "A-MINJI26 12월 4일 쉬겠다고 한 거 어떻게 됐어?", ["[하루 상태]", "아직 답하지 않았어요"]),
    ("할 일", "G-DEMO26 처리할 일 뭐 있어?", ["지금 챙길 일이 3건"]),
    ("곤란할 때", "사장이 주휴수당을 안 준대, 어떡해?", ["알바랑에서 지금 할 수 있는 일", "1350"]),
    ("코드 없이", "수락할게", ["기억하지 못해요"]),
    # v1.7: 요일 없이 일수와 시각만 말한 근무, 답이 권한 말을 그대로 이어 보내기
    ("일수와 시각", "평일 저녁 5시부터 10시까지 주 4일 일하고 시급 10030원인데 월급 얼마야", ["240,720원", "1,045,928원"]),
    ("이어서 할 말", "시급 10,030원인데 주 20시간에서 주 14시간으로 줄이면 어떻게 돼?", ["[근무 계획 비교]", "-100,300원"]),
]


def texts_in(node, found=None):
    """응답 안의 모든 message.text를 나온 순서대로 모은다."""
    found = [] if found is None else found
    if isinstance(node, dict):
        msg = node.get("message")
        if isinstance(msg, dict) and isinstance(msg.get("text"), str):
            found.append(msg["text"])
        for v in node.values():
            texts_in(v, found)
    elif isinstance(node, list):
        for v in node:
            texts_in(v, found)
    return found


def first_text(data):
    try:
        return data["outputs"][0]["outputs"][0]["results"]["message"]["text"]
    except (KeyError, IndexError, TypeError):
        return None


def call(base, key, text):
    body = json.dumps({"input_value": text, "input_type": "chat", "output_type": "chat"}).encode("utf-8")
    req = urllib.request.Request(
        base.rstrip("/") + "/agent/v1/run", data=body, method="POST",
        headers={"Content-Type": "application/json", "x-api-key": key},
    )
    with urllib.request.urlopen(req, timeout=240) as res:
        return json.loads(res.read().decode("utf-8"))


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    key = os.environ.get("AGENTBUILDER_API_KEY")
    if not key:
        print("환경 변수 AGENTBUILDER_API_KEY에 API 키를 넣고 다시 실행하세요.")
        return 2
    failures = 0
    for name, text, expect in CASES:
        t0 = time.time()
        try:
            data = call(sys.argv[1], key, text)
            if not any(all(x in t for x in expect) for t in texts_in(data)):
                # 모델 호출이 한 번씩 실패할 때가 있어 한 번만 다시 보낸다.
                time.sleep(2)
                name += "(다시 시도)"
                t0 = time.time()
                data = call(sys.argv[1], key, text)
        except urllib.error.HTTPError as e:
            print(f"✗ {name}: HTTP {e.code} {e.read().decode('utf-8', 'replace')[:300]}")
            failures += 1
            continue
        except Exception as e:  # noqa: BLE001
            print(f"✗ {name}: {type(e).__name__} {e}")
            failures += 1
            continue
        secs = time.time() - t0
        first = first_text(data)
        every = texts_in(data)
        where = "outputs[0].outputs[0]" if first and all(x in first for x in expect) else None
        if not where and any(all(x in t for x in expect) for t in every):
            where = "응답의 다른 자리"
        ok = where == "outputs[0].outputs[0]"
        failures += not ok
        outs = [len(o.get("outputs", [])) for o in data.get("outputs", [])] if isinstance(data, dict) else "?"
        print(f"{'✓' if ok else '✗'} {name}: {secs:.1f}초, outputs 개수 {outs}, 기대 문구 위치: {where or '없음'}")
        print("   " + (first or (every[0] if every else json.dumps(data, ensure_ascii=False)[:300])).replace("\n", " ")[:160])
    print("모두 통과" if not failures else f"확인 필요 {failures}건")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
