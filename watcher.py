#!/usr/bin/env python3
"""Token-free news watcher: polls RSS/JSON sources, dedupes, scores with rules.
No LLM calls. No outbound messages unless WEBHOOK_URL is set (it is not)."""
import gzip, json, os, re, sqlite3, sys, time, fcntl, traceback, html
import urllib.request, urllib.parse, urllib.error
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
DB_PATH = os.path.join(DATA, "watcher.db")
CAND = os.path.join(DATA, "candidates.jsonl")
BREAK_LOG = os.environ.get("BREAK_LOG") or os.path.join(DATA, "breaking.log")
RUN_LOG = os.path.join(DATA, "run.log")
KST = timezone(timedelta(hours=9))
CFG = json.load(open(os.path.join(BASE, "config.json"), encoding="utf-8"))


def now():
    return datetime.now(timezone.utc)


def log(msg):
    line = f"{datetime.now(KST).strftime('%Y-%m-%d %H:%M:%S KST')} {msg}"
    print(line, flush=True)
    with open(RUN_LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


# ---------------------------------------------------------------- HTTP
def fetch(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": CFG["user_agent"], "Accept-Encoding": "gzip",
        "Accept": "application/rss+xml, application/xml, application/json, text/xml, */*"})
    with urllib.request.urlopen(req, timeout=CFG["request_timeout_sec"]) as r:
        body = r.read(5_000_000)
        if r.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        return body


# ---------------------------------------------------------------- text utils
HANGUL = re.compile(r"[\uac00-\ud7a3]")
TRACK_PARAMS = re.compile(r"^(utm_|fbclid|gclid|ref$|ref_|cmpid|ocid|mod$|source$|from$|rss)", re.I)


def norm_url(u):
    try:
        p = urllib.parse.urlsplit(u.strip())
        q = [(k, v) for k, v in urllib.parse.parse_qsl(p.query) if not TRACK_PARAMS.match(k)]
        host = p.netloc.lower().removeprefix("www.").removeprefix("m.")
        path = p.path.rstrip("/")
        return urllib.parse.urlunsplit(("https", host, path, urllib.parse.urlencode(sorted(q)), ""))
    except Exception:
        return u.strip()


def clean_title(t):
    t = html.unescape(re.sub(r"<[^>]+>", "", t or "")).strip()
    return re.sub(r"\s+", " ", t)


STOP = set("the a an of to in on for and or is are was with by at from as its it that this be after over new says said".split())


def title_tokens(title):
    t = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", title.lower())
    t = re.sub(r"[^\w\s]", " ", t)
    if len(HANGUL.findall(t)) >= 4:  # Korean: character bigrams (robust to particles)
        s = re.sub(r"\s+", "", t)
        return "ko", {s[i:i + 2] for i in range(len(s) - 1)}
    return "en", {w for w in t.split() if len(w) > 1 and w not in STOP}


def jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


_kw_cache = {}
# Longest first so "에서" is not left behind after a shorter particle.
_PARTICLES = ("으로부터", "에서부터", "이라고", "이라는", "까지", "부터", "으로", "에서", "에게", "한테",
              "이라", "라는", "은", "는", "이", "가", "을", "를", "의", "에", "와", "과", "도", "만", "로", "께", "랑")
# 2-char keywords may continue a compound ("국회의원", "한미일") but not a different word.
_PREFIX_BLOCK = {"유가": ("족", "증권"), "장애": ("인",), "상장": ("학",), "금리": ("단",)}
_NOISE_RE = [re.compile(p, re.I) for p in CFG.get("filters", {}).get("noise_patterns", [])]


def kw_regex(kw):
    if kw not in _kw_cache:
        if HANGUL.search(kw) or not re.match(r"^[\w&\- .]+$", kw):
            _kw_cache[kw] = re.compile(re.escape(kw))
        else:
            flags = 0 if (kw.isupper() and len(kw) <= 5) else re.I
            _kw_cache[kw] = re.compile(r"(?<![A-Za-z0-9])" + re.escape(kw) + r"(?![A-Za-z0-9])", flags)
    return _kw_cache[kw]


# "이유가" ends with the letters 유가 but is not oil. "고유가"/"국제유가" are.
_SUFFIX_PRE_BLOCK = {"유가": {"이"}}


def _strip_hangul_edges(token):
    return re.sub(r"^[^\uac00-\ud7a3]+|[^\uac00-\ud7a3]+$", "", token)


def _prefix_ok(kw, pre):
    if not pre or len(kw) >= 3:
        return True
    return pre not in _SUFFIX_PRE_BLOCK.get(kw, ())


def _rest_ok(kw, rest):
    if rest == "":
        return True
    stripped = rest
    changed = True
    while changed and stripped:
        changed = False
        for p in _PARTICLES:
            if stripped == p or (stripped.endswith(p) and len(stripped) > len(p)):
                stripped = stripped[:-len(p)]
                changed = True
                break
    if stripped == "":
        return True
    if len(kw) >= 3:
        return True
    return len(stripped) <= 2 and not stripped.startswith(_PREFIX_BLOCK.get(kw, ()))


def _match_hangul_token(kw, token):
    if not token:
        return False
    if token == kw:
        return True
    if token.endswith(kw) and _prefix_ok(kw, token[:-len(kw)]):
        return True
    for p in _PARTICLES:  # longest first
        if token.endswith(p) and len(token) - len(p) >= 2:
            return _match_hangul_token(kw, token[:-len(p)])
    if token.startswith(kw) and _rest_ok(kw, token[len(kw):]):
        return True
    return False


def hangul_keyword_in_text(kw, text):
    """Match a Hangul keyword on words, not as a raw substring.

    Substring search treated 유가족 / 이유가 / 액화석유가스 as 유가(oil) and
    장학생 as 상장. A keyword hits as a whole word, a compound suffix
    (국제유가), or a short compound prefix (국회의원, 한미일) — not inside
    an unrelated word.
    """
    spaced = re.sub(r"[^0-9A-Za-z\uac00-\ud7a3]+", " ", text)
    for raw in spaced.split():
        if _match_hangul_token(kw, _strip_hangul_edges(raw)):
            return True
    return False


# "AI" in a bird-flu headline is avian influenza, not the technology.
_AVIAN_FLU = re.compile(r"조류|인플루엔자|방역|가금|H5N|H5형|H7N")
# A trade-secret prosecution is not a data breach.
_TRADE_SECRET = re.compile(r"영업비밀|산업스파이")


def keyword_in_text(kw, text):
    text = text or ""
    if kw == "AI" and _AVIAN_FLU.search(text):
        return False
    if kw == "유출" and _TRADE_SECRET.search(text) and not re.search(r"해킹|개인정보|데이터", text):
        return False
    # 장애 on a rail line is the switch, not a network outage. A server or an airport still counts.
    if (kw == "장애" and re.search(r"지하철|선로|열차|철도|운행", text)
            and not re.search(r"서버|네트워크|통신|클라우드|인터넷|거래소|시스템|항공|공항", text)):
        return False
    if re.fullmatch(r"[\uac00-\ud7a3]+", kw):
        return hangul_keyword_in_text(kw, text)
    return kw_regex(kw).search(text) is not None


def kw_score(text, kws):
    hits = [kw for kw in kws if keyword_in_text(kw, text)]
    # "비트코인" should not also score the shorter "코인"; "OpenAI" should not also score "AI".
    hits = [h for h in hits if not any(h != other and h.lower() in other.lower() for other in hits)]
    return sum(kws[h] for h in hits), hits


def parse_date(s):
    if not s:
        return None
    s = s.strip()
    try:
        d = parsedate_to_datetime(s)
    except Exception:
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=KST)
    return d.astimezone(timezone.utc)


# ---------------------------------------------------------------- parsers
def local(tag):
    return tag.rsplit("}", 1)[-1].lower()


def parse_feed(body, src):
    root = ET.fromstring(body)
    out = []
    for el in root.iter():
        if local(el.tag) not in ("item", "entry"):
            continue
        d = {}
        for ch in el:
            n = local(ch.tag)
            if n == "link":
                href = ch.attrib.get("href")
                if href and ch.attrib.get("rel", "alternate") == "alternate":
                    d.setdefault("link", href)
                elif ch.text and ch.text.strip():
                    d.setdefault("link", ch.text.strip())
            elif n in ("title", "pubdate", "published", "updated", "date"):
                d.setdefault(n, (ch.text or "").strip())
            elif n == "source":
                d["publisher"] = (ch.text or "").strip()
        title = clean_title(d.get("title", ""))
        link = d.get("link", "")
        if not title or not link:
            continue
        publisher = d.get("publisher")
        if src["name"].startswith("GoogleNews") and " - " in title:
            title, pub2 = title.rsplit(" - ", 1)
            publisher = publisher or pub2
        pub = parse_date(d.get("pubdate") or d.get("published") or d.get("updated") or d.get("date"))
        out.append(dict(title=title, url=link, published=pub, publisher=publisher or src["name"], engagement=None))
    return out


def parse_hn(body, src):
    out = []
    for h in json.loads(body).get("hits", []):
        created = datetime.fromtimestamp(h["created_at_i"], timezone.utc)
        url = h.get("url") or f"https://news.ycombinator.com/item?id={h['objectID']}"
        out.append(dict(title=h.get("title", ""), url=url, published=created, publisher="HackerNews",
                        engagement={"points": h.get("points") or 0, "comments": h.get("num_comments") or 0,
                                    "hn": f"https://news.ycombinator.com/item?id={h['objectID']}"}))
    return out


def parse_reddit(body, src):
    out = []
    for c in json.loads(body).get("data", {}).get("children", []):
        d = c.get("data", {})
        if d.get("stickied"):
            continue
        out.append(dict(title=d.get("title", ""), url=d.get("url") or "https://www.reddit.com" + d.get("permalink", ""),
                        published=datetime.fromtimestamp(d.get("created_utc", 0), timezone.utc), publisher=src["name"],
                        engagement={"points": d.get("ups", 0), "comments": d.get("num_comments", 0)}))
    return out


def fetch_binance(src):
    cc = CFG["crypto_price"]
    out, last_err, got = [], None, 0
    for sym, label in cc["symbols"].items():
        kl = None
        for ep in cc["endpoints"]:
            try:
                kl = json.loads(fetch(f"{ep}/api/v3/klines?symbol={sym}&interval=5m&limit=13"))
                break
            except Exception as e:
                last_err = e
        if not kl:
            continue
        got += 1
        o, c = float(kl[0][1]), float(kl[-1][4])
        pct = (c / o - 1) * 100
        log(f"  binance {label}: {c:g} USDT, ~1h change {pct:+.2f}%")
        if abs(pct) < cc["batch_move_pct"]:
            continue
        direction = "급등" if pct > 0 else "급락"
        bucket = now().strftime("%Y%m%d%H")
        out.append(dict(title=f"{label} 1시간 {pct:+.1f}% {direction} ({c:g} USDT)",
                        url=f"signal://binance/{label}/{'up' if pct > 0 else 'down'}/{bucket}",
                        published=now(), publisher="Binance", engagement={"move_pct": round(pct, 2)}))
        time.sleep(0.3)
    if got == 0 and last_err:
        raise last_err
    return out


