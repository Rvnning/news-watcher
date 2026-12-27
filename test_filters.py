#!/usr/bin/env python3
"""Regression checks for keyword matching, relevance, and paraphrase dedup."""
import os, sqlite3, tempfile
from datetime import datetime, timedelta, timezone

import watcher

NOW = watcher.now()


def src(topic, name="Test", typ="rss"):
    return {"name": name, "topic": topic, "type": typ, "weight": 2.0}


def item(title, topic_src="markets", hours_ago=1, url=None, publisher=None):
    return dict(title=title, url=url or ("https://example.com/" + str(abs(hash(title)))),
                published=NOW - timedelta(hours=hours_ago), publisher=publisher or "Example",
                engagement=None)


def screen(title, topic):
    s = src(topic)
    pub = NOW - timedelta(hours=1)
    if watcher.noise_title(title):
        return "noise"
    _t, kw = watcher.classify(title, topic)
    if not watcher.passes_relevance(_t, kw, title):
        return "offtopic"
    return None


def test_hangul_false_friends():
    assert not watcher.keyword_in_text("유가", "이태원 참사 유가족 반발")
    assert not watcher.keyword_in_text("유가", "6개월 징역, 이유가")
    assert not watcher.keyword_in_text("유가", "공주 주택서 액화석유가스 폭발")
    assert not watcher.keyword_in_text("유가", "유가증권 시장")
    assert watcher.keyword_in_text("유가", "이란 확전 우려에 국제유가 2%대 급등")
    assert watcher.keyword_in_text("유가", "이란전 고유가에 석유공룡 횡재")
    assert not watcher.keyword_in_text("상장", "고교 상상장학생 모집")
    assert watcher.keyword_in_text("상장", "코스닥 신규 상장")
    assert not watcher.keyword_in_text("장애", "장애인 고용 확대")
    assert watcher.keyword_in_text("장애", "인천공항 네트워크 장애")
    assert watcher.keyword_in_text("대통령", "李대통령은 다문화 정책을 시정")
    assert watcher.keyword_in_text("한미", "한미일 외교장관 회의")
    assert watcher.keyword_in_text("비트코인", "비트코인 급락")
    assert not watcher.keyword_in_text("금리", "금리단길 돼지갈비 맛집")
    assert watcher.keyword_in_text("금리", "기준금리 인상과 금리인하 전망")


def test_relevance_gates():
    assert screen("후티 반군, 아덴 대통령궁·공항 미사일로 타격", "politics") == "offtopic"
    assert screen("[북한날씨] 전 지역 대체로 맑음", "politics") == "noise"
    assert screen("폴란드 헌재소장 직무정지…대통령·총리 권력 다툼", "politics") == "offtopic"
    assert screen("해커, 바이낸스에서 63억 달러 해킹", "crypto") is None
    assert screen("뉴욕증시 기술주 매도…나스닥 2.9% 급락·인텔 29% 폭락", "markets") is None
    assert screen("After Intel’s historic stock drop, analysts say don’t buy the dip", "markets") is None
    assert screen("삼성 사장단, 샘 올트먼 만났다…AI 미래전략 논의", "ai_tech") is None
    assert screen("서울대 AI연구원 제5회 회장배 골프대회", "ai_tech") == "noise"
    assert screen("Here's Why I'm Buying Bitcoin Right Now", "crypto") == "noise"
    assert screen("Crypto exchanges explained | Consumer Reports", "crypto") == "noise"
    assert screen("Serbia just elected the world's brainiest parliament", "ai_tech") == "offtopic"
    assert screen("Nearly 6 million coffee makers recalled over burn risk", "markets") == "offtopic"
    assert screen("이 대통령, 야당 순방 비판에 돼지 눈에는 돼지만 보여", "politics") is None
    assert screen("한미일 외교장관, 북한 비핵화 재확인", "politics") is None
    assert screen("Is Cheesecake Factory decor really so bad?", "politics") == "noise"
    assert screen("[게시판] KT&G장학재단, 상상장학생 모집", "markets") == "noise"
    assert screen("업비트 비트코인 하락…빔 급등, 거래대금 5위", "crypto") == "noise"
    # Third-country politics with no KR/US anchor stays out. A KR state visit does not.
    assert screen("시진핑, 독일·스위스와 연쇄 회담", "politics") == "offtopic"
    assert screen("이재명 대통령, 폴란드 순방에서 정상회담", "politics") is None
    assert screen("독일 ‘첫 여성 대통령’ 화두 띄운 메르켈", "politics") == "offtopic"
    assert screen("[박상영의 경제본색](24) 세 차례 미룬 가상자산 과세", "crypto") == "noise"
    assert screen("이재명 대통령님, 어떤 미래를 물려주시겠습니까?", "politics") == "noise"
    assert "nk" in watcher.salient_tokens("올해 北 소행 가상자산 해킹 피해액 90% 육박")
    assert "ustech" in watcher.salient_tokens("뉴욕증시, 하락세로 마감…나스닥 2.86%↓")
    assert "krindex" in watcher.salient_tokens("코스피, 장중 5% 출렁")


