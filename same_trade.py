"""別の報告者が同じ取引を報告している書類に印を付け、集計では1回だけ数える。

■ 何が起きるか
ファンドとその運用会社・GP、ファンドから送り込まれた取締役、同じグループの会社、配偶者などは、
同じ株の買いをそれぞれ自分の Form 4 で報告する（例: OrbiMed のファンドの買いを、OrbiMed Advisors と
取締役の Carl L. Gordon が別々に報告し、Gordon は脚注で受益を否認する）。書類も内部者も違うので
受付番号での重複判定（insider_store）にも訂正の判定（link_amendments）にも掛からず、金額が二重に入る。

■ 候補
同じ発行体（cik）・同じ取引日・同じ単価・同じ株数の行が、別の書類（受付番号）に複数あるもの。
訂正・再提出で置き換えられた行（is_superseded=1）は除く。

■ 同じ取引と決める根拠（どれか1つ。原本の脚注で確かめた形）
- shared_reporter   : 2通の報告者に同じ CIK がいる（同じ人・会社が同じ取引を2通で報告している）。
- named_in_footnote : 間接保有（I）の行の保有形態の欄か脚注が、もう一方の書類の報告者の名前を挙げている
                      （例: 「Securities held by OrbiMed Private Investments VII ... OrbiMed Advisors LLC ...」、
                      「Shares were purchased by ARCH Venture Fund XIV, L.P.」、「Held indirectly through LOR, Inc.」）。
この組は、代表の書類（その取引の行がいちばん多い書類。同数なら先に出た方）の行だけを数え、
ほかの書類の同じ取引の行に same_trade_as（代表の「受付番号#行番号」）・same_trade_basis・is_duplicate_report=1 を付ける。

■ 迷う組（印だけ付けて数えたまま）
- same_vehicle : 両方とも間接保有で、保有形態の欄が同じ文言（例: 「By Positivo LLC」）。
                 ただし「By ESPP Trust」「By IRA」「By self as trustee」のように、文言が同じでも各自の口座のことが多いので消さない。
- spouse       : 一方が「配偶者名義（spouse）」の間接保有。
same_trade_as と same_trade_basis だけ入れ、is_duplicate_report は 0 のまま。

■ 消さないもの
直接保有（D）どうしで報告者も重ならない組（IPO の directed share・配当再投資・従業員持株・PIPE で、
別々の人が同じ日・同じ単価・同じ株数で買ったもの）は、印も付けない。
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict

TABLE = "insider_trades"
CONFIRMED = ("shared_reporter", "named_in_footnote")
POSSIBLE = ("same_vehicle", "spouse")

# 名前の照合で、それだけでは会社を言い当てない語（法人の種類・ローマ数字など）
_NAME_FILLER = {
    "LLC", "LP", "L", "P", "INC", "LTD", "CO", "CORP", "CORPORATION", "COMPANY", "THE", "OF", "AND", "GP", "N", "A",
    "LLLP", "PTE", "PLC", "SCSP", "SA", "SL", "AG", "GMBH", "BV", "NV", "TRUST", "FUND", "HOLDINGS", "PARTNERS",
    "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII", "XIII", "XIV", "XV", "JR", "SR",
}


def _words(text) -> list[str]:
    return re.sub(r"[^A-Z0-9 ]", " ", str(text or "").upper()).split()


def name_appears(name: str, text: str) -> bool:
    """報告者の名前が文中に出てくるか。

    - 会社名など: 名前の語の並びがそのまま出てくる（法人の種類などを除いた固有の語が1つ以上あること）。
    - 人名（SEC の表記は「姓 名 ミドル」）: 「名 …(2語まで)… 姓」の並びで出てくる。
    """
    w = _words(name)
    if not w or not text:
        return False
    t = " " + " ".join(_words(text)) + " "
    core = [x for x in w if x not in _NAME_FILLER and len(x) >= 2]
    if len(w) >= 2 and core and f" {' '.join(w)} " in t:
        return True
    if 2 <= len(w) <= 4 and all(x.isalpha() for x in w) and len(w[0]) >= 2 and len(w[1]) >= 2:
        last, first = w[0], w[1]
        if re.search(rf" {first}( [A-Z]+){{0,2}} {last} ", t):
            return True
    return False


def _reporters(value) -> list[tuple[str, str]]:
    try:
        return [(str(c or "").lstrip("0"), str(n or "")) for c, n in json.loads(value or "[]")]
    except (TypeError, ValueError):
        return []


# 文言が同じでも、各自の口座・制度を指すことが多い保有形態（同じ取引の根拠にしない）
_GENERIC_VEHICLE = re.compile(r"^(SEE |FOOTNOTE|EXPLANATION|BY (TRUST|LLC|FUND|CORPORATION|PARTNERSHIP)$|$)")
_PERSONAL_ACCOUNT = {"ESPP", "IRA", "ROTH", "401K", "409A", "PLAN", "SELF", "SPOUSE", "WIFE", "HUSBAND", "CHILDREN",
                     "CHILD", "DAUGHTER", "SON", "CUSTODIAN", "UTMA", "UGMA", "PENSION", "PROFIT", "SEP"}


def pair_basis(a: dict, b: dict) -> str | None:
    """2通の書類の同じ取引の行 a・b が、同じ取引の報告と言える根拠（無ければ None）。"""
    ra, rb = a["reporters"], b["reporters"]
    if {c for c, _ in ra if c} & {c for c, _ in rb if c}:
        return "shared_reporter"
    for x, y in ((a, b), (b, a)):
        if x["ownership"] == "I" and any(name_appears(n, x["note"]) for _, n in y["reporters"]):
            return "named_in_footnote"
    va = " ".join(_words(str(a["note"] or "").split(" | ")[0]))
    vb = " ".join(_words(str(b["note"] or "").split(" | ")[0]))
    if (a["ownership"] == "I" and b["ownership"] == "I" and va and va == vb and not _GENERIC_VEHICLE.match(va)
            and not _PERSONAL_ACCOUNT & set(va.split())):
        return "same_vehicle"
    for x in (a, b):
        if x["ownership"] == "I" and "SPOUSE" in _words(str(x["note"] or "").split(" | ")[0]):
            return "spouse"
    return None


def candidate_rows(conn: sqlite3.Connection) -> dict[tuple, list[dict]]:
    """同じ発行体・取引日・単価・株数の行が、2通以上の書類にあるもの。"""
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for rid, acc, line, fd, cik, bd, price, shares, own, note, reps in conn.execute(
            f"SELECT id, accession, line_no, filing_date, cik, buy_date, avg_price, total_shares, ownership, "
            f"ownership_note, reporters FROM {TABLE} "
            "WHERE is_superseded = 0 AND accession IS NOT NULL AND avg_price IS NOT NULL AND total_shares IS NOT NULL "
            "ORDER BY id"):
        key = (str(cik or "").lstrip("0"), str(bd or "")[:10], round(float(price), 6), round(float(shares), 6))
        groups[key].append({"id": rid, "accession": acc, "line": line, "date": str(fd or "")[:10],
                            "ownership": (own or "").upper() or None, "note": note or "",
                            "reporters": _reporters(reps), "known": own is not None})
    return {k: v for k, v in groups.items() if len({r["accession"] for r in v}) > 1}


def compute(conn: sqlite3.Connection) -> dict[int, tuple]:
    """行 id → (same_trade_as, same_trade_basis, is_duplicate_report) のあるべき値。"""
    state: dict[int, tuple] = {}
    for rows in candidate_rows(conn).values():
        by_acc: dict[str, list[dict]] = defaultdict(list)
        for r in rows:
            by_acc[r["accession"]].append(r)
        accs = sorted(by_acc, key=lambda a: (by_acc[a][0]["date"], a))
        parent = {a: a for a in accs}

        def root(a):
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        possible: dict[str, str] = {}
        confirmed_basis: dict[str, str] = {}
        for i, a in enumerate(accs):
            for b in accs[i + 1:]:
                basis = pair_basis(by_acc[a][0], by_acc[b][0])
                if basis in CONFIRMED:
                    ra, rb = root(a), root(b)
                    if ra != rb:
                        parent[rb] = ra
                    confirmed_basis.setdefault(a, basis)
                    confirmed_basis.setdefault(b, basis)
                elif basis in POSSIBLE:
                    possible.setdefault(a, basis)
                    possible.setdefault(b, basis)

        components: dict[str, list[str]] = defaultdict(list)
        for a in accs:
            components[root(a)].append(a)
        for members in components.values():
            if len(members) < 2:
                continue
            # 代表: その取引の行がいちばん多い書類（同数なら先に出た方）。ほかの書類の行は数えない
            rep = max(members, key=lambda a: (len(by_acc[a]), -accs.index(a)))
            rep_ref = f"{rep}#{by_acc[rep][0]['line']}"
            for a in members:
                possible.pop(a, None)
                if a == rep:
                    continue
                basis = pair_basis(by_acc[rep][0], by_acc[a][0])
                basis = basis if basis in CONFIRMED else confirmed_basis[a]
                for r in by_acc[a]:
                    state[r["id"]] = (rep_ref, basis, 1)
        # 迷う組: 印だけ（いちばん先に出た書類を指す）。数えたまま
        first = accs[0]
        for a, basis in possible.items():
            if a != first:
                for r in by_acc[a]:
                    state.setdefault(r["id"], (f"{first}#{by_acc[first][0]['line']}", basis, 0))
    return state


def link_same_trades(conn: sqlite3.Connection) -> dict:
    """same_trade_as / same_trade_basis / is_duplicate_report を付け直す（冪等。値が変わる行だけ書き換える）。"""
    want = compute(conn)
    have = {rid: (a, b, d) for rid, a, b, d in conn.execute(
        f"SELECT id, same_trade_as, same_trade_basis, is_duplicate_report FROM {TABLE}")}
    changes = []
    for rid, cur in have.items():
        new = want.get(rid, (None, None, 0))
        if cur != new:
            changes.append((*new, rid))
    conn.executemany(
        f"UPDATE {TABLE} SET same_trade_as = ?, same_trade_basis = ?, is_duplicate_report = ? WHERE id = ?", changes)
    conn.commit()
    dup_rows, dup_value, marked = conn.execute(
        f"SELECT COALESCE(SUM(is_duplicate_report), 0), "
        f"COALESCE(SUM(CASE WHEN is_duplicate_report = 1 THEN total_value END), 0), "
        f"COUNT(CASE WHEN same_trade_as IS NOT NULL AND is_duplicate_report = 0 THEN 1 END) FROM {TABLE}").fetchone()
    groups = conn.execute(
        f"SELECT COUNT(DISTINCT same_trade_as) FROM {TABLE} WHERE is_duplicate_report = 1").fetchone()[0]
    return {"changed_rows": len(changes), "duplicate_groups": int(groups), "duplicate_rows": int(dup_rows),
            "duplicate_value": float(dup_value), "possible_rows": int(marked)}


# ---------------------------------------------------------------- 古い行の保有形態・報告者を埋める
def accessions_to_backfill(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """候補の組にあって、保有形態・報告者がまだ分からない書類 [(受付番号, URL)]（新しい順）。"""
    accs = {}
    for rows in candidate_rows(conn).values():
        for r in rows:
            if not r["known"]:
                accs[r["accession"]] = r["date"]
    if not accs:
        return []
    urls = dict(conn.execute(
        f"SELECT accession, MIN(filing_url) FROM {TABLE} WHERE accession IN ({','.join('?' * len(accs))}) "
        "GROUP BY accession", list(accs)).fetchall())
    return [(a, urls.get(a)) for a in sorted(accs, key=lambda a: (accs[a], a), reverse=True)]


def apply_filing_details(conn: sqlite3.Connection, accession: str, reporters, rows: list[dict]) -> int:
    """取り出した原本の内容（報告者と、明細ごとの date/shares/price/ownership/ownership_note）を、
    同じ書類の行に取引日・株数・単価で突き合わせて書き込む。合わない行は ownership='?'（取りに行き直さない印）。"""
    reps = json.dumps([list(x) for x in reporters], ensure_ascii=False)
    pool = [dict(r) for r in rows]
    n = 0
    for rid, bd, price, shares in conn.execute(
            f"SELECT id, buy_date, avg_price, total_shares FROM {TABLE} WHERE accession = ? ORDER BY line_no",
            (accession,)).fetchall():
        hit = next((r for r in pool if str(r.get("date", ""))[:10] == str(bd or "")[:10]
                    and price is not None and shares is not None
                    and abs(float(r.get("shares") or 0) - float(shares)) < 1e-6
                    and abs(float(r.get("price") or 0) - float(price)) < 1e-4), None)
        if hit:
            pool.remove(hit)
        conn.execute(f"UPDATE {TABLE} SET ownership = ?, ownership_note = ?, reporters = ? WHERE id = ?",
                     ((hit or {}).get("ownership") or "?", (hit or {}).get("ownership_note"), reps, rid))
        n += 1
    conn.commit()
    return n


def details_from_form4(obj) -> tuple[list[tuple[str, str]], list[dict]]:
    """edgartools の Form 4 から (報告者 [(CIK, 名前)], 買いの明細 [{date, shares, price, ownership, ownership_note}])。"""
    from data_quality import ownership_fields

    owners = getattr(getattr(obj, "reporting_owners", None), "owners", None) or []
    reporters = [(str(getattr(o, "cik", "") or ""), str(getattr(o, "name", "") or "")) for o in owners]
    rows = []
    purchases = getattr(obj, "common_stock_purchases", None)
    if purchases is not None and not purchases.empty:
        footnotes = getattr(obj, "footnotes", None)
        for _, r in purchases.iterrows():
            rows.append({"date": str(r.get("Date", ""))[:10], "shares": float(r.get("Shares", 0) or 0),
                         "price": float(r.get("Price", 0) or 0), **ownership_fields(r, footnotes)})
    return reporters, rows