# ---------------------------------------------------------------- DB
def db():
    con = sqlite3.connect(DB_PATH)
    con.execute("""CREATE TABLE IF NOT EXISTS items(
        id INTEGER PRIMARY KEY, url_norm TEXT UNIQUE, url TEXT, title TEXT, lang TEXT, tokens TEXT,
        source TEXT, publisher TEXT, topic TEXT, published TEXT, first_seen TEXT, last_update TEXT,
        engagement TEXT, cluster_sources TEXT, score REAL, reason TEXT, queue TEXT, fired INTEGER DEFAULT 0)""")
    con.execute("CREATE INDEX IF NOT EXISTS ix_seen ON items(first_seen)")
    con.execute("CREATE TABLE IF NOT EXISTS aliases(url_norm TEXT PRIMARY KEY, item_id INTEGER)")
    con.execute("CREATE TABLE IF NOT EXISTS source_state(name TEXT PRIMARY KEY, fails INTEGER, skip_until_cycle INTEGER, last_ok TEXT, last_err TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
    return con


# ---------------------------------------------------------------- scoring
def _index_close(title):
    """A cash-session close. A chip word in the same headline does not make it a tech story."""
    return bool(re.search(r"코스피|코스닥", title or "") and re.search(r"마감|종가", title or "")
                and not re.search(r"해킹|사임|인수|출시", title or ""))


def classify(title, fixed_topic):
    scores = {t: kw_score(title, v["keywords"]) for t, v in CFG["topics"].items()}
    if _index_close(title) and scores["markets"][0] > 0:
        return "markets", scores["markets"]
    if fixed_topic != "auto":
        return fixed_topic, scores[fixed_topic]
    best = max(scores, key=lambda t: scores[t][0])
    if scores[best][0] >= CFG["topic_min_keyword_score"]:
        return best, scores[best]
    return "other", (0.0, [])


_OPINION_URL = re.compile(r"/(?:opinion|opinions|column|columns|commentary|editorial)s?(?:/|$)", re.I)


# A coin line that is only a price print. A hack, a rule change, or an ETF flow stays.
# A spot print ("비트코인 1.05% 오른"), not a dollar size ("Hit $827 million") and not a fee.
_PRICE_TICK = re.compile(
    r"(?:비트코인|이더리움|리플|솔라나|도지코인|Bitcoin|Ethereum|XRP|Solana|BTC|ETH)"
    r".{0,32}\d+(?:\.\d+)?\s*%\s*(?:오른|내린|상승|하락|급등|급락|반등)",
    re.I)
_PRICE_KEEP = re.compile(
    r"해킹|승인|규제|조사|유출|압수|소송|금지|동결|법안|hack|approv|outflow|lawsuit|"
    r"freeze|flaw|resign|scam|exploit|breach|ETF|etf",
    re.I)
# "양산시, …" / "부안군, …" is a local-government blurb, whatever the one keyword was.
# Words that merely end in 시 (증시, 날씨) are not a city.
_LOCAL_GOV = re.compile(r"^(?:\[[^\]]+\]\s*)?([가-힣]{2,4}(?:시|군|구)),")
_LOCAL_GOV_SKIP = ("증시", "날씨", "실시", "당시", "동시", "일시", "주시")


def _local_gov_blurb(title):
    m = _LOCAL_GOV.search(title or "")
    return bool(m) and not m.group(1).endswith(_LOCAL_GOV_SKIP)


def noise_title(title, url="", publisher=""):
    if url and _OPINION_URL.search(url):
        return True
    # A personal blog reposting an old flash is not a wire.
    if publisher and re.search(r"blog|블로그", publisher, re.I):
        return True
    if url and re.search(r"blog\.naver|m\.blog\.naver", url, re.I):
        return True
    if _local_gov_blurb(title):
        return True
    if title and _PRICE_TICK.search(title) and not _PRICE_KEEP.search(title) and not breaking_in_title(title):
        return True
    return any(rx.search(title) for rx in _NOISE_RE)


def strong_hits(topic, hits):
    weak = set(CFG.get("filters", {}).get("weak_keywords", {}).get(topic, []))
    return [h for h in hits if h not in weak]


def breaking_in_title(title):
    return any(keyword_in_text(k, title) for k in CFG["breaking_keywords"])


# A country name sitting in front of 대통령, with no Korea/US anchor, is not this beat.
# The word itself is not listed: 파라과이 and the next country are the same shape.
# 국회 alone is a building, not a Korea/US stake. A foreign president collecting a prize
# there is still a third-country story. 방한·정상회담·이재명·트럼프 keep the visit.
_KR_US_ANCHOR = re.compile(
    r"이재명|윤석열|트럼프|Trump|북한|한미|국민의힘|국힘|민주|여당|야당|백악관|White House|Congress|"
    r"미국|한국|대한민국|방한|순방|정상회담|李|김정은|특검|GOP|Democrats|Republicans|"
    r"Senate|중간선거|midterm|White House",
    re.I)
_FOREIGN_PRESIDENT = re.compile(r"([가-힣]{3,8})\s*대통령")
_FOREIGN_PRESIDENT_SKIP = {"우리", "신임", "현직", "전임", "새", "부"}


def foreign_head_of_state(title):
    """True when the president in the headline is a third country's, not Korea or the US."""
    if not title or _KR_US_ANCHOR.search(title):
        return False
    m = _FOREIGN_PRESIDENT.search(title)
    return bool(m) and m.group(1) not in _FOREIGN_PRESIDENT_SKIP


def politics_in_scope(hits, title):
    """한미 정치만 남긴다. 제3국 이름은 한미 닻이 있을 때만 남긴다."""
    if foreign_head_of_state(title):
        return False
    foreign = CFG.get("filters", {}).get("foreign_markers", [])
    has_foreign = any(m in title for m in foreign)
    # 헌법재판소·대통령처럼 어느 나라 기사에나 나오는 단어는 제3국을 구하지 못한다.
    kr_us = {"이재명", "트럼프", "Trump", "북한", "김정은", "한미", "국민의힘", "민주당", "더불어민주당",
             "여당", "야당", "백악관", "White House", "Congress", "Senate", "GOP", "Democrats",
             "Republicans", "Vance", "밴스", "중간선거", "midterm", "midterms", "정상회담"}
    if has_foreign:
        if any(h in kr_us for h in hits) or re.search(r"순방|방한|정상회담|이재명|李|여야|국힘|민주", title):
            return True
        return False
    anchors = set(CFG.get("filters", {}).get("politics_anchors", []))
    if any(h in anchors for h in hits):
        return True
    return "대통령" in hits and HANGUL.search(title) is not None


def passes_relevance(topic, kw, title):
    """Fixed-topic feeds used to keep every item. Require a real on-beat keyword."""
    _score, hits = kw
    if topic == "other":
        return False
    if topic == "politics":
        if not hits or not politics_in_scope(hits, title):
            return False
        # A lone "Trump" or "북한" match is how weather, features, and trivia get in.
        # The Korean president's own remarks are the exception: the beat is that office.
        if len(hits) >= 2 or breaking_in_title(title):
            return True
        if any(h in {"탄핵", "impeach", "shutdown", "셧다운", "이재명", "특검", "indict"} for h in hits):
            return True
        return "대통령" in hits and HANGUL.search(title)
    if strong_hits(topic, hits):
        return True
    # [속보] + a weak keyword still keeps a real incident (airport outage, etc.).
    return bool(hits) and breaking_in_title(title)


def _signal_in_title(pattern, title):
    if re.fullmatch(r"[\uac00-\ud7a3]+", pattern):
        return keyword_in_text(pattern, title)
    return re.search(r"(?<![A-Za-z0-9])" + re.escape(pattern) + r"(?:s|es|ers|er|ed|ing)?(?![A-Za-z0-9])",
                      title, re.I) is not None


def salient_tokens(title):
    signals = CFG.get("filters", {}).get("dedup", {}).get("signals", {})
    found = set()
    for token, patterns in signals.items():
        if any(_signal_in_title(p, title) for p in patterns):
            found.add(token)
    # "하락 마감" / "dives" is the same session as "급락" when the index or Intel is named.
    move = bool(re.search(r"하락|급락|폭락|추락|출렁|털썩|사이드카|증발|쇼크|충격|뚝|↓", title)) or bool(
        re.search(r"(?<![A-Za-z])(?:plunge|crash|wipe|worst|slides?|dives?|tumbles?|slumps?|tanks?|drop)(?![A-Za-z])",
                  title, re.I))
    if move and found & {"nasdaq", "intel"}:
        found.add("selloff")
        found.add("ustech")
    elif "selloff" in found and found & {"nasdaq", "intel"}:
        found.add("ustech")
    if move and found & {"kospi", "kosdaq"}:
        found.add("selloff")
        found.add("krindex")
    return found


# Ordinary news words. These are not names, so they cannot glue two headlines together.
_CONTENT_STOP = set("""
첫 점검 챙긴다 강화 나서 찾아 방문 핵심 당부 속도 확보 오늘 내일 이번 관련 위해 대한 통해 따라
지난 올해 내년 지난달 연속 역대 최대 규모 발표 전망 시장 한국 미국 중국 일본 글로벌 세계 국내 해외
정부 국회 대통령 비트코인 암호화폐 가상자산 코인 반도체 증시 코스피 주가 급락 급등 하락 상승 투자
기업 산업 경제 금융 은행 금리 환율 수출 수입 달러 억원 조원 한다 했다 이다 그리고 우리 있는 없는
이번주 다음주 가운데 이후 이전 현재 최근 모두 가장 매우 다시 계속 가능 필요 예정 공식 직접 설명
협력 추진 논의 대응 지원 확대 감소 증가 기록 마감 출발 개장 폐장 장중 시간 오전 오후 회장 사장
중간선거 대선 선거 민주당 공화당 백악관 행정부 정상회담 머니투데이 연합뉴스 데이터센터
해킹 탈취 거래소 출금 자금 기자 뉴스 속보 종합 단독 현장 영상 사진
bitcoin crypto market price stock stocks fed election midterms midterm says said after before
about their from with this that have been will into over just more than year years day days week
white house administration president korean korea japan japanese court
the and how are for you was its not has can but his who now new one out all may any our per via amid
what does here most when where which while than then them your
""".split())
_EN_ENTITY_STOP = {w.lower() for w in """
The A An In On Of To For And Or But At By As Is Are Was With From After Before New How Why What
This That It Its US AI We He She They I If So No Not May Can Could Would Should Will Just More
Over Into After About Says Said After When Where Which While Than Then Them Your Our
""".split()}
# Long particles only. A one-syllable ending is often part of the name itself.
_CONTENT_PARTICLE = re.compile(
    r"(으로부터|에서부터|이라고|이라는|까지|부터|으로|에서|에게|한테)$")
_EN_ENTITY = re.compile(r"[A-Z][A-Za-z0-9]{1,}")


# Case markers that are not part of a name. One-syllable endings such as 도/이
# stay, because they are often the last syllable of the word itself (공매도).
_SHORT_PARTICLE = set("과와은는을를의서")


def _peel_particle(word):
    w = word
    changed = True
    while changed and len(w) > 3:
        changed = False
        m = _CONTENT_PARTICLE.search(w)
        if m and len(w) - len(m.group()) >= 3:
            w = w[:len(w) - len(m.group())]
            changed = True
            continue
        if w[-1] in _SHORT_PARTICLE and len(w) - 1 >= 3:
            w = w[:-1]
            changed = True
    return w


def _title_words(title):
    raw = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", title or "")
    raw = re.sub(r"[^0-9A-Za-z\uac00-\ud7a3\s]", " ", raw)
    return raw.split()


def content_tokens(title):
    """Content words for title overlap. Names and ordinary words both count here.

    A shared ordinary word is not enough on its own. find_cluster also asks
    for character overlap or a shared proper name.
    """
    out = set()
    for w in _title_words(title):
        if re.fullmatch(r"[\uac00-\ud7a3]+", w):
            w = _peel_particle(w)
            if len(w) >= 2 and w not in _CONTENT_STOP:
                out.add(w)
        else:
            wl = w.lower()
            if wl in _CONTENT_STOP or len(wl) <= 2 or wl.isdigit():
                continue
            out.add(wl)
    return out


def named_entities(title):
    """Proper-name candidates, with no list of people, places, or companies.

    English names are the capitalized tokens in the headline. Hangul has no
    case, so a Hangul token counts only when it is not an ordinary news word
    and is long enough to be a name. Whether it actually identifies one event
    is decided later, by recurrence across outlets inside the time window.
    """
    out = set()
    for m in _EN_ENTITY.finditer(title or ""):
        w = m.group()
        if w.lower() in _EN_ENTITY_STOP or w.lower() in _CONTENT_STOP:
            continue
        if w.isupper() or (len(w) >= 3 and any(ch.islower() for ch in w[1:])):
            out.add(w.lower())
        elif len(w) >= 3:
            out.add(w.lower())
    for w in _title_words(title):
        if not re.fullmatch(r"[\uac00-\ud7a3]+", w):
            continue
        w = _peel_particle(w)
        if 3 <= len(w) <= 8 and w not in _CONTENT_STOP:
            out.add(w)
    return out


def _char_trigrams(title):
    s = re.sub(r"[^0-9A-Za-z\uac00-\ud7a3]", "", (title or "").lower())
    if len(s) < 3:
        return {s} if s else set()
    return {s[i:i + 3] for i in range(len(s) - 2)}


_SPEC_NUM = re.compile(r"\d+\.\d+|\d{4,}")
_QUOTE_SPAN = re.compile(r"[\"“”「『]([^\"“”」』]{4,})[\"“”」』]")
_SESSION_INDEX = (
    ("kospi", re.compile(r"코스피|KOSPI", re.I)),
    ("kosdaq", re.compile(r"코스닥|KOSDAQ", re.I)),
    ("nasdaq", re.compile(r"나스닥|Nasdaq", re.I)),
    ("fx", re.compile(r"원[·/\s]?달러|환율")),
)
_UP_WORD = re.compile(r"상승|급등|오른|반등|오름|강세|전환")
_DOWN_WORD = re.compile(r"하락|급락|내린|약세|밀리|밀려|낙폭|폭락")
_TAPE_WORD = re.compile(r"%|개장|마감|장중|등락|상승|하락|급등|급락|반등|내린|오른|보합")


def specific_numbers(title):
    """Decimals and long figures. Years and round budget totals are not one story.

    7만6000 and 76,000 are the same print, so a 만-grouped figure is expanded first.
    """
    raw = (title or "").replace(",", "").replace("，", "")
    raw = re.sub(r"(\d+)만(\d+)?", lambda m: str(int(m.group(1)) * 10000 + int(m.group(2) or 0)), raw)
    raw = re.sub(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*[Kk]\b",
                 lambda m: str(int(float(m.group(1)) * 1000)), raw)
    out = set()
    for m in _SPEC_NUM.finditer(raw):
        s = m.group()
        if re.fullmatch(r"(?:19|20)\d\d", s):
            continue
        out.add(s)
    return out


# A reaction, a column, or a product pitch. These stay in the store but cannot
# reach the score band the scout reads (8) or the breaking line (9).
_SOFT_ROUNDUP = re.compile(r"Tech Today|이\s*시각 주요", re.I)
_SOFT_HARD_ACT = re.compile(
    r"통과|지명|청문|재가|서킷\s*브레이커|사이드\s*카|담보비율|면제|시장안정|"
    r"거래.?중단|매매.?중단|입출금|전면.?중단|서비스.?중단|유출|사임|납입|지지율|"
    r"해킹|hack|breach",
    re.I)
_SOFT_NOISE = re.compile(
    r"답하라|여론전|장외투쟁|셀프면죄|사유화|물구나무|라방|사주|규탄|긴급진단|긴급 설문|리서치센터|"
    r"마켓뷰|마켓인사이드|We Asked|Which Hits|what[- ]if|저항선|지지선|\b2030\b|악수|통장|박람회|의무화|"
    r"간담회|숏\s*베팅|하방\s*위험|급등\s*이유|폭락\s*경고|목표주가|목표가|목표치|지킬까|적금|"
    r"Why\s+\S+(?:\s+\S+){0,6}\s+(?:Surging|Soaring|Rising|Falling)|"
    r"Weekly recap|Extreme Fear|Further Price Drop|추가 하락",
    re.I)
# A demand to undo an event is the reaction, even when the title also says 지명.
# 특권 is not in this list: "특권 폐지 법안 통과" is the bill, not the taunt.
_SOFT_DEMAND = re.compile(r"철회하라|맹공|소굴|약탈|전횡|막장")
# A visit, a show, or a first shipment is the schedule, not the decision.
_SOFT_PROMO = re.compile(r"위문|공연|첫\s*수출|첫\s*선적")
# An accident during a show is the event. The show word does not cap it.
_PROMO_INCIDENT = re.compile(r"사고|사망|부상|화재|압사|붕괴|중상|폭발")
# Quoted blame, a rebuttal, or a demand for an apology. Not the rally itself.
_SQUABBLE = re.compile(
    r"맹비난|정면\s*반박|반박|헛소리|제정신|후안무치|염치|맞불|직격|"
    r"사과해야|사과하라|사과\s*[·ㆍ]|사죄|망가져|치가\s*떨|다시해야|비난|뻔뻔|불만|비겁")
_QUOTE_MARK = re.compile(r"[\"“”‘']")
# A column shape: a series mark, a weekly bracket, a forecast label, a streak stat.
_COLUMN_WRAP = re.compile(
    r"[①②③④⑤⑥⑦⑧⑨⑩]|\[이번\s*주|\[오늘의|위클리|\bForecast\b|\bWeekly Report\b|Straight Days|희비|"
    r"\bfor \d+ Years\b|\b[Pp]unishes\b|\blame duck\b|Straight Weeks|Volatile\s+\S+\s+Week|"
    r"\bWhat Happens\b|\bhints?\b|\bplan to\b|\bkidding\b|\bdefiant\b|\bReflects on\b|\bclouds\b",
    re.I)
# Outlook endings. A leak or a passed bill in the same headline is still the event.
_OUTLOOK = re.compile(
    r"할까|까(?:\.{2,}|…)|되나|에\s*촉각|운명|수 있나|지분\s*가치|접점|(?:매수|관망|매도)냐|"
    r"\bhopes?\b|\bcalls out\b",
    re.I)
_LOCAL_PR_ACTOR = re.compile(r"(?:^|[\s,\"'“”‘’·])[가-힣]{2,4}(?:도|시|군)|도시공사|금감원|금융감독원")
_LOCAL_PR_ACT = re.compile(r"규제자유특구|금융교육|배후도시|관문도시|도전|조성")
# One listed name jumping, not the index. 반도체지수 and 나스닥 stay on the tape.
_INDEX_PRINT = re.compile(
    r"코스피|코스닥|나스닥|Nasdaq|다우|Dow|S&P|비트코인|Bitcoin|BTC|이더리움|Ethereum|"
    r"반도체지수|필라델피아|환율",
    re.I)
_SINGLE_SPIKE = re.compile(r"\d+(?:\.\d+)?\s*%[^%]{0,12}(?:폭등|급등|뛰)")
_RECAP_STAT = re.compile(r"(?:시총|시가총액)")
_COLUMN_BYLINE = re.compile(r"[가-힣]{2,4}의\s*[‘'\"「]")
_TAPE_INTERVIEW = re.compile(r"\bto tape\b", re.I)
_COIN_STACK = re.compile(r"\bbuys?\b", re.I)
# 장외집회 is the rally. 장외투쟁 is the slogan.
_STRESS_REACTION = re.compile(r"답하라|여론전|장외(?!집회)|라방|셀프|사유화|물구나무|사주|비판")
_RALLY = re.compile(r"집회|시위|행진|농성")
_BREAKING_MARK = re.compile(r"\[속보\]|【속보】|\bBREAKING\b|\bJUST IN\b", re.I)


def _single_name_spike(title):
    return bool(_SINGLE_SPIKE.search(title)) and not _INDEX_PRINT.search(title)


def _party_talk(title):
    """A swipe at the other side. A quoted 겨냥 is the swipe, not a missile heading."""
    if _SQUABBLE.search(title or ""):
        return True
    return bool("겨냥" in (title or "") and _QUOTE_MARK.search(title or ""))


def _rally_event(title):
    """The demonstration itself, not a quote attacking the people who held it.

    A denunciation (규탄) is the reaction. A protest at a product launch is not
    the political rally the desk was holding.
    """
    if re.search(r"규탄", title or ""):
        return False
    if re.search(r"시위", title or "") and not re.search(r"집회", title or "") and re.search(
            r"상장|개발중단", title or ""):
        return False
    # 장외집회 is the event the desk held. A later stop, without 장외, is the tour.
    if re.search(r"집회", title or "") and not re.search(r"장외|촛불", title or ""):
        return False
    return bool(_RALLY.search(title or "")) and not _party_talk(title)


# A party or a politician whose only act is speech. A vote, a nomination, a
# hearing, an investigation, a ruling, or a rally that is actually held stays.
_SPEECH_ACT = re.compile(r"규탄|비판|요구|공세|주장|논평|사과해야|사과하라|촉구|발언")
_INSTITUTION_ACT = re.compile(
    r"통과|표결|지명|청문|수사|판결|구형|선고|집회|시위|체포|구속|해임|사임|임명|"
    r"지시|지지율|합의|후보|점검|시행|착수|압류|강제집행|선포|(?<![가-힣])기소(?![가-힣])")
_PARTY_SUBJECT = re.compile(r"국민의힘|국힘|민주당|개혁신당|더불어민주")
_PRES_QUOTE = re.compile(r"(?:이재명|李|이)\s*대통령\s*[,，]?\s*[\"“]")
_PROTOCOL = re.compile(r"기념식|오찬|접견|격려|축사|치사|만찬|환담|예방|의 날")


def _speech_only(title):
    """Party talk or a ceremonial remark, not a decision."""
    if not title:
        return False
    # A reception is the schedule even when it mentions an earlier agreement.
    if _PROTOCOL.search(title) and re.search(r"대통령", title):
        return True
    if _INSTITUTION_ACT.search(title):
        return False
    if _SPEECH_ACT.search(title):
        return True
    if _PARTY_SUBJECT.search(title) and _QUOTE_MARK.search(title):
        return True
    if _PRES_QUOTE.search(title):
        return True
    # "김종인 “…" is someone speaking. A named office (후보, 청문) already returned.
    if re.search(r"(?<![가-힣])[가-힣]{3,4}\s*[\"“](?=\S)", title) and not re.search(
            r"미사일|피격|발사|폭격|침공|공격|해킹|hack|사고|사망|화재|통과|지명|청문", title, re.I):
        return True
    if re.search(r"\b(tears into|blasts?|slams?|rips into)\b", title, re.I):
        return True
    # Asking a legislature to pass a bill is the demand. The passage is the event.
    if re.search(r"\burges?\b", title, re.I) and re.search(r"\b(?:pass|approve)\b", title, re.I):
        if not re.search(r"\b(?:passed|passes|approved)\b", title, re.I):
            return True
    return False


def _market_print(title):
    """An intraday index, a daily FX print, or a daily bond yield. The close stays."""
    if re.search(r"마감|종가", title or ""):
        return False
    if re.search(r"개장|장초반|장 초반|장중", title or ""):
        return True
    # A mixed open with no rebound is the tick. "혼조 출발…기술주 반등" is the session.
    if (re.search(r"혼조", title or "") and re.search(r"출발", title or "")
            and not re.search(r"마감|반등|급락|급등|폭락", title or "")):
        return True
    # A mixed print that is not the close. The close itself stays.
    if (re.search(r"혼조", title or "") and re.search(r"뉴욕증시|나스닥", title or "")
            and not re.search(r"마감|출발|개장", title or "")):
        m = re.search(r"(\d+(?:\.\d+)?)\s*%", title or "")
        if not m or float(m.group(1)) < 5:
            return True
    # A small open print is the tick. A 5% open is the session.
    if (re.search(r"출발", title or "") and re.search(r"코스피|코스닥", title or "")
            and not re.search(r"마감", title or "")):
        m = re.search(r"(\d+(?:\.\d+)?)\s*%", title or "")
        if m and float(m.group(1)) < 5:
            return True
    # "5,450선 출발" is the open print. "혼조 출발…기술주 반등" is the session itself.
    if re.search(r"선\s*출발", title or "") and re.search(r"코스피|코스닥|나스닥", title or ""):
        return True
    if re.search(r"코스피|코스닥", title or "") and re.search(r"사수|보합권", title or ""):
        return True
    if (re.search(r"환율|원달러|원·달러|달러·원", title or "")
            and re.search(r"하락|상승|강세|약세|원대|올라|내려|오른|내린|급등|급락", title or "")
            and not re.search(r"개입|투입|방어", title or "")):
        return True
    if (re.search(r"USDT|USDC|테더", title or "")
            and re.search(r"달러|시세|시총", title or "")
            and not re.search(r"상장|발행|제재|해킹", title or "")):
        return True
    # A reclaim or a one-hour bounce is a tick. The break through a level is the move.
    if re.search(r"재탈환|일시\s*회복|일시\s*반납|코인시세|대비\s*반등", title or "") and not re.search(r"무너|하회|붕괴", title or ""):
        return True
    # Nearing a coin level is the tick. Crossing it (하회, 붕괴) is the move.
    if (re.search(r"비트코인|Bitcoin|\bBTC\b", title or "", re.I)
            and re.search(r"근접", title or "")
            and not re.search(r"하회|붕괴|무너|Below", title or "", re.I)):
        return True
    if re.search(r"국채|국고채", title or "") and re.search(r"금리", title or "") and not re.search(r"인상|인하|동결", title or ""):
        return True
    # Later prints of a coin that already broke: the minute tick, the hundredths
    # move, the reclaim, the liquidation tally, the conditional, the wobble.
    # The first round-level break (하회, 붕괴, Below) stays.
    if re.search(r"비트코인|Bitcoin|\bBTC\b|이더리움|Ethereum", title or "", re.I):
        if re.search(r"one minute|1분|분당", title or "", re.I):
            return True
        if (re.search(r"\d+\.\d{2}\s*%", title or "")
                and re.search(r"\bfalls?\b|\bdrops?\b|하락", title or "", re.I)
                and not re.search(r"하회|붕괴|무너|Below|마감", title or "", re.I)):
            return True
        if (re.search(
                r"(?:비트코인|Bitcoin|\bBTC\b|이더리움|Ethereum).{0,24}(?:\brebounds?\b|\brecovers?\b)"
                r"|(?:\brebounds?\b|\brecovers?\b).{0,24}(?:Bitcoin|\bBTC\b|비트코인)",
                title or "", re.I)
                and not re.search(r"하회|붕괴|무너|Below", title or "", re.I)):
            return True
        # A liquidation tally is a tick. "liquidations surge" is the break itself.
        if re.search(r"청산|liquidation", title or "", re.I) and not re.search(
                r"하회|붕괴|무너|Below|surge", title or "", re.I):
            return True
        if re.search(r"\brisks?\b|\bbraces?\b|점친|조짐|\bpanic\b|\bdump it\b", title or "", re.I):
            return True
        if re.search(r"휘청", title or "") and not re.search(r"하회|붕괴|무너|마감", title or ""):
            return True
        if (re.search(r"사상\s*최고|all-time|from its (?:high|peak)|below its|52-week high", title or "", re.I)
                and re.search(r"폭락|하락|\bfalls?\b|\bdrops?\b|\bbelow\b", title or "", re.I)
                and not re.search(r"하회|붕괴|마감|\$\s*\d", title or "", re.I)):
            return True
    # A futures or premarket print is not the cash close.
    if re.search(r"\bpremarket\b|\bfutures\b", title or "", re.I) and re.search(
            r"\btumbles?\b|\bdrops?\b|\bfalls?\b|\bslides?\b", title or "", re.I):
        return True
    if re.search(r"스테이블코인|stablecoin", title or "", re.I) and re.search(
            r"시총|억달러|시가", title or "") and not re.search(
            r"상장|발행|제재|해킹|디페그|depeg", title or "", re.I):
        return True
    if re.search(r"volatility gauge|getting nervous", title or "", re.I):
        return True
    return False


def _pitch_or_forecast(title):
    """A product launch, a broker note, or a conference. Not a ruling or a hack."""
    # A contest about hacking is still a contest. The breach itself is not.
    if re.search(r"대회|경진", title or "") and re.search(r"개최|겨룬다|내달", title or ""):
        return True
    if re.search(r"해킹|hack|사고|리콜|사망|파산|제재", title or "", re.I):
        return False
    if re.search(r"출시|파트너\s*선정|업무협약|\bMOU\b|학술대회|보강\s*예정", title or ""):
        return True
    # A forum that was held, or a custodian swap, is the invitation. Not a ruling.
    if re.search(r"포럼|인사이트|컨퍼런스", title or "") and re.search(r"개최|성료|열려", title or ""):
        return True
    if re.search(r"수탁|custodian", title or "", re.I) and re.search(r"결별|교체|변경|switch", title or "", re.I):
        return True
    if re.search(r"증권|씨티", title or "") and re.search(r"전망|피벗|시기상조|인하|인상|리스크", title or ""):
        if not re.search(r"실적|영업이익|적자|제재|수사|압수", title or ""):
            return True
    if re.search(r"(?:증권|씨티)\s*[\"“]", title or "") and not re.search(r"수사|압수|제재", title or ""):
        return True
    if re.search(r"증권", title or "") and re.search(r"적자|영업손실", title or ""):
        return True
    if re.search(r"상속", title or "") and re.search(r"촉구|공론화|공감대|사각지대", title or ""):
        return True
    if re.search(r"\d+\s*%", title or "") and re.search(r"효율", title or ""):
        return True
    if re.search(r"인사", title or "") and re.search(r"바꾼|바뀌|교체|이끈다", title or ""):
        return True
    if re.search(r"못했다|발목", title or "") and re.search(r"증시|코스피", title or ""):
        if not re.search(r"중단|해킹|사고", title or ""):
            return True
    if re.search(r"확률", title or "") and re.search(r"\d+\s*%", title or ""):
        return True
    if re.search(r"구형|징역", title or "") and not re.search(r"해킹|hack|개인정보", title or "", re.I):
        return True
    if re.search(r"수상|감사장|혁신상", title or "") and not re.search(r"해킹|사고|리콜|사망", title or ""):
        return True
    if re.search(r"\[AI\s*픽\]", title or ""):
        return True
    if re.search(r"출격", title or "") and not re.search(r"해킹|사고|리콜|사망", title or ""):
        return True
    if re.search(r"\bpetition\b|\bAsk HN\b|\belevated errors\b", title or "", re.I):
        return True
    if re.search(r"\b13F\b|dormant|wake up|\bStake While\b", title or "", re.I):
        return True
    if re.search(r"롱", title or "") and re.search(r"숏", title or "") and re.search(r"vs|대", title or ""):
        return True
    if re.search(r"수수료", title or "") and re.search(r"거래", title or "") and not re.search(r"해킹|제재|인상", title or ""):
        return True
    if (re.search(r"\bmoves?\b|\btransferred\b|\bsends?\b|이동", title or "", re.I)
            and re.search(r"wallet|Coinbase Prime|지갑", title or "", re.I)
            and not re.search(r"hack|해킹|stolen|도난|freeze|동결", title or "", re.I)):
        return True
    # A pact, a campus, a contest, or a supplier prize is the calendar.
    # A ban, an approval, a fire, or a halt is the event.
    if re.search(r"협약|업무협약", title or "") and not re.search(r"파기|위반|제소|무효", title or ""):
        return True
    if (re.search(r"데이터\s*센터", title or "")
            and re.search(r"조성|구축|착공|캠퍼스|매매계약|가동", title or "")
            and not re.search(r"중단|화재|사고|해킹|승인|금지|공격", title or "")):
        return True
    if re.search(r"선정", title or "") and re.search(r"공급사|우수|파트너", title or ""):
        return True
    if re.search(r"개최", title or "") and re.search(r"대회|경진|미트업|콘퍼런스", title or ""):
        return True
    if re.search(r"인재", title or "") and re.search(r"양성|육성|키운다|투입", title or ""):
        return True
    if re.search(r"주요\s*공시", title or ""):
        return True
    if re.search(r"편입", title or "") and re.search(r"ETF|etf|비중", title or ""):
        return True
    if re.search(r"선봬|적립", title or "") and not re.search(r"해킹|제재|중단", title or ""):
        return True
    if re.search(r"처분손실", title or ""):
        return True
    if (re.search(r"상장|IPO", title or "", re.I)
            and re.search(r"나선다|검토|주춤", title or "")
            and not re.search(r"예비심사|상장예심|승인|통과|청약", title or "")):
        return True
    if (re.search(r"지원", title or "") and re.search(r"억원|조원", title or "")
            and re.search(r"수은|수출입은행|정책금융", title or "")
            and not re.search(r"중단|위기|긴급", title or "")):
        return True
    if re.search(r"개봉", title or "") and re.search(r"영화", title or ""):
        return True
    if re.search(r"공동\s*개발", title or ""):
        return True
    if re.search(r"출하", title or "") and not re.search(r"중단|사고|지연", title or ""):
        return True
    if re.search(r"본격화", title or "") and not re.search(r"수사|압수|기소|해킹|조사", title or ""):
        return True
    if re.search(r"구축", title or "") and re.search(r"인프라|CCTV|캠퍼스", title or ""):
        return True
    if re.search(r"채비|한자리|쏜다|소비(?:자)?심리", title or ""):
        return True
    if re.search(r"CCTV", title or "") and re.search(r"구축|고도화|도입", title or ""):
        return True
    if re.search(r"협업", title or "") and re.search(r"대출|카드", title or ""):
        return True
    if re.search(r"\bjoins?\b", title or "", re.I) and re.search(r"\bETF\b", title or ""):
        return True
    if re.search(r"전망", title or "") and re.search(r"나와|나왔다", title or "") and not re.search(
            r"성장률|기준금리", title or ""):
        return True
    # A meeting to talk about cooperation is the calendar. A signed result is not.
    if re.search(r"논의", title or "") and re.search(r"협력", title or "") and not re.search(
            r"합의|타결|통과|제재|결렬", title or ""):
        return True
    # A battle metaphor is the column. The order itself names the post.
    if re.search(r"전면전", title or "") and not re.search(r"전권|위원장|임명|지시", title or ""):
        return True
    # A whale tally or a new retail desk is a product note, not a break.
    if re.search(r"고래|Whales?", title or "", re.I) and re.search(
            r"매집|Accumulat|pile into|샀", title or "", re.I):
        return True
    if re.search(r"\bHold\b", title or "") and re.search(r"\bDefend\b", title or "") and re.search(
            r"\bBTC\b|Bitcoin", title or ""):
        return True
    if re.search(r"\bOpens?\b", title or "", re.I) and re.search(r"Bitcoin Trading", title or "", re.I):
        return True
    if re.search(r"팔고", title or "") and re.search(r"매수", title or ""):
        return True
    if re.search(r"논의", title or "") and re.search(r"인력|총력", title or "") and not re.search(
            r"합의|타결|통과|제재", title or ""):
        return True
    return False


def _outlook_question(title):
    """A question or a weekly preview, not the decision the question is about."""
    if not title:
        return False
    if re.search(r"사임|해킹|마감|무너|하회|붕괴|통과|임명|지명|수사|점검|확보|개최|지지율|인수|동결", title):
        return False
    if re.search(r"\b(?:Slumps Below|Breaks Below|Falls Below|Crashes|Implodes|Flash Crash|liquidations surge)\b",
                 title, re.I):
        return False
    # A trailing question is the outlook. A headline that already states the
    # measured result (the ETF shed $1.3B, then asks what it means) is the result.
    if re.search(r"[?？]\s*$", title):
        reported = (
            re.search(r"\$\s?\d|%|억|만\s*달러|\bBillion\b|\bMillion\b", title, re.I)
            and re.search(r"\bShed\b|\bInflows?\b|\bOutflows?\b|유출|유입|하락|급락|마감|하회|Slid|Crash", title, re.I)
        )
        if not reported:
            return True
    if re.search(r"(?:하나|될까|할까|인가|려나|싶나|보나|생기나)(?:…|\.{2,}|\s*$)", title):
        return True
    if re.search(r"(?:나|까)\s*$", title):
        return True
    if re.search(r"향배", title):
        return True
    if re.search(r"\[마켓스토리\]|\[미국증시\s*레이더\]|\[특징코인\]", title):
        return True
    if re.search(r"(?:이번|다음)\s*주", title) and re.search(r"코스피|나스닥|비트코인|실적", title):
        return True
    if re.search(r"\bPrice Analysis\b|\bWhat Is Going On\b|\bCould Fall\b|\bWarns\b|"
                 r"\bTechnical Analysis\b|\bWhat's Next\b|\bSelloff Deepens\b|\bswung\b|\bnew era\b", title, re.I):
        return True
    if re.search(r"공백|주시|다변화|변수", title) and re.search(r"엔비디아|Nvidia|코스피|비트코인", title):
        return True
    if re.search(r"가격\s*전망|가격\s*분석", title):
        return True
    if re.search(r"간다\?", title):
        return True
    if re.search(r"여부", title or "") and re.search(r"주목|관심", title or ""):
        return True
    if re.search(r"\bto blame\b|\bbreaking point\b|\bretracement\b|\bfibonacci\b|\bcould hit\b", title, re.I):
        return True
    if re.search(r"\bprojects?\b", title, re.I) and re.search(r"\bprice\b", title, re.I):
        return True
    if re.search(r"\bWeekly\s*:", title):
        return True
    # An explainer asks why a move happened. The move itself does not.
    if re.search(r"\bWhy\b.{0,80}\b(?:Breaking|Could)\b", title, re.I):
        return True
    if re.search(r"베팅", title or "") and not re.search(r"마감|해킹|통과|승인", title or ""):
        return True
    if re.search(r"가려진|단기\s*조정|골든크로스|데드크로스", title or ""):
        return True
    if re.search(r"이유", title or "") and re.search(r"구조|배경|해설|분석|늘어", title or ""):
        return True
    # A wager on the next print, with no break in the headline, is the column.
    if re.search(r"\bBets\b", title or "") and not re.search(
            r"\b(?:Below|Drops?|Wiping|Crash)\b|하회|붕괴|무너", title or "", re.I):
        return True
    # A roundup that only says what to watch. A close, a crash, or an order stays.
    if (re.search(r"증시", title or "") and re.search(r"강세|주목", title or "")
            and re.search(r"주목", title or "")
            and not re.search(r"마감|급락|폭락|붕괴|통과|지시", title or "")):
        return True
    if re.search(r"신호|조짐", title or "") and re.search(r"약세|냉각|가격", title or "") and not re.search(
            r"해킹|마감|하회|붕괴|사고|무너", title or ""):
        return True
    return False


def _schedule(title):
    """Travel and an opening ceremony. Announcing that the meeting will happen stays.

    An airport arrival or a return home is the itinerary, including when the
    trip itself was the earlier event. A meeting being gaveled in is the
    calendar of that meeting. An emergency summons, a vote, and a new
    agreement stay.
    """
    if not title or re.search(r"합의|타결|체결|개최|서명|공동성명", title):
        return False
    if re.search(r"순방|개막", title) and re.search(r"대통령|정상", title):
        return True
    if re.search(r"정상회담|정상회의", title) and re.search(r"참석|일정|출발|열릴", title):
        return True
    if (re.search(r"도착|귀국", title) and re.search(r"대통령|공항", title)
            and not re.search(r"사고|사망|해킹|지시|선포", title)):
        return True
    if (re.search(r"개의", title) and re.search(r"회의", title)
            and not re.search(r"의결|가결|통과|부결|소집", title)):
        return True
    return False


def _local_promo(title):
    """A province, a city agency, or a regulator announcing a plan or a class."""
    if re.search(r"규제자유특구|금융교육|배후도시|관문도시", title or ""):
        return True
    return bool(_LOCAL_PR_ACTOR.search(title or "") and re.search(r"도전|조성", title or ""))


def soft_noise(title):
    """True when the headline is commentary, a reaction, or a pitch.

    A roundup, a demand to undo a decision, and a ceremonial visit stay under
    the scout line even if a desk stamps [속보] on them. A rally is the event
    only when the headline says the rally is happening. Criticism that mentions
    the rally stays under the line. A bill, a nomination, a trading halt, or a
    leak keeps the full score unless the headline is only demanding that it be
    undone. 특권 폐지 통과 and an accident during a performance keep the score.
    """
    if not title:
        return False
    if _rally_event(title):
        return False
    if (_speech_only(title) or _market_print(title) or _pitch_or_forecast(title)
            or _outlook_question(title) or _schedule(title)):
        return True
    if _COLUMN_WRAP.search(title):
        return True
    if _SOFT_ROUNDUP.search(title) or (_RECAP_STAT.search(title) and "증발" in title):
        return True
    if _party_talk(title) and not _SOFT_HARD_ACT.search(title):
        return True
    if re.search(r"(?:이번|다음)\s*주", title) and re.search(r"증시|환율", title):
        return True
    if re.search(r"특권", title) and not _SOFT_HARD_ACT.search(title):
        return True
    if re.search(r"출범", title) and re.search(r"회의", title) and not _SOFT_HARD_ACT.search(title):
        return True
    if _SOFT_DEMAND.search(title):
        return True
    if _SOFT_PROMO.search(title) and not _SOFT_HARD_ACT.search(title) and not _PROMO_INCIDENT.search(title):
        return True
    if _local_promo(title) and not _SOFT_HARD_ACT.search(title) and not _PROMO_INCIDENT.search(title):
        return True
    if _OUTLOOK.search(title) and not _SOFT_HARD_ACT.search(title):
        return True
    # A round AUM level breaking is a price stat. An ETF inflow or outflow is the flow.
    if re.search(r"순자산", title) and re.search(r"깨|무너|붕괴", title) and not _SOFT_HARD_ACT.search(title):
        return True
    if _single_name_spike(title):
        return True
    if _TAPE_INTERVIEW.search(title) and re.search(r"interview", title, re.I):
        return True
    if (_COIN_STACK.search(title) and re.search(r"\b(?:Bitcoin|BTC)\b", title)
            and re.search(r"\d{3,}", title) and not _SOFT_HARD_ACT.search(title)):
        return True
    if re.search(r"성공적", title) and re.search(r"수면", title):
        return True
    if _STRESS_REACTION.search(title) and not _SOFT_HARD_ACT.search(title):
        return True
    # A denunciation, pressure for a vote that has not happened, a protocol visit,
    # a photo essay, a correction, or an unverified claim. The rally announcement,
    # the passage, and the nomination stay.
    if re.search(r"규탄", title) and not re.search(r"통과|가결|당론|발의", title):
        return True
    if re.search(r"압박", title) and not re.search(r"통과|가결|당론|재가|임명|발의", title):
        return True
    if re.search(r"시위", title) and not re.search(r"집회", title) and re.search(r"상장|개발중단", title):
        return True
    if re.search(r"전통시장|골목시장|수산시장|건어물시장|민생|물가|분원", title) and re.search(
            r"방문|찾아|찾은", title) and re.search(r"대통령|장관", title):
        if not re.search(r"데이터\s*센터|해킹|화재|사망|착공", title):
            return True
    if re.search(r"시장", title) and re.search(r"방문|찾아|찾은", title) and re.search(r"대통령|장관", title):
        if not re.search(r"데이터\s*센터|자본시장|해킹|화재|사망|착공|전권", title):
            return True
    # A photo stop or a branch lab. The groundbreaking is the event.
    if re.search(r"대통령", title) and re.search(r"기념\s*촬영|현장\s*방문|연구소", title):
        if not re.search(r"데이터\s*센터|착공|해킹|화재|사망|전권|지시", title):
            return True
    if re.search(r"현장\s*점검", title) and not re.search(r"데이터\s*센터|해킹|사고|화재|보안", title):
        return True
    if re.search(r"화보", title) and not re.search(r"해킹|사고|사망", title):
        return True
    if re.search(r"정정", title) and not re.search(r"통과|임명|해킹|기소|발의", title):
        return True
    if re.search(r"\bclaims?\b", title, re.I) and not re.search(
            r"\b(?:sued|arrested|charged|indicted|passed|approved)\b|기소|체포|통과|해킹", title, re.I):
        return True
    if re.search(r"\bundervalued\b|\bovervalued\b|\blive updates\b|\bInstitutional\s*:", title, re.I):
        return True
    if re.search(r"^\[[^\]]*(?:위기|칼럼|전망)[^\]]*\]", title):
        return True
    if re.search(r"유감", title):
        return True
    # A quoted reaction. A strike or a rally that is actually held stays.
    if re.search(r"반발", title) and not re.search(r"파업|점거|연행|체포", title):
        return True
    # An outdoor rally the desk already treats as the event says 장외집회.
    # A stop on the tour, and a candle protest, are not that tape.
    if re.search(r"집회", title) and not re.search(r"장외|촛불", title):
        return True
    if re.search(r"개발\s*속도", title) and not re.search(r"해킹|중단|사고|승인", title):
        return True
    if re.search(r"\bsays\s*$", title or "", re.I):
        return True
    # "The next story is X" is the column. The breach it mentions is not.
    if re.search(r"다음\s*서사", title or ""):
        return True
    # An explainer, a retrospective, or a digest. The move it describes is not.
    if re.search(r"(?:^|\s)Why\b", title or "", re.I) and not re.search(
            r"해킹|hack|breach|통과|임명", title or "", re.I):
        return True
    if re.search(r"\bHistory Says\b|\bLooks Smarter\b|\bNothing Burger\b|\bFantasy\b", title or "", re.I):
        return True
    if re.search(r"\bFrom Its High\b", title or "", re.I):
        return True
    if re.search(r"\bWhat\b.{0,50}\bWorth\b", title or "", re.I):
        return True
    if re.search(r"\bWhat\b.{0,80}\bSays\b", title or "", re.I) and not re.search(
            r"\b(?:passed|approved|hack)\b|해킹|통과", title or "", re.I):
        return True
    if re.search(r"^(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?\s+\d{1,2}:", title or "") and "|" in (title or ""):
        return True
    if re.search(r"\bat a Loss\b", title or "", re.I) and re.search(r"\bReach", title or "", re.I):
        return True
    if re.search(r"오늘의\s*암호화폐", title or ""):
        return True
    if re.search(r"^\[[가-힣]{2,8}로\]", title or ""):
        return True
    if (re.search(r"주목", title or "") and re.search(r"아냐|아니다|아니라", title or "")
            and not re.search(r"해킹|기소|체포", title or "")):
        return True
    coins = re.findall(r"비트코인|이더리움|리플|XRP|도지코인|솔라나", title or "")
    if (len(coins) >= 3 and re.search(r"가능성", title or "")
            and not re.search(r"하회|무너|깨졌|해킹|상장|붕괴", title or "")):
        return True
    if (re.search(r"\bsays\b", title or "", re.I)
            and re.search(r"\bno immediate\b|\bquantum\b", title or "", re.I)
            and not re.search(r"\b(?:names?|naming|pardon|passed|offered|taps?)\b|해킹|임명|통과", title or "", re.I)):
        return True
    # A stop on a state visit. Going home is the event.
    if (re.search(r"오찬|전람관|시찰|참관", title or "") and re.search(r"방문|방중|국빈", title or "")
            and not re.search(r"귀국|마무리|합의|체결|사망|사고|해킹", title or "")):
        return True
    # A feature, a daily wrap, or a letter. The decision those pieces discuss is not.
    if re.search(r"\b(?:Quarterly Letter|Market Today|Price Data)\b|^Behind\b|\bDetail\b", title, re.I):
        return True
    if re.search(r"경고음", title):
        return True
    # "랠리가 끝났다" is the recap. An index print that mentions the rally is the move.
    if re.search(r"효과.{0,20}증발", title or ""):
        return True
    if re.search(r"랠리.{0,24}(?:끝|증발)", title or "") and not re.search(
        r"반도체지수|필라델피아", title or ""):
        return True
    # Cheering a decision already reported is the reaction, not a second event.
    if re.search(r"환호", title):
        return True
    if _BREAKING_MARK.search(title) or _SOFT_HARD_ACT.search(title):
        return False
    return _SOFT_NOISE.search(title) is not None or _COLUMN_BYLINE.search(title) is not None
_EVENT_VERB = re.compile(r"중단|해킹|유출|사임|납입|청문|재가")
_CFO_STOP = {"after", "days", "record", "with", "president", "the", "following", "crypto",
             "catastrophic", "billion", "white", "house", "hack", "before", "from"}


def _cfo_tag(title):
    """Firm plus the CFO exit. Two companies changing CFO the same day stay apart."""
    if not title or not re.search(r"\bCFO\b|최고재무", title):
        return None
    if not re.search(r"\b(?:exits?|replaces?|replaced|steps down)\b|사임|교체|경질|사퇴", title, re.I):
        return None
    for word in re.findall(r"\b[A-Z][A-Za-z0-9]{2,}\b", title):
        if word.lower() in _CFO_STOP or word.upper() == "CFO":
            continue
        return "cfo:" + word.lower()
    hang = re.search(r"([가-힣]{2,10})\s*(?:의\s*)?(?:CFO|최고재무)", title)
    if hang:
        return "cfo:" + hang.group(1)
    return "cfo"


def stress_tag(title):
    """One tag per tape. A reaction is not the tape, and a policy response is its own tape.

    A bill headline that also mentions the opposition protest still belongs to the vote.
    """
    if not title:
        return None
    if re.search(r"지명", title) and re.search(r"장관|청장|수석|총리", title):
        return "nomination"
    if re.search(r"특검", title) and re.search(r"통과|상정|필리버스터|표결|처리", title):
        return "bill"
    if re.search(r"통과", title) and re.search(r"법안|국회|법 ", title):
        return "bill"
    if re.search(r"\b(?:passes|passed)\b", title, re.I) and re.search(r"\b(?:bill|act)\b", title, re.I):
        return "bill"
    if re.search(r"APEC|에이펙|아펙", title, re.I) and re.search(r"정상회담|회담|meeting|summit", title, re.I):
        return "apec-summit"
    if re.search(r"정상회담", title):
        return "summit"
    if re.search(r"FOMC", title, re.I) and re.search(r"차례|축소|번으로", title):
        return "fomc-cal"
    if re.search(r"ETF|etf", title) and re.search(r"유출|이탈|outflow|\bsold\b", title, re.I):
        return "etf-flow"
    if re.search(r"지지율|국정지지", title):
        return "approval"
    if re.search(r"사임|사퇴", title) and re.search(r"대통령", title):
        return "resign"
    if re.search(r"전기요금|전력요금", title) and re.search(r"데이터센터", title):
        return "power"
    if re.search(r"담보비율|반대매매", title):
        return "margin"
    if re.search(r"\bF4\b|시장안정", title):
        return "stabilizer"
    if re.search(r"gpt\s*[- ]?\s*6", title, re.I) and re.search(r"cyber|사이버", title, re.I):
        return "model-cyber"
    if re.search(r"비서실장|chief of staff", title, re.I) and re.search(r"교체|replace", title, re.I):
        return "staff-cos"
    # Same offer, whether the wire says 대변인직 제안 or "offered the press secretary job".
    if re.search(r"대변인|press secretary|spokesman", title, re.I) and re.search(
            r"제안|offer|offered|decline|taps?\b|names?\b|naming|임명|지명|역할|\brole\b|\bjob\b|for press secretary", title, re.I):
        return "press-sec"
    # Same order to investigate, in Korean or English.
    if (re.search(r"법무부|DOJ|Justice Department", title, re.I)
            and re.search(r"조사|probe|look into", title, re.I)
            and re.search(r"지시|orders?|urges|call for|targets?|directs?", title, re.I)):
        return "doj-probe"
    # Same summons. 보안 책임자 and CISO are the same seat.
    # One regulator inspection of the crypto sector: the summons and the later orders.
    if (re.search(r"금감원|금융감독|금융당국", title)
            and re.search(r"가상자산", title)
            and re.search(r"소집|점검|주문|CISO|보안", title)):
        return "ciso-call"
    if re.search(r"CISO|보안\s*책임자", title, re.I) and re.search(r"소집", title):
        return "ciso-call"
    cfo = _cfo_tag(title)
    if cfo:
        return cfo
    # One New York close. The open and a midday tick are not this tape.
    # A close that is the rebound (an up day, dip-buying) stays on that tape.
    if (re.search(r"뉴욕증시|월가", title) or (
            re.search(r"나스닥|Nasdaq|다우|S&P", title) and re.search(r"마감|종가", title))) and re.search(
            r"마감|종가|하락|급락|혼조|↓", title) and not re.search(r"개장|출발|장중", title):
        if not (re.search(r"반등|↑|저가\s*매수", title) and not re.search(r"↓|하락|급락", title)):
            return "us-close"
    # Chips found in a datacenter, including the affair wording of the same find.
    if (re.search(r"엔비디아|Nvidia|AI\s*칩|AI칩", title)
            and re.search(r"데이터\s*센터|반입", title)
            and re.search(r"발견|설치|연결|확인", title)):
        return "chip-find"
    # One lawsuit. The countersuit and the "they stole it" retelling are the same filing.
    if (re.search(r"오픈AI|OpenAI", title, re.I) and re.search(r"애플|Apple", title)
            and re.search(r"소송|맞소|반소", title)):
        return "oa-apple"
    # The affair allegation and the later "who is she" follow-ups.
    if (re.search(r"젠슨|Huang|Jensen|앨리스", title)
            and re.search(r"불륜|간첩|국가안전부|spy", title, re.I)):
        return "spy-probe"
    # The resignation and the interim appointment are one transition.
    # A supply check that mentions the resignation is a different act.
    if (re.search(r"엔비디아|Nvidia|젠슨|Huang|Jensen", title, re.I)
            and re.search(r"사임|사퇴|퇴진|resign|Transition|임시\s*CEO|interim CEO", title, re.I)
            and not re.search(r"점검|공급|확보|추천", title)):
        return "ceo-exit"
    # Remarks from the same exchange visit: the order and the later retellings.
    if re.search(r"대통령", title) and re.search(r"거래소|자본시장|불공정", title):
        return "pres-mkt"
    # The closing print only. Opens and midday ticks are not this tape.
    # A crash that also prints the close is the crash, not a second session.
    if (re.search(r"코스피|코스닥", title)
            and re.search(r"마감|턱걸이", title)
            and not re.search(r"개장|장초반|장중", title)
            and not re.search(r"급락|폭락|붕괴", title)):
        return "kr-close"
    # One slide. A seizure is a different act. An ETF outflow is tagged earlier.
    # The slide has to be the coin's, not a stock that mentions Bitcoin later.
    # One downward break of the same coin. A later round number is the same move.
    # A conditional (risks, 점친) is a forecast, not the break.
    # The coin, then the move. A different asset that merely mentions Bitcoin
    # ("OP drops, trailing Bitcoin") is not this tape. Below needs a price.
    _after = (
        r"하회|하락|급락|약세|무너|추락|붕괴|폭락|lowest|summer low|"
        r"Slides|Tumbles|Slumped|Falls|Drops|Plummets|Breaks Below|Slumps Below|"
        r"Crashes|Implodes|holds below|tanks below|"
        r"Below\s+(?:US)?\$|Below\s+\d{4,}|"
        r"Flash Crash|liquidations?\s+surge|"
        r"깨졌|깨져|밀려|(?<![A-Za-z])down(?![A-Za-z])"
    )
    _before = r"급락|하락|폭락|붕괴|하회|무너|Slides|Tumbles|Slumped|Crashes|Implodes|Flash Crash|liquidations?\s+surge"
    if (re.search(
            rf"(?:비트코인|Bitcoin|\bBTC\b).{{0,64}}(?:{_after})"
            rf"|(?:{_before}).{{0,32}}(?:Bitcoin|\bBTC\b|비트코인)", title, re.I)
            and not re.search(r"강제집행|압류|해킹|hack|breach", title, re.I)
            and not re.search(r"\brisks?\b|\bbraces?\b|\brebounds?\b|\brecovers?\b|점친|조짐|회복", title, re.I)):
        return "btc-slide"
    # "5만 달러 붕괴" is the same coin break when no stock index is named.
    if (re.search(r"만\s*달러", title) and re.search(r"붕괴|깨졌|깨져", title)
            and not re.search(r"코스피|코스닥|증시|주가|삼성|환율|해킹|hack|breach", title, re.I)):
        return "btc-slide"
    # The same person returning to the same job, in any wording.
    # A price break that mentions the return stays on the price tape, checked above.
    # The rally is not the decision, and the Kospi open is not the bitcoin bounce.
    if re.search(r"젠슨|Jensen|Huang", title) and re.search(r"복귀|reinstat|컴백|귀환", title, re.I):
        up = re.search(r"급등|폭등|반등|상승|회복|껑충", title)
        down = re.search(r"급락|폭락|하락|무너|추락|↓", title)
        if re.search(r"코스피|코스닥|사이드\s*카", title):
            if up and not down:
                return "kr-rally"
            if down:
                return "mkt-fade"
        elif re.search(r"비트코인|Bitcoin", title):
            if up and not down:
                return "btc-cheer"
            if down:
                return "mkt-fade"
        elif re.search(r"나스닥|닛케이|증시|반도체지수|필라델피아", title):
            if up and not down:
                return "mkt-cheer"
            if down:
                return "mkt-fade"
        return "ceo-return"
    # The same site visit, including the photo and the later analysis.
    if re.search(r"울산", title) and re.search(r"데이터\s*센터", title):
        return "site-visit"
    # One draft: the ownership cap and the bank-led stablecoin are the same bill.
    if re.search(r"대주주", title) and re.search(r"지분", title) and re.search(r"제한|상한", title):
        return "crypto-bill"
    if re.search(r"스테이블코인", title) and re.search(r"은행", title) and re.search(r"과반|지분", title):
        return "crypto-bill"
    # The fine for a hack, as distinct from the hack.
    if re.search(r"해킹", title) and re.search(r"과징금|배상|무과실", title):
        return "hack-fine"
    # One print of the household mortgage rate making a high.
    if re.search(r"가계대출|주담대", title) and re.search(r"금리", title) and re.search(r"돌파|최고|5%", title):
        return "loan-rate"
    # The policy rate decision, the dissent, and the same-day restatement.
    if re.search(r"기준금리", title) and re.search(r"인상|동결|인하", title) and not re.search(r"전망|베팅|주목", title):
        return "policy-rate"
    if re.search(r"강제집행|압류", title) and re.search(r"가상자산|코인|비트코인|Bitcoin", title, re.I):
        return "crypto-seize"
    if (re.search(r"이민|deport", title, re.I) and re.search(r"트럼프|Trump", title)
            and re.search(r"중간선거|midterm", title, re.I)):
        return "deport-midterm"
    # The closing rebound, not the opening print. 출발/개장 stays its own story.
    if (re.search(r"나스닥|Nasdaq|반도체지수|필라델피아", title, re.I)
            and re.search(r"반등|급등|↑|오른", title)
            and not re.search(r"출발|개장", title)):
        return "us-rebound"
    if _STRESS_REACTION.search(title):
        return None
    # "반도체" alone is not the tape: an oil headline can mention chips in passing.
    if re.search(r"코스피|코스닥|나스닥|삼성전자|SK하이닉스|반도체주", title) and re.search(
            r"서킷\s*브레이커|사이드\s*카|급락|폭락|붕괴|투매|깨져|무너", title):
        return "kr-selloff"
    if re.search(r"반도체\s*(?:급락|폭락|투매|붕괴)", title):
        return "kr-selloff"
    if re.search(r"코스피|코스닥", title) and re.search(
            r"(?:[5-9]|1\d)(?:\.\d+)?\s*%\s*(?:내린|하락|급락|폭락|밀린)", title):
        return "kr-selloff"
    # The same crash, rewritten around the round number instead of the word 급락.
    if re.search(r"코스피|코스닥", title) and re.search(r"5,?000|5천(?:피|선)|오천피", title) and re.search(
            r"붕괴|깨|무너|턱걸이|와르르|검은|급락|폭락|투매", title):
        return "kr-selloff"
    # One reclaim of a round index level. The close of that session stays kr-close.
    if (re.search(r"코스피|코스닥", title) and re.search(r"탈환|회복", title)
            and not re.search(r"급락|폭락|하락|마감", title)):
        return "kr-reclaim"
    if (re.search(r"코스피|코스닥", title) and re.search(r"\d{3,4}\s*선", title)
            and re.search(r"상승|오른", title)
            and not re.search(r"하락|급락|폭락|마감", title)):
        return "kr-reclaim"
    # One state visit. A banquet and a museum stop are the same trip as the departure.
    if (re.search(r"김정은", title) and re.search(r"방중|국빈|톈진|텐진|시진핑", title)
            and re.search(r"귀국|마무리|종료|복귀|오찬|전람|시찰|방문", title)):
        return "nk-visit"
    # One shopping link of the same assistant.
    if re.search(r"닷츠|\bDots\b", title) and re.search(r"쇼핑|연동", title):
        return "dots-shop"
    # One groundbreaking. The president's attendance and the "first shovel" are the same start.
    if re.search(r"착공|첫\s*삽", title) and re.search(r"데이터\s*센터|AIDC|AI데이터", title):
        return "groundbreak"
    # Investors lighting candles over the same crash.
    if re.search(r"촛불", title) and re.search(r"증시|코스피|개미|투자자", title):
        return "candle-mkt"
    # One party rally tour. A candle protest is tagged above and stays apart.
    if re.search(r"장외\s*집회", title):
        return "party-rally"
    # The order to give one person the market brief. A later metaphor does not retitle it.
    if re.search(r"자본시장", title) and re.search(r"위원장|전권|직접\s*보고|직접보고", title):
        return "mkt-chair"
    # Withdrawals coming back after a breach. A column that mentions the hack is not this tape.
    if (re.search(r"입출금|Withdrawals?", title, re.I)
            and re.search(r"재개|복구|Restores?|재오픈|Reopens?", title, re.I)):
        return "withdraw-back"
    return None


def event_verbs(title):
    return set(_EVENT_VERB.findall(title or ""))


_ACT_MAP = (
    ("협력", "partner"), ("손잡", "partner"), ("동맹", "partner"), ("통합", "partner"),
    ("투자", "invest"), ("상속", "inherit"),
    ("강제집행", "seize"), ("압류", "seize"), ("매각", "seize"),
    ("예비심사", "listing"), ("상장예심", "listing"), ("예심", "listing"),
    ("부정행위", "cheat"),
    ("점검", "review"), ("재확인", "review"),
    ("인사", "appoint"), ("승진", "appoint"), ("발탁", "appoint"),
    ("사업부장", "appoint"),
)


def _act_set(title):
    """The thing being done, so two wordings of one partnership can meet."""
    found = set()
    text = title or ""
    for word, key in _ACT_MAP:
        if word in text:
            found.add(key)
    if re.search(r"\binvest", text, re.I):
        found.add("invest")
    return found


# Words that name a sector, not a company, so they don't split one investment.
_ACT_NAME_SKIP = {
    "스타트업", "로봇", "반도체", "글로벌", "시장", "인프라", "시스템", "제조", "현장",
    "한국형", "소버린", "국내", "확대", "데이터", "센터", "모델", "공개",
}


def bill_names(title):
    """The law's own name. 국회 and 통과 are not a name, so two bills stay apart."""
    names = set()
    for m in re.finditer(r"[가-힣]{2,16}법(?:안)?", title or ""):
        w = re.sub(r"안$", "", m.group())
        if len(w) >= 3 and w not in {"법률"}:
            names.add(w)
    for m in re.finditer(r"\b([A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+){0,4})\s+(?:Act|Bill)\b", title or ""):
        names.add(m.group(1).lower())
    if re.search(r"Epstein", title or "", re.I):
        names.add("epstein")
    return names


def offices(title):
    """부처+직위. 법무장관 and 국세청장 are different posts."""
    found = set()
    for m in re.finditer(r"([가-힣]{2,6})?\s*(장관|청장|수석|총리|실장)", title or ""):
        prefix = re.sub(r"[부의]$", "", m.group(1) or "")
        if len(prefix) >= 2:
            found.add(prefix + m.group(2))
    return found


_APPOINT_SKIP = {"대통령", "이재명", "트럼프", "국민의힘", "민주당", "정부", "국회", "후보", "후보자"}


def appointment_people(title):
    """The nominee, not the president who named them."""
    return {e for e in named_entities(title or "")
            if len(e) >= 3 and e not in _APPOINT_SKIP and not e.startswith("후보")
            and not e.endswith(("장관", "청장", "수석", "총리", "실장", "부"))}


def _quote_jaccard(a, b):
    """Overlap of the quoted clause, so two wires carrying the same sentence meet."""
    ba = "".join(_QUOTE_SPAN.findall(a or ""))
    bb = "".join(_QUOTE_SPAN.findall(b or ""))
    ga, gb = _char_trigrams(ba), _char_trigrams(bb)
    if len(ga) < 4 or len(gb) < 4:
        return 0.0
    return jaccard(ga, gb)


def session_signature(title):
    """Index tape: the index leads the headline, and the print has a direction.

    Open, midday, and close stay apart. Up and down stay apart. A reversal
    (전환) counts as the new direction so the bounce does not join the drop.
    """
    head = re.sub(r"^\[[^\]]+\]\s*", "", title or "")[:24]
    idx = None
    for name, rx in _SESSION_INDEX:
        if rx.search(head):
            idx = name
            break
    # A feature that merely mentions the index ("반등을 기다리기") is not a tape.
    if not idx or not re.search(r"\d+(?:\.\d+)?\s*%|개장|마감|장중|[\d,]{4,}", title or ""):
        return None
    up, down = _UP_WORD.search(title or ""), _DOWN_WORD.search(title or "")
    if re.search(r"전환", title or "") and up:
        direction = "up"
    elif up and down:
        direction = "turn"
    elif up:
        direction = "up"
    elif down:
        direction = "down"
    else:
        direction = "flat"
    if re.search(r"개장|출발", title or ""):
        phase = "open"
    elif re.search(r"마감|종가", title or ""):
        phase = "close"
    elif re.search(r"장중", title or ""):
        phase = "intra"
    else:
        phase = "none"
    return (idx, direction, phase)


def _session_compatible(a, b):
    if not a or not b or a[0] != b[0] or a[1] != b[1] or a[1] == "flat":
        return False
    # The closing print stays its own story. Earlier updates may join each other.
    if "close" in (a[2], b[2]) and a[2] != b[2]:
        return False
    return True


def _merge_session(a, b):
    if not a:
        return b
    if not b or not _session_compatible(a, b):
        return a
    phase = a[2] if a[2] != "none" else b[2]
    return (a[0], a[1], phase)


# A one-character surname in a headline is the same person as the Hangul name.
# This is a script map, not a list of people.
_HANJA_SURNAME = str.maketrans({
    "曺": "조", "曹": "조", "李": "이", "金": "김", "朴": "박", "崔": "최",
    "鄭": "정", "姜": "강", "趙": "조", "尹": "윤", "韓": "한", "吳": "오",
    "林": "임", "黃": "황", "黄": "황", "張": "장", "申": "신", "徐": "서",
    "權": "권", "洪": "홍", "安": "안", "宋": "송", "劉": "유", "高": "고",
    "文": "문", "梁": "양", "孫": "손", "白": "백", "許": "허", "丁": "정",
})
# Stems that show up in every briefing. They do not make two matters one event.
_FOLLOW_STEM_STOP = _CONTENT_STOP | set("""
오늘 내일 오전 오후 논의 진행 검토 발표 관련 사건 구성 예정 가능 신속 공정
동시 접수 브리핑 내년 강제 심리 기간 재판 연구 전담 회의 비공개 주심 배당
동시에 착수 밝혔다 말했다 없다 있다 한다 했다 까지 없어 첫 일제 우려 영향
""".split())
_FOLLOW_ORG = (
    ("const-court", re.compile(r"헌재|헌법재판소")),
    ("blue-house", re.compile(r"청와대")),
    ("white-house", re.compile(r"백악관|White House", re.I)),
)
_US_EQUITY = re.compile(r"뉴욕증시|미국증시|월가|나스닥|다우|Nasdaq|Dow")
_OTHER_MARKET = re.compile(r"코스피|코스닥|닛케이|유럽|아시아|亞증시|대만증시")
_SURNAME_ROLE = re.compile(r"([가-힣])(?:대통령|대법원장)")


def _norm_title(title):
    t = (title or "").translate(_HANJA_SURNAME)
    t = t.replace("美", "미국")
    return re.sub(r"미국\s*증시", "미국증시", t)


def _follow_stems(title):
    t = re.sub(r"\[[^\]]*\]", " ", _norm_title(title))
    out = set()
    for w in re.findall(r"[가-힣]{2,}", t):
        w = _peel_particle(w)
        if len(w) >= 2 and w not in _FOLLOW_STEM_STOP:
            out.add(w)
    return out


def _stem_overlap(left, right):
    """Shared matter word. 탄핵 and 탄핵심판 are the same matter; 오늘 is not."""
    for x in left:
        for y in right:
            short, long = (x, y) if len(x) <= len(y) else (y, x)
            if len(short) < 2 or short in _FOLLOW_STEM_STOP:
                continue
            if short == long or short in long:
                return True
    return False


def _us_equity_dir(title):
    t = _norm_title(title)
    # A Kospi close that only mentions the US tape in passing is not that tape.
    if _OTHER_MARKET.search(t) or not _US_EQUITY.search(t):
        return None
    down = bool(re.search(r"급락|폭락|하락|↓", t))
    up = bool(re.search(r"급등|폭등|상승|반등|↑", t))
    if down and up:
        return None
    if down:
        return "down"
    if up:
        return "up"
    return None


def _session_end(title):
    if re.search(r"출발|개장", title or ""):
        return "open"
    if re.search(r"마감|종가", title or ""):
        return "close"
    return "mid"


def _person_and_act(title):
    t = _norm_title(title)
    # A trailing particle means the token is a phrase, not a person's name.
    names = {n for n in named_entities(t)
             if re.fullmatch(r"[가-힣]{3}", n) and n[-1] not in "은는이가을를의도에"}
    surnames = set(_SURNAME_ROLE.findall(t))
    acts = {w for w in _follow_stems(t) if len(w) >= 3 and w not in names}
    return names, surnames, acts


# Offices and bodies. A shared role is not a shared speaker.
_OFFICE_ACTOR = re.compile(
    r"(?:원장|대행|총장|장관|법원|지법|의원|위원장|위원|대통령|청장|특검|회의|대표회)$")
_SIDE_PARTY = re.compile(r"([가-힣]{2,6})\s*측")
_COIN_ASSET = (
    ("btc", re.compile(r"비트코인|Bitcoin|\bBTC\b", re.I)),
    ("eth", re.compile(r"이더리움|Ethereum|\bETH\b", re.I)),
    ("xrp", re.compile(r"리플|\bXRP\b", re.I)),
)
_LEVEL_NUM = re.compile(
    r"(\d+\s*만\s*\d{0,4}|\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{4,}(?:\.\d+)?)\s*(?:달러|\$)?")
_LEVEL_UP = re.compile(r"돌파|넘어|웃돌|재돌파")
_LEVEL_DOWN = re.compile(r"붕괴|하회|깨졌|깨져|무너|밑돌")


def _side_party(title):
    """The named side issuing the briefing. 이름측 and 이름 측 are the same speaker."""
    return {m.group(1) for m in _SIDE_PARTY.finditer(_norm_title(title))}


def _actor_tokens(title):
    """Hangul names long enough to be a speaker or a group. Offices stay out."""
    out = set()
    for w in named_entities(_norm_title(title)):
        if not re.fullmatch(r"[가-힣]{3,8}", w):
            continue
        if w.endswith("측") and len(w) >= 4:
            w = w[:-1]
        if w in _CONTENT_STOP or w in _FOLLOW_STEM_STOP or _OFFICE_ACTOR.search(w):
            continue
        out.add(w)
    return out


def _norm_level_num(raw):
    s = re.sub(r"[\s,]", "", raw or "")
    m = re.fullmatch(r"(\d+)만(\d*)", s)
    if m:
        return str(int(m.group(1)) * 10000 + int(m.group(2) or 0))
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return s
    return None


def _level_cross(title):
    """The coin, the round level, and the direction. A new level is a new print."""
    t = title or ""
    asset = next((key for key, pat in _COIN_ASSET if pat.search(t)), None)
    if not asset:
        return None
    up, down = bool(_LEVEL_UP.search(t)), bool(_LEVEL_DOWN.search(t))
    if up == down:
        return None
    found = None
    for m in _LEVEL_NUM.finditer(t):
        level = _norm_level_num(m.group(1))
        if level and (found is None or len(level) >= len(found)):
            found = level
    if not found:
        return None
    return (asset, found, "up" if up else "down")


def _same_level_cross(a, b):
    left, right = _level_cross(a), _level_cross(b)
    return bool(left and left == right)


def _same_march(a, b):
    """The same street march, including a later start from the same gathering.

    The verb alone is not enough. A price tape that says 행진 is a different use.
    """
    if not (re.search(r"행진", a or "") and re.search(r"행진", b or "")):
        return False
    if re.search(r"코스피|코스닥|비트코인|증시", a or "") or re.search(
            r"코스피|코스닥|비트코인|증시", b or ""):
        return False
    if _same_group_act(a, b):
        return True
    left = _follow_stems(a) - {"행진", "도보행진", "교복행진"}
    right = _follow_stems(b) - {"행진", "도보행진", "교복행진"}
    same_place = bool(re.search(r"국회", a or "") and re.search(r"국회", b or ""))
    if _stem_overlap(left, right) and (same_place or (_actor_tokens(a) & _actor_tokens(b))):
        return True
    return bool(same_place and re.search(r"탄핵", a or "") and re.search(r"탄핵", b or ""))


def _later_bulletin(title, prev):
    """A later bulletin of a matter the desk already stamped.

    The first [속보] keeps the bonus when the earlier copy was not itself a bulletin.
    """
    if not _same_followup(title, prev):
        return False
    if soft_noise(prev) and not soft_noise(title):
        return False
    if _breaking_kw(title) and not _breaking_kw(prev):
        return False
    return True


def _same_group_act(a, b):
    """The same group repeating the same street action. A shared guest is not this."""
    if not (_actor_tokens(a) & _actor_tokens(b)):
        return False
    return any(verb in (a or "") and verb in (b or "") for verb in ("행진", "집회", "농성", "시위"))


def _same_followup(a, b):
    """Same subject and the same matter, after surname and market spelling differences.

    A later briefing, a later print of the same move, or the same person's same
    act. A different matter (an approval rating, another court's meeting, another
    region's selloff) is not this. The same side speaking twice, the same group
    repeating a march, and the same coin crossing the same level are this too.
    """
    if not a or not b:
        return False
    # Different laws and different posts stay apart, even with the same president.
    tag_a, tag_b = stress_tag(a), stress_tag(b)
    if tag_a == "bill" and tag_b == "bill":
        left, right = bill_names(a), bill_names(b)
        if left and right and not (left & right):
            return False
    if tag_a == "nomination" and tag_b == "nomination":
        if not (offices(a) & offices(b) or appointment_people(a) & appointment_people(b)):
            return False
    na, nb = _norm_title(a), _norm_title(b)
    orgs_a = {key for key, pat in _FOLLOW_ORG if pat.search(na)}
    orgs_b = {key for key, pat in _FOLLOW_ORG if pat.search(nb)}
    if orgs_a & orgs_b and _stem_overlap(_follow_stems(a), _follow_stems(b)):
        return True
    da, db = _us_equity_dir(a), _us_equity_dir(b)
    # An open is not the close. Two prints of the same move, neither of them the open, are.
    if da and da == db and _session_end(a) != "open" and _session_end(b) != "open":
        return True
    names_a, sur_a, acts_a = _person_and_act(a)
    names_b, sur_b, acts_b = _person_and_act(b)
    same_person = bool(names_a & names_b) or any(
        n.startswith(s) for s in sur_a for n in names_b) or any(
        n.startswith(s) for s in sur_b for n in names_a)
    if same_person and (acts_a & acts_b):
        return True
    if _side_party(a) & _side_party(b):
        return True
    if _same_group_act(a, b):
        return True
    if _same_level_cross(a, b):
        return True
    if _same_march(a, b):
        return True
    return False


def _breaking_kw(title):
    return max(
        [w for kwd, w in CFG["breaking_keywords"].items() if kw_regex(kwd).search(title or "")] or [0])


def find_cluster(recent, lang, toks, topic, salient, content=None, grams=None, entities=None, publisher=None, title=""):
    """Return an existing item id to merge into, or None.

    Title Jaccard misses paraphrases ('돼지 눈' vs '국민은 전부 돼지'). Those
    share salient entities. A new fact token (보상, 사망, 피소) starts a new row
    so a follow-up is not swallowed by the first headline.

    A second path merges outlet rewrites: character trigrams or content-word
    overlap, and a lower bar when the headlines also share a proper name that
    is not already spread across many different stories in the window.
    """
    dedup = CFG.get("filters", {}).get("dedup", {})
    if not dedup:
        return None
    win = timedelta(hours=CFG["cluster_window_hours"])
    t_thr = CFG["title_similarity"]["bigram_jaccard" if lang == "ko" else "word_jaccard"]
    soft = dedup.get("title_jaccard_with_shared", 0.38)
    min_shared = dedup.get("min_shared_salient", 2)
    sal_need = dedup.get("salient_jaccard", 0.5)
    new_facts = set(dedup.get("new_fact_tokens", []))
    tri_high = dedup.get("char_trigram_jaccard", 0.34)
    tok_high = dedup.get("content_jaccard", 0.40)
    tri_mid = dedup.get("entity_char_trigram", 0.16)
    tok_mid = dedup.get("entity_content_jaccard", 0.22)
    max_df = dedup.get("max_entity_cluster_df", 8)
    # Subset merge must name a real entity. {trump} alone must not swallow every Trump story.
    # People (trump, 대통령) are in many unrelated stories, so they cannot be the reason
    # a narrower headline is swallowed by a broader one.
    subset_anchors = {"binance", "ustech", "nasdaq", "intel", "kospi", "kosdaq",
                      "altman", "samsung", "sk", "openai", "oil", "anthropic",
                      "tether", "coinbase", "upbit", "polymarket", "pig", "multiculture",
                      "basicincome", "tax", "denuclear", "diplomat"}
    content = content or set()
    grams = grams or set()
    entities = entities or set()
    nums = specific_numbers(title)
    sess = session_signature(title)
    ent_df = {}
    for rec in recent:
        if now() - rec[3] > win:
            continue
        for ent in (rec[8] if len(rec) > 8 else ()):
            ent_df[ent] = ent_df.get(ent, 0) + 1
    best, bj = None, 0.0
    for rec in recent:
        rid, rlang, rtoks, rfs, rtopic, rsal = rec[:6]
        rcontent = rec[6] if len(rec) > 6 else set()
        rgrams = rec[7] if len(rec) > 7 else set()
        rentities = rec[8] if len(rec) > 8 else set()
        rpub = rec[9] if len(rec) > 9 else None
        rtitle = rec[10] if len(rec) > 10 else ""
        rnums = rec[11] if len(rec) > 11 else specific_numbers(rtitle)
        rsess = rec[12] if len(rec) > 12 else session_signature(rtitle)
        if now() - rfs > win:
            continue
        # A column does not become the event, and the event does not climb into
        # a column that arrived first. A softer retelling of the same act may
        # still join the event already stored.
        incoming_soft = soft_noise(title)
        stored_soft = soft_noise(rtitle)
        soft_mismatch = incoming_soft != stored_soft
        same_topic = rtopic == topic
        # 보상 / 사망 / 피소 / ETF flows are a different development in either direction.
        # The countersuit's "theft" is the claim in the filing, not a second breach.
        if (salient ^ rsal) & new_facts:
            if stress_tag(title) != "oa-apple" or stress_tag(rtitle) != "oa-apple":
                continue
        # A later briefing or a later print of the same move joins the first line
        # even when a surname is written in Hanja or the index is named differently.
        if _same_followup(title, rtitle):
            if not (soft_mismatch and not (incoming_soft and not stored_soft)):
                if bj < 50:
                    best, bj = rid, 50
                continue
        # A Trump reaction ("모른다", "주시") is not the hack headline.
        # 이재명 / 대통령 are spelled too many ways to use the same gate.
        if (salient ^ rsal) & {"trump"}:
            continue
        core_new, core_old = salient - new_facts, rsal - new_facts
        ents = subset_anchors | {"btc", "eth", "nk", "krindex"}
        # Binance's compensation and Polymarket's compensation are different incidents.
        # A single selloff tape may name the index in one headline and a chipmaker in another.
        tag_early, rtag_early = stress_tag(title), stress_tag(rtitle)
        # Different laws, or a different post and a different person, are not one tape
        # even when both headlines say 국회 통과 or 지명.
        if tag_early == "bill" and rtag_early == "bill":
            left, right = bill_names(title), bill_names(rtitle)
            if left and right and not (left & right):
                continue
        if tag_early == "nomination" and rtag_early == "nomination":
            same_post = bool(offices(title) & offices(rtitle)) or bool(
                appointment_people(title) & appointment_people(rtitle))
            if not same_post:
                continue
        same_tape = bool(tag_early and tag_early == rtag_early and tag_early not in {"summit", "bill", "nomination"})
        if tag_early == "bill" and rtag_early == "bill":
            same_tape = bool(bill_names(title) & bill_names(rtitle))
        if tag_early == "nomination" and rtag_early == "nomination":
            same_tape = bool(offices(title) & offices(rtitle)) or bool(
                appointment_people(title) & appointment_people(rtitle))
        if (core_new & ents) and (core_old & ents) and not (core_new & ents & core_old) and not same_tape:
            continue
        # A bitcoin slide does not join a closing print, and a closing print does not
        # join a stock rout, just because the words overlap. A tagged headline also
        # does not climb onto an untagged story that merely shares a name.
        if tag_early and tag_early != rtag_early:
            continue
        shared = core_new & core_old
        union = core_new | core_old
        sj = (len(shared) / len(union)) if union else 0.0
        smaller, larger = (core_new, core_old) if len(core_new) <= len(core_old) else (core_old, core_new)
        named_subset = len(smaller) >= 2 and smaller <= larger and bool(smaller & subset_anchors)
        # "A $6.4 billion hack" with no exchange name still belongs to the Binance cluster.
        anon_hack = smaller <= {"hack", "btc", "eth"} and "binance" in larger and "hack" in smaller
        subset_hit = named_subset or anon_hack
        # Two Binance-hack headlines are one incident even when one also names
        # Bitcoin or North Korea and the salient Jaccard falls under 0.5.
        # Altman-Samsung and Altman-SK are each one meeting. Denuclearization
        # headlines from the same day are one announcement.
        same_incident = (
            {"binance", "hack"} <= shared
            or ("altman" in shared and bool(shared & {"samsung", "sk"}))
            or "denuclear" in shared
        )
        # hack/vasset/selloff alone are too common to glue unrelated stories together.
        generic = {"hack", "vasset", "selloff"}
        salient_hit = subset_hit or same_incident or (
            len(shared) >= min_shared and sj >= sal_need and bool(shared - generic)
        )
        j = jaccard(toks, rtoks) if rlang == lang else 0.0
        title_hit = same_topic and rlang == lang and (j >= t_thr or (j >= soft and len(shared) >= 1))
        inter = content & rcontent
        uni = content | rcontent
        cjac = (len(inter) / len(uni)) if uni else 0.0
        gj = jaccard(grams, rgrams)
        shared_names = entities & rentities
        # A name already sitting on many separate stories is not one event.
        distinctive = {e for e in shared_names if ent_df.get(e, 0) <= max_df}
        cross_outlet = bool(publisher and rpub and publisher != rpub)
        high = gj >= tri_high or cjac >= tok_high
        mid = gj >= tri_mid or (cjac >= tok_mid and len(inter) >= 2)
        # Disjoint names are different events unless the wording itself matches.
        disjoint = bool(entities and rentities and not shared_names)
        entity_hit = bool(distinctive) and mid and cross_outlet and not disjoint
        content_hit = (high or entity_hit) and not (disjoint and not high)
        # A shared print (1.62, 36.9, 5,637) or the same quoted sentence, or the
        # same index tape in the same direction. Opposite sessions do not glue.
        sessions_clash = bool(sess and rsess and not _session_compatible(sess, rsess))
        number_hit = bool(nums and rnums and (nums & rnums)) and same_topic and not sessions_clash
        session_hit = _session_compatible(sess, rsess)
        quote_hit = _quote_jaccard(title, rtitle) >= dedup.get("quote_jaccard", 0.34)
        tag, rtag = stress_tag(title), stress_tag(rtitle)
        stress_hit = bool(tag and tag == rtag and tag not in {"summit", "bill", "nomination"})
        if tag == "summit" and rtag == "summit":
            # Same meeting only when the place or guest is shared. The office title is not a place.
            stress_hit = bool(entities & rentities)
        if tag == "bill" and rtag == "bill":
            stress_hit = bool(bill_names(title) & bill_names(rtitle))
        if tag == "nomination" and rtag == "nomination":
            stress_hit = bool(offices(title) & offices(rtitle)) or bool(
                appointment_people(title) & appointment_people(rtitle))
        # A repeated halt, leak, resignation, or payment can name the company in
        # every headline, so the name is no longer "rare". The shared verb keeps
        # it to one event. Ordinary words never become names.
        verb_hit = bool(event_verbs(title) & event_verbs(rtitle)) and any(len(e) >= 3 for e in shared_names)
        # Same companies or people and the same act (a partnership, an investment,
        # a seizure). One very common name is not enough.
        acts = _act_set(title) & _act_set(rtitle)
        shared_core = {e for e in shared_names if len(e) >= 3 and e not in _ACT_NAME_SKIP}
        # Same company and the same act. Two names with no shared act are not one event,
        # so a password bug and a bank pulling the same product stay apart.
        name_act = bool(acts) and bool(shared_core)
        if soft_mismatch:
            if not (incoming_soft and not stored_soft and (name_act or stress_hit or verb_hit)):
                continue
            salient_hit = title_hit = content_hit = False
            number_hit = session_hit = quote_hit = False
        if not same_topic and not content_hit and not session_hit and not quote_hit and not stress_hit and not verb_hit and not name_act:
            # Same event on two beats: the Nasdaq drop on the tech feed and the markets feed.
            cross = len(shared) >= 3 or bool(shared & {"nasdaq", "intel", "ustech", "krindex", "binance", "altman"})
            if not cross:
                continue
        if salient_hit or title_hit or content_hit or number_hit or session_hit or quote_hit or stress_hit or verb_hit or name_act:
            score = len(shared) + (1.5 if "binance" in rsal and "hack" in salient else 0) + sj
            if content_hit or number_hit or session_hit or quote_hit or stress_hit or verb_hit or name_act:
                score += 1 + len(distinctive) + max(gj, cjac)
            if number_hit or session_hit or quote_hit or stress_hit or verb_hit or name_act:
                score += 1
            # The same tape beats a headline that only shares a few words.
            if stress_hit:
                score += 10
            if title_hit:
                score += j
            if score > bj:
                best, bj = rid, score
    return best


_LEVEL_BREAK = re.compile(r"깨졌|깨져|하회|무너|붕괴|Below|Breaks Below|Slumps Below", re.I)


def _headline_preference(stored, incoming):
    """Keep the level break, the reclaim, the departure, or the naming on the tape."""
    st, it = stress_tag(stored), stress_tag(incoming)
    if not st or st != it:
        return None
    if st == "btc-slide":
        def named(text):
            return bool(re.search(r"깨졌|깨져", text or ""))
        sn, inn = named(stored), named(incoming)
        sc, ic = bool(_LEVEL_BREAK.search(stored or "")), bool(_LEVEL_BREAK.search(incoming or ""))
        # The first round-number break stays. A later print of how far it fell does not.
        if sn != inn:
            return "stored" if sn else "incoming"
        if sc != ic:
            return "stored" if sc else "incoming"
        if sc and ic:
            # A stock headline that also names the coin is not the coin's line.
            def marketish(text):
                return bool(re.search(r"나스닥|증시|코스피|코스닥|다우", text or ""))
            sm, im = marketish(stored), marketish(incoming)
            if sm != im:
                return "incoming" if sm else "stored"
            return "stored"
    elif st == "kr-reclaim":
        sb, ib = "탈환" in (stored or ""), "탈환" in (incoming or "")
        if sb and not ib:
            return "stored"
        if ib and not sb:
            return "incoming"
    elif st == "nk-visit":
        def home(text):
            return bool(re.search(r"귀국|마무리", text or ""))
        if home(stored) and not home(incoming):
            return "stored"
        if home(incoming) and not home(stored):
            return "incoming"
    elif st == "press-sec":
        def named(text):
            return bool(re.search(r"\bnames\b", text or "")) and not re.search(r"\bsays\b", text or "", re.I)
        if named(stored) and not named(incoming):
            return "stored"
        if named(incoming) and not named(stored):
            return "incoming"
    elif st == "us-close":
        def closed(text):
            return bool(re.search(r"마감", text or ""))
        if closed(stored) and not closed(incoming):
            return "stored"
        if closed(incoming) and not closed(stored):
            return "incoming"
    return None


def headline_rank(title):
    """Keyword weight plus a breaking marker. Used to keep the clearest headline."""
    best_kw = 0.0
    for topic in CFG["topics"].values():
        best_kw = max(best_kw, kw_score(title, topic["keywords"])[0])
    bk = max([w for kwd, w in CFG["breaking_keywords"].items() if kw_regex(kwd).search(title)] or [0])
    return best_kw + bk


def score_item(row, src_weight, kw, eng, cluster_n, followup=False):
    reasons = [f"src{src_weight:g}"]
    s = src_weight
    k = min(kw[0], 5.0)
    if k:
        s += k; reasons.append(f"kw+{k:g}({','.join(kw[1][:5])})")
    # The first bulletin of a subject keeps the breaking bonus. A later one does not.
    if not followup:
        bk = _breaking_kw(row["title"])
        if bk:
            s += bk; reasons.append(f"breakingkw+{bk:g}")
    pub = datetime.fromisoformat(row["published"])
    age_h = max((now() - pub).total_seconds() / 3600, 0.25)
    if eng:
        if "move_pct" in eng:
            m = abs(eng["move_pct"])
            b = 6.0 if m >= CFG["crypto_price"]["breaking_move_pct"] else 2.0
            s += b; reasons.append(f"price{eng['move_pct']:+.1f}%+{b:g}")
        else:
            pph = eng.get("points", 0) / max(age_h, 0.5)
            cph = eng.get("comments", 0) / max(age_h, 0.5)
            div = 25.0 if row["source"].startswith("HackerNews") else 500.0
            vb = round(min(6.0, pph / div) + min(2.0, cph / div), 2)
            if vb >= 0.1:
                s += vb; reasons.append(f"velocity+{vb:g}({pph:.0f}pts/h)")
    if cluster_n > 1:
        cb = min(6.0, 1.5 * (cluster_n - 1))
        s += cb; reasons.append(f"cluster{cluster_n}+{cb:g}")
    if row.get("reprint"):
        reasons.append("reprint")
    elif age_h <= 1:
        s += 1; reasons.append("fresh+1")
    elif age_h > 18:
        s -= 3; reasons.append("old-3")
    elif age_h > 6:
        s -= 2; reasons.append("old-2")
    if row["topic"] == "other":
        s -= 3; reasons.append("offtopic-3")
    # Commentary, party reactions, and product pitches stay stored, under the scout line.
    if soft_noise(row.get("title") or "") or row.get("reprint") or followup:
        s = min(s, 7.4); reasons.append("softcap" if not followup else "followcap")
    return round(s, 2), " ".join(reasons), age_h


_STALE_TAGS = {"etf-flow", "us-rebound", "press-sec", "doj-probe", "apec-summit"}


def _older_titles(con, skip_id=None):
    """Titles stored between 20h and 96h ago. skip_id is the row being updated."""
    fresh_cut = (now() - timedelta(hours=20)).isoformat()
    old = (now() - timedelta(hours=96)).isoformat()
    for iid, prev in con.execute(
            "SELECT id, title FROM items WHERE first_seen<? AND first_seen>?", (fresh_cut, old)):
        if skip_id is not None and iid == skip_id:
            continue
        yield prev


def _snub_tag(title):
    """The same refusal, restated. Not a stress tag: joining it would age the original row."""
    if (re.search(r"김정은", title or "") and re.search(r"트럼프|Trump", title or "")
            and re.search(r"만남|대화|외면|회담", title or "")):
        return "nk-talk"
    return None


def stale_event(con, title, skip_id=None):
    """The same act, or the same percent, already stored earlier than this window.

    A live index level is not a reprint. A 4.2% semiconductor print the next day is.
    The row being rescored is not evidence of itself. A snub repeated later the
    same day is a reprint even inside the usual 20 hour gap, and it stays its own row.
    """
    if con is None or not title:
        return False
    if _snub_tag(title):
        cut = (now() - timedelta(hours=8)).isoformat()
        old = (now() - timedelta(hours=96)).isoformat()
        for iid, prev in con.execute(
                "SELECT id, title FROM items WHERE first_seen<? AND first_seen>?", (cut, old)):
            if skip_id is not None and iid == skip_id:
                continue
            if _snub_tag(prev):
                return True
    tag = stress_tag(title)
    pcts = set(re.findall(r"(\d+\.\d+)\s*%", title))
    level = _level_cross(title)
    march = bool(re.search(r"행진", title or ""))
    if tag not in _STALE_TAGS and not pcts and not level and not march:
        return False
    for prev in _older_titles(con, skip_id):
        if tag in _STALE_TAGS and stress_tag(prev) == tag:
            return True
        if pcts and pcts & set(re.findall(r"(\d+\.\d+)\s*%", prev or "")):
            return True
        # The same coin crossing the same level, or the same march continuing,
        # is a reprint even after the 24-hour cluster window. The first bulletin
        # stays when the earlier copy was not itself a bulletin.
        if level and _same_level_cross(title, prev) and (
                _breaking_kw(prev) or not _breaking_kw(title)):
            return True
        if march and _same_march(title, prev) and (
                _breaking_kw(prev) or not _breaking_kw(title)):
            return True
    return False


# ---------------------------------------------------------------- hooks / outputs
def fire_webhook(item):
    """Wake a bot for a breaking item. No-op unless WEBHOOK_URL is set."""
    url = os.environ.get("WEBHOOK_URL")
    if not url:
        return False
    try:
        data = json.dumps(item, ensure_ascii=False).encode()
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10).read()
        return True
    except Exception as e:
        log(f"webhook error: {e}")
        return False


