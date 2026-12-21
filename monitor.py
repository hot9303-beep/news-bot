import difflib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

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
SIMILARITY = 0.75    # 제목 유사도 (높을수록 엄격)
MAX_SEND = 30        # 한 번 실행에 최대 전송 건수
MAX_IDS = 3000
MAX_TITLES = 600
HTTP_TIMEOUT = 15    # 초
TIME_BUDGET = 200    # 한 번 실행의 최대 시간(초)
MAX_FAILS = 3        # 전송이 연속 이만큼 실패하면 중단

START = time.time()
TOKEN = "".join(os.environ["TELEGRAM_BOT_TOKEN"].split())
CHAT_ID = "".join(os.environ["TELEGRAM_CHAT_ID"].split())
STATE_FILE = "seen.json"


LOG_FILE = "last_run.log"


def log(*a):
    line = f"[{time.time() - START:5.1f}s] " + " ".join(str(x) for x in a)
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def check_bot():
    """토큰과 chat_id가 정상인지 진단해서 로그에 남긴다 (값 자체는 기록하지 않음)."""
    raw_t = os.environ["TELEGRAM_BOT_TOKEN"]
    raw_c = os.environ["TELEGRAM_CHAT_ID"]
    log(
        "토큰 원본 길이", len(raw_t), "→ 정리 후", len(TOKEN),
        "| 형식 OK" if re.fullmatch(r"\d+:[A-Za-z0-9_-]+", TOKEN) else "| 형식 이상",
    )
    log(
        "chat_id 원본 길이", len(raw_c), "→ 정리 후", len(CHAT_ID),
        "| 형식 OK" if re.fullmatch(r"-?\d+", CHAT_ID) else "| 형식 이상",
    )
    try:
        with urllib.request.urlopen(
            f"https://api.telegram.org/bot{TOKEN}/getMe", timeout=HTTP_TIMEOUT
        ) as r:
            log("getMe 결과: HTTP", r.status, "(토큰 정상)")
    except urllib.error.HTTPError as e:
        log("getMe 결과: HTTP", e.code, e.read()[:120].decode("utf-8", "replace"))
    except Exception as e:
        log("getMe 오류:", e)


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
        return {"ids": data, "titles": []}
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
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
        root = ET.fromstring(r.read())
    out = []
    for item in root.iter("item"):
        title, src = split_title(item.findtext("title", ""))
        out.append(
            {
                "id": item.findtext("guid") or item.findtext("link"),
                "title": title,
                "source": item.findtext("source") or src,
                "link": item.findtext("link", ""),
            }
        )
    return out


def safe_fetch(kw):
    try:
        return kw, fetch(kw), None
    except Exception as e:
        return kw, [], e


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
    try:
        urllib.request.urlopen(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            data,
            timeout=HTTP_TIMEOUT,
        )
    except urllib.error.HTTPError as e:
        body = e.read()[:200].decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {e.code}: {body}") from None


def main():
    try:
        os.remove(LOG_FILE)
    except OSError:
        pass
    log("시작")
    check_bot()
    state = load_state()
    first_run = state is None
    state = state or {"ids": [], "titles": []}
    ids = list(state["ids"])
    ids_set = set(ids)
    titles = list(state["titles"])

    # 1) 키워드별 수집 (병렬)
    collected = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(safe_fetch, KEYWORDS))
    fails = 0
    for kw, arts, err in results:
        if err:
            fails += 1
            log(f"fetch 실패 {kw}: {err}")
            continue
        for art in arts:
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
    log(f"수집 완료: 키워드 {len(KEYWORDS)}개 중 실패 {fails}, 신규 기사 {len(collected)}건")

    # 2) 제목 유사도로 중복 제거
    accepted = []  # (art, normalized_title)
    pending = []
    for art in collected.values():
        n = norm(art["title"])
        if is_duplicate(n, titles + pending):
            ids_set.add(art["id"])
            ids.append(art["id"])
            continue
        pending.append(n)
        accepted.append((art, n))
    log(f"중복 제거 후 전송 대상 {len(accepted)}건 (첫 실행={first_run})")

    # 3) 전송 (성공한 것만 '본 기사'로 기록)
    sent = 0
    consecutive_fail = 0
    skipped = 0
    for art, n in accepted:
        if first_run:
            ids.append(art["id"])
            titles.append(n)
            continue
        if sent >= MAX_SEND or time.time() - START > TIME_BUDGET:
            skipped += 1
            if sent >= MAX_SEND:  # 너무 많으면 건너뛴 것은 본 것으로 처리
                ids.append(art["id"])
                titles.append(n)
            continue
        if consecutive_fail >= MAX_FAILS:
            log("전송이 연속 실패해서 중단합니다")
            break
        src = f"\n({art['source']})" if art["source"] else ""
        text = f"🔔 [{', '.join(art['kws'])}]\n{art['title']}{src}\n{art['link']}"
        try:
            send(text)
            sent += 1
            consecutive_fail = 0
            ids.append(art["id"])
            titles.append(n)
            log(f"전송 성공 {sent}: {art['title'][:30]}")
            time.sleep(1)
        except Exception as e:
            consecutive_fail += 1
            log(f"전송 실패: {e}")

    if skipped and not first_run:
        try:
            send(f"외 {skipped}건은 생략했어요.")
        except Exception as e:
            log(f"전송 실패: {e}")

    log(f"끝: 전송 {sent}건")

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(
            {"ids": ids[-MAX_IDS:], "titles": titles[-MAX_TITLES:]},
            f,
            ensure_ascii=False,
        )


if __name__ == "__main__":
    main()
