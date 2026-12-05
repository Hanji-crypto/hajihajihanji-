"""インサイダー買いが出ても「買わない」銘柄の判定（SEC EDGAR だけで作る）。

インサイダーの市場買い（Form 4 の P）は、経営陣が自分の金で買った確信のシグナルとして見る。けれど、
  - 買い手が会社・ファンドで、発行体との取引（株交換・出資の契約）に沿って買っただけ（SVRE を買った VisionWave）
  - 金額が単位の誤り（ADS 価格 × 普通株数。SVRE の 326,419,200 株 × $3.48 = 約 $11 億）
  - 株を刷り続けて薄める会社・上場維持が危うい会社（VWAV: 1対4,000 の併合、0.0475 ドルまで下がる新株予約権、
    転換社債、ATM、NT 10-K）
では、買いが出ても買ってはいけない。ここはその目安（ルール）と判定。良い買いのシグナルを消さないことを優先し
（オーナーが一番重く見ているのは大きな上昇の見逃し）、「買わない」の重さは後追い検証で決めた（下）。

■ 目安（コード・重さ）
| コード | 目安 | 重さ |
|---|---|---|
| a_deal_party   | 買い手が事業会社（自身で 10-K・10-Q・20-F を出す）で、取締役とみなされて届け出た（VisionWave → SVRE）／脚注に株交換・合併の契約 | 数えない（その銘柄の買いがこれだけなら 買わない） |
| a_entity       | 買い手が法人・ファンド（取締役を出す専門ファンド・事業会社の 10% 株主を含む） | 注意（数える） |
| b_amount       | 1 行の金額が浮動株時価（XBRL の EntityPublicFloat）の 20 倍超。ADS × 普通株数は data_quality が ADS 数に直す | 数えない |
| c_equity_line  | 株を随時売る枠（SEPA・ELOC・common stock purchase agreement）                    | 1 つで 買わない |
| c_reset_warrant| 行使価格が引き下げられる・現金なしで行使できる新株予約権（alternate cashless・reset・floor price） | 1 つで 買わない |
| c_toxic_convert| 転換社債・転換手形（convertible promissory note・debenture・Yorkville / YA II）   | 重なると 買わない |
| c_share_growth | 発行済み株数が 6 か月で +50% 超（XBRL の dei:EntityCommonStockSharesOutstanding） | 重なると 買わない |
| c_atm          | ATM（at-the-market offering）                                                     | 重なると 買わない |
| d_reverse_split| 直近 12 か月の株式併合（8-K の 3.03/5.03・6-K で "reverse stock split" など、または株数が半分以下） | 重なると 買わない |
| d_delisting    | 直近 12 か月の 8-K Item 3.01（上場基準の不足の通知）                               | 重なると 買わない |
| d_penny        | 株価（最新の Form 4 の取引価格、または終値）が 1 ドル未満                          | 重なると 買わない |
| d_late_filing  | 直近 12 か月の NT 10-K・NT 10-Q・NT 20-F                                          | 重なると 買わない |
| d_going_concern| 直近の 10-K・10-Q・20-F に継続企業の注記（"substantial doubt" + "going concern"）  | 重なると 買わない |
| c_offering     | 直近 180 日の 424B3・424B4・424B5（募集・転売の目論見書）                          | 注意 |
| c_shelf        | 直近 180 日の S-1・S-3・F-1・F-3（登録届出）                                       | 注意 |
| e_loi          | 直近 180 日の 8-K・6-K に拘束力の無い基本合意・条件の合意（non-binding・LOI・MOU・term sheet）が 3 件以上 | 注意 |
| e_pivot        | 直近 24 か月に社名を変えた（Submissions API の formerNames）                        | 注意 |
「重なると 買わない」（STACK）は STACK_MIN（3）個以上で 買わない、それ未満は 注意。
上場から間もない会社（最初の 424B4 の前に決算書類が無い）で、株価が 50 ドル以上なら、上場の目論見書にしか出てこない
c_equity_line・c_toxic_convert・c_reset_warrant は数えない（上場前の出資・転換手形の経緯。ANT の誤り。IPO_DOC_MIN_PRICE）。

■ 重さの決め方（後追い検証。whale-eye-market-data の watch/no_buy_backtest.py）
2026-03-20〜09-30 の提出日ごとの買いの上位 10 社（毎朝の Top5 と同じ選び方を広げた）1,200 件を、その日に EDGAR で
見えていた書類だけで判定し、60 営業日の値動き（調整後終値、株価のある 996 件）と比べた。
  - c・d のどれか 1 つで 買わない（最初の案）: 264 件・60 日後の中央値 −18%。ただし 60 日の間に +50% 以上上がった 67 件のうち
    29 件（ELOG の併合 1 つだけで +370% など）を 買わない にしてしまう。オーナーは大きな上昇の見逃しを一番重く見るので採らない。
  - 今の重さ: 買わない 106 件（74 銘柄）・60 日後の中央値 −29%・上がった割合 18%。+50% 以上の上昇のうち 17 件（11 銘柄）を
    買わない にした（60 日後も +50% 以上だったのは NCT・ZSTK の 2 件。残りは VCIG +210%→−92% のような一時の急騰）。
    注意 530 件は中央値 −4%、目安なし 360 件は +2.4%。
  - 3 つ重なった件（ちょうど 3 つ）だけでも中央値 −28%・上がった割合 17% で、4 つ以上と変わらないので STACK_MIN = 3。
  - 取締役を出す専門ファンド（OrbiMed・RA Capital・Fairmount）や事業会社の 10% 株主（Uber → LIME）の買いは数える
    （外すと LIME +73% などを消す）。浮動株時価は前年の値で古く、PIPE で 1〜5 倍の買いが実際にある（ARTV・QTTB）ので 20 倍。

■ データ欠損
取れなかった項目は黙って飛ばさず、Verdict.gaps に「データ欠損: 何が」と残し、画面・メール・アラートに出す。

■ SEC へのアクセス
User-Agent は汎用の名前（個人の情報は入れない）。毎秒 10 件未満。全文検索（efts.sec.gov）・Submissions API・XBRL。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pandas as pd

USER_AGENT = "WhaleEye-BuyRisk/1.0 (research tool)"
MIN_INTERVAL_SEC = 0.15
TIMEOUT_SEC = 20
FTS_TRIES = 5

NO_BUY = "買わない"
CAUTION = "注意"
OK = ""

# --- 期間・しきい値（変えたらテストと docstring の表も直す） ---
DILUTION_DAYS = 180
LISTING_DAYS = 365
PIVOT_DAYS = 730
SHARE_GROWTH_6M = 0.50
SHARE_GROWTH_MIN_GAP = 120        # 株数の比較に使う 2 点の最短の間隔（日）
REVERSE_SPLIT_DROP = 0.5          # 株数が半分以下になったら併合とみなす
PENNY = 1.0
LOI_MIN = 3

AMOUNT_FLOAT_MULTIPLE = 20.0     # 金額が浮動株時価のこれだけ倍を超えたら単位の誤り（XBRL の浮動株時価は前年の値で古い）

# 重さ（後追い検証で決めた。docstring の「重さの決め方」）
HARD = {"c_equity_line", "c_reset_warrant"}                 # 1 つで「買わない」
STACK = {"c_toxic_convert", "c_share_growth", "d_reverse_split", "d_delisting", "d_penny", "d_late_filing",
         "d_going_concern", "c_atm"}                         # STACK_MIN 個以上重なったら「買わない」、それ未満は「注意」
STACK_MIN = 3
SOFT = {"c_offering", "c_shelf", "e_loi", "e_pivot", "a_entity"}   # 「注意」

LABELS = {
    "a_deal_party": "買い手は発行体と取引中の会社（株交換・出資の契約／取締役とみなされた会社）。インサイダーの確信の買いではない",
    "a_entity": "買い手は法人・ファンド（個人の役員・取締役ではない）",
    "b_amount": "金額の誤り（単位が合わない・浮動株時価を超える）",
    "c_equity_line": "株を随時売る枠（SEPA・equity line）",
    "c_reset_warrant": "行使価格が引き下げられる・現金なしで行使できる新株予約権",
    "c_toxic_convert": "転換社債・転換手形",
    "c_atm": "ATM（市場で随時売る増資）",
    "c_offering": "募集・転売の目論見書（424B）",
    "c_shelf": "登録届出（S-1・S-3・F-1・F-3）",
    "c_share_growth": "発行済み株数が 6 か月で +50% 超",
    "d_reverse_split": "直近 12 か月の株式併合",
    "d_delisting": "上場基準の不足の通知（8-K Item 3.01）",
    "d_penny": "株価が 1 ドル未満",
    "d_late_filing": "決算書類の提出の延期届（NT 10-K・NT 10-Q）",
    "d_going_concern": "継続企業の注記（going concern）",
    "e_loi": "拘束力の無い基本合意・条件の合意が多い",
    "e_pivot": "社名の変更（事業の乗り換え）",
}

SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
SUBMISSIONS_FILE_URL = "https://data.sec.gov/submissions/{name}"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
FTS_URL = "https://efts.sec.gov/LATEST/search-index"
ARCHIVE = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{doc}"
BROWSE = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}&type={form}&dateb=&owner=include&count=40"

# 全文検索の問い合わせ（キー → (検索語, 書類の種類)）
FTS_QUERIES = {
    "c_equity_line": ('"standby equity purchase agreement" OR "equity line" OR "equity purchase agreement" '
                      'OR "common stock purchase agreement" OR "ELOC"', "8-K,S-1,S-1/A,424B3,10-Q,10-K"),
    "c_reset_warrant": ('"alternate cashless exercise" OR "alternative cashless exercise" OR "reset price" '
                        'OR "floor price"', "8-K,424B4,424B5,S-1,S-1/A,6-K,F-1"),
    "c_toxic_convert": ('"convertible promissory note" OR "convertible debenture" OR "secured convertible note" '
                        'OR "YA II PN" OR "Yorkville"', "8-K,6-K,10-Q,10-K,S-1,424B3"),
    "c_atm": ('"at the market offering" OR "at-the-market offering" OR "at the market sales agreement"',
              "8-K,424B5,6-K"),
    "d_reverse_split": ('"reverse stock split" OR "reverse share split" OR "share consolidation" '
                        'OR "ADS ratio change"', "8-K,6-K"),
    "d_going_concern": ('"substantial doubt" "going concern"', "10-K,10-Q,20-F"),
    "e_loi": ('"non-binding" OR "letter of intent" OR "memorandum of understanding" OR "term sheet"', "8-K,6-K"),
}
OFFERING_FORMS = {"424B3", "424B4", "424B5", "424B7"}
SHELF_FORMS = {"S-1", "S-1/A", "S-3", "S-3/A", "F-1", "F-1/A", "F-3", "F-3/A"}
LATE_FORMS = {"NT 10-K", "NT 10-Q", "NT 20-F", "NT 10-K/A", "NT 10-Q/A"}
PERIODIC_FORMS = {"10-K", "10-Q", "20-F", "10-K/A", "20-F/A", "40-F"}

ENTITY_PATTERN = re.compile(
    r"\b(INC|INCORPORATED|CORP|CORPORATION|CO\.?|COMPANY|LLC|L\.L\.C|LP|L\.P|LLP|LTD|LIMITED|HOLDINGS?|FUND|FUNDS|"
    r"CAPITAL|PARTNERS|MANAGEMENT|ADVISORS|ADVISERS|GROUP|PLC|S\.A|N\.V|B\.V|GMBH|AG|BANK|INVESTMENTS?|VENTURES?|"
    r"SPV|TRUST\s+CO|ASSOCIATES|OPPORTUNIT(Y|IES)|MASTER)\b\.?",
    re.IGNORECASE)
# 株交換・合併の契約に沿った取得（PIPE の securities purchase agreement は入れない。専門ファンドの PIPE は良い買いが多い）
DEAL_PATTERN = re.compile(
    r"share exchange|securities exchange agreement|exchange agreement|merger agreement|business combination agreement",
    re.IGNORECASE)


# ---------------------------------------------------------------- SEC
class Sec:
    """SEC へのアクセス（汎用の User-Agent・毎秒 10 件未満・失敗は None）。cache_dir があれば JSON を保存して使い回す。"""

    def __init__(self, cache_dir: str | os.PathLike | None = None, max_age_sec: float | None = 20 * 3600,
                 user_agent: str = USER_AGENT, opener=None):
        self.cache = Path(cache_dir) if cache_dir else None
        self.max_age = max_age_sec
        self.ua = user_agent
        self.opener = opener or urllib.request.urlopen
        self._lock = threading.Lock()
        self._last = 0.0
        self.requests = 0

    def _cache_path(self, url: str) -> Path | None:
        if not self.cache:
            return None
        tail = re.sub(r"[^A-Za-z0-9._-]+", "_", url.split("://", 1)[-1])[:80]
        return self.cache / f"{tail}-{hashlib.sha1(url.encode()).hexdigest()[:16]}"

    def get_json(self, url: str):
        p = self._cache_path(url)
        if p and p.exists() and (self.max_age is None or time.time() - p.stat().st_mtime < self.max_age):
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass
        tries = FTS_TRIES if "efts.sec.gov" in url else 3   # 全文検索はときどき 500 を続けて返すので粘る
        for attempt in range(tries):
            with self._lock:
                wait = MIN_INTERVAL_SEC - (time.monotonic() - self._last)
                if wait > 0:
                    time.sleep(wait)
                self._last = time.monotonic()
            self.requests += 1
            try:
                req = urllib.request.Request(url, headers={"User-Agent": self.ua, "Accept-Encoding": "identity"})
                with self.opener(req, timeout=TIMEOUT_SEC) as res:
                    data = json.load(res)
                if p:
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(json.dumps(data), encoding="utf-8")
                return data
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return {"_missing": 404}
                time.sleep(1.5 * (attempt + 1))
            except Exception:  # noqa: BLE001  通信の失敗・壊れた JSON（全文検索はときどき 500 を返す）
                time.sleep(1.5 * (attempt + 1))
        return None


def norm_cik(cik) -> str | None:
    s = str(cik or "").strip()
    if s.endswith(".0"):
        s = s[:-2]
    return s.zfill(10) if s.isdigit() and int(s) else None


# ---------------------------------------------------------------- 発行体の材料（時点を問わず全部取り、判定で時点を切る）
@dataclass
class IssuerFacts:
    cik: str
    name: str = ""
    foreign: bool = False
    filings: list = field(default_factory=list)      # [{date, form, items, acc, doc}]
    shares: list = field(default_factory=list)       # [{end, filed, val}]
    public_float: list = field(default_factory=list)  # [{end, filed, val}]
    former_names: list = field(default_factory=list)  # [{name, to}]
    fts: dict = field(default_factory=dict)          # key → [{date, form, acc}]
    gaps: list = field(default_factory=list)
    ipo_date: str = ""                               # 新規上場の日（最初の 424B4。それより前に決算書類が無い時だけ）


def _rows_from_recent(r: dict) -> list[dict]:
    n = len(r.get("form", []))
    return [{"date": r["filingDate"][i], "form": r["form"][i], "items": r.get("items", [""] * n)[i] or "",
             "acc": r["accessionNumber"][i], "doc": r.get("primaryDocument", [""] * n)[i] or ""} for i in range(n)]


def fetch_issuer(sec: Sec, cik, since: str = "2024-06-01") -> IssuerFacts:
    c = norm_cik(cik)
    f = IssuerFacts(cik=c or str(cik))
    if not c:
        f.gaps.append("CIK が分からない（書類を確かめられない）")
        return f
    sub = sec.get_json(SUBMISSIONS_URL.format(cik=c))
    if not sub or "_missing" in sub:
        f.gaps.append("書類の一覧（Submissions API）")
    else:
        f.name = sub.get("name", "")
        rows = _rows_from_recent(sub.get("filings", {}).get("recent", {}))
        for extra in sub.get("filings", {}).get("files", []):
            if extra.get("filingTo", "") < since:
                continue
            more = sec.get_json(SUBMISSIONS_FILE_URL.format(name=extra["name"]))
            if more and "_missing" not in more:
                rows += _rows_from_recent(more)
            else:
                f.gaps.append("書類の一覧（古い分）")
        f.filings = rows
        f.ipo_date = ipo_date(rows, complete=not sub.get("filings", {}).get("files"))
        forms = {r["form"] for r in rows}
        f.foreign = bool(forms & {"20-F", "6-K", "40-F"}) and not bool(forms & {"10-K", "10-Q"})
        f.former_names = [{"name": x.get("name", ""), "to": str(x.get("to", ""))[:10]} for x in sub.get("formerNames", [])]
    facts = sec.get_json(FACTS_URL.format(cik=c))
    if not facts or "_missing" in facts:
        f.gaps.append("発行済み株数（XBRL）")
    else:
        dei = facts.get("facts", {}).get("dei", {})
        for key, dest in (("EntityCommonStockSharesOutstanding", f.shares), ("EntityPublicFloat", f.public_float)):
            for unit in dei.get(key, {}).get("units", {}).values():
                dest += [{"end": x.get("end", ""), "filed": x.get("filed", ""), "val": float(x["val"])}
                         for x in unit if x.get("val") is not None]
        if not f.shares:
            f.gaps.append("発行済み株数（XBRL に無い）")
    for key, (q, forms) in FTS_QUERIES.items():
        hits = fts_hits(sec, c, q, forms, since)
        if hits is None:
            f.gaps.append(f"全文検索（{LABELS[key]}）")
        else:
            f.fts[key] = hits
    return f


IPO_DOC_FORMS = SHELF_FORMS | OFFERING_FORMS | {"DRS", "DRS/A", "F-1/A", "S-1MEF", "F-1MEF"}


def ipo_date(rows: list[dict], complete: bool = True) -> str:
    """新規上場の日（最初の 424B4）。書類の一覧が全部あり、その前に決算書類（10-K・10-Q・20-F）が無い時だけ。
    上場の目論見書（S-1・424B4）は上場前の資金調達の経緯（転換手形・株式の購入契約など）を書くので、
    株価が IPO_DOC_MIN_PRICE 以上なら、上場の日までの目論見書・登録届出にしか無い IPO_HISTORY_CODES を数えない。"""
    if not complete:
        return ""
    b4 = sorted(r["date"] for r in rows if r["form"] == "424B4")
    if not b4:
        return ""
    if any(r["form"] in PERIODIC_FORMS and r["date"] < b4[0] for r in rows):
        return ""
    return b4[0]


IPO_HISTORY_CODES = {"c_equity_line", "c_toxic_convert", "c_reset_warrant"}
IPO_DOC_MIN_PRICE = 50.0
# 上場の目論見書にしか出てこない「株式の購入契約」「転換手形」は、小型の上場では本当に上場と同時に株を売る枠を作っている
# （後追い: ATTO・ADRX・APMD・JMKE・CNXU・GLOO など 8 銘柄、株価 8〜26 ドル、60 日後の中央値 −20%）。一方、大きな会社の上場では
# 上場前の戦略的な出資や転換手形の経緯にすぎない（ANT 2026-11: 株価 87 ドルで「買わない」になった誤り）。株価 50 ドル以上なら数えない。


def _is_ipo_doc(f: IssuerFacts, r: dict) -> bool:
    ipo = getattr(f, "ipo_date", "")
    return bool(ipo) and r.get("date", "") <= ipo and r.get("form", "") in IPO_DOC_FORMS


def fts_hits(sec: Sec, cik: str, q: str, forms: str, since: str) -> list[dict] | None:
    out, start = {}, 0
    while True:
        qs = urllib.parse.urlencode({"q": q, "ciks": cik, "forms": forms, "dateRange": "custom",
                                     "startdt": since, "enddt": "2099-12-31", "from": start})
        d = sec.get_json(f"{FTS_URL}?{qs}")
        if not d or "hits" not in d:
            return None
        hits = d["hits"]["hits"]
        for h in hits:
            s = h.get("_source", {})
            acc = s.get("adsh") or h["_id"].split(":")[0]
            out.setdefault(acc, {"date": s.get("file_date", ""), "form": s.get("form", ""), "acc": acc,
                                 "file": h["_id"].split(":")[-1]})
        start += len(hits)
        if not hits or start >= d["hits"]["total"]["value"] or start >= 500:
            break
    return sorted(out.values(), key=lambda x: x["date"])


# ---------------------------------------------------------------- 判定
@dataclass
class Reason:
    code: str
    label: str
    detail: str
    url: str = ""
    date: str = ""


@dataclass
class Verdict:
    ticker: str
    asof: str
    level: str = OK                 # 買わない / 注意 / ""
    reasons: list = field(default_factory=list)   # [Reason]
    gaps: list = field(default_factory=list)      # 取れなかった項目（「データ欠損」）
    invalid_trades: list = field(default_factory=list)   # 数えない書類（受付番号）と理由
    counted_trades: int = 0

    def to_dict(self) -> dict:
        d = asdict(self)
        d["reasons"] = [asdict(r) if isinstance(r, Reason) else r for r in self.reasons]
        return d

    @property
    def codes(self) -> list[str]:
        return [r.code for r in self.reasons]

    def summary(self, limit: int = 4) -> str:
        """1 行の説明。例「買わない: 株式併合（2026-12-02）・転換社債（2026-11-20）」。"""
        if not self.level:
            base = "危険の目安に当たらない"
        else:
            parts = [f"{r.label}" + (f"（{r.date}）" if r.date else "") for r in self.reasons[:limit]]
            more = f" ほか{len(self.reasons) - limit}件" if len(self.reasons) > limit else ""
            base = f"{self.level}: " + "・".join(parts) + more
        if self.gaps:
            base += "／データ欠損: " + "・".join(self.gaps[:3])
        return base


def _days_before(asof: str, days: int) -> str:
    return (pd.Timestamp(asof) - pd.Timedelta(days=days)).date().isoformat()


def _filing_url(cik: str, r: dict) -> str:
    acc = r["acc"].replace("-", "")
    doc = r.get("doc") or r.get("file") or ""
    if doc:
        return ARCHIVE.format(cik=int(cik), acc=acc, doc=doc)
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/"


def _latest(points: list[dict], asof: str, key: str = "filed"):
    vis = [p for p in points if p.get(key, "") and p[key] <= asof]
    return max(vis, key=lambda p: (p["end"], p["filed"])) if vis else None


def issuer_reasons(f: IssuerFacts, asof: str, price: float | None = None, price_src: str = "") -> tuple[list[Reason], list[str]]:
    """発行体の目安（c・d・e）。asof の時点で見えていた書類だけ使う。"""
    R: list[Reason] = []
    gaps = list(f.gaps)
    cik = f.cik
    since_c, since_d, since_p = _days_before(asof, DILUTION_DAYS), _days_before(asof, LISTING_DAYS), _days_before(asof, PIVOT_DAYS)
    vis = [r for r in f.filings if r["date"] <= asof]

    def first(rows, code, detail):
        if rows:
            r = max(rows, key=lambda x: x["date"])
            R.append(Reason(code, LABELS[code], detail.format(n=len(rows), form=r["form"], date=r["date"]),
                            _filing_url(cik, r), r["date"]))

    first([r for r in vis if r["form"] in OFFERING_FORMS and r["date"] >= since_c], "c_offering",
          "直近180日に {n} 件（最新 {form} {date}）")
    first([r for r in vis if r["form"] in SHELF_FORMS and r["date"] >= since_c], "c_shelf",
          "直近180日に {n} 件（最新 {form} {date}）")
    first([r for r in vis if r["form"] in LATE_FORMS and r["date"] >= since_d], "d_late_filing",
          "直近12か月に {n} 件（最新 {form} {date}）")
    first([r for r in vis if r["form"].startswith("8-K") and "3.01" in r["items"] and r["date"] >= since_d],
          "d_delisting", "直近12か月に {n} 件（最新 {date}）")

    # 全文検索の目安
    fts = f.fts
    for code, days, min_n in (("c_equity_line", DILUTION_DAYS, 1), ("c_reset_warrant", DILUTION_DAYS, 1),
                              ("c_toxic_convert", DILUTION_DAYS, 1), ("c_atm", DILUTION_DAYS, 1),
                              ("e_loi", DILUTION_DAYS, LOI_MIN)):
        if code not in fts:
            continue
        since = _days_before(asof, days)
        hits = [h for h in fts[code] if since <= h["date"] <= asof]
        if code in IPO_HISTORY_CODES and price is not None and price >= IPO_DOC_MIN_PRICE:
            hits = [h for h in hits if not _is_ipo_doc(f, h)]   # 大きな会社の上場の目論見書は上場前の経緯（ANT）
        if len(hits) >= min_n:
            h = hits[-1]
            R.append(Reason(code, LABELS[code], f"直近180日の書類 {len(hits)} 件（最新 {h['form']} {h['date']}）",
                            _filing_url(cik, h), h["date"]))

    # 併合: 8-K/6-K の本文 + 株数の急減
    split_dates = []
    if "d_reverse_split" in fts:
        items_of = {r["acc"]: r["items"] for r in f.filings}
        for h in fts["d_reverse_split"]:
            if since_d <= h["date"] <= asof and (h["form"].startswith("6-K") or
                                                 {"3.03", "5.03"} & set(items_of.get(h["acc"], "").split(","))):
                split_dates.append(h)
    sh = sorted([p for p in f.shares if p["filed"] and p["filed"] <= asof], key=lambda p: (p["end"], p["filed"]))
    for a, b in zip(sh, sh[1:]):
        if b["filed"] >= since_d and a["val"] > 0 and b["val"] / a["val"] <= REVERSE_SPLIT_DROP:
            split_dates.append({"date": b["filed"], "form": "XBRL", "acc": "",
                                "note": f"株数 {a['val']:,.0f}→{b['val']:,.0f}"})
    if split_dates:
        h = max(split_dates, key=lambda x: x["date"])
        R.append(Reason("d_reverse_split", LABELS["d_reverse_split"],
                        h.get("note") or f"{h['form']} {h['date']}",
                        _filing_url(cik, h) if h.get("acc") else BROWSE.format(cik=int(cik), form="8-K"), h["date"]))

    # 株数の増加（6 か月で +50%。間隔が違う時は (1.5)^(日数/182) に直す）
    if sh:
        last = sh[-1]
        base = [p for p in sh if (pd.Timestamp(last["end"]) - pd.Timestamp(p["end"])).days >= SHARE_GROWTH_MIN_GAP]
        if base:
            b0 = base[-1]
            gap = (pd.Timestamp(last["end"]) - pd.Timestamp(b0["end"])).days
            limit = (1 + SHARE_GROWTH_6M) ** (max(gap, 182) / 182)
            if gap <= 400 and b0["val"] > 0 and last["val"] / b0["val"] > limit:
                R.append(Reason("c_share_growth", LABELS["c_share_growth"],
                                f"{b0['end']} {b0['val']:,.0f} 株 → {last['end']} {last['val']:,.0f} 株"
                                f"（{last['val'] / b0['val'] - 1:+.0%}・{gap}日）",
                                BROWSE.format(cik=int(cik), form="10-Q"), last["filed"]))
    elif "発行済み株数（XBRL）" not in gaps and "発行済み株数（XBRL に無い）" not in gaps:
        gaps.append("発行済み株数（その時点の値が無い）")

    # 継続企業の注記: 直近の決算書類に書かれているか
    periodic = [r for r in vis if r["form"] in PERIODIC_FORMS and r["date"] >= since_d]
    if "d_going_concern" in fts and periodic:
        latest = max(periodic, key=lambda r: r["date"])
        if any(h["acc"] == latest["acc"] for h in fts["d_going_concern"]):
            R.append(Reason("d_going_concern", LABELS["d_going_concern"], f"{latest['form']} {latest['date']}",
                            _filing_url(cik, latest), latest["date"]))

    # 株価
    if price is None or price != price:
        gaps.append("株価（直近の取引価格が無い）")
    elif price < PENNY:
        R.append(Reason("d_penny", LABELS["d_penny"], f"{price:.4g} ドル（{price_src}）"))

    # 社名の変更
    for x in f.former_names:
        if since_p <= x["to"] <= asof:
            R.append(Reason("e_pivot", LABELS["e_pivot"], f"旧名 {x['name']}（{x['to']} まで）",
                            BROWSE.format(cik=int(cik), form=""), x["to"]))
            break
    return R, gaps


def weight(code: str) -> int:
    """理由の重さ（0 = 1 つで買わない・1 = 重なると買わない・2 = 注意）。表示の並びと印に使う。"""
    if code in HARD or code in ("a_deal_party", "b_amount"):
        return 0
    return 1 if code in STACK else 2


WEIGHT_TAGS = {0: "買わない", 1: f"危険（{STACK_MIN}つ重なると買わない）", 2: "注意"}


def is_entity(name: str) -> bool:
    return bool(ENTITY_PATTERN.search(str(name or "")))


def trade_flags(insider: str, position: str, value: float | None, public_float: float | None,
                owner_is_operating: bool = False, note: str = "") -> list[str]:
    """書類 1 件の買い手・金額の目安（a・b）。共同提出（"A / B"）は全員が法人の時だけ法人とみなす。"""
    names = [n.strip() for n in str(insider or "").split(" / ") if n.strip()]
    pos = str(position or "")
    flags = []
    entity = bool(names) and all(is_entity(n) for n in names)
    if entity:
        # 外すのは、事業会社（自身で 10-K・20-F を出す）が取締役とみなされて届け出た買い（VisionWave → SVRE・
        # SMFG → JEF。発行体との資本提携・株交換の当事者）と、脚注に株交換・合併の契約がある買い。
        # 専門ファンドの取締役派遣（OrbiMed・RA Capital など）と、事業会社の 10% 株主（Uber → LIME・IAC → MGM）は
        # 数える（注意）。後追い検証で、どちらも大きな上昇の前に出ていた
        if (owner_is_operating and "director" in pos.lower()) or DEAL_PATTERN.search(note or ""):
            flags.append("a_deal_party")
        else:
            flags.append("a_entity")
    if value is not None and public_float and value > AMOUNT_FLOAT_MULTIPLE * public_float:
        flags.append("b_amount")
    return flags


def evaluate(ticker: str, asof: str, facts: IssuerFacts | None, trades: pd.DataFrame | None = None,
             price: float | None = None, price_src: str = "", owner_operating: dict | None = None) -> Verdict:
    """1 銘柄の判定。trades は asof までの直近の買い（insider・position・total_value・accession・ownership_note 任意）。"""
    v = Verdict(ticker=ticker, asof=asof)
    pf = _latest(facts.public_float, asof) if facts else None
    pf_val = pf["val"] if pf else None
    if facts is None:
        v.gaps.append("発行体の書類（取得できない）")
        R = []
    else:
        R, v.gaps = issuer_reasons(facts, asof, price, price_src)
    invalid, entity_only, counted = [], 0, 0
    if trades is not None and not trades.empty:
        for acc, g in trades.groupby(trades.get("accession", pd.Series(range(len(trades)), index=trades.index))):
            r0 = g.iloc[0]
            fl = trade_flags(r0.get("insider", ""), r0.get("position", ""), float(g["total_value"].sum()), pf_val,
                             bool((owner_operating or {}).get(str(acc))), str(r0.get("ownership_note", "") or ""))
            if "a_deal_party" in fl or "b_amount" in fl:
                invalid.append({"accession": str(acc), "flags": fl, "insider": str(r0.get("insider", "")),
                                "url": str(r0.get("filing_url", "") or ""), "date": str(r0.get("filing_date", "") or "")})
            else:
                counted += 1
                entity_only += "a_entity" in fl
        if invalid:
            codes = sorted({c for x in invalid for c in x["flags"] if c in ("a_deal_party", "b_amount")})
            for c in codes:
                hit = sorted((x for x in invalid if c in x["flags"]), key=lambda x: x.get("date", ""))
                who = "・".join(sorted({x["insider"] for x in hit}))[:120]
                last = hit[-1]   # 元の書類へのリンクは最新の Form 4
                R.insert(0, Reason(c, LABELS[c], f"{who}（{len(hit)} 件の書類。数えない）",
                                   last.get("url", ""), last.get("date", "")))
        if counted and entity_only == counted:
            R.append(Reason("a_entity", LABELS["a_entity"], "数えた買いはすべて法人・ファンド"))
    v.reasons, v.invalid_trades, v.counted_trades = R, invalid, counted
    codes = set(v.codes)
    if codes & HARD or len(codes & STACK) >= STACK_MIN or (invalid and counted == 0):
        v.level = NO_BUY
    elif codes:
        v.level = CAUTION
    # 重い理由を先に
    v.reasons.sort(key=lambda r: weight(r.code))
    return v


# ---------------------------------------------------------------- 保存（buy_risk.json）と読み出し
DEFAULT_PATH = Path(__file__).resolve().parent / "buy_risk.json"


def load_verdicts(path: str | os.PathLike | None = None) -> dict:
    try:
        return json.loads(Path(path or DEFAULT_PATH).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"tickers": {}, "trades": {}}


def verdict_of(store: dict, ticker: str) -> dict | None:
    return (store.get("tickers") or {}).get(str(ticker or "").upper())


def invalid_accessions(store: dict) -> dict[str, list[str]]:
    """数えない書類（受付番号 → 目安のコード）。data_quality.clean_trades が使う。"""
    return {k: v for k, v in (store.get("trades") or {}).items() if v}


def owner_is_operating(sec: Sec, filing_url: str) -> tuple[bool | None, str]:
    """Form 4 の報告者（法人）が、自身で 10-K・10-Q・20-F を出す事業会社か。脚注の本文も返す。"""
    m = re.search(r"/data/(\d+)/(\d{18}|\d{10}-\d{2}-\d{6})", filing_url or "")
    if not m:
        return None, ""
    folder, acc = m.group(1), m.group(2).replace("-", "")
    idx = sec.get_json(f"https://www.sec.gov/Archives/edgar/data/{folder}/{acc}/index.json")
    if not idx or "directory" not in idx:
        return None, ""
    owner_ciks = []
    note = ""
    xml = [x["name"] for x in idx["directory"].get("item", []) if x["name"].endswith(".xml")]
    if xml:
        text = _get_text(sec, f"https://www.sec.gov/Archives/edgar/data/{folder}/{acc}/{xml[0]}")
        if text:
            owner_ciks = re.findall(r"<rptOwnerCik>\s*(\d+)\s*</rptOwnerCik>", text)
            note = " ".join(re.findall(r"<footnote[^>]*>(.*?)</footnote>", text, re.S))[:4000]
    for oc in owner_ciks:
        if cik_is_operating(sec, oc):
            return True, note
    return (False if owner_ciks else None), note


def cik_is_operating(sec: Sec, cik) -> bool | None:
    """その CIK が自身で 10-K・10-Q・20-F を出す事業会社か（ファンド・個人は出さない）。取れなければ None。"""
    c = norm_cik(cik)
    if not c:
        return None
    sub = sec.get_json(SUBMISSIONS_URL.format(cik=c))
    if not sub or "filings" not in sub:
        return None
    return bool(set(sub["filings"]["recent"].get("form", [])) & PERIODIC_FORMS)


def _get_text(sec: Sec, url: str) -> str | None:
    p = sec._cache_path(url)
    if p and p.exists():
        return p.read_text(encoding="utf-8", errors="replace")
    with sec._lock:
        wait = MIN_INTERVAL_SEC - (time.monotonic() - sec._last)
        if wait > 0:
            time.sleep(wait)
        sec._last = time.monotonic()
    sec.requests += 1
    try:
        req = urllib.request.Request(url, headers={"User-Agent": sec.ua, "Accept-Encoding": "identity"})
        with sec.opener(req, timeout=TIMEOUT_SEC) as res:
            text = res.read().decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return None
    if p:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return text


# ---------------------------------------------------------------- 毎日の更新（auto_update.yml・daily_digest.yml から）
REFRESH_DAYS = 30        # 直近これだけの日数に買いのあった銘柄を判定する
REFRESH_MAX = 400        # 1 回で判定する銘柄の上限（金額の大きい順。新しい提出日の銘柄は必ず入れる）
MUST_DAYS = 3
FETCH_WORKERS = 4        # 発行体の書類を並列で取る数


def recent_buys(db_path: str, asof: str | None = None, days: int = REFRESH_DAYS) -> pd.DataFrame:
    """判定に使う直近の買い（訂正で置き換えられた行・同じ取引の重複を除いた生の行。金額は data_quality の補正後）。"""
    import sqlite3

    from data_quality import clean_trades

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        raw = pd.read_sql_query("SELECT * FROM insider_trades", conn)
    finally:
        conn.close()
    asof = asof or str(raw["filing_date"].max())
    since = (pd.Timestamp(asof) - pd.Timedelta(days=days)).date().isoformat()
    raw = raw[(raw["filing_date"] >= since) & (raw["filing_date"] <= asof)]
    clean, _ = clean_trades(raw, apply_buy_risk=False)
    if "filing_url_raw" in clean.columns:
        clean["filing_url"] = clean["filing_url_raw"]
    return clean


def refresh(db_path: str, out_path: str | os.PathLike | None = None, asof: str | None = None,
            sec: Sec | None = None, max_tickers: int = REFRESH_MAX, deadline: float | None = None,
            tickers: list[str] | None = None, log=print) -> dict:
    """直近の買いのある銘柄を判定して buy_risk.json に書く（前回の分は残し、判定した銘柄だけ置き換える）。"""
    sec = sec or Sec()
    out_path = out_path or DEFAULT_PATH
    store = load_verdicts(out_path)
    store.setdefault("tickers", {})
    store.setdefault("trades", {})
    tr = recent_buys(db_path, asof)
    if tr.empty:
        return store
    asof = asof or str(tr["filing_date"].max())
    by = tr.groupby("ticker").agg(value=("total_value", "sum"), last=("filing_date", "max"), cik=("cik", "first"))
    must = by[by["last"] >= (pd.Timestamp(asof) - pd.Timedelta(days=MUST_DAYS)).date().isoformat()]
    rest = by.drop(must.index).sort_values("value", ascending=False)
    order = list(must.sort_values("value", ascending=False).index) + list(rest.index)
    order = order[:max(max_tickers, len(must))]
    if tickers:
        order = [t for t in tickers if t in by.index]
    done = 0
    # 発行体の書類は並列で取る（全文検索は 1 件 10 秒かかることがあり、順番に取ると 30 分で 40 銘柄しか進まない）。
    # 間隔は Sec のロックで毎秒 10 件未満に保つ。
    from concurrent.futures import ThreadPoolExecutor

    pool = ThreadPoolExecutor(max_workers=FETCH_WORKERS)
    futs = {t: pool.submit(fetch_issuer, sec, by.loc[t, "cik"]) for t in order}
    for t in order:
        if deadline and time.time() > deadline:
            log(f"時間切れ: {done}/{len(order)} 銘柄で止めた（残りは前回の判定のまま）")
            break
        g = tr[tr["ticker"] == t]
        op, notes = {}, {}
        for acc, gg in g.groupby("accession"):
            name = str(gg["insider"].iloc[0])
            if all(is_entity(n) for n in name.split(" / ") if n.strip()):
                known = store["trades"].get(str(acc))
                if known is not None and "_checked" in known:
                    op[acc] = "a_deal_party" in known
                    continue
                o, note = owner_is_operating(sec, str(gg["filing_url"].iloc[0]))
                op[acc], notes[acc] = bool(o), note
        g = g.assign(ownership_note=g["accession"].map(notes).fillna(g.get("ownership_note", pd.Series("", index=g.index)).fillna("")))
        prices = pd.to_numeric(g.sort_values("filing_date")["avg_price"], errors="coerce").dropna()
        price = float(prices.iloc[-1]) if len(prices) else None
        facts = futs[t].result()
        v = evaluate(t, asof, facts, g, price, f"直近の Form 4 の取引価格 {asof} まで", op)
        d = v.to_dict()
        d["company"] = facts.name or str(g["company"].iloc[0])
        d["cik"] = facts.cik
        store["tickers"][t] = d
        for acc in g["accession"].dropna().unique():
            flags = next((x["flags"] for x in v.invalid_trades if x["accession"] == str(acc)), [])
            store["trades"][str(acc)] = sorted(set(flags) | {"_checked"})
        done += 1
    pool.shutdown(wait=False, cancel_futures=True)
    store["generated_utc"] = pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%dT%H:%MZ")
    store["asof"] = asof
    store["rules"] = {"hard": sorted(HARD), "stack": sorted(STACK), "stack_min": STACK_MIN, "soft": sorted(SOFT),
                      "labels": LABELS}
    Path(out_path).write_text(json.dumps(store, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    n = {lv: sum(1 for x in store["tickers"].values() if x["asof"] == asof and x["level"] == lv) for lv in (NO_BUY, CAUTION)}
    log(f"判定 {done} 銘柄（{asof} 時点）: 買わない {n[NO_BUY]}・注意 {n[CAUTION]}／SEC へのリクエスト {sec.requests} 回")
    return store


def refresh_trades(db_path: str, out_path: str | os.PathLike | None = None, sec: Sec | None = None,
                   deadline: float | None = None, log=print) -> dict:
    """DB の全期間の、法人が買い手の書類だけを確かめる（買い手が事業会社か・株交換の契約か）。発行体の判定はしない。"""
    sec = sec or Sec()
    out_path = out_path or DEFAULT_PATH
    store = load_verdicts(out_path)
    store.setdefault("tickers", {})
    store.setdefault("trades", {})
    tr = recent_buys(db_path, days=100_000)
    ent = tr[tr["insider"].map(lambda s: bool(str(s).strip()) and all(is_entity(n) for n in str(s).split(" / ") if n.strip()))]
    todo = ent.groupby("accession").first()
    todo = todo[[a not in store["trades"] for a in todo.index]]
    n = 0
    for acc, r in todo.iterrows():
        if deadline and time.time() > deadline:
            log("時間切れ（残りは次の実行で）")
            break
        o, note = owner_is_operating(sec, str(r["filing_url"]))
        if o is None:
            continue
        fl = trade_flags(r["insider"], r["position"], None, None, bool(o), note)
        store["trades"][str(acc)] = sorted(set(f for f in fl if f in ("a_deal_party", "b_amount")) | {"_checked"})
        n += 1
    Path(out_path).write_text(json.dumps(store, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    bad = sum("a_deal_party" in v for v in store["trades"].values())
    log(f"法人の買い手の書類 {n} 件を確かめた（取引中の会社として数えない書類は全部で {bad} 件）")
    return store


def main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="インサイダー買いの銘柄に「買わない」「注意」を付け、buy_risk.json に書く")
    ap.add_argument("--db", default=str(Path(__file__).resolve().parent / "insider.db"))
    ap.add_argument("--out", default=str(DEFAULT_PATH))
    ap.add_argument("--asof", default=None, help="YYYY-MM-DD（既定は DB の最新の提出日）")
    ap.add_argument("--max-tickers", type=int, default=REFRESH_MAX)
    ap.add_argument("--max-minutes", type=float, default=30)
    ap.add_argument("--tickers", default="", help="この銘柄だけ（カンマ区切り）")
    ap.add_argument("--cache", default=None, help="SEC の応答を保存する場所（同じ日の再実行を速くする）")
    ap.add_argument("--trades-only", action="store_true", help="全期間の法人の買い手の書類だけ確かめる（初回の埋め戻し）")
    a = ap.parse_args(argv)
    if a.trades_only:
        refresh_trades(a.db, a.out, Sec(a.cache), time.time() + a.max_minutes * 60)
        return 0
    refresh(a.db, a.out, a.asof, Sec(a.cache), a.max_tickers, time.time() + a.max_minutes * 60,
            [t.strip().upper() for t in a.tickers.split(",") if t.strip()] or None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