def append_jsonl(rec):
    with open(CAND, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def item_record(con, iid, event):
    r = con.execute("SELECT id,title,url,source,publisher,topic,published,first_seen,engagement,cluster_sources,score,reason,queue FROM items WHERE id=?", (iid,)).fetchone()
    keys = "id title url source publisher topic published first_seen engagement cluster_sources score reason queue".split()
    d = dict(zip(keys, r))
    d["engagement"] = json.loads(d["engagement"]) if d["engagement"] else None
    d["cluster_sources"] = json.loads(d["cluster_sources"])
    d["event"] = event
    d["logged_at"] = now().isoformat()
    return d


def maybe_fire(con, iid, age_h, kw_points=0.0, engagement=None):
    r = con.execute("SELECT score,topic,fired FROM items WHERE id=?", (iid,)).fetchone()
    score, topic, fired = r
    move = abs((engagement or {}).get("move_pct") or 0)
    price_break = move >= CFG["crypto_price"]["breaking_move_pct"]
    kw_ok = kw_points >= CFG.get("breaking_min_keyword_score", 1.0) or price_break
    is_break = score >= CFG["breaking_threshold"] and age_h <= CFG["breaking_max_age_hours"] and topic != "other" and kw_ok
    if is_break and not fired:
        con.execute("UPDATE items SET queue='breaking', fired=1 WHERE id=?", (iid,))
        rec = item_record(con, iid, "breaking")
        sent = fire_webhook(rec)
        with open(BREAK_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": datetime.now(KST).isoformat(timespec="seconds"), "topic": rec["topic"],
                                "title": rec["title"], "url": rec["url"], "score": rec["score"],
                                "reason": rec["reason"], "webhook_sent": sent}, ensure_ascii=False) + "\n")
        return True
    return False


