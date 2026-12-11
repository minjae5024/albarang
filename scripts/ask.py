"""배포한 알바랑 Agent에 문장 하나를 보내고 답을 그대로 출력한다.

사용(PowerShell):
    $env:AGENTBUILDER_API_KEY = "빌더에서 발급한 API 키"
    python D:\\공모전\\be-my-agent\\scripts\\ask.py "코드 G-DEMO26. 민지 2026년 11월 급여 계산해 줘."

문장을 주지 않으면 한 줄씩 입력받아 계속 묻는다(빈 줄을 넣으면 끝).
주소를 바꾸려면 환경 변수 ALBARANG_ENDPOINT에 릴리즈 주소를 넣는다.
"""
import os
import sys
import time
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from endpoint_check import call, first_text, texts_in  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")
BASE = os.environ.get("ALBARANG_ENDPOINT", "https://albarang-agent-51adf7.agent.be-myagent.ai")


def ask(key: str, text: str) -> None:
    t0 = time.time()
    try:
        data = call(BASE, key, text)
    except urllib.error.HTTPError as e:
        print(f"[오류] HTTP {e.code} {e.read().decode('utf-8', 'replace')[:300]}")
        return
    except Exception as e:  # noqa: BLE001
        print(f"[오류] {type(e).__name__} {e}")
        return
    answer = first_text(data) or "\n".join(texts_in(data)) or str(data)[:500]
    print(answer)
    print(f"\n({time.time() - t0:.1f}초)")


def main() -> int:
    key = os.environ.get("AGENTBUILDER_API_KEY")
    if not key:
        print("환경 변수 AGENTBUILDER_API_KEY에 API 키를 넣고 다시 실행하세요.")
        return 2
    if len(sys.argv) > 1:
        ask(key, " ".join(sys.argv[1:]))
        return 0
    print("문장을 입력하세요. 빈 줄을 넣으면 끝납니다.")
    while True:
        try:
            text = input("\n> ").strip()
        except EOFError:
            break
        if not text:
            break
        ask(key, text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