def test_paraphrase_dedup():
    tmp = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp, "watcher.db")
    watcher.CAND = os.path.join(tmp, "candidates.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp, "breaking.log")
    watcher.RUN_LOG = os.path.join(tmp, "run.log")
    os.makedirs(tmp, exist_ok=True)
    con = watcher.db()
    recent = []
    stats = {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    titles = [
        "Hackers steal over $6 billion from crypto exchange Binance in staggering heist",
        "North Korean hackers blamed for $6.3B heist from crypto firm Binance",
        "Why bitcoin held up better after the record Binance hack",
        "바이낸스, 8.4조 해킹 피해 전액 보상…준비금 증명 공개",
        "삼성 사장단, 샘 올트먼 만났다…AI 미래전략 논의",
        "[속보] 삼성 사장단, 샘 올트먼 초청 AI 간담회",
        "최태원, 샘 올트먼과 오찬…SK·오픈AI 협력",
        "이 대통령, 야당 해외 순방 비판에 돼지 눈에는 돼지만 보여",
        "국힘, 순방 반박 이대통령에 비판하는 국민은 전부 돼지인가",
        "후티 반군, 아덴 대통령궁 미사일 타격",
        "폴리마켓 해킹으로 이용자 가상자산 탈취…390만 달러 피해 보상 발표",
    ]
    for i, t in enumerate(titles):
        topic = "crypto" if i < 4 or i == 10 else "ai_tech" if i < 7 else "politics"
        watcher.process(con, src(topic, "GoogleNews"), [item(t, url=f"https://news.example/{i}", publisher=f"P{i}")], recent, stats)
    con.commit()
    rows = con.execute("SELECT topic, title FROM items ORDER BY id").fetchall()
    titles_kept = [t for _topic, t in rows]
    assert stats["offtopic"] >= 1, stats
    # Hack paraphrases collapse; the compensation follow-up stays; Samsung and SK stay apart.
    hack_rows = [t for t in titles_kept if "Binance" in t or "binance" in t or "바이낸스" in t]
    assert len(hack_rows) == 2, hack_rows
    assert any("전액 보상" in t for t in titles_kept)
    assert any("폴리마켓" in t for t in titles_kept)
    assert any("삼성" in t for t in titles_kept)
    assert any("최태원" in t for t in titles_kept)
    assert sum(1 for t in titles_kept if "돼지" in t) == 1, titles_kept
    assert not any("후티" in t for t in titles_kept)
    con.close()


def test_compensation_is_not_the_hack():
    """A compensation headline seen first must not swallow the hack itself."""
    tmp = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp, "watcher.db")
    watcher.CAND = os.path.join(tmp, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp, "b.log")
    watcher.RUN_LOG = os.path.join(tmp, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    titles = [
        "바이낸스, 8.4조 해킹 피해 전액 보상…준비금 증명 공개",
        "바이낸스서 63억달러 가상자산 탈취…북한 해킹조직 개입 의혹",
        "비트코인 7만달러 붕괴…바이낸스 63억 달러 해킹 충격",
    ]
    for i, t in enumerate(titles):
        watcher.process(con, src("crypto"), [item(t, url=f"https://ex.example/c{i}", publisher=f"C{i}")], recent, stats)
    kept = [r[0] for r in con.execute("SELECT title FROM items").fetchall()]
    assert len(kept) == 2, kept
    assert any("전액 보상" in t for t in kept)
    assert any("탈취" in t or "붕괴" in t for t in kept)
    con.close()


def test_reactions_stay_separate():
    tmp = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp, "watcher.db")
    watcher.CAND = os.path.join(tmp, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp, "b.log")
    watcher.RUN_LOG = os.path.join(tmp, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    titles = [
        ("crypto", "비트코인 급락…바이낸스 63억 달러 해킹 충격"),
        ("politics", "트럼프, 바이낸스 해킹 북한 소행 여부에 모른다"),
        ("crypto", "올해 전 세계 가상자산 해킹 피해액 89%, 북한 소행"),
        ("crypto", "국내외 가상자산거래소 노린 해킹, 금전 피해로 이어졌다"),
    ]
    for i, (topic, t) in enumerate(titles):
        watcher.process(con, src(topic), [item(t, url=f"https://ex.example/r{i}", publisher=f"R{i}")], recent, stats)
    kept = [r[0] for r in con.execute("SELECT title FROM items").fetchall()]
    assert any("63억" in t for t in kept), kept
    assert any("모른다" in t for t in kept), kept
    assert any("89%" in t for t in kept), kept
    con.close()


def test_score_suppression():
    score, hits = watcher.kw_score("비트코인 급락", watcher.CFG["topics"]["crypto"]["keywords"])
    assert "비트코인" in hits and "코인" not in hits


# Day-specific names from the 2026-11-01 audit. A later story that uses one of
# these words must not be dropped because that day's label file mentioned it.
_DAY_SPECIFIC = (
    "광주", "전남", "논산", "군공항", "명태균", "윤여준", "분류체계", "6만5000",
    "O'Leary", "10월 종가", "블루스윕", "아이큐랩", "갤버즈", "이재용", "에르도안",
)


def test_opinion_noise_and_foreign_politics():
    assert watcher.CFG["cluster_window_hours"] == 24
    patterns = "\n".join(watcher.CFG["filters"]["noise_patterns"])
    for term in _DAY_SPECIFIC:
        assert term not in patterns, term
    assert "푸틴" not in watcher.CFG["filters"]["foreign_markers"]
    src_text = open(watcher.__file__, encoding="utf-8").read()
    assert "_event_anchors" not in src_text
    for term in _DAY_SPECIFIC:
        assert term not in src_text, term

    for title in (
        "[칼럼] 코스피가 흔들릴 때",
        "[사설] 반도체 수출을 두고",
        "[기고] 금리 인하를 서두를 이유",
        "[시론] 예산안의 빈칸",
        "[오피니언] 중간선거 이후",
        "[전망] 다음 주 환율",
        "[초점] 수출 통계의 착시",
        "[예능] 주말 결방 안내",
        "[이주의 은행 예금금리] 12개월 최고 연 4.10%",
        "[이주의 은행 적금금리-11월 1주] 케이뱅크",
        "주요 은행 금리표",
    ):
        assert watcher.noise_title(title), title
    assert watcher.noise_title("이번 주 금리 전망", "https://news.example.com/opinion/rates")
    assert watcher.noise_title("칼럼입니다", "https://news.example.com/column/lee")
    assert watcher.noise_title("해설", "https://news.example.com/columns/weekly")
    # A bare 전망, a section title that merely contains the word, and a quoted
    # show name are ordinary headlines.
    assert not watcher.noise_title("키옥시아 실적 전망")
    assert not watcher.noise_title("코스피 실적 전망")
    assert watcher.noise_title("[뉴욕증시-주간전망] 기술주 반등")
    assert watcher.noise_title("[증시전망] 코스피 6,000선 회복 뒤 다시 흔들")
    assert watcher.noise_title("[굿모닝 증시] 오늘 일정")
    assert watcher.noise_title("[김대호 진단] 반도체 열전")
    assert watcher.noise_title("양산시, 생성형 AI 활용 경진대회 장려상")
    assert watcher.noise_title("한국콜마, ESG 대통령표창 2관왕")
    assert watcher.noise_title("Will Solana Hit $500 by 2028?")
    assert watcher.noise_title("비트코인 1.05% 오른 7만 8,249달러")
    assert not watcher.noise_title("[오전 브리핑] 비트코인 1억425만원…한은, 가상자산 진출 현황 조사")
    assert not watcher.noise_title("Crypto: Ethereum drops 16% after record ETF outflows")
    assert not watcher.noise_title("뉴욕증시, 기술주 급락")
    assert not watcher.noise_title("‘SNL’ Weekend Update Mocks Trump’s Midterm Plea")
    for title in (
        "광주 인공지능 데이터센터 착공",
        "전남·논산 군공항 이전 논의",
        "명태균 씨 관련 수사",
        "윤여준 전 장관 정치 개혁 발언",
        "새 분류체계 발표",
        "6만5000원 돌파",
        "O'Leary says the market is open",
        "10월 종가 기준 수익률",
        "블루스윕 이후 시리즈",
        "아이큐랩 신규 서비스",
        "갤버즈 신제품 공개",
    ):
        assert not watcher.noise_title(title), title

    # A third-country president with no Korea/US anchor is off this beat. 방한 and 정상회담 stay.
    assert screen("푸틴 러시아 대통령, 대 유럽 전쟁 준비 발언", "politics") == "offtopic"
    assert screen("'비리 의혹' 페냐 파라과이 대통령 탄핵 파면…피의자 전락", "politics") == "offtopic"
    assert screen("에르도안 튀르키예 대통령 국빈방한…3일 李대통령과 정상회담", "politics") is None
    assert screen("李대통령, 6일 동티모르 대통령과 정상회담", "politics") is None
    # 국회 is where the prize was handed over. It is not a Korea/US stake.
    assert screen("노벨평화상 라무스오르타 동티모르 대통령, 국회서 인터넷평화상 수상", "politics") == "offtopic"
    assert screen("코스피 실적 전망", "markets") is None
    assert screen("[속보] 반도체 10월 수출 564억달러…2개월 연속 500억달러대", "ai_tech") is None
    assert screen("[예능] 주말 결방 안내", "politics") == "noise"


def test_session_and_print_cluster_without_merging_directions():
    """The same tape in the same direction collapses. The drop and the bounce do not."""
    tmp = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp, "watcher.db")
    watcher.CAND = os.path.join(tmp, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp, "b.log")
    watcher.RUN_LOG = os.path.join(tmp, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    titles = [
        "[속보] 코스피 1.62% 내린 5,637.77 개장",
        "코스피, 외국인·개인 매도세에 장중 1.62% 약세",
        "[속보] 코스피, 낙폭 축소해 보합권서 등락…장중 상승 전환도",
        "코스피, 장중 상승 전환해 1%대 오름세…코스닥도 반등",
        "[속보] 원·달러 환율, 9.5원 오른 1343.8원",
        "원·달러 환율 9.5원 급등, 1343.8원",
        "[속보] 李대통령 \"반도체·피지컬AI 등 3대 메가 프로젝트 21.3조 투자\"",
        "李대통령 \"AI·반도체 등 3대 메가프로젝트에 21.3조 투자\"",
        "[속보] 李대통령 \"국방예산 8.2% 증액…핵잠 확보할 것\"",
    ]
    for i, t in enumerate(titles):
        topic = "markets" if i < 6 else "politics"
        watcher.process(con, src(topic), [item(t, url=f"https://ex.example/s{i}", publisher=f"S{i}")], recent, stats)
    kept = [r[0] for r in con.execute("SELECT title FROM items ORDER BY id").fetchall()]
    assert sum("1.62%" in t or "5,637" in t for t in kept) == 1, kept
    assert sum("상승 전환" in t or "오름세" in t for t in kept) == 1, kept
    assert sum("9.5" in t or "1343.8" in t for t in kept) == 1, kept
    assert sum("21.3" in t for t in kept) == 1, kept
    assert any("8.2%" in t for t in kept), kept
    con.close()


def test_generic_similarity_keeps_distinct_events():
    """Near-copy headlines from two outlets merge. Different events do not."""
    tmp = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp, "watcher.db")
    watcher.CAND = os.path.join(tmp, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp, "b.log")
    watcher.RUN_LOG = os.path.join(tmp, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    titles = [
        ("ai_tech", "이재용, 日서 AI 반도체 승부처 점검…첨단 패키징 협력 강화"),
        ("ai_tech", "이재용, 일본 요코하마 패키징랩 첫 점검…AI 반도체 승부처 챙긴다"),
        ("politics", "에르도안 튀르키예 대통령 국빈방한…3일 李대통령과 정상회담"),
        ("politics", "李대통령, 6일 동티모르 대통령과 정상회담"),
        ("politics", "李대통령, 튀르키예·동티모르 연쇄 정상회담…원전·방산 수출 협력"),
        ("crypto", "바이낸스서 63억달러 가상자산 탈취…북한 해킹조직 개입 의혹"),
        ("crypto", "바이낸스 출금 재개…입출금 정상화"),
    ]
    for i, (topic, t) in enumerate(titles):
        watcher.process(con, src(topic), [item(t, url=f"https://ex.example/n{i}", publisher=f"N{i}")], recent, stats)
    kept = [r[0] for r in con.execute("SELECT title FROM items ORDER BY id").fetchall()]
    assert sum("이재용" in t for t in kept) == 1, kept
    assert any("튀르키예" in t or "에르도안" in t for t in kept)
    assert any("동티모르" in t for t in kept)
    assert sum(1 for t in kept if "튀르키예" in t or "에르도안" in t or "동티모르" in t) >= 2, kept
    assert any("탈취" in t or "63억" in t for t in kept)
    assert any("출금 재개" in t for t in kept), kept
    con.close()


def test_reprint_outside_24h_window():
    """A 30-hour-old annual-stat row is outside the window, and the reprint is not the hack."""
    tmp = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp, "watcher.db")
    watcher.CAND = os.path.join(tmp, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp, "b.log")
    watcher.RUN_LOG = os.path.join(tmp, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    first = [
        "바이낸스서 63억달러 가상자산 탈취…북한 해킹조직 개입 의혹",
        "올해 전 세계 가상자산 해킹 피해액 89%, 북한 소행",
    ]
    for i, t in enumerate(first):
        watcher.process(con, src("crypto"), [item(t, url=f"https://ex.example/a{i}", publisher=f"A{i}", hours_ago=2)], recent, stats)
    # Age only yesterday's annual-stat row. The hack stays inside the window,
    # so a merge into the hack would still be visible.
    recent[1] = (*recent[1][:3], recent[1][3] - timedelta(hours=30), *recent[1][4:])
    later = item("\"올해 가상자산 해킹 피해 89%, 북한 소행 추정\" - 머니투데이",
                 url="https://ex.example/a2", publisher="머니투데이", hours_ago=1)
    watcher.process(con, src("crypto"), [later], recent, stats)
    kept = [r[0] for r in con.execute("SELECT title FROM items").fetchall()]
    assert len(kept) == 3, kept
    assert any("63억" in t or "탈취" in t for t in kept)
    assert sum("89%" in t for t in kept) == 2, kept
    con.close()


def test_labeled_day_holdout():
    """Afternoon of 2026-11-01 is a holdout: do not lose a large share of true stories.

    The exact false-positive rate is not pinned. Thresholds were chosen on the
    morning slice, and this check only guards the safety property.
    """
    import json
    fixture = os.path.join(os.path.dirname(__file__), "tests", "fixtures", "news-fp-2026-11-01.json")
    data = json.load(open(fixture, encoding="utf-8"))
    rows = sorted(data["items"], key=lambda r: (r["first_seen"], r["id"]))
    cut = datetime.fromisoformat("2026-11-01T06:00:00+00:00")
    saved = (watcher.now, watcher.DB_PATH, watcher.CAND, watcher.BREAK_LOG, watcher.RUN_LOG)
    clock = {"t": None}
    tmp = tempfile.mkdtemp()
    try:
        watcher.now = lambda: clock["t"]
        watcher.DB_PATH = os.path.join(tmp, "watcher.db")
        watcher.CAND = os.path.join(tmp, "c.jsonl")
        watcher.BREAK_LOG = os.path.join(tmp, "b.log")
        watcher.RUN_LOG = os.path.join(tmp, "r.log")
        con = watcher.db()
        recent = []
        weights = {s["name"]: s["weight"] for s in watcher.CFG["sources"]}
        clusters = {}
        for j in rows:
            clock["t"] = datetime.fromisoformat(j["first_seen"])
            src_row = {"name": j["source"], "topic": j["topic"], "type": "rss",
                       "weight": weights.get(j["source"], 1.0)}
            it = dict(title=j["title"], url=j["url"],
                      published=datetime.fromisoformat(j["published"]),
                      publisher=j["publisher"] or j["source"], engagement=None)
            st = {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
            watcher.process(con, src_row, [it], recent, st)
            un = it["url"] if str(it["url"]).startswith("signal://") else watcher.norm_url(it["url"])
            hit = con.execute("SELECT item_id FROM aliases WHERE url_norm=?", (un,)).fetchone()
            if hit:
                clusters.setdefault(hit[0], []).append(j)
        afternoon_tp = [j for j in rows if j["verdict"] == "정탐" and datetime.fromisoformat(j["first_seen"]) >= cut]
        assert len(afternoon_tp) == 60
        id_to_cluster = {}
        for iid, members in clusters.items():
            for m in members:
                id_to_cluster[m["id"]] = iid
        lost = 0
        for j in afternoon_tp:
            iid = id_to_cluster.get(j["id"])
            if iid is None:
                lost += 1
                continue
            tps = [m for m in clusters[iid] if m["verdict"] == "정탐"]
            if len(tps) != 1:
                lost += 1
        assert lost / len(afternoon_tp) <= 0.25, lost
        def true_hits(words):
            return {iid for iid, members in clusters.items()
                    if any(m["verdict"] == "정탐" and any(w in m["title"] for w in words) for m in members)}
        turkey = true_hits(("에르도안", "튀르키예"))
        timor = true_hits(("동티모르",))
        assert turkey and timor and not (turkey & timor)
        con.close()
    finally:
        watcher.now, watcher.DB_PATH, watcher.CAND, watcher.BREAK_LOG, watcher.RUN_LOG = saved


def test_tapes_cluster_and_reactions_stay_under_scout():
    """One tape per crash, vote, and appointment. Reactions stay under the scout line."""
    tmp = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp, "watcher.db")
    watcher.CAND = os.path.join(tmp, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp, "b.log")
    watcher.RUN_LOG = os.path.join(tmp, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    titles = [
        ("markets", "[속보] 증시 급락에 코스피 서킷브레이커 발동…5천피 밑으로"),
        ("markets", "[속보] 코스피 '서킷브레이커' 발동...5000피 붕괴"),
        ("ai_tech", "[속보] 반도체주 추락…삼성전자 9%·SK하이닉스 11%대 급락"),
        ("markets", "[속보] 정부, 증시 급락에 긴급 대응‥신용융자 담보비율 의무 3개월 면제"),
        ("markets", "[속보] F4 \"증시 변동성 확대하면 시장안정 추가 조치\""),
        ("politics", "[속보] 조작기소 특검법안 여당 주도 국회 통과"),
        ("politics", "[속보] 조작기소 특검법 여권 주도로 국회 본회의 통과"),
        ("politics", "국힘 \"조작특검으로 대통령 셀프면죄\"…특검법 반대 여론전"),
        ("politics", "[속보] 이재명 대통령, 법무부 장관 후보자에 이용철 지명"),
        ("politics", "[속보] 이 대통령, 법무장관 이용철…국세청장 안덕수 지명"),
        ("politics", "[속보] 이 대통령, KBS 사장 후보자 인사청문요청안 재가"),
        ("crypto", "비트코인, 7만6000달러 하회…기술주 급락에 약세"),
        ("crypto", "Bitcoin Slumps Below US$76,000 as the selloff deepens"),
        ("crypto", "비트코인 ETF 4억3020만달러 순유출"),
        ("crypto", "가상자산 거래소 고팍스, 해킹 위협에 입출금 매매 중단"),
        ("crypto", "고팍스, 해킹 예고 협박에 가상자산 거래 전면 중단"),
        ("ai_tech", "오픈AI, 해킹 예방하는 보안 모델 GPT-6 사이버 공개"),
        ("ai_tech", "오픈AI, 해킹 취약점을 찾는 GPT-6 Cyber 공개"),
    ]
    for i, (topic, t) in enumerate(titles):
        watcher.process(con, src(topic), [item(t, url=f"https://ex.example/tape{i}", publisher=f"S{i}")], recent, stats)
    kept = [r[0] for r in con.execute("SELECT title FROM items ORDER BY id").fetchall()]
    assert sum("서킷브레이커" in t or "반도체주" in t for t in kept) == 1, kept
    assert any("담보비율" in t for t in kept), kept
    assert any("시장안정" in t for t in kept), kept
    assert sum("특검" in t and "통과" in t for t in kept) == 1, kept
    assert any("여론전" in t for t in kept), kept
    assert sum("지명" in t for t in kept) == 1, kept
    assert any("청문" in t for t in kept), kept
    assert sum("76000" in t.replace(",", "") or "7만6000" in t or "76,000" in t for t in kept) == 1, kept
    assert any("순유출" in t for t in kept), kept
    assert sum("고팍스" in t for t in kept) == 1, kept
    assert sum("GPT-6" in t for t in kept) == 1, kept

    def scout(title, topic, cluster_n=1):
        _topic, kw = watcher.classify(title, topic)
        row = {"title": title, "source": "T", "topic": topic, "published": watcher.now().isoformat()}
        return watcher.score_item(row, 2.0, kw, None, cluster_n)[0]

    # Two outlets of the same crash clear the breaking line. A reaction does not, however many outlets repeat it.
    assert scout("[속보] 코스피 서킷브레이커 발동…5천피 붕괴", "markets", 2) >= 9
    assert scout("[속보] 정부, 증시 급락에 신용융자 담보비율 의무 3개월 면제", "markets", 2) >= 9
    assert scout("[속보] 한동훈, 코스피 5000선 붕괴에 대통령이 직접 답하라", "politics", 6) <= 7.4
    assert watcher.stress_tag("[속보]민주 압승·유가 급락에 다우 3% 급등…반도체는 약세") is None
    assert watcher.stress_tag("[속보] 코스피 서킷브레이커 발동") == "kr-selloff"
    assert scout("증시급락 전문가 긴급진단", "markets", 4) <= 7.4
    assert scout("DoorDash to Acquire Instacart | Tech Today", "ai_tech", 3) <= 7.4
    assert scout("국민은행 아동수당통장 출시…최고 연 3.1% 금리", "markets", 3) <= 7.4
    tape = con.execute("SELECT score FROM items WHERE title LIKE '%서킷브레이커%'").fetchone()
    assert tape[0] >= 8, tape
    con.close()


NOV7 = [
    ("정탐", "markets", "미국 10월 고용 16.5만 명 증가...금리 인상 전망 강화"),
    ("정탐", "politics", "Trump says Stephen Miller to replace Susie Wiles as White House chief of staff"),
    ("정탐", "ai_tech", "[속보] 미래에셋증권도 해킹…고객·임직원 정보 일부 유출"),
    ("오탐", "markets", "뉴욕증시, AI주 저가 매수에 혼조 마감…나스닥 1.09%↑"),
    ("정탐", "markets", "서학개미, 국내증시 급락장속 11월 첫주 美주식 2.6조 폭풍 매수"),
    ("정탐", "politics", "Secret Service arrests man near White House after he said he heard voices telling him to kill Trump"),
    ("오탐", "politics", "[속보] 한동훈 “이재명 공소취소용 특검법은 ‘특권법’…대통령 위한 1인 특권계급 생겨”"),
    ("오탐", "markets", "[속보]\"`블루웨이브 쇼크`에 세계증시 시총 하루만에 4800조 원 증발\""),
    ("오탐", "politics", "국민의힘 \"대통령 인사 전횡 막장의 끝…이용철 지명 철회하라\""),
    ("오탐", "politics", "연평부대 15년 만에 위문열차 공연…이재명 대통령 “장병 목소리 귀 기울일 것”"),
    ("오탐", "politics", "이재명 대통령, 연평부대 위문열차 공연에 “장병들의 작은 바람도 하나씩 실현”"),
    ("오탐", "politics", "이 대통령 \"K-단감 중국 첫 수출…우리 농가에 새로운 기회\""),
    ("정탐", "politics", "[속보] 국힘, 서울 도심서 장외집회…장동혁 \"李대통령 탄핵해야\""),
    ("오탐", "markets", "박용진의 '코스피 1000만원 매수'...덮을 수 없는 증시 폭락"),
    ("정탐", "markets", "뉴욕증시, 혼조 출발… 급락했던 기술주 반등"),
    ("정탐", "crypto", "미국 재무부·Fed, 소액 비트코인·암호화폐 거래 추적 계획 철회"),
    ("오탐", "politics", "Trump to tape ‘60 Minutes’ interview after GOP midterm rout"),
    ("정탐", "crypto", "Bitcoin price dips under $75K as crypto markets miss tech-stock rebound"),
    ("오탐", "crypto", "Strive buys 15,124 Bitcoin in October, closes in on top treasury holders"),
    ("오탐", "politics", "Stephen Miller replaces Susie Wiles as Trump's White House chief of staff after GOP's midterm defeat"),
    ("오탐", "politics", "트럼프, 민주당 AI 놓고 충돌·백악관 비서실장 교체...뉴욕 증시 반등"),
    ("오탐", "crypto", "Bitcoin, Ethereum, and XRP Face Further Price Drops Amid Crypto Market Sell-Off"),
    ("정탐", "markets", "뉴욕증시, AI 기술주 폭락 후 저가 매수세…나스닥 1.1%↑"),
    ("오탐", "markets", "증시 폭락에도 나 홀로 폭등…제주항공 37% 뛰자 증권가 '돌변' - 머니투데이"),
    ("오탐", "ai_tech", "[속보] AI 기술주 저가 매수세 유입, 미국 반도체지수 4.2% 급등"),
    ("오탐", "politics", "'비리 의혹' 페냐 파라과이 대통령 탄핵 파면…피의자 전락"),
    ("정탐", "ai_tech", "반도체 지자체, 내년 법인지방소득세 최대 약 12배로 늘 전망"),
    ("오탐", "politics", "[속보] 박지원 “‘대통령의 Y’ 성공적…6시간 수면도 DJ 닮아”"),
    ("오탐", "politics", "[속보] 국민 “與, 대통령 범죄 혐의 덮기 위해 국회를 사법 파괴 소굴로 만들어”"),
    ("오탐", "politics", "[속보] 국민의힘 “162조 미래대응기금은 미래약탈기금”…이재명 정부 재정정책 맹공"),
    ("오탐", "politics", "이 대통령, 연평도 위문열차 부활에…\"장병의 작은 바람도 하나씩 실현\""),
    ("오탐", "crypto", "‘Extreme Fear’ Hits Bitcoin for the First Time in 3 Months as BTC Plummets"),
    ("정탐", "ai_tech", "[속보] '수능' AI 안경 부정행위 경보에 메타·삼성·구글도 덩달아 긴장"),
    ("정탐", "crypto", "[ETF 플로우] 비트코인(BTC) ETF 5,618억 순유출…이더리움(ETH)도 1,271억 빠져"),
    ("오탐", "crypto", "Binance recovery, US crypto bill talks, Bitcoin ETF exits | Weekly recap"),
]


def test_nov7_true_stories_stay_and_reactions_drop():
    """2026-11-07 scout labels. Rallies stay. Demands, visits, and foreign presidencies do not."""
    assert sum(v == "정탐" for v, _t, _s in NOV7) == 13
    tmp = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp, "watcher.db")
    watcher.CAND = os.path.join(tmp, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp, "b.log")
    watcher.RUN_LOG = os.path.join(tmp, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}

    def scout(title, topic, cluster_n=4):
        got, kw = watcher.classify(title, topic)
        row = {"title": title, "source": "T", "topic": got, "published": watcher.now().isoformat()}
        return watcher.score_item(row, 2.0, kw, None, cluster_n)[0]

    for verdict, topic, title in NOV7:
        if verdict == "정탐":
            assert not watcher.soft_noise(title), title
            assert not watcher.noise_title(title), title
            got, kw = watcher.classify(title, topic)
            assert watcher.passes_relevance(got, kw, title), title
            assert scout(title, topic) >= 8, (title, scout(title, topic))
        else:
            got, kw = watcher.classify(title, topic)
            capped = watcher.soft_noise(title) or watcher.noise_title(title) or not watcher.passes_relevance(got, kw, title)
            assert capped or watcher.stress_tag(title) in {"staff-cos", "us-rebound"}, title
            if watcher.soft_noise(title):
                assert scout(title, topic, 6) <= 7.4, title

    # A downtown rally is the event. A slogan that only says 장외투쟁 is not.
    rally = "[속보] 국힘, 서울 도심서 장외집회…장동혁 \"李대통령 탄핵해야\""
    assert not watcher.soft_noise(rally)
    assert scout(rally, "politics", 3) >= 9
    assert scout("국힘, 장외투쟁으로 여론전", "politics", 4) <= 7.4

    # Demanding a nomination be withdrawn is not the nomination.
    assert watcher.soft_noise("국민의힘 \"이용철 지명 철회하라\"")
    assert not watcher.soft_noise("[속보] 이재명 대통령, 법무부 장관 후보자에 이용철 지명")
    assert not watcher.soft_noise("미국 재무부, 소액 비트코인 거래 추적 계획 철회")

    # Two laws, two posts. The same law and the same post still meet.
    assert not (watcher.bill_names("간호법안 국회 본회의 통과") & watcher.bill_names("조작기소특검법 국회 통과"))
    assert watcher.bill_names("조작기소 특검법안 국회 통과") & watcher.bill_names("조작기소 특검법 본회의 통과")
    assert not (watcher.offices("교육부 장관 후보자 김철수 지명") & watcher.offices("법무부 장관 후보자 이용철 지명"))
    assert watcher.offices("법무부 장관 후보자에 이용철 지명") & watcher.offices("법무장관 이용철 지명")

    extra = [
        ("politics", "[속보] 이재명 대통령, 간호법안 국회 본회의 통과"),
        ("politics", "[속보] 이재명 대통령, 예산법안 국회 본회의 통과"),
        ("politics", "[속보] 이재명 대통령, 교육부 장관 후보자에 김철수 지명"),
        ("politics", "[속보] 이재명 대통령, 법무부 장관 후보자에 이용철 지명"),
    ]
    batch = [(topic, title) for _v, topic, title in NOV7] + extra
    for i, (topic, title) in enumerate(batch):
        watcher.process(con, src(topic), [item(title, url=f"https://ex.example/n7-{i}", publisher=f"P{i}")], recent, stats)
    rows = con.execute("SELECT title, score FROM items").fetchall()
    kept = [r[0] for r in rows]
    for verdict, topic, title in NOV7:
        if verdict != "정탐":
            continue
        if watcher.stress_tag(title) in {"staff-cos", "us-rebound"}:
            continue
        assert any(title[:18] in k or k[:18] in title for k in kept), title
    assert not any("파라과이" in t for t in kept)
    assert sum("chief of staff" in t or "비서실장" in t for t in kept) == 1, kept
    assert sum("나스닥" in t or "반도체지수" in t for t in kept) == 1, kept
    for title, score in rows:
        if "chief of staff" in title or "비서실장" in title or "나스닥" in title or "반도체지수" in title:
            assert score >= 8, (score, title)
    assert any("혼조 출발" in t for t in kept)
    assert any("간호법" in t for t in kept) and any("예산법" in t for t in kept)
    assert any("교육부" in t for t in kept) and any("법무부" in t for t in kept)
    assert sum("위문" in t for t in kept) >= 1  # stored, under the scout line
    for title, score in con.execute("SELECT title, score FROM items"):
        if "위문" in title or "철회하라" in title or "소굴" in title or "Extreme Fear" in title:
            assert score <= 7.4, (score, title)
        if "장외집회" in title:
            assert score >= 8, (score, title)
    con.close()


NOV8_TRUE = [
    "젤렌스키 \"북한 KN-23 미사일, 우크라 에너지 시설 공격에 사용돼\"",
    "[속보] 트럼프, 데이나 화이트 UFC 회장에 백악관 대변인직 제안",
    "미국발 AI 데이터센터 불안…국내 업계 \"사업 추진 문제없어\"",
    "Binance Replaces CFO Kaiser Ng With Justin Yek Days After Record $6.3 Billion Crypto Hack",
    "트럼프 \"민주, 법무장관 등 탄핵 위협\"…법무부에 조사 지시",
    "Bitcoin ETFs Shed $1.3 Billion in a Week and XRP ETFs Saw Zero Inflows. Is Wall Street Done Buying Crypto for the Year?",
    "반도체 호황에 기업 여윳돈 넘쳐…고액 예금 1천조 육박",
    "AI 해킹에 금융권 ‘비상’… 금융당국, CISO 긴급 소집·전수점검 착수",
    "챗GPT 국내 앱 이용자 1천800만명 첫 돌파…사용시간 2배로",
    "[속보] 진성준 “한미 전작권 전환 기존 합의 유지”",
    "조작기소특검 위헌 찬반 쟁점은…대통령이 본인 사건 특검 임명",
]


def test_nov8_squabbles_capped_and_same_act_clusters():
    """2026-11-08. Party talk that mentions a rally stays capped. The rally does not.

    A spokesperson offer, a justice-department order, a security-chief summons,
    and a CFO exit each stay one line across Korean and English wording.
    """
    assert len(NOV8_TRUE) == 11

    def scout(title, topic, cluster_n=4):
        got, kw = watcher.classify(title, topic)
        row = {"title": title, "source": "T", "topic": got, "published": watcher.now().isoformat()}
        return watcher.score_item(row, 2.0, kw, None, cluster_n)[0]

    for title in NOV8_TRUE:
        assert not watcher.soft_noise(title), title
        assert not watcher.noise_title(title), title
        got, kw = watcher.classify(title, "auto")
        assert watcher.passes_relevance(got, kw, title), title
        assert scout(title, got) >= 8, (title, scout(title, got))

    rally = "[속보] 국힘, 서울 도심서 장외집회…장동혁 \"李대통령 탄핵해야\""
    talk = "민주당, 국힘 장외집회 맹비난…\"이재명 대통령 탄핵 들먹인 국민의힘 제정신 아니다\""
    assert not watcher.soft_noise(rally)
    assert watcher.soft_noise(talk)
    assert scout(talk, "politics", 6) <= 7.4
    assert watcher.soft_noise("[속보] 한병도 \"대통령 탄핵 들먹인 국민의힘, 제정신 아냐…후안무치\"")
    assert watcher.soft_noise("[속보]서영교 \"조작기소 특검법 대통령 이해충돌은 헛소리\"")
    assert watcher.soft_noise("오세훈 \"국민연금으로 지방선거용 주식도박…대통령 사과해야\"")
    assert not watcher.soft_noise("특권 폐지 법안 국회 통과")
    assert not watcher.soft_noise("[속보] 공연 중 사고…관객 부상")
    assert watcher.soft_noise("연평부대 위문열차 공연")
    assert watcher.soft_noise("[美선거 산업여파] ① 텍사스도 블루웨이브…보조금 변동 촉각")
    assert watcher.soft_noise("[이번주 증시] 코스피 반등 '시험대'")
    assert watcher.soft_noise("채권금리 빠르게 내렸지만…'추격 매수냐 관망이냐'")
    assert watcher.soft_noise("Bitcoin, Ether Forecast: hack rattles the tape")
    assert watcher.soft_noise("Bitcoin Has Traded at a Discount on Coinbase for 61 Straight Days")
    assert watcher.soft_noise("Bitcoin Slides Below US$76,000 in a Volatile Crypto Week")
    assert not watcher.soft_noise("Bitcoin price dips under $75K as crypto markets miss tech-stock rebound")
    assert watcher.soft_noise("AI데이터센터 확대 나선 충북도, 신규 규제자유특구 도전")
    assert watcher.soft_noise("금감원, 군장병 금융교육 강화")

    groups = [
        ("politics", [
            "[속보] 트럼프, 데이나 화이트 UFC 회장에 백악관 대변인직 제안",
            "Trump says he offered White House press secretary job to Dana White",
            "Breaking News: President Trump said he had offered Dana White the role of White House press secretary",
            "Trump taps UFC boss as press secretary, urges criminal probes into Democrats",
            "Trump's post-midterm plan? Dana White for press secretary",
        ]),
        ("politics", [
            "트럼프 \"민주, 법무장관 등 탄핵 위협\"…법무부에 조사 지시",
            "Trump orders DOJ to look into Democrats for 'threatening' people",
            "Trump targets Slotkin in call for DOJ probe of alleged Democratic threats to Republicans",
        ]),
        ("ai_tech", [
            "AI 해킹에 금융권 비상…금융당국, CISO 긴급 소집·전수점검 착수",
            "가상자산업계 잇단 해킹에…금융당국, 보안 책임자 소집",
            "가상자산 연쇄 해킹 비상…금감원, CISO 긴급 소집",
            "금융당국, 가상자산업계 잇단 해킹에 보안책임자 소집",
        ]),
        ("crypto", [
            "Binance Replaces CFO Kaiser Ng With Justin Yek Days After Record Crypto Hack",
            "Binance CFO exits days after catastrophic crypto hack",
        ]),
    ]
    tmp = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp, "watcher.db")
    watcher.CAND = os.path.join(tmp, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp, "b.log")
    watcher.RUN_LOG = os.path.join(tmp, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    n = 0
    for topic, titles in groups:
        for title in titles:
            watcher.process(con, src(topic), [item(title, url=f"https://ex.example/n8-{n}", publisher=f"Q{n}")], recent, stats)
            n += 1
    kept = con.execute("SELECT title, score FROM items").fetchall()
    titles = [t for t, _s in kept]
    assert sum("대변인" in t or "press secretary" in t for t in titles) == 1, titles
    assert sum("법무부" in t or "DOJ" in t for t in titles) == 1, titles
    assert sum("CISO" in t or "보안 책임자" in t or "보안책임자" in t for t in titles) == 1, titles
    assert sum("CFO" in t for t in titles) == 1, titles
    con.close()


def test_nov2_holdout_keeps_true_stories():
    """Afternoon of 2026-11-02 is held out. True stories in that slice stay stored."""
    import json
    fixture = os.path.join(os.path.dirname(__file__), "tests", "fixtures", "news-fp-2026-11-02.json")
    rows = sorted(json.load(open(fixture, encoding="utf-8"))["items"], key=lambda r: (r["first_seen"], r["id"]))
    cut = datetime.fromisoformat("2026-11-02T06:00:00+00:00")
    saved = (watcher.now, watcher.DB_PATH, watcher.CAND, watcher.BREAK_LOG, watcher.RUN_LOG)
    clock = {"t": None}
    tmp = tempfile.mkdtemp()
    try:
        watcher.now = lambda: clock["t"]
        watcher.DB_PATH = os.path.join(tmp, "watcher.db")
        watcher.CAND = os.path.join(tmp, "c.jsonl")
        watcher.BREAK_LOG = os.path.join(tmp, "b.log")
        watcher.RUN_LOG = os.path.join(tmp, "r.log")
        con = watcher.db()
        recent = []
        weights = {s["name"]: s["weight"] for s in watcher.CFG["sources"]}
        clusters = {}
        for j in rows:
            clock["t"] = datetime.fromisoformat(j["first_seen"])
            src_row = {"name": j["source"], "topic": j["topic"], "type": "rss",
                       "weight": weights.get(j["source"], 1.0)}
            it = dict(title=j["title"], url=j["url"],
                      published=datetime.fromisoformat(j["published"]),
                      publisher=j["publisher"] or j["source"], engagement=None)
            st = {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
            watcher.process(con, src_row, [it], recent, st)
            un = it["url"] if str(it["url"]).startswith("signal://") else watcher.norm_url(it["url"])
            hit = con.execute("SELECT item_id FROM aliases WHERE url_norm=?", (un,)).fetchone()
            if hit:
                clusters.setdefault(hit[0], []).append(j)
        afternoon_tp = [j for j in rows if j["verdict"] == "정탐" and datetime.fromisoformat(j["first_seen"]) >= cut]
        assert len(afternoon_tp) == 32
        id_to = {}
        for iid, members in clusters.items():
            for m in members:
                id_to[m["id"]] = iid
        lost = 0
        for j in afternoon_tp:
            iid = id_to.get(j["id"])
            if iid is None:
                lost += 1
                continue
            tps = [m for m in clusters[iid] if m["verdict"] == "정탐"]
            if len(tps) != 1:
                lost += 1
        assert lost == 0, lost
        con.close()
    finally:
        watcher.now, watcher.DB_PATH, watcher.CAND, watcher.BREAK_LOG, watcher.RUN_LOG = saved


NOV9_TRUE = [
    ("ai_tech", "Goldman Sachs Is Pulling Claude Code from Its Bankers and Traders"),
    ("ai_tech", "앤트로픽, AI 데이터센터용 발전기 34억달러에 확보…전력 인프라 직접 투자"),
    ("ai_tech", "Nvidia CEO Jensen Huang's letter to staff about affair"),
    ("politics", "[속보] 이용철 법무후보 \"대통령과의 친분, 결격 사유 될 수 없어\""),
    ("crypto", "Blumenthal sets Jan 4 deadline for Binance, Tether and Trump crypto firms as power shifts"),
    ("markets", "日, 환율 방어에 7월 30일 하루 68조원 투입…사상 최대 개입"),
    ("politics", "Trump Says Tough Deportation Policy Likely Hurt GOP in Midterms"),
    ("ai_tech", "국산 AI 반도체, 엔비디아 GPU와 연결…SKT·리벨리온 3자 협력"),
    ("ai_tech", "KDI \"AI투자 중심 양호한 성장…반도체 소득효과 가계엔 아직\""),
    ("ai_tech", "엔비디아, AI 스타트업 리얼월드·업스테이지·모티프에 투자"),
    ("politics", "국회 문턱 넘은 ‘조작기소 특검법’…靑 “내일 아닌 다음 주 국무회의 상정 예정”"),
    ("crypto", "[속보] 비트코인 7만5000달러 하회…리플(XRP) 1.11달러대 약세, 이더리움·솔라나도 하락"),
    ("politics", "[속보] 李대통령 지지율 35.9%…“증시 급락·금융시장 불안 영향” [리얼미터]"),
    ("crypto", "구글·애플 로그인 가상자산 지갑 해킹...4만여개 지갑 자산 긴급 이동"),
    ("ai_tech", "카카오모빌리티·엔비디아, AI 결합해 레벨4 자율주행 개발"),
    ("crypto", "비트코인도 압류·매각 가능해진다…가상자산 강제집행 절차 시행"),
    ("markets", "개인·외인 매도 확대…반등하던 코스피, 5000대 겨우 지켜 약보합 마감 - 머니투데이"),
    ("markets", "금융위, “우대금리 축소 실태 연말까지 점검”"),
]


def test_nov9_true_stories_stay_and_same_act_is_one_line():
    """2026-11-09. Speech, ceremony, and intraday prints stay under 8.

    The same companies doing the same thing are one line. A different act is not.
    A figure already stored the day before does not get a fresh point.
    """
    assert len(NOV9_TRUE) == 18

    def scout(title, topic, cluster_n=4):
        got, kw = watcher.classify(title, topic)
        row = {"title": title, "source": "T", "topic": got, "published": watcher.now().isoformat()}
        return watcher.score_item(row, 2.0, kw, None, cluster_n)[0]

    for topic, title in NOV9_TRUE:
        assert not watcher.soft_noise(title), title
        assert not watcher.noise_title(title), title
        got, kw = watcher.classify(title, topic)
        assert watcher.passes_relevance(got, kw, title), title
        assert scout(title, topic) >= 8, (title, scout(title, topic))

    assert watcher.soft_noise("[속보]“탈옥 프로젝트에 가담한 이재명”…국힘, 청와대 앞 최고위서 규탄")
    assert watcher.soft_noise("개혁신당 \"李대통령, '조작기소 특검법' 거부권 행사해야\"")
    assert watcher.soft_noise("[속보]김종인 “李대통령, 이대로면 트럼프와 같은 결과”")
    assert watcher.soft_noise("[속보]李대통령 \"소방재원 안정적 확보, 국민 안전 위한 투자도 더욱 확대\"")
    assert watcher.soft_noise("李대통령, 우즈벡 상원의장 접견…정상외교 합의 이행")
    assert watcher.soft_noise("[속보] 코스피 0.50% 내린 5,034.20 개장")
    assert watcher.soft_noise("원달러 환율, 달러 강세에도 1340원대로…4거래일만에 하락")
    assert not watcher.soft_noise("日, 환율 방어에 7월 30일 하루 68조원 투입…사상 최대 개입")
    assert watcher.soft_noise("삼성전자, 천장형 디지털 엑스레이 출시…AI로 촬영 효율 높인다")
    assert watcher.soft_noise("부산서 반도체 제조기술 국제학술대회…AI 혁신·협력 논의")
    assert watcher.soft_noise("[속보] '사드기밀 유출' 정의용 前 국가안보실장 징역 10개월 구형")
    assert watcher.noise_title("[속보] 코스피, 1%대 오름세로 상승탄력 강화", "https://news.google.com/rss/x", "Naver Blog")
    assert screen("탄핵 하루 만에 군부대 구금된 파라과이 대통령…검찰 \"혐의별 최대 징역 10년\"", "politics") == "offtopic"
    assert not watcher.soft_noise("특권 폐지 법안 국회 통과")
    assert not watcher.soft_noise("[속보] 공연 중 사고…관객 부상")

    groups = [
        ("ai_tech", "국산 AI 반도체, 엔비디아 GPU와 연결…SKT·리벨리온 3자 협력", [
            "[AI픽] 국산 NPU, 엔비디아와 손잡고 글로벌 AI 시장 공략",
            "SKT·엔비디아·리벨리온 'GPU·NPU 통합 시스템' 개발… 한국형 소버린 AI 인프라 구축",
            "카카오모빌리티·엔비디아, AI 결합해 레벨4 자율주행 개발",
        ]),
        ("ai_tech", "엔비디아, AI 스타트업 리얼월드·업스테이지·모티프에 투자", [
            "모티프, 엔비디아 투자 받는다…내년 1분기 새 AI 모델 공개",
            "엔비디아, 국내 AI 스타트업 4곳 투자 확대…반도체부터 로봇까지",
        ]),
        ("crypto", "[속보] 비트코인 7만5000달러 하회", [
            "비트코인, 1억200만원대로 하락",
            "구글·애플 로그인 가상자산 지갑 해킹...4만여개 지갑",
        ]),
        ("crypto", "비트코인도 압류·매각 가능해진다…가상자산 강제집행 절차 시행", [
            "가상자산 강제집행, 거래소 매각 절차도 시행",
        ]),
        ("markets", "개인·외인 매도 확대…반등하던 코스피, 5000대 겨우 지켜 약보합 마감", [
            "[속보] 외인 7일째 폭풍 매도…코스피 5,000선 턱걸이",
            "[속보] 코스피 0.50% 내린 5,034.20 개장",
        ]),
    ]
    tmp = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp, "watcher.db")
    watcher.CAND = os.path.join(tmp, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp, "b.log")
    watcher.RUN_LOG = os.path.join(tmp, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    n = 0
    for topic, lead, rest in groups:
        for k in range(3):
            watcher.process(con, src(topic), [item(lead, url=f"https://ex.example/n9-{n}", publisher=f"L{n}")], recent, stats)
            n += 1
        for title in rest:
            watcher.process(con, src(topic), [item(title, url=f"https://ex.example/n9-{n}", publisher=f"R{n}")], recent, stats)
            n += 1
    rows = con.execute("SELECT title, score FROM items").fetchall()
    titles = [t for t, _s in rows]
    assert sum("리벨리온" in t or "손잡고" in t for t in titles) == 1, titles
    assert sum("카카오모빌리티" in t for t in titles) == 1, titles
    assert sum("리얼월드" in t or "투자 확대" in t or "투자 받는다" in t for t in titles) == 1, titles
    assert sum("하회" in t or "1억" in t for t in titles) == 1, titles
    assert sum("해킹" in t for t in titles) == 1, titles
    assert sum("강제집행" in t for t in titles) == 1, titles
    assert sum("마감" in t or "턱걸이" in t for t in titles) == 1, titles
    assert sum("개장" in t for t in titles) == 1, titles
    for title, score in rows:
        if "개장" in title:
            assert score <= 7.4, (score, title)
        if "리벨리온" in title or "하회" in title or "마감" in title or "턱걸이" in title or "강제집행" in title:
            assert score >= 8, (score, title)
        if "카카오모빌리티" in title:
            assert score >= 8 or scout(title, "ai_tech") >= 8, (score, title)

    # Yesterday's 4.2% print does not get a fresh point today.
    saved_now = watcher.now
    try:
        watcher.now = lambda: NOW - timedelta(hours=30)
        old = "나스닥·필라델피아 반도체 지수 4.2% 반등…S&P 500도 상승"
        watcher.process(con, src("markets"), [item(old, url="https://ex.example/old-semi", publisher="Old")], recent, stats)
        watcher.now = lambda: NOW
        fresh = "美 AI·반도체주 반등 성공…필라델피아 반도체 지수 4.2%↑ S&P 500 0.31%↑·나스닥 1.09%↑"
        watcher.process(con, src("markets"), [item(fresh, url="https://ex.example/new-semi", publisher="New")], recent, stats)
        sc = con.execute("SELECT score FROM items WHERE title=?", (fresh,)).fetchone()
        assert sc is not None and sc[0] <= 7.4, sc
    finally:
        watcher.now = saved_now
    con.close()


NOV13_TRUE = [
    ("ai_tech", "[속보] 젠슨 황 엔비디아 CEO 전격 사임…33년 'AI 제국' 흔들리나"),
    ("ai_tech", "Gemini 4 Hydrogen"),
    ("ai_tech", "Microsoft’s Outlook email hit by new outage"),
    ("ai_tech", "中 AI기업들 '美 규제 확대될라' 엔비디아칩 확보 총력전"),
    ("politics", "[속보] 이 대통령 \"금융시장 불공정행위 엄정단속, 중수청에 별도 지시\""),
    ("ai_tech", "트럼프, 엔비디아 차기 CEO에 팀 쿡 추천…글로벌 AI 업계 지각변동 예고"),
    ("ai_tech", "[속보] KB캐피탈, 해킹에 개인정보 유출…임직원·고객 1800명 규모"),
    ("politics", "[속보] 이 대통령 지지율 39%…민주 39%·국힘 26% [한국갤럽]"),
    ("ai_tech", "삼성전자, ‘AI 열관리’ 판 키운다…美 데이터센터 냉각업체 ‘모딘’ 인수 추진"),
    ("ai_tech", "[증시 레이더] 코스피 ↓ 5,290 마감⋯반도체 상승분 모두 반납"),
    ("crypto", "Bitcoin Price Breaks Below $72K as $656M Liquidation Bloodbath Hits Crypto"),
    ("markets", "美 연준, 2027년 기준금리 결정 FOMC 7번으로 축소…10월은 통화정책 전략 논의 집중"),
    ("markets", "[뉴욕증시] 젠슨 황 퇴진·유가 급등, 하락 마감···AMD·브로드컴 '반사이익'"),
    ("crypto", "Trump Sends First Bipartisan SEC and CFTC Nominees to Senate as Crypto Rules Loom"),
    ("crypto", "미 법무부 “북한 탈취 가상자산 27억 달러 동결”…신종 해킹 수법도 공개"),
    ("ai_tech", "AI 투자 여전히 뜨겁네…앤트로픽 IPO, 공모물량 6배 몰려"),
    ("ai_tech", "젠슨 황 사임에 韓 AI 공급망 긴급 점검…GPU 26만장 확보 차질 없나"),
    ("politics", "\"APEC 계기 미중러 정상회담 19일 개최…북한 논의 가능성\""),
    ("crypto", "[속보] 비트코인 7만달러 무너졌다…6만9369달러 추락, 117억달러 숏 청산 가능성 주목"),
    ("ai_tech", "美 당국 앨리스 황 '中 간첩' 결론 못 내…말레이, 엔비디아 반도체 우회 유출 조사"),
    ("markets", "구다이글로벌, 코스피 상장 예비심사 신청…내년 상반기 IPO 목표"),
    ("ai_tech", "[속보] 젠슨황 연인 앨리스 황, “中국가안전부 반도체팀 소속” [대만 자유시보]"),
]

NOV15_TRUE = [
    ("crypto", "Binance Reopens 87 Crypto Networks After $6.3B Hack, Targets Full Withdrawals Next Week"),
    ("crypto", "Crypto liquidations surge past $1.9 billion as Bitcoin nears $63,000"),
    ("ai_tech", "[속보] 'AI 안경 의혹' 세무사 수석합격자 \"전자기기·생성형 AI로 부정행위 했다\""),
    ("markets", "코스피 '빚투' 37% 삼전·닉스에 몰려…\"증시 변동성 키워\""),
    ("ai_tech", "비반도체 수출도 두자릿수 성장…호주 1위·네덜란드 2위"),
    ("crypto", "\"당하고 또 당했다\" 가상자산업계 5번째 해킹…코인원 수탁업체 뚫려"),
    ("ai_tech", "[속보] 靑 \"AI 부정행위 엄중히 봐…오늘 정책실장 주재 대책회의\""),
    ("markets", "나스닥 23시간 거래 초읽기…韓증시 '머니무브' 촉각"),
    ("crypto", "거래소 해킹 잇따르자···금감원, 19일 가상자산업권 긴급회의 소집"),
    ("ai_tech", "10월 ICT 수출 703억달러 역대 최대…AI 반도체가 성장 견인"),
    ("crypto", "Bitcoin mining company MARA sells 13,597 BTC for $1.1 billion in six weeks"),
]


def test_nov13_and_nov15_true_stories_stay():
    """2026-11-13 designed the rules. 2026-11-15 and the 11/09 list confirm them.

    Every labeled true story stays at 8 or on the breaking line. The same act,
    in another wording or another language, is one row. A question, an open
    print, a trip itinerary, and a product pitch stay under 8.
    """
    assert len(NOV13_TRUE) == 22
    assert len(NOV15_TRUE) == 11

    def scout(title, topic, cluster_n=4):
        got, kw = watcher.classify(title, topic)
        row = {"title": title, "source": "T", "topic": got, "published": watcher.now().isoformat()}
        return watcher.score_item(row, 2.0, kw, None, cluster_n)[0]

    for topic, title in NOV13_TRUE + NOV15_TRUE:
        assert not watcher.soft_noise(title), title
        assert not watcher.noise_title(title), title
        got, kw = watcher.classify(title, topic)
        assert watcher.passes_relevance(got, kw, title), (title, got, kw)
        assert scout(title, topic) >= 8, (title, scout(title, topic))

    # A cash close is markets even when the feed is tagged tech.
    assert watcher.classify("[증시 레이더] 코스피 ↓ 5,290 마감⋯반도체 상승분 모두 반납", "ai_tech")[0] == "markets"
    # Short "AI" in a farm outbreak is not the tech beat. A trade secret is not a breach.
    flu = "전남 오리농장서 H5형 AI 항원 검출…방역 당국 살처분"
    assert not watcher.keyword_in_text("AI", flu)
    got, kw = watcher.classify(flu, "ai_tech")
    assert not watcher.passes_relevance(got, kw, flu)
    assert not watcher.keyword_in_text("유출", "영업비밀 유출 혐의로 송치")
    assert watcher.keyword_in_text("유출", "해킹으로 개인정보 유출")

    assert watcher.soft_noise("코스피, 5,450선 출발")
    assert not watcher.soft_noise("뉴욕증시, 혼조 출발… 급락했던 기술주 반등")
    assert watcher.soft_noise("원·달러 환율, 9원 오른 1,430원")
    assert not watcher.soft_noise("日, 환율 방어에 하루 68조원 투입")
    assert watcher.soft_noise("이번주 코스피, 반등할까")
    assert watcher.soft_noise("[마켓스토리] 다음 주 나스닥 향배")
    assert watcher.soft_noise("[AI픽] 엘리스그룹, 데이터센터 가동")
    assert watcher.soft_noise("Ask HN: employees petition to bring the CEO back")
    assert watcher.soft_noise("BlackRock ETF wallet moves 1,200 BTC to Coinbase Prime")
    assert watcher.soft_noise("이 대통령, 내일 아세안 순방 출발")
    assert not watcher.soft_noise("\"APEC 계기 미중러 정상회담 19일 개최…북한 논의 가능성\"")
    assert watcher.soft_noise("비트코인 9만달러 재탈환")
    assert not watcher.soft_noise("[속보] 비트코인 7만달러 무너졌다")

    groups = [
        ("markets", "[뉴욕증시] 젠슨 황 퇴진·유가 급등, 하락 마감", [
            "[속보] 유가에 젠슨 황까지 뉴욕증시 일제히 하락…나스닥 0.4%↓",
            "[속보] 뉴욕증시 혼조 마감…다우 +0.10%, S&P500 -0.40%, 나스닥 -0.91%",
        ]),
        ("crypto", "Bitcoin Price Breaks Below $72K as liquidations hit crypto", [
            "[속보] 비트코인 7만달러 무너졌다",
            "Bitcoin Slumps Below $70,000 as the selloff deepens",
            "[속보] KB캐피탈, 해킹에 개인정보 유출",
        ]),
        ("ai_tech", "[속보] 젠슨 황 엔비디아 CEO 전격 사임", [
            "[속보] 엔비디아, 임시 CEO에 콜레트 크레스 CFO 임명",
            "NVIDIA Announces CEO Transition",
            "젠슨 황 사임에 韓 AI 공급망 긴급 점검…GPU 확보 차질 없나",
        ]),
        ("politics", "[속보] 이 대통령 \"금융시장 불공정행위 엄정단속, 중수청에 별도 지시\"", [
            "이 대통령, 거래소 찾아 자본시장 불공정 단속을 다시 말했다",
        ]),
        ("markets", "美 연준, FOMC 7번으로 축소", [
            "연준, 기준금리 결정 FOMC를 7차례로 줄이기로",
        ]),
        ("markets", "구다이글로벌, 코스피 상장 예비심사 신청", [
            "구다이글로벌 상장예심 청구",
        ]),
        ("ai_tech", "美 당국 앨리스 황 '中 간첩' 결론 못 내", [
            "젠슨황 연인 앨리스 황, 中국가안전부 반도체팀 소속",
        ]),
        ("crypto", "\"당하고 또 당했다\" 코인원 수탁업체 해킹", [
            "코인원 외주업체 해킹으로 입출금 중단",
        ]),
        ("ai_tech", "[속보] 세무사 수석합격자 \"생성형 AI로 부정행위 했다\"", [
            "[속보] 세무사 수석, AI 부정행위 인정",
            "[속보] 청와대, AI 부정행위 대책회의",
        ]),
    ]
    tmp = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp, "watcher.db")
    watcher.CAND = os.path.join(tmp, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp, "b.log")
    watcher.RUN_LOG = os.path.join(tmp, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    n = 0
    for topic, lead, rest in groups:
        for _k in range(2):
            watcher.process(con, src(topic), [item(lead, url=f"https://ex.example/w-{n}", publisher=f"L{n}")], recent, stats)
            n += 1
        for title in rest:
            watcher.process(con, src(topic), [item(title, url=f"https://ex.example/w-{n}", publisher=f"R{n}")], recent, stats)
            n += 1
    titles = [t for (t,) in con.execute("SELECT title FROM items")]
    assert sum("뉴욕증시" in t or "나스닥 0.4%" in t for t in titles) == 1, titles
    assert sum("72K" in t or "7만달러" in t or "70,000" in t for t in titles) == 1, titles
    assert sum("KB캐피탈" in t for t in titles) == 1, titles
    assert sum("전격 사임" in t or "CEO Transition" in t or "임시 CEO" in t for t in titles) == 1, titles
    assert sum("공급망" in t for t in titles) == 1, titles
    assert sum("불공정" in t or "거래소" in t for t in titles) == 1, titles
    assert sum("FOMC" in t or "차례" in t for t in titles) == 1, titles
    assert sum("구다이" in t or "상장예심" in t for t in titles) == 1, titles
    assert sum("간첩" in t or "국가안전부" in t for t in titles) == 1, titles
    assert sum("코인원" in t for t in titles) == 1, titles
    assert sum("부정행위" in t for t in titles) == 1, titles

    con.close()

    # The same summit, a day and a half later and in English, does not start a new scout line.
    saved_now = watcher.now
    tmp2 = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp2, "watcher.db")
    watcher.CAND = os.path.join(tmp2, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp2, "b.log")
    watcher.RUN_LOG = os.path.join(tmp2, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    try:
        base = NOW
        watcher.now = lambda: base - timedelta(hours=40)
        first = "\"APEC 계기 미중러 정상회담 19일 개최…북한 논의 가능성\""
        watcher.process(con, src("politics"), [item(first, url="https://ex.example/apec-kr", publisher="KR")], recent, stats)
        watcher.now = lambda: base
        again = "Trump, Xi and Putin plan unprecedented joint meeting on APEC sidelines, White House and Kremlin say"
        watcher.process(con, src("politics"), [item(again, url="https://ex.example/apec-en", publisher="EN")], recent, stats)
        sc = con.execute("SELECT score, reason FROM items WHERE title=?", (again,)).fetchone()
        assert sc is not None and sc[0] <= 7.4, sc
        kept = con.execute("SELECT score, reason FROM items WHERE title LIKE '%19일 개최%'").fetchone()
        assert kept is not None and "reprint" not in kept[1], kept
    finally:
        watcher.now = saved_now
        con.close()


# 2026-11-20 designed the rules. 2026-11-21 confirms them.
NOV20_TRUE = [
    ("markets", "[속보]뉴욕증시, 앤트로픽 상장 기대에 상승 출발…나스닥 1.90%↑"),
    ("ai_tech", "[뉴욕증시-1보] 앤트로픽 상장은 매도 신호였나…2%대 급락 마감"),
    ("ai_tech", "[속보] 삼성전자 사업부장, 반도체 메모리 황상준·모바일경험 최원준"),
    ("ai_tech", "중국 반도체 막는다면서?…美, 엔비디아·AMD 칩 88만개 수출 승인"),
    ("crypto", "금감원, 'AI 해킹' 대비 가상자산 CISO 소집…\"철저한 대비 필요 시점 \""),
    ("politics", "[속보] 이 대통령 지지율 40%…민주 36%·국힘 28%[한국갤럽]"),
    ("markets", "[속보] ‘SM 주가조작’ 혐의 카카오 김범수 2심도 무죄"),
    ("ai_tech", "SK하이닉스, HBM 넘어 AI 시스템까지…차세대 메모리 기술 공개"),
    ("markets", "검은 금요일 맞은 亞증시…韓·日·대만, 일제히 4∼6%대 급락"),
    ("politics", "Trump administration moves to have lawsuit dismissed in challenge to Alaska's US Senate race"),
    ("politics", "[속보] 與, '조희대 대법원장 탄핵' 당론 채택"),
    ("politics", "\"수능 부정행위 일벌백계\"…李 대통령, 국가시험제도 전면 개편 지시"),
    ("politics", "[속보] 민주유공자법, 여당 주도로 국회 본회의 통과"),
    ("politics", "[속보] 이 대통령, 김종철 경찰청장 임명안 재가"),
    ("crypto", "Crypto Selloff Drags Bitcoin To Below US$62,000, Ethereum Near US$1,750"),
    ("ai_tech", "[속보] 앤트로픽 주가 111.5달러에 거래 시작"),
    ("crypto", "Binance hack laundering ramps up as $149 million in bitcoin mixed through coinjoins: Elliptic"),
    ("politics", "\"북한 김정은, 트럼프와의 만남에 가치 못 느껴\""),
    ("ai_tech", "美 반도체 우회 규제에…中 문샷AI, 엔비디아 첨단칩 2000억원 계약 취소"),
    ("markets", "[속보] 급락장에 코스피 이어 코스닥서도 매도 사이드카"),
]
NOV21_TRUE = [
    ("crypto", "Bitcoin Drops Below $59K, Wiping Out $1.5B In Crypto Bets: MSTR, BMNR, ASST Stocks Extend Losses"),
    ("markets", "AI 거품 공포에 뉴욕증시 급락…나스닥 5.28% 폭락"),
    ("ai_tech", "코인 해킹에 ‘AI 카드’ 꺼낸 홍콩…코인 지갑·은행 계좌 함께 추적"),
    ("ai_tech", "4년 만에 대중 무역흑자 돌아섰지만…반도체 빼면 적자 확대"),
    ("ai_tech", "\"반도체 호황에도 파급 미미…10억원당 취업유발 2.4명\""),
    ("markets", "대만, 증시 폭락에 공매도 규제 강화…23일부터 전일 종가 밑 매도 금지"),
    ("politics", "소득 없었던 첫 미중러 정상회담...트럼프·푸틴 \"역사 만들었다\" 자화자찬"),
    ("politics", "트럼프 “중간선거 패배에도 이란 공격 다시 결정할 것”…밴스 “대통령 지지가 내 임무\""),
    ("politics", "與 \"조희대 대법원장 탄핵안 12월 3일 발의 추진\""),
    ("politics", "[속보] 李대통령, 울산 AI데이터센터 찾아 “지방 중심 AI 투자로 균형 발전\""),
    ("politics", "李대통령, 12월 트럼프·1월 다카이치 만난다…실용외교 보폭 확장"),
]


def test_nov20_and_nov21_true_stories_stay():
    """2026-11-20 designed the rules. 2026-11-21 confirms them.

    Every labeled true story stays at 8. The same appointment, the same
    inspection, the same visit, and the same downward break are one row.
    A later print, a denunciation, and a next-day retelling stay under 8.
    """
    assert len(NOV20_TRUE) == 20
    assert len(NOV21_TRUE) == 11

    def scout(title, topic, cluster_n=4):
        got, kw = watcher.classify(title, topic)
        row = {"title": title, "source": "T", "topic": got, "published": watcher.now().isoformat()}
        return watcher.score_item(row, 2.0, kw, None, cluster_n)[0]

    for topic, title in NOV20_TRUE + NOV21_TRUE:
        assert not watcher.soft_noise(title), title
        assert not watcher.noise_title(title), title
        got, kw = watcher.classify(title, topic)
        assert watcher.passes_relevance(got, kw, title), (title, got, kw)
        assert scout(title, topic) >= 8, (title, scout(title, topic))

    rail = "[속보] 지하철 2호선 성수지선 양방향 운행중지…선로전환기 장애"
    assert not watcher.keyword_in_text("장애", rail)
    got, kw = watcher.classify(rail, "ai_tech")
    assert not watcher.passes_relevance(got, kw, rail)
    assert watcher.keyword_in_text("장애", "인천공항 네트워크 장애")

    assert watcher.soft_noise("Trump urges Congress to pass a new farm bill")
    assert not watcher.soft_noise("Trump taps UFC boss as press secretary, urges criminal probes into Democrats")
    assert watcher.soft_noise("Bitcoin falls 3.57% to $56,814")
    assert watcher.soft_noise("Bitcoin (BTC/USDT) Drops 1.02% in One Minute on Binance")
    assert watcher.soft_noise("Crypto Today: Bitcoin risks breaking below $61K as Ethereum corrects")
    assert not watcher.soft_noise("Bitcoin Drops Below $59K, Wiping Out $1.5B In Crypto Bets")
    assert watcher.soft_noise("국힘, 광화문 집회서 李대통령 규탄")
    assert not watcher.soft_noise("[속보] 국힘, 서울 도심서 장외집회…장동혁 \"李대통령 탄핵해야\"")
    assert watcher.soft_noise("양승조 수공 사장, 호남 반도체 클러스터 물 공급 현장 점검")
    assert not watcher.soft_noise("[속보] 이재명 대통령, 울산 SK 건설 현장 점검…AI 데이터센터")
    assert watcher.soft_noise("삼성증권, 자문사 CEO 포럼 개최")
    assert watcher.soft_noise("Anthropic employee claims general proof of the Riemann Hypothesis")
    assert not watcher.soft_noise("뉴욕증시, 혼조 출발… 급락했던 기술주 반등")

    groups = [
        ("ai_tech", "[속보] 삼성전자 사업부장, 반도체 메모리 황상준·모바일경험 최원준", [
            "[속보] 삼성전자 사장단 인사…전영현·노태문 '투톱' 체제 유지",
            "삼성전자, 반도체 사장 3명 발탁…전영현·노태문 미래사업 전념",
            "삼성전자 사장 승진 모두 반도체…기존 투톱에 성과·기술 방점",
        ]),
        ("crypto", "금감원, 'AI 해킹' 대비 가상자산 CISO 소집", [
            "금감원, 가상자산사업자 28곳 보안 점검 강화",
            "금감원, 가상자산사업자에 보안 강화 주문",
        ]),
        ("politics", "[속보] 李대통령, 울산 AI데이터센터 찾아 “지방 중심 AI 투자로 균형 발전”", [
            "이재명 대통령, 울산 SK AI 데이터센터 방문",
            "울산 AI데이터센터 찾은 이재명 대통령 [현장 화보]",
            "SK, 울산서 AI 데이터센터 15GW 구상 첫발…성패 가를 변수는",
        ]),
        ("crypto", "Crypto Selloff Drags Bitcoin To Below US$62,000", [
            "Bitcoin Drops Below $59K, Wiping Out $1.5B In Crypto Bets",
            "비트코인, 4개월만에 6만달러선 붕괴",
            "Bitcoin falls 3.57% to $56,814",
        ]),
    ]
    tmp = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp, "watcher.db")
    watcher.CAND = os.path.join(tmp, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp, "b.log")
    watcher.RUN_LOG = os.path.join(tmp, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    n = 0
    for topic, lead, rest in groups:
        watcher.process(con, src(topic), [item(lead, url=f"https://ex.example/n20-{n}", publisher=f"L{n}")], recent, stats)
        n += 1
        for title in rest:
            watcher.process(con, src(topic), [item(title, url=f"https://ex.example/n20-{n}", publisher=f"R{n}")], recent, stats)
            n += 1
    titles = [t for (t,) in con.execute("SELECT title FROM items")]
    assert sum("삼성전자" in t for t in titles) == 1, titles
    assert sum("금감원" in t and "가상자산" in t for t in titles) == 1, titles
    assert sum("데이터센터" in t or "데이터 센터" in t for t in titles) == 1, titles
    assert sum("62,000" in t or "59K" in t or "6만" in t or "3.57%" in t for t in titles) == 1, titles
    shown = con.execute("SELECT title FROM items WHERE title LIKE '%62,000%' OR title LIKE '%59K%'").fetchone()
    assert shown and "3.57%" not in shown[0]
    con.close()

    saved_now = watcher.now
    tmp2 = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp2, "watcher.db")
    watcher.CAND = os.path.join(tmp2, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp2, "b.log")
    watcher.RUN_LOG = os.path.join(tmp2, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    try:
        base = NOW
        watcher.now = lambda: base - timedelta(hours=30)
        first = "\"북한 김정은, 트럼프와의 만남에 가치 못 느껴\""
        watcher.process(con, src("politics"), [item(first, url="https://ex.example/nk-1", publisher="KR")], recent, stats)
        before = con.execute("SELECT score, reason FROM items WHERE title LIKE '%가치 못 느껴%'").fetchone()
        watcher.now = lambda: base
        again = "김정은, 트럼프 대화제의 외면하고 교육공장으로"
        watcher.process(con, src("politics"), [item(again, url="https://ex.example/nk-2", publisher="EN")], recent, stats)
        sc = con.execute("SELECT score, reason FROM items WHERE title=?", (again,)).fetchone()
        assert sc is not None and sc[0] <= 7.4, sc
        kept = con.execute("SELECT score, reason FROM items WHERE title LIKE '%가치 못 느껴%'").fetchone()
        assert kept == before and "reprint" not in kept[1], (before, kept)
    finally:
        watcher.now = saved_now
        con.close()


NOV26_TRUE = [
    ("ai_tech", "[속보] 엔비디아 이사회, 젠슨 황 CEO 복귀 결정"),
    ("markets", "[속보] 젠슨황 복귀에 코스피 6%대 급등 출발…코스닥도 3%대 상승"),
    ("politics", "[속보] 북한 항공기 추정 비행체 영공 침범…울릉군 지역에 위급 문자"),
    ("politics", "[속보] 군 \"북한 항공기 아닌 러 군용기 수대 동해 KADIZ 진입\""),
    ("markets", "[속보] 코스피, 6.16% 급락해 4697.51 마감…전날 급등분 반납"),
    ("markets", "[속보] 美, 한국 등 14개 경제주체에 ‘과잉생산 관세’ 예고"),
    ("markets", "[속보] 美 USTR \"한국, 일본, EU 등 관세 15% 상한 유지\""),
    ("markets", "[속보] 美 10월 PCE 물가 전년 대비 3.8%↑…예상치 부합"),
    ("politics", "[속보] 대법원, ‘한덕수 재판 위증 혐의’ 윤석열 전 대통령 무죄 확정"),
    ("politics", "[속보] 김정은, 핵시설 현지지도…\"전술핵 다영역 활용화 주목해야\""),
    ("markets", "[속보] 지속되는 한은의 ‘호미질’…기준금리 25bp 인상"),
    ("markets", "[속보] 황건일·이수형 금통위원, 기준금리 동결 소수의견"),
    ("crypto", "美 전략적 비트코인(BTC) 비축 법안, 하원 금융서비스위원회 통과"),
    ("ai_tech", "미 FCC, 스페이스X 우주 AI 데이터센터용 위성 최대 100만기 배치 승인"),
    ("crypto", "US seeks to recover $1.1B in crypto stolen in North Korea-linked Binance hack"),
    ("markets", "한국은행 집계 가계대출 금리 5% 돌파…주담대 14년만 최고치"),
]


def test_nov26_calendar_stays_under_scout_and_true_stories_stay():
    """2026-11-26. A campus, an MOU, or a contest must stay under 8 even when
    several outlets carry it. The rate decision, the return, and the breaks stay.
    """
    assert len(NOV26_TRUE) == 16

    def scout(title, topic, cluster_n=4):
        got, kw = watcher.classify(title, topic)
        row = {"title": title, "source": "T", "topic": got, "published": watcher.now().isoformat()}
        return watcher.score_item(row, 2.0, kw, None, cluster_n)[0]

    for topic, title in NOV26_TRUE:
        assert not watcher.soft_noise(title), title
        assert not watcher.noise_title(title), title
        got, kw = watcher.classify(title, topic)
        assert watcher.passes_relevance(got, kw, title), (title, got, kw)
        assert scout(title, topic) >= 8, (title, scout(title, topic))

    calendar = [
        "KT클라우드, 안산에 110MW 규모 AI 데이터센터 캠퍼스 조성",
        "인하대 인공지능융합연구센터-시냅스이미징, 반도체 장비 AI 기술개발 협약",
        "SK에코플랜트, '2026 콘테크 미트업 데이' 개최… AI 데이터센터 혁신기술 발굴",
        "삼성전자서비스, 기술경진·안전혁신대회 개최…AI 시대 서비스 역량 강화",
        "경북도, AI·반도체·로봇 등 인재 4만2000명 양성…첨단산업 인재 생태계 조성에 2360억원 투입",
        "[코스피·코스닥 전 거래일(23일) 주요공시]",
        "이재명 대통령, 서울 은평구 대림골목시장 방문",
        "아리바이오, '코스피 직상장' 나선다…AR1001 글로벌 상업화 도전",
        "국산 AI로 사이버보안 실력 겨룬다…내달 'AI 해킹방어 대회'",
        "카카오뱅크, 글로벌 프론티어 AI 기업 미스트랄과 ‘금융 특화 LLM’ 공동 개발",
        "BC카드, 스테이블코인 결제 기반 확보…상용화 채비",
        "중부발전, 용인 반도체클러스터 에너지 인프라 구축 본격화",
        "증시 급락에…소비자심리지수 7개월 만에 최저",
        "보령 웅천 AI 데이터센터, 사업부지 매매계약 체결",
    ]
    for title in calendar:
        assert watcher.soft_noise(title), title
        assert scout(title, "ai_tech", cluster_n=6) <= 7.4, (title, scout(title, "ai_tech", 6))

    assert not watcher.soft_noise("엔비디아 조사 본격화")
    assert not watcher.soft_noise("이재용, 日서 AI 반도체 승부처 점검…첨단 패키징 협력 강화")
    assert not watcher.soft_noise("[속보] 李대통령, 울산 AI데이터센터 찾아")

    groups = [
        ("crypto", "디지털자산기본법, 거래소 지분 20%·스테이블코인 은행 '과반 지분'", [
            "업비트·빗썸 대주주 지분 20% 제한 추진",
        ]),
        ("crypto", "가상자산거래소 해킹땐 최대 1000억대 과징금…무과실 배상도", [
            "거래소 해킹 배상 책임 무과실로 확대",
        ]),
        ("markets", "한국은행 집계 가계대출 금리 5% 돌파…주담대 14년만 최고치", [
            "주담대 금리 5% 넘어 14년 만에 최고",
        ]),
        ("markets", "[속보] 지속되는 한은의 ‘호미질’…기준금리 25bp 인상", [
            "[속보] 황건일·이수형 금통위원, 기준금리 동결 소수의견",
            "국고채 금리, 기준금리 인상에 일제히 상승",
        ]),
        ("ai_tech", "[속보] 엔비디아 이사회, 젠슨 황 CEO 복귀 결정", [
            "Nvidia reinstates Jensen Huang as CEO",
        ]),
        ("markets", "[속보] 젠슨황 복귀에 코스피 6%대 급등 출발…코스닥도 3%대 상승", [
            "[속보] 젠슨 황 컴백에 삼전닉스 나란히 급등…코스피 상승에 매수 사이드카도",
        ]),
        ("crypto", "[속보] 비트코인 6만3000달러 회복, 젠슨 황 복귀 소식도 전해져", []),
    ]
    tmp = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp, "watcher.db")
    watcher.CAND = os.path.join(tmp, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp, "b.log")
    watcher.RUN_LOG = os.path.join(tmp, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    n = 0
    for topic, lead, rest in groups:
        watcher.process(con, src(topic), [item(lead, url=f"https://ex.example/n26-{n}", publisher=f"L{n}")], recent, stats)
        n += 1
        for title in rest:
            watcher.process(con, src(topic), [item(title, url=f"https://ex.example/n26-{n}", publisher=f"R{n}")], recent, stats)
            n += 1
    titles = [t for (t,) in con.execute("SELECT title FROM items")]
    assert sum("지분" in t or "스테이블코인" in t for t in titles) == 1, titles
    assert sum("과징금" in t or "배상" in t for t in titles) == 1, titles
    assert sum("가계대출" in t or "주담대" in t for t in titles) == 1, titles
    assert sum("기준금리" in t for t in titles) == 1, titles
    assert sum("이사회" in t or "reinstates" in t for t in titles) == 1, titles
    assert sum("코스피" in t and "급등" in t for t in titles) == 1, titles
    assert sum("6만" in t for t in titles) == 1, titles
    con.close()


NOV28_TRUE = [
    ("politics", "이 대통령 \"자본시장대전환위원장에 전권…직접보고 지시\""),
    ("politics", "[속보] 이재명 대통령, 정부 메가프로젝트 동해 AIDC 착공식 참석"),
    ("markets", "[속보]뉴욕증시, 기술주 강세에 상승 마감…다우, 4년 만 최고 주간상승률"),
    ("ai_tech", "`젠슨 황 불륜상대` 연계 中 데이터센터서 엔비디아 AI칩 발견"),
    ("ai_tech", "오픈AI, 애플에 맞소송…AI 기기 시장 주도권 싸움에 삼성전자 수혜 기대"),
    ("crypto", "Binance Restores Crypto Withdrawals a Month After $6.3 Billion Breach as Bitcoin Slides to $59K"),
    ("markets", "[속보] ‘증시 폭락’에 투자자들 촛불 들었다…“정상화 대책 마련해야”"),
    ("ai_tech", "OpenAI Reveals they solved VP ≠ VNP before Anthropic"),
    ("crypto", "Institutional Bitcoin ETP Holdings Hit Record $29.8B as Saylor Sees a New Role for BTC"),
    ("ai_tech", "[속보] 필라델피아 반도체지수 7.8%↓…'젠슨황 복귀' 랠리 하루 만에 꺾여"),
    ("politics", "李대통령, 5·18 진압경찰 등 포상취소에 \"당연…역사교정 계속\""),
    ("markets", "[속보] 앤트로픽 6.54% 급락…상장 4거래일 만에 공모가 하회"),
    ("markets", "美 연은 3분의 2, 10월 회의서 금리 인상 지지"),
    ("markets", "한국은행 집계 가계대출 금리 5% 돌파…주담대 14년만 최고치"),
    ("markets", "[속보] 美, 한국 등 14개 경제주체에 ‘과잉생산 관세’ 예고"),
    ("crypto", "CFTC, 파생상품 거래소 준비금으로ㅈ암호화폐 인정…비트코인(BTC)·스테이블코인 포함"),
    ("politics", "Trump says pardon for Nvidia boss Huang ‘always an option’ after accusations of breaking export laws"),
]


def test_nov28_columns_and_visits_stay_under_scout():
    """2026-11-28. Explainers, visits, and holding notes stay under 8.

    A groundbreaking, a chip find, and a candle protest each stay one line.
    """
    assert len(NOV28_TRUE) == 17

    def scout(title, topic, cluster_n=4):
        got, kw = watcher.classify(title, topic)
        row = {"title": title, "source": "T", "topic": got, "published": watcher.now().isoformat()}
        return watcher.score_item(row, 2.0, kw, None, cluster_n)[0]

    for topic, title in NOV28_TRUE:
        assert not watcher.soft_noise(title), title
        assert not watcher.noise_title(title), title
        got, kw = watcher.classify(title, topic)
        assert watcher.passes_relevance(got, kw, title), (title, got, kw)
        assert scout(title, topic) >= 8, (title, scout(title, topic))

    noise = [
        "이재명 대통령, 판 직접 바꾼다.. 자본시장 개혁 전면전 돌입 > 뉴스",
        "이재명 대통령, 강릉 주문진시장 찾아 민생물가 점검",
        "[속보] KIST 강릉 분원 찾은 이재명 대통령...예산 반영 약속",
        "삼성전자 46조 온양 HBM 공장 착공에 TSMC 일감 늘어나는 이유…AI 칩 분업 구조",
        "Why Bitcoin's Dominance Over Crypto Could Finally Be Breaking: Helius CEO",
        "Behind Binance Hack, a Reckoning Over Who Controls Crypto",
        "Coinbase Behind Sharp Drop in Bitcoin Apparent Demand: The 680,000 BTC Detail",
        "Agent plagues may hack bitcoin, Situational Awareness Quarterly Letter writes",
        "Bitcoin Whales Accumulate $7.4 Billion in BTC, Breaking a Nine-Year Pattern",
        "MicroStrategy and Strive Hold 894,700 BTC, Defend Bitcoin as Savings Asset",
        "Russia's VTB Opens Bitcoin Trading After Crypto Test Rules",
        "정점식 \"李대통령, 임명이 최악…가장 뻔뻔\"",
        "선거 참패에도 관세 휘두르는 트럼프…여당서도 불만 고개",
        "부산변호사회 \"조작 기소 특검법·대법원장 탄핵 추진 유감\"",
        "비트코인(BTC), 5만9000달러 일시 반납",
        "Crypto Market Today, Nov. 27: Bitcoin Sits Near $59,000",
        "마지막 금리인상에 베팅?…외인, 금통위 앞두고 국채선물 대량 매수",
        "[속보] 코스피, 3.94% 내린 4,809.00 출발",
        "日증시, 젠슨 황 효과 하루 만에 증발…닛케이 2.78% 급락 마감(종합)",
        "張 \"대통령 탄핵하고 대법 지켜야\"…국힘 '曺 고향' 경주서 집회",
        "Bitcoin Liquidity Tightens and Hawkish Fed Bets Weigh on Crypto",
        "Trump has damaged bitcoin and crypto reputation, Dennis Porter says",
        "유럽 증시 상승, 자동차·명품주 강세…미국 PCE 및 연준 금리 인상 주목",
        "엔비디아 AI칩 임대료 약세 신호…\"가격 냉각 조짐\"",
        "[속보] 비트코인 58000달러선 근접, 리플(XRP)도 약세…美 10월 PCE 발표 이후 흐름 '촉각'",
        "\"면죄부를 왜 대통령이?\" 야당·언론 이어 공화당도 트럼프에 '반발' [자막뉴스]",
        "中, 로봇 두뇌까지 엔비디아 의존...자체 AI 반도체 개발 속도 낸다",
        "비트코인(BTC), 투자 심리 붕괴에 AI 해킹까지...다음 서사는 '토큰화'",
        "이재명 대통령, 강릉시 연곡면 지하수저류댐 공사 현장 방문",
        "연구원들과 기념 촬영하는 이재명 대통령",
        "천연물 바이오 연구소 찾은 이재명 대통령",
        "정점식, 대통령 특검 임명 회피 가능성 제기하며 \"비겁하게 행동 말라\"",
        "[위클리 재테크 레터] 코스닥 8% 급등 뒤에도 안심 못 한다…증안펀드·빚투·대출금리 점검",
    ]
    for title in noise:
        assert watcher.soft_noise(title), title
        assert scout(title, "markets", cluster_n=6) <= 7.4, (title, scout(title, "markets", 6))

    groups = [
        ("politics", "[속보] 이재명 대통령, 정부 메가프로젝트 동해 AIDC 착공식 참석", [
            "아시아 최대 규모 동해 GS AI데이터센터 첫 삽…최대 120조원",
        ]),
        ("ai_tech", "`젠슨 황 불륜상대` 연계 中 데이터센터서 엔비디아 AI칩 발견", [
            "엔비디아 최첨단 AI칩, 中데이터센터에 설치…앨리스 황과 연결고리도",
        ]),
        ("markets", "[속보] ‘증시 폭락’에 투자자들 촛불 들었다…“정상화 대책 마련해야”", [
            "'반토막 코스피'에 개미들 촛불 들었다",
        ]),
        ("markets", "한국은행 집계 가계대출 금리 5% 돌파…주담대 14년만 최고치", [
            "가계대출 금리 3년 만에 5% 넘어…주택대출 금리는 약 15년 만에 최고",
        ]),
        ("markets", "[속보] 코스피, 6%대 급락 4,697…전날 급등분 모두 반납", [
            "'롤러코스피' 6%대 급락 4,697 마감…전날 급등분 모두 반납",
        ]),
        ("crypto", "비트코인(BTC), 투자 심리 붕괴에 AI 해킹까지...다음 서사는 '토큰화'", [
            "Binance Restores Crypto Withdrawals a Month After $6.3 Billion Breach as Bitcoin Slides to $59K",
        ]),
        ("ai_tech", "`젠슨 황 불륜상대` 연계 中 데이터센터서 엔비디아 AI칩 발견", [
            "엔비디아 AI 칩 중국 반입 확인…앨리스 황 연계 시설",
        ]),
        ("ai_tech", "오픈AI, 애플에 맞소송…AI 기기 시장 주도권 싸움에 삼성전자 수혜 기대", [
            "오픈AI, 애플 상대 기밀탈취 반소…\"호텔 캘리포니아 같은 회사\"",
        ]),
    ]
    tmp = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp, "watcher.db")
    watcher.CAND = os.path.join(tmp, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp, "b.log")
    watcher.RUN_LOG = os.path.join(tmp, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    n = 0
    for topic, lead, rest in groups:
        watcher.process(con, src(topic), [item(lead, url=f"https://ex.example/n28-{n}", publisher=f"L{n}")], recent, stats)
        n += 1
        for title in rest:
            watcher.process(con, src(topic), [item(title, url=f"https://ex.example/n28-{n}", publisher=f"R{n}")], recent, stats)
            n += 1
    titles = [t for (t,) in con.execute("SELECT title FROM items")]
    assert sum("착공" in t or "첫 삽" in t for t in titles) == 1, titles
    assert sum(("데이터센터" in t and ("발견" in t or "설치" in t)) or "반입" in t for t in titles) == 1, titles
    assert sum("맞소송" in t or "반소" in t for t in titles) == 1, titles
    assert sum("촛불" in t for t in titles) == 1, titles
    assert sum("가계대출" in t or "주담대" in t for t in titles) == 1, titles
    assert sum("4,697" in t or "4697" in t for t in titles) == 1, titles
    scored = list(con.execute("SELECT title, score FROM items"))
    restores = [(t, s) for t, s in scored if "Restores" in t]
    assert len(restores) == 1, scored
    assert all(s <= 7.4 for t, s in scored if "다음 서사" in t)
    con.close()


DEC6_TRUE = [
    ("markets", "[속보] 美 11월 고용 6000명 줄었다…'예상치 크게 하회'"),
    ("crypto", "[속보] 비트코인 5만달러 깨졌다…2년 4개월만에 처음"),
    ("politics", "Trump names Mike Waltz as White House press secretary"),
    ("markets", "뉴욕증시, 엔비디아·오픈AI 격악재에 하락‥나스닥 2.37% ↓"),
    ("markets", "[속보]뉴욕증시 혼조 마감…S&P500·나스닥 ↓"),
    ("markets", "[속보] 코스피 5500선 약 1개월 만 탈환"),
    ("politics", "[속보] 김정은, 中텐진서 귀국길 오른듯…첫 국빈방중 마무리"),
    ("markets", "트럼프 \"연준, 잘못된 사고방식 바꿔야…금리 올려선 안 돼\""),
    ("politics", "美 트럼프 대통령 북미 정상회담 의지…\"김정은과 조만간 만날 것\""),
    ("politics", "Trump Defends Huang After Brutal Senate Hearing"),
    ("crypto", "\"中 연계 해커들, AI 활용해 美 CIA·FBI 등 잇따라 해킹\""),
    ("crypto", "Trump Media Reveals Terms Of $450 Million In Bitcoin-Backed Loans"),
    ("politics", "US Senate unanimously passes Epstein Files Transparency Act II now headed to Trump"),
    ("ai_tech", "Tim Scott spurs Commerce’s Lutnick to testify in NVIDIA probe, breaking with Trump White House"),
    ("ai_tech", "기업 기밀 외부반출 없이 '클로드' 쓴다…AWS·앤트로픽 협력"),
    ("ai_tech", "엔비디아 주춤한 사이 메타, 구글 AI칩 도입 추진…5년 장기계약"),
    ("crypto", "코인 환치기 통로 막는다…가상자산 해외이전, 오늘부터 당국 감시"),
]


def test_dec6_same_tape_and_columns_stay_under_scout():
    """2026-12-03 and 12-05. A later print of the same move is one line.

    An explainer, a mixed open, and a stop on a state visit stay under 8.
    The level break, the close, and the departure stay.
    """
    assert len(DEC6_TRUE) == 17

    def scout(title, topic, cluster_n=4):
        got, kw = watcher.classify(title, topic)
        row = {"title": title, "source": "T", "topic": got, "published": watcher.now().isoformat()}
        return watcher.score_item(row, 2.0, kw, None, cluster_n)[0]

    for topic, title in DEC6_TRUE:
        assert not watcher.soft_noise(title), title
        assert not watcher.noise_title(title), title
        got, kw = watcher.classify(title, topic)
        assert watcher.passes_relevance(got, kw, title), (title, got, kw)
        assert scout(title, topic) >= 8, (title, scout(title, topic))

    noise = [
        "Why a cybersecurity scare sent bitcoin and other cryptocurrencies down sharply",
        "Bitcoin Is Down More Than 50% From Its High. History Says It's Clear What Comes Next.",
        "Bitcoin Has Lost 62% of Its Value. Warren Buffett's $25 Offer Looks Smarter Than Ever.",
        "BTC or Buffett’s Berkshire? What $1,000 at the Bitcoin ETF Debut Is Worth Now",
        "What BlackRock's Report Says About the Latest Crypto Slide",
        "MSTR Stock: Bitcoin Crash Jolts Strategy Out Of Digital Credit Fantasy",
        "Crypto Reverses - zkDragon Calls Anthropic's Paper a Nothing Burger",
        "Dec. 2: Congressional Republicans Are Breaking With Trump | Tablet — The Scroll",
        "Bitcoin (BTC) Supply at a Loss Reaches 55%, Returning to a Zone Seen Around Previous Crypto Market Bottoms",
        "오늘의 암호화폐: 양자컴퓨팅 우려 지속에 비트코인·이더리움·XRP 낙폭 확대",
        "비트코인·이더리움·XRP·도지코인, 금리인상 전망 강화 속 하락···\"BTC 급등 가능성 낮다\"",
        "[율곡로] 오마하 현인이 저세상에서 K-증시를 바라본다면",
        "\"11월 주가하락, AI성장 구조적 붕괴아냐…금리·유동성에 주목해야\"",
        "뉴욕증시, 오픈AI 매출 우려·비농업 고용 소화하며 혼조 출발",
        "[속보] 뉴욕증시 혼조…다우 상승에도 엔비디아 부진에 나스닥 0.45%↓",
        "Binance’s He Yi says Bitcoin, Ethereum face no immediate quantum threat amid $100B crypto crash",
        "[속보]북한 \"김정은, 어제 시진핑과 오찬…중앙당교 방문후 텐진행\"",
        "[속보] 북한 \"김정은, 톈진서 도시계획전람관·고문화거리 등 방문\"",
    ]
    for title in noise:
        assert watcher.soft_noise(title), title
        assert scout(title, "markets", cluster_n=6) <= 7.4, (title, scout(title, "markets", 6))

    groups = [
        ("crypto", "[속보] 비트코인 5만달러 깨졌다…2년 4개월만에 처음", [
            "[속보] 비트코인 4만1000달러선으로 급락",
            "Bitcoin down 13.8% at $41,399",
            "[속보]비트코인 4만2000달러선까지 밀려…거래량 6배 급증",
        ]),
        ("markets", "[속보] 코스피 5500선 약 1개월 만 탈환", [
            "코스피, 美 반도체 약세에도 5390선 상승",
            "코스피, 外人·기관 매수에 5500선 회복",
        ]),
        ("politics", "Trump names Mike Waltz as White House press secretary", [
            "Trump says he's naming Mike Waltz as new White House press secretary - ABC News",
        ]),
        ("politics", "US Senate unanimously passes Epstein Files Transparency Act II now headed to Trump", [
            "Senate passes bill on access to Epstein files, but Trump’s signature is uncertain",
        ]),
        ("ai_tech", "오픈AI 비서 닷츠로 올리브영·무신사 등 아이 쇼핑 가능…8곳 연동", [
            "G마켓, 챗GPT 기반 닷츠 지원…승인된 외부 AI에 쇼핑 허용",
        ]),
        ("politics", "[속보] 김정은, 中텐진서 귀국길 오른듯…첫 국빈방중 마무리", [
            "[속보]북한 \"김정은, 어제 시진핑과 오찬…중앙당교 방문후 텐진행\"",
            "[속보] 북한 \"김정은, 톈진서 도시계획전람관·고문화거리 등 방문\"",
        ]),
    ]
    tmp = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp, "watcher.db")
    watcher.CAND = os.path.join(tmp, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp, "b.log")
    watcher.RUN_LOG = os.path.join(tmp, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    n = 0
    for topic, lead, rest in groups:
        watcher.process(con, src(topic), [item(lead, url=f"https://ex.example/d6-{n}", publisher=f"L{n}")], recent, stats)
        n += 1
        for title in rest:
            watcher.process(con, src(topic), [item(title, url=f"https://ex.example/d6-{n}", publisher=f"R{n}")], recent, stats)
            n += 1
    titles = [t for (t,) in con.execute("SELECT title FROM items")]
    assert sum("깨졌다" in t for t in titles) == 1, titles
    assert sum("4만" in t or "13.8%" in t or "밀려" in t for t in titles) == 0, titles
    assert sum("탈환" in t for t in titles) == 1, titles
    assert sum("5390" in t or "5500선 회복" in t for t in titles) == 0, titles
    assert sum("names Mike Waltz" in t for t in titles) == 1, titles
    assert sum("says he's naming" in t for t in titles) == 0, titles
    assert sum("Epstein" in t or "epstein" in t.lower() for t in titles) == 1, titles
    assert sum("닷츠" in t for t in titles) == 1, titles
    assert sum("귀국" in t for t in titles) == 1, titles
    assert sum("오찬" in t or "전람관" in t for t in titles) == 0, titles
    con.close()

    # The follow-up can arrive first. The break, the reclaim, and the departure still win.
    tmp = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp, "watcher.db")
    watcher.CAND = os.path.join(tmp, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp, "b.log")
    watcher.RUN_LOG = os.path.join(tmp, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    early = [
        ("crypto", "[속보] 비트코인 4만1000달러선으로 급락", "[속보] 비트코인 5만달러 깨졌다…2년 4개월만에 처음"),
        ("markets", "코스피, 5390선 상승", "[속보] 코스피 5500선 약 1개월 만 탈환"),
        ("politics", "[속보]북한 \"김정은, 어제 시진핑과 오찬…중앙당교 방문후 텐진행\"",
         "[속보] 김정은, 中텐진서 귀국길 오른듯…첫 국빈방중 마무리"),
    ]
    n = 0
    for topic, first, second in early:
        watcher.process(con, src(topic), [item(first, url=f"https://ex.example/e-{n}", publisher=f"A{n}")], recent, stats)
        n += 1
        watcher.process(con, src(topic), [item(second, url=f"https://ex.example/e-{n}", publisher=f"B{n}")], recent, stats)
        n += 1
    titles = [t for (t,) in con.execute("SELECT title FROM items")]
    assert any("깨졌다" in t for t in titles), titles
    assert any("탈환" in t for t in titles), titles
    assert any("귀국" in t for t in titles), titles
    banquet = [t for t in titles if "오찬" in t]
    for title in banquet:
        assert watcher.soft_noise(title), title
    con.close()

    # A stock drop that also names the coin does not become the coin's headline.
    tmp = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp, "watcher.db")
    watcher.CAND = os.path.join(tmp, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp, "b.log")
    watcher.RUN_LOG = os.path.join(tmp, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    stock = "[속보]엔비디아·오픈AI 악재에 나스닥 2.4%↓…비트코인 5만달러 붕괴"
    coin = "[속보] 비트코인 4만5000달러 붕괴"
    watcher.process(con, src("crypto"), [item(stock, url="https://ex.example/stk")], recent, stats)
    watcher.process(con, src("crypto"), [item(coin, url="https://ex.example/coin")], recent, stats)
    titles = [t for (t,) in con.execute("SELECT title FROM items")]
    assert any("4만5000" in t for t in titles), titles
    assert not any("나스닥" in t for t in titles), titles
    nasdaq = "美 증시, 오픈AI 매출 부진·엔비디아 공시 지연에 급락 … 나스닥 2.4% 하락"
    assert not watcher.soft_noise(nasdaq), nasdaq
    con.close()


DEC13_TRUE = [
    ("ai_tech", "[속보] 12월 1~10일 수출 377억달러… 반도체 244% 급증"),
    ("politics", "[속보] 천대엽 대법원장 권한대행 오늘 오전 긴급 대법관회의 소집"),
    ("markets", "아시아 증시 '검은 금요일'…韓·日·대만 동반 급락"),
    ("politics", "이재명 대통령 지지율 35%…취임 후 최저치 기록"),
    ("ai_tech", "국가AI전략위, AI발 암호 위협에 양자보안 전략 긴급점검"),
    ("ai_tech", "美상무부, 양자 컴퓨팅·반도체 일부 기술에 수출허가 적용"),
    ("crypto", "업비트·바이낸스·코인베이스는 왜 비트코인 옮기나…양자컴퓨터 공포에 거래소 비상"),
    ("politics", "Senate passes House bill to avoid government shutdown, sending it to Trump"),
    ("crypto", "Bitcoin falls below $47,000 after Fed rate hike as SEC proposes crypto custody rules"),
]


def test_dec13_followup_drops_breaking_bonus():
    """A later bulletin of the same subject does not keep the breaking bonus.

    Hanja surnames, 美 증시 and 뉴욕증시, and a quoted briefing are the same
    matter. A different subject the same day still scores as its own story.
    """
    court = "[속보] 헌재, 오늘 오후 3시 조희대 탄핵심판 첫 브리핑"
    court_later = [
        '[속보] 헌재 "曺탄핵심판 사건 접수와 동시에 검토 착수"',
        '[속보] 헌재 "曺탄핵 심리기간 내년 6월8일까지…강제성은 없어"',
        '[속보] 헌재 "조희대 탄핵심판 사건, 신속·공정하게 심리 진행"',
        '[속보] 헌재 "조희대 탄핵심판 14일 재판관회의…전담연구팀 구성 논의"',
        '[속보] 헌재 "조희대 탄핵심판, 주심·재판장 비공개 배당"',
    ]
    ny = "[속보] 뉴욕증시, 고물가·긴축 우려에 일제히 약 3% 급락"
    ny_later = [
        "“연준 금리정책 미쳤다” 트럼프 격앙…AI 투자 불안에 뉴욕증시 2%대 급락",
        "'근원 CPI+AI 자금난' 더블악재 美 증시 강타 … 나스닥 3.03%, 반도체 지수 4.69% 급락",
    ]
    move = "청와대 관저 입주한 이재명 대통령, 주민센터 찾아 전입신고"
    move_later = '李대통령, 청운효자동 전입신고…"이재명 주민도 잘 부탁한다"'

    def scout(title, topic, cluster_n=4, followup=False):
        got, kw = watcher.classify(title, topic)
        row = {"title": title, "source": "T", "topic": got, "published": watcher.now().isoformat()}
        return watcher.score_item(row, 2.0, kw, None, cluster_n, followup=followup)

    for title in court_later:
        assert watcher._same_followup(court, title), title
        sc, reason, _age = scout(title, "politics", followup=True)
        assert sc <= 7.4 and "breakingkw" not in reason, (title, sc, reason)
    first, reason, _age = scout(court, "politics", followup=False)
    assert first >= 8 and "breakingkw" in reason, (first, reason)

    for topic, title in DEC13_TRUE:
        assert not watcher.soft_noise(title), title
        got, kw = watcher.classify(title, topic)
        assert watcher.passes_relevance(got, kw, title), (title, got, kw)
        assert scout(title, topic)[0] >= 8, (title, scout(title, topic))
        assert not watcher._same_followup(court, title), title
        assert not watcher._same_followup(ny, title), title
        assert not watcher._same_followup(move, title), title

    tmp = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp, "watcher.db")
    watcher.CAND = os.path.join(tmp, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp, "b.log")
    watcher.RUN_LOG = os.path.join(tmp, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    groups = [
        ("politics", court, court_later),
        ("markets", ny, ny_later),
        ("politics", move, [move_later]),
    ]
    n = 0
    for topic, lead, rest in groups:
        watcher.process(con, src(topic), [item(lead, url=f"https://ex.example/d13-{n}", publisher=f"L{n}")], recent, stats)
        n += 1
        for title in rest:
            watcher.process(con, src(topic), [item(title, url=f"https://ex.example/d13-{n}", publisher=f"R{n}")], recent, stats)
            n += 1
    quote = '[속보] 천대엽 대법원장 권한대행 "권한범위 논의 거쳐 정하겠다"'
    watcher.process(con, src("politics"), [item(quote, url=f"https://ex.example/d13-{n}", publisher="Q")], recent, stats)
    n += 1
    for topic, title in DEC13_TRUE:
        watcher.process(con, src(topic), [item(title, url=f"https://ex.example/d13-{n}", publisher=f"T{n}")], recent, stats)
        n += 1
    titles = [t for (t,) in con.execute("SELECT title FROM items")]
    assert sum("첫 브리핑" in t for t in titles) == 1, titles
    assert sum("曺" in t or "심리기간" in t or "비공개 배당" in t for t in titles) == 0, titles
    assert sum("약 3%" in t for t in titles) == 1, titles
    assert sum("2%대" in t or "3.03%" in t for t in titles) == 0, titles
    assert sum("청와대 관저" in t for t in titles) == 1, titles
    assert sum("청운효자동" in t for t in titles) == 0, titles
    for _topic, title in DEC13_TRUE:
        assert any(title in t or t in title for t in titles), (title, titles)
    court_row = con.execute("SELECT score, reason FROM items WHERE title LIKE '%첫 브리핑%'").fetchone()
    assert court_row[0] >= 8 and "breakingkw" in court_row[1], court_row
    seminar = "AI의 암호체계 위협에…AI전략위 긴급 세미나 열고 PQC정책 검토"
    check = "국가AI전략위, AI발 암호 위협에 양자보안 전략 긴급점검"
    meeting = "[속보] 천대엽 대법원장 권한대행 오늘 오전 긴급 대법관회의 소집"
    quote = '[속보] 천대엽 대법원장 권한대행 "권한범위 논의 거쳐 정하겠다"'
    assert not watcher._same_followup(check, seminar)
    assert watcher.soft_noise(quote) and not watcher.soft_noise(meeting)
    assert not (watcher._same_followup(meeting, quote) and not watcher.soft_noise(quote))
    assert scout(check, "ai_tech")[0] >= 8
    assert scout(meeting, "politics")[0] >= 8
    meet = con.execute("SELECT score, reason FROM items WHERE title LIKE '%대법관회의%'").fetchone()
    assert meet and "followcap" not in meet[1] and "breakingkw" in meet[1], meet
    con.close()


def test_dec27_repeat_briefing_and_itinerary_stay_under_scout():
    """A second report of the same matter stays under 8. The first bulletin stays.

    The same side speaking twice, the same group marching again, and the same
    coin crossing the same level are repeats. An airport return and a meeting
    being gaveled in are the itinerary. A departure, a summons, and a different
    level stay.
    """
    march = "[속보] 총학 공동행동 “탄핵 반대…국회로 행진”"
    march_again = "[속보] 공동행동 “탄핵은 자해행위…국회 행진”"
    side = "[속보] 재단측, 대법원 재제청 관련 문서요청"
    side_again = "[속보] 재단 측, 탄핵심판 입증계획 제출"
    other_side = "[속보] 국회 측, 탄핵심판에 증인 신청"
    level = "[속보] 비트코인 4만9000달러 돌파"
    level_again = "[속보] 비트코인 4만9000달러 재돌파"
    other_level = "[속보] 비트코인 5만달러 돌파"
    street = "학생들, 탄핵 반대 행진…국회 앞 집결"
    street_break = "[속보] 학생 400여명 국회 앞 행진…탄핵 반대"
    street_later = "[속보] 국회 앞 모인 학생들, 당사로 행진 시작…탄핵 기각"
    tape = "외국인 팔자 행진에 코스피 보유 비중 최저"

    def scout(title, topic, cluster_n=4, followup=False):
        got, kw = watcher.classify(title, topic)
        row = {"title": title, "source": "T", "topic": got, "published": watcher.now().isoformat()}
        return watcher.score_item(row, 2.0, kw, None, cluster_n, followup=followup)

    assert watcher._same_followup(march, march_again)
    assert watcher._same_followup(side, side_again)
    assert not watcher._same_followup(side, other_side)
    assert watcher._same_level_cross(level, level_again)
    assert not watcher._same_level_cross(level, other_level)
    assert watcher._same_march(street_break, street_later)
    assert not watcher._same_march(street_later, tape)
    assert watcher._later_bulletin(march_again, march)
    assert not watcher._later_bulletin(street_break, street)

    for title, topic in (
        (march, "politics"), (side, "politics"), (level, "crypto"),
        (street_break, "politics"), (other_level, "crypto"),
        ("[속보] 김정은, 中텐진서 귀국길 오른듯…첫 국빈방중 마무리", "politics"),
        ("[속보] 대법원장 권한대행 오늘 오전 긴급 대법관회의 소집", "politics"),
    ):
        assert not watcher.soft_noise(title), title
        assert scout(title, topic)[0] >= 8, (title, scout(title, topic))

    for title in (
        "[속보] 대통령, 서울공항 도착…정상회담 마치고 귀국",
        "[속보] 법관대표회의 임시회의 개의…입장 논의",
        "[속보] 지법 전체판사회의 개의…대응 논의",
    ):
        assert watcher.soft_noise(title), title
        assert scout(title, "politics")[0] <= 7.4, title

    for title, topic in ((march_again, "politics"), (side_again, "politics"), (level_again, "crypto")):
        sc, reason, _age = scout(title, topic, followup=True)
        assert sc <= 7.4 and "breakingkw" not in reason, (title, sc, reason)

    tmp = tempfile.mkdtemp()
    watcher.DB_PATH = os.path.join(tmp, "watcher.db")
    watcher.CAND = os.path.join(tmp, "c.jsonl")
    watcher.BREAK_LOG = os.path.join(tmp, "b.log")
    watcher.RUN_LOG = os.path.join(tmp, "r.log")
    con = watcher.db()
    recent, stats = [], {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    pol = src("politics", name="GoogleNews-KR-Politics")
    cry = src("crypto", name="GoogleNews-KR-Crypto")
    watcher.process(con, pol, [item(street, url="https://ex.example/m0", publisher="M0", hours_ago=0.2)], recent, stats)
    watcher.process(con, pol, [item(street_break, url="https://ex.example/m1", publisher="M1", hours_ago=0.2)], recent, stats)
    kept = con.execute("SELECT title, score, reason FROM items WHERE title LIKE '%400여명%'").fetchone()
    assert kept and kept[1] >= 8 and "followcap" not in kept[2], kept

    watcher.process(con, pol, [item(side, url="https://ex.example/s0", publisher="S0", hours_ago=0.2)], recent, stats)
    watcher.process(con, pol, [item(side_again, url="https://ex.example/s1", publisher="S1", hours_ago=0.2)], recent, stats)
    side_rows = list(con.execute("SELECT title, score, reason FROM items WHERE title LIKE '%재단%'"))
    assert any(score >= 8 and "문서요청" in title for title, score, _reason in side_rows), side_rows
    assert all(score < 8 for title, score, _reason in side_rows if "입증계획" in title), side_rows

    watcher.process(con, cry, [item(level, url="https://ex.example/b0", publisher="B0", hours_ago=0.2)], recent, stats)
    first_level = con.execute("SELECT id, score FROM items WHERE title LIKE '%4만9000%'").fetchone()
    assert first_level and first_level[1] >= 8, first_level
    aged = (watcher.now() - timedelta(hours=40)).isoformat()
    con.execute("UPDATE items SET first_seen=? WHERE id=?", (aged, first_level[0]))
    for i, rec in enumerate(recent):
        if rec[0] == first_level[0]:
            recent[i] = (*rec[:3], rec[3] - timedelta(hours=40), *rec[4:])
    watcher.process(con, cry, [item(level_again, url="https://ex.example/b1", publisher="B1", hours_ago=0.2)], recent, stats)
    again = con.execute("SELECT score, reason FROM items WHERE title LIKE '%재돌파%'").fetchone()
    assert again and again[0] <= 7.4, again
    con.close()


if __name__ == "__main__":
    test_hangul_false_friends()
    test_relevance_gates()
    test_paraphrase_dedup()
    test_compensation_is_not_the_hack()
    test_reactions_stay_separate()
    test_score_suppression()
    test_opinion_noise_and_foreign_politics()
    test_session_and_print_cluster_without_merging_directions()
    test_generic_similarity_keeps_distinct_events()
    test_reprint_outside_24h_window()
    test_labeled_day_holdout()
    test_nov2_holdout_keeps_true_stories()
    test_tapes_cluster_and_reactions_stay_under_scout()
    test_nov7_true_stories_stay_and_reactions_drop()
    test_nov8_squabbles_capped_and_same_act_clusters()
    test_nov9_true_stories_stay_and_same_act_is_one_line()
    test_nov13_and_nov15_true_stories_stay()
    test_nov20_and_nov21_true_stories_stay()
    test_nov26_calendar_stays_under_scout_and_true_stories_stay()
    test_nov28_columns_and_visits_stay_under_scout()
    test_dec6_same_tape_and_columns_stay_under_scout()
    test_dec13_followup_drops_breaking_bonus()
    test_dec27_repeat_briefing_and_itinerary_stay_under_scout()
    print("ok")