# ---------------------------------------------------------------- main cycle
def process(con, src, items, recent, stats):
    max_age = timedelta(hours=CFG["max_item_age_hours"])
    for it in items:
        title = clean_title(it["title"])
        if not title:
            continue
        if noise_title(title, it.get("url") or "", it.get("publisher") or ""):
            stats["noise"] += 1
            continue
        pub = it["published"] or now()
        if pub > now() + timedelta(minutes=10):
            pub = now()
        if now() - pub > max_age:
            stats["too_old"] += 1
            continue
        un = it["url"] if it["url"].startswith("signal://") else norm_url(it["url"])
        lang, toks = title_tokens(title)
        topic, kw = classify(title, src["topic"])
        if not passes_relevance(topic, kw, title):
            stats["offtopic"] += 1
            continue
        salient = salient_tokens(title)
        content = content_tokens(title)
        grams = _char_trigrams(title)
        entities = named_entities(title)
        publisher = it.get("publisher") or src["name"]
        ts = now().isoformat()
        ex = con.execute("SELECT item_id FROM aliases WHERE url_norm=?", (un,)).fetchone()
        target = ex[0] if ex else None
        if target is None:
            target = find_cluster(recent, lang, toks, topic, salient, content, grams, entities, publisher, title)
            if target is not None:
                con.execute("INSERT OR IGNORE INTO aliases VALUES(?,?)", (un, target))
        if target is not None:
            # existing story: merge source into cluster, refresh engagement, rescore.
            # A clearer rewrite (속보, higher keyword weight) replaces the displayed
            # title and url. url_norm stays the first copy so the row identity holds.
            row = con.execute(
                "SELECT title,source,topic,published,engagement,cluster_sources,url FROM items WHERE id=?",
                (target,)).fetchone()
            cs = set(json.loads(row[5]))
            key = it["publisher"] or src["name"]
            changed = key not in cs
            cs.add(key)
            eng = json.loads(row[4]) if row[4] else None
            if it["engagement"] and row[1] == src["name"]:
                eng = it["engagement"]; changed = True
            better = headline_rank(title) > headline_rank(row[0])
            pref = _headline_preference(row[0], title)
            if pref == "stored":
                better = False
            elif pref == "incoming":
                better = True
            # A pitch that retells the event joins the row. It does not replace the headline.
            # Neither does a headline that drops the tape's tag: later copies find the row by that tag.
            if _same_followup(row[0], title):
                stored_break = _breaking_kw(row[0]) > 0
                incoming_break = _breaking_kw(title) > 0
                if incoming_break and not stored_break:
                    better = True
                else:
                    better = False
            if better and soft_noise(title) and not soft_noise(row[0]):
                better = False
            if better and stress_tag(row[0]) and stress_tag(title) != stress_tag(row[0]):
                better = False
            if not changed and not better:
                stats["dup"] += 1
                continue
            stats["merged"] += 1
            display_title = title if better else row[0]
            display_url = it["url"] if better and it.get("url") else row[6]
            r = dict(title=display_title, source=row[1], topic=row[2], published=row[3],
                     reprint=stale_event(con, display_title, skip_id=target))
            ftopic = CFG["topics"].get(row[2])
            kw2 = kw_score(display_title, ftopic["keywords"]) if ftopic else (0.0, [])
            w = next((s["weight"] for s in CFG["sources"] if s["name"] == row[1]), 1.0)
            sc, reason, age_h = score_item(r, w, kw2, eng, len(cs))
            if better:
                con.execute("""UPDATE items SET title=?, url=?, lang=?, tokens=?, cluster_sources=?, engagement=?,
                               score=?, reason=?, last_update=? WHERE id=?""",
                            (display_title, display_url, lang, json.dumps(sorted(toks), ensure_ascii=False),
                             json.dumps(sorted(cs), ensure_ascii=False), json.dumps(eng) if eng else None,
                             sc, reason, ts, target))
                for i, rec in enumerate(recent):
                    if rec[0] == target:
                        # Narrow to names both headlines use, so a roundup that adds
                        # a second event cannot become the hub for that event.
                        old_ent = rec[8] if len(rec) > 8 else set()
                        shared_ent = (old_ent & entities) if old_ent and entities else (old_ent or entities)
                        old_nums = rec[11] if len(rec) > 11 else set()
                        new_nums = specific_numbers(title)
                        # The displayed headline may be the first copy that actually prints the figure.
                        kept_nums = (old_nums & new_nums) or new_nums or old_nums
                        kept_sess = _merge_session(rec[12] if len(rec) > 12 else None, session_signature(title))
                        recent[i] = (target, lang, toks, rec[3], rec[4], salient, content, grams,
                                     shared_ent, rec[9] if len(rec) > 9 else publisher,
                                     title, kept_nums, kept_sess)
                        break
            else:
                con.execute("UPDATE items SET cluster_sources=?, engagement=?, score=?, reason=?, last_update=? WHERE id=?",
                            (json.dumps(sorted(cs), ensure_ascii=False), json.dumps(eng) if eng else None, sc, reason, ts, target))
                for i, rec in enumerate(recent):
                    if rec[0] == target:
                        old_ent = rec[8] if len(rec) > 8 else set()
                        shared_ent = (old_ent & entities) if old_ent and entities else (old_ent or entities)
                        old_nums = rec[11] if len(rec) > 11 else set()
                        kept_nums = (old_nums & specific_numbers(title)) if old_nums else specific_numbers(title)
                        kept_sess = _merge_session(rec[12] if len(rec) > 12 else None, session_signature(title))
                        kept_title = rec[10] if len(rec) > 10 else title
                        recent[i] = (*rec[:8], shared_ent, rec[9] if len(rec) > 9 else publisher,
                                     kept_title, kept_nums, kept_sess)
                        break
            if maybe_fire(con, target, age_h, kw2[0], eng):
                stats["breaking"] += 1
                append_jsonl(item_record(con, target, "upgraded_breaking"))
            continue
        # new story
        r = dict(title=title, source=src["name"], topic=topic, published=pub.isoformat(),
                 reprint=stale_event(con, title))
        cs = [it["publisher"] or src["name"]]
        win = timedelta(hours=CFG["cluster_window_hours"])
        followup = any(
            _later_bulletin(title, prev)
            for rec in recent if now() - rec[3] <= win
            for prev in [rec[10] if len(rec) > 10 else ""])
        sc, reason, age_h = score_item(r, src["weight"], kw, it["engagement"], 1, followup=followup)
        cur = con.execute("""INSERT INTO items(url_norm,url,title,lang,tokens,source,publisher,topic,published,first_seen,last_update,
                     engagement,cluster_sources,score,reason,queue) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'batch')""",
                          (un, it["url"], title, lang, json.dumps(sorted(toks), ensure_ascii=False), src["name"], it["publisher"],
                           topic, pub.isoformat(), ts, ts, json.dumps(it["engagement"]) if it["engagement"] else None,
                           json.dumps(cs, ensure_ascii=False), sc, reason))
        iid = cur.lastrowid
        con.execute("INSERT OR IGNORE INTO aliases VALUES(?,?)", (un, iid))
        recent.append((iid, lang, toks, now(), topic, salient, content, grams, entities, publisher,
                        title, specific_numbers(title), session_signature(title)))
        stats["new"] += 1
        fired = maybe_fire(con, iid, age_h, kw[0], it["engagement"])
        if fired:
            stats["breaking"] += 1
        append_jsonl(item_record(con, iid, "new"))


