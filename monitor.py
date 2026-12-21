import difflib
import json
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

# ===== 키워드 (여기만 수정하세요) =====
KEYWORDS = [
    # 핵심
    "롯데", "롯데지주", "신동빈", "부산롯데타워", "롯데자이언츠",
    # 부산 현안
    "북항", "북항재개발", "북항 재개발", "부산시", "돔구장", "부산진구", "전재수",
    # 롯데 계열사
    "롯데케미칼", "롯데웰푸드", "롯데칠성음료", "롯데쇼핑", "롯데백화점",
    "롯데마트", "롯데슈퍼", "롯데하이마트", "롯데온", "롯데홈쇼핑",
    "롯데면세점", "롯데호텔", "호텔롯데", "롯데월드", "롯데건설",
    "롯데물산", "롯데렌탈", "롯데카드", "롯데손해보험", "롯데캐피탈",
    "롯데정보통신", "롯데이노베이트", "롯데글로벌로지스", "롯데바이오로직스",
    "롯데에너지머티리얼즈", "롯데GRS", "롯데리아", "롯데컬처웍스",
    "롯데시네마", "롯데아울렛", "롯데리츠", "롯데헬스케어", "롯데자산개발",
    "롯데알미늄", "롯데액셀러레이터",
]
EXCLUDE = []  # 제목에 이 단어가 들어 있으면 제외 (예: ["부고"])

WINDOW = "6h"        # 최근 몇 시간 기사까지 볼지
SIMILARITY = 0.75    # 제목 유사도 (높을수록 엄격, 이 이상이면 같은 기사로 간주)
MAX_SEND = 30        # 한 번 실행에 최대 전송 건수
MAX_IDS = 3000
MAX_TITLES = 600

TOKEN = "".join(os.environ["TELEGRAM_BOT_TOKEN"].split())
CHAT_ID = "".join(os.environ["TELEGRAM_CHAT_ID"].split())
STATE_FILE = "seen.json"


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
        return {"ids": data, "titles": []}  # 예전 형식 호환
    except FileNotFoundError:
        return None  # 첫 실행


def norm(title):
    return re.sub(r"[^0-9a-z가-힣]", "", title.lower())


def split_title(raw):
    if " - " in raw:
        t, src = raw.rsplit(" - ", 1)
        return t.strip(), src.strip()
    return raw.strip(), ""


def fetch(keyword):
    q = urllib.parse.quote(f'"{keyword}" when:{WINDOW}')
    url = f"https://news.google.com/rss/search?q={q}&hl=ko&gl=KR&ceid=KR:ko"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        root = ET.fromstring(r.read())
    for item in root.iter("item"):
        title, src = split_title(item.findtext("title", ""))
        yield {
            "id": item.findtext("guid") or item.findtext("link"),
            "title": title,
            "source": item.findtext("source") or src,
            "link": item.findtext("link", ""),
        }


def is_duplicate(n, known):
    if not n:
        return True
    for t in known:
        sm = difflib.SequenceMatcher(None, n, t)
        if sm.real_quick_ratio() < SIMILARITY or sm.quick_ratio() < SIMILARITY:
            continue
        if sm.ratio() >= SIMILARITY:
            return True
    return False


def send(text):
    data = urllib.parse.urlencode({"chat_id": CHAT_ID, "text": text}).encode()
    urllib.request.urlopen(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage", data, timeout=30
    )


def main():
    state = load_state()
    first_run = state is None
    state = state or {"ids": [], "titles": []}
    ids = list(state["ids"])
    ids_set = set(ids)
    titles = list(state["titles"])

    # 1) 키워드별 수집 (같은 기사는 키워드만 합침)
    collected = {}
    for kw in KEYWORDS:
        try:
            for art in fetch(kw):
                if art["id"] in ids_set:
                    continue
                if any(x in art["title"] for x in EXCLUDE):
                    ids_set.add(art["id"])
                    ids.append(art["id"])
                    continue
                if art["id"] in collected:
                    collected[art["id"]]["kws"].append(kw)
                else:
                    art["kws"] = [kw]
                    collected[art["id"]] = art
        except Exception as e:
            print(f"fetch 실패 {kw}: {e}")
        time.sleep(0.3)

    # 2) 제목 유사도로 중복 제거
    accepted = []
    for art in collected.values():
        ids_set.add(art["id"])
        ids.append(art["id"])
        n = norm(art["title"])
        if is_duplicate(n, titles):
            continue
        titles.append(n)
        accepted.append(art)

    # 3) 전송 (첫 실행은 저장만)
    if not first_run:
        for art in accepted[:MAX_SEND]:
            src = f"\n({art['source']})" if art["source"] else ""
            text = f"🔔 [{', '.join(art['kws'])}]\n{art['title']}{src}\n{art['link']}"
            try:
                send(text)
            except Exception as e:
                print(f"전송 실패: {e}")
            time.sleep(1)
        if len(accepted) > MAX_SEND:
            try:
                send(f"외 {len(accepted) - MAX_SEND}건은 생략했어요.")
            except Exception as e:
                print(f"전송 실패: {e}")

    print(f"신규 {len(collected)}건 중 전송 대상 {len(accepted)}건")

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(
            {"ids": ids[-MAX_IDS:], "titles": titles[-MAX_TITLES:]},
            f,
            ensure_ascii=False,
        )


if __name__ == "__main__":
    main()