def run_cycle():
    con = db()
    cyc = int((con.execute("SELECT v FROM meta WHERE k='cycle'").fetchone() or ["0"])[0]) + 1
    con.execute("INSERT OR REPLACE INTO meta VALUES('cycle',?)", (str(cyc),))
    con.commit()
    log(f"=== cycle {cyc} start ===")
    since = (now() - timedelta(hours=CFG["cluster_window_hours"])).isoformat()
    recent = []
    for r in con.execute(
            "SELECT id,lang,tokens,first_seen,topic,title,publisher FROM items WHERE first_seen>=?", (since,)):
        recent.append((r[0], r[1], set(json.loads(r[2])), datetime.fromisoformat(r[3]), r[4],
                       salient_tokens(r[5]), content_tokens(r[5]), _char_trigrams(r[5]),
                       named_entities(r[5]), r[6] or "",
                       r[5], specific_numbers(r[5]), session_signature(r[5])))
    total = {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
    ok, failed = [], []
    for src in CFG["sources"]:
        st = con.execute("SELECT fails, skip_until_cycle FROM source_state WHERE name=?", (src["name"],)).fetchone()
        if st and st[1] and cyc < st[1]:
            log(f"  skip {src['name']} (backoff until cycle {st[1]})")
            continue
        stats = {"new": 0, "merged": 0, "dup": 0, "too_old": 0, "breaking": 0, "noise": 0, "offtopic": 0}
        try:
            if src["type"] == "binance":
                items = fetch_binance(src)
            else:
                body = fetch(src["url"])
                items = {"rss": parse_feed, "hn": parse_hn, "reddit": parse_reddit}[src["type"]](body, src)
                if not items:
                    raise ValueError("0 items parsed")
            process(con, src, items, recent, stats)
            con.execute("INSERT OR REPLACE INTO source_state VALUES(?,?,?,?,?)", (src["name"], 0, 0, now().isoformat(), None))
            con.commit()
            ok.append(src["name"])
            log(f"  ok {src['name']}: fetched={len(items)} {stats}")
        except Exception as e:
            con.rollback()
            fails = (st[0] if st else 0) + 1
            skip = cyc + min(CFG["source_failure_backoff_cycles"] * fails, 24) if fails >= 2 else 0
            err = f"{type(e).__name__}: {str(e)[:150]}"
            con.execute("INSERT OR REPLACE INTO source_state VALUES(?,?,?,?,?)",
                        (src["name"], fails, skip, None, err))
            con.commit()
            failed.append(src["name"])
            log(f"  FAIL {src['name']}: {err}")
        for k in total:
            total[k] += stats[k]
        time.sleep(CFG["delay_between_requests_sec"])
    log(f"=== cycle {cyc} done: ok={len(ok)} failed={len(failed)} {total} failed_sources={failed} ===")
    con.close()


if __name__ == "__main__":
    os.makedirs(DATA, exist_ok=True)
    lockf = open(os.path.join(DATA, "cycle.lock"), "w")
    try:
        fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("another cycle is running; exiting")
        sys.exit(0)
    try:
        run_cycle()
    except Exception:
        log("cycle crashed: " + traceback.format_exc())
        sys.exit(1)
