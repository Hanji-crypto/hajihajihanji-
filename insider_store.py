"""insider_trades への書き込み（取り込み側の唯一の入口）。同じ書類を何度流しても行が増えない。

■ なぜ要るか（2026-12 に見つかった重複）
EDGAR の索引は、共同提出の Form 4（内部者が複数・発行体と提出者が別など）を提出者の CIK ごとに
別の URL で載せる（…/data/<CIK>/<受付番号>-index.html）。2026-11-23 より前の取り込みは URL だけで
取得済みを判定していたため、同じ書類が URL の数だけ入り、3,314 書類・10,163 行が二重に入っていた。

■ 一意のキー
1 通の Form 4 には、同じ日・同じ単価・同じ株数の取引行が本当に複数あることがある
（例: 直接保有と信託・家族名義など、保有形態ごとに行を分けて報告する。SEC の原本で確認済み）。
そのため (受付番号, 内部者, 取引日, 単価, 株数) を一意にすると本物の行を潰してしまう。
キーは「受付番号 + 書類の中の行番号（line_no）」にする。
- accession : 受付番号（0001234567-26-000123）。URL から読めない時は URL をそのまま入れる。
- line_no   : その書類の買いの明細を取り込んだ順に 0, 1, 2, ...（同じ書類なら何度パースしても同じ順）。
UNIQUE(accession, line_no) の索引を張り、INSERT OR IGNORE で入れる。

■ 既存の DB の移行（migrate）
取り込みの最初に毎回呼ぶ。済んでいれば何もしない（冪等）。
1. accession / line_no の列を足す。
2. 同じ受付番号が複数の URL で入っている書類は、行数が最も多い URL の写しだけを残す
   （古い取り込みが書類内の同値の行を落とした写しがあり、多い方が原本に一致する。同数なら先に入った方）。
3. 残った行に accession と line_no（id 順）を入れ、一意の索引を張る。
insider_trades_backup_* などほかの表には触らない。

■ 訂正（Form 4/A）と再提出（link_amendments）
同じ取引が別の受付番号でもう一度出ることがある。どちらの行も消さずに残し、印を付ける。
- form_type        : "4" / "4/A"（取り込み時の EDGAR の書式。分からない古い行は NULL）
- amends_accession : この書類が訂正・再提出している元の書類の受付番号
- amendment_kind   : "4/A"（訂正）/ "refiled"（中身が同じ書類の再提出）
- superseded_by    : この行を置き換えた書類の受付番号
- is_superseded    : 1 なら置き換えられた側。金額の集計（data_quality.clean_trades）では数えない
規則（同じ発行体 CIK・同じ内部者の、先に出た書類だけを元とみなす。提出日→受付番号の順）:
- 4/A: 取引日が重なる、いちばん新しい先の書類が元。元の行のうち 4/A に出てくる取引日の行だけを置き換える
  （4/A が一部の取引だけを直す時に、直していない行まで消さないため）。
- 再提出: 4/A でなくても、取引の中身（取引日・単価・株数の組）が先の書類とまったく同じなら再提出。元の行をすべて置き換える。
連鎖（元 → 4/A → 2 通目の 4/A）は、いちばん新しいものだけが数えられる。
"""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict

from data_quality import accession_from_url

TABLE = "insider_trades"
UNIQUE_INDEX = "ux_insider_trades_accession_line"
INSERT_COLUMNS = (
    "filing_date", "insider", "position", "ticker", "company", "cik",
    "avg_price", "buy_date", "total_shares", "total_value", "filing_url", "accession", "line_no", "form_type",
    "ownership", "ownership_note", "reporters",
)
AMENDMENT = "4/A"
REFILED = "refiled"
# migrate で足す列（名前, 型）。古い DB にも順に足す
ADDED_COLUMNS = (
    ("accession", "TEXT"), ("line_no", "INTEGER"),
    ("form_type", "TEXT"), ("amends_accession", "TEXT"), ("amendment_kind", "TEXT"),
    ("superseded_by", "TEXT"), ("is_superseded", "INTEGER NOT NULL DEFAULT 0"),
    # 同じ取引を別の報告者が出した書類（same_trade.py）
    ("ownership", "TEXT"), ("ownership_note", "TEXT"), ("reporters", "TEXT"),
    ("same_trade_as", "TEXT"), ("same_trade_basis", "TEXT"), ("is_duplicate_report", "INTEGER NOT NULL DEFAULT 0"),
)

CREATE_TABLE = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filing_date TEXT,
    insider TEXT,
    position TEXT,
    ticker TEXT,
    company TEXT,
    cik TEXT,
    avg_price REAL,
    buy_date TEXT,
    total_shares REAL,
    total_value REAL,
    filing_url TEXT,
    accession TEXT,
    line_no INTEGER,
    form_type TEXT,
    amends_accession TEXT,
    amendment_kind TEXT,
    superseded_by TEXT,
    is_superseded INTEGER NOT NULL DEFAULT 0
)
"""


def accession_key(filing_url) -> str | None:
    """行の書類キー: 受付番号、読めなければ URL そのもの。"""
    return accession_from_url(filing_url) or (filing_url if isinstance(filing_url, str) and filing_url else None)


def _columns(conn: sqlite3.Connection) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({TABLE})")}


def duplicate_copies(conn: sqlite3.Connection) -> list[int]:
    """同じ受付番号が複数の URL で入っている時、残さない方の写しの行 id。"""
    by_acc: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    for rid, url in conn.execute(f"SELECT id, filing_url FROM {TABLE} ORDER BY id"):
        acc = accession_key(url)
        if acc:
            by_acc[acc][url].append(rid)
    drop: list[int] = []
    for copies in by_acc.values():
        if len(copies) < 2:
            continue
        keep = max(copies, key=lambda u: (len(copies[u]), -min(copies[u])))
        for url, ids in copies.items():
            if url != keep:
                drop.extend(ids)
    return drop


def migrate(conn: sqlite3.Connection, vacuum: bool = True) -> dict:
    """既存の DB を一意のキーつきに移行する（済んでいれば何もしない）。消した行数などを返す。"""
    conn.execute(CREATE_TABLE)
    cols = _columns(conn)
    for col, typ in ADDED_COLUMNS:
        if col not in cols:
            conn.execute(f"ALTER TABLE {TABLE} ADD COLUMN {col} {typ}")

    drop = duplicate_copies(conn)
    dropped_value = 0.0
    if drop:
        conn.execute("CREATE TEMP TABLE IF NOT EXISTS _drop_ids (id INTEGER PRIMARY KEY)")
        conn.execute("DELETE FROM _drop_ids")
        conn.executemany("INSERT INTO _drop_ids (id) VALUES (?)", ((i,) for i in drop))
        (dropped_value,) = conn.execute(
            f"SELECT COALESCE(SUM(total_value), 0) FROM {TABLE} WHERE id IN (SELECT id FROM _drop_ids)").fetchone()
        conn.execute(f"DELETE FROM {TABLE} WHERE id IN (SELECT id FROM _drop_ids)")
        conn.execute("DROP TABLE _drop_ids")

    # accession / line_no が空の行（移行前の行）に値を入れる。行番号は書類ごとに id 順。
    pending = conn.execute(
        f"SELECT COUNT(*) FROM {TABLE} WHERE accession IS NULL OR line_no IS NULL").fetchone()[0]
    if pending:
        next_no: dict[str, int] = {}
        for acc, n in conn.execute(
                f"SELECT accession, MAX(line_no) FROM {TABLE} WHERE accession IS NOT NULL AND line_no IS NOT NULL "
                "GROUP BY accession"):
            next_no[acc] = n + 1
        updates = []
        for rid, url in conn.execute(
                f"SELECT id, filing_url FROM {TABLE} WHERE accession IS NULL OR line_no IS NULL ORDER BY id"):
            acc = accession_key(url)
            if acc is None:
                continue  # URL の無い行は一意のキーを持てない（今の DB には無い）
            no = next_no.get(acc, 0)
            next_no[acc] = no + 1
            updates.append((acc, no, rid))
        conn.executemany(f"UPDATE {TABLE} SET accession = ?, line_no = ? WHERE id = ?", updates)

    conn.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {UNIQUE_INDEX} ON {TABLE}(accession, line_no)")
    conn.execute(f"CREATE INDEX IF NOT EXISTS idx_insider_trades_filing_url ON {TABLE}(filing_url)")
    conn.commit()
    if drop and vacuum:
        conn.execute("VACUUM")  # 消した分だけファイルを小さくする（毎日コミットする DB のため）
    return {"deleted_rows": len(drop), "deleted_value": float(dropped_value), "filled_rows": int(pending)}


def existing_accessions(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute(f"SELECT DISTINCT accession FROM {TABLE} WHERE accession IS NOT NULL")}


def insert_filing(conn: sqlite3.Connection, *, filing_date, insider, position, ticker, company, cik,
                  filing_url, accession, rows, form_type=None, reporters=None) -> int:
    """1 通の書類の買いの明細を入れる。同じ書類が入っていれば何も足さない。入れた行数を返す。

    rows: [{"price", "buy_date", "shares", "value"}, ...]（data_quality.purchase_rows の結果。並びが line_no になる）
    form_type: EDGAR の書式（"4" / "4/A"）。訂正の判定（link_amendments）に使う。
    reporters: 報告者 [(CIK, 名前), ...]。行の "ownership"（D/I）・"ownership_note"（保有形態と脚注）とあわせて、
      別の報告者が同じ取引を出した書類の判定（same_trade.py）に使う。
    """
    reporters_json = json.dumps([list(x) for x in reporters], ensure_ascii=False) if reporters else None
    acc = accession or accession_key(filing_url)
    placeholders = ", ".join("?" * len(INSERT_COLUMNS))
    before = conn.total_changes
    conn.executemany(
        f"INSERT OR IGNORE INTO {TABLE} ({', '.join(INSERT_COLUMNS)}) VALUES ({placeholders})",
        [
            (str(filing_date), insider, position, ticker, company, cik,
             r["price"], r["buy_date"], r["shares"], r["value"], filing_url, acc, i, form_type,
             r.get("ownership"), r.get("ownership_note"), reporters_json)
            for i, r in enumerate(rows)
        ],
    )
    return conn.total_changes - before


def rows_without_form_type(conn: sqlite3.Connection) -> tuple[str, str] | None:
    """form_type が分からない行の提出日の範囲（無ければ None）。"""
    lo, hi = conn.execute(
        f"SELECT MIN(substr(filing_date, 1, 10)), MAX(substr(filing_date, 1, 10)) FROM {TABLE} "
        "WHERE form_type IS NULL AND filing_date IS NOT NULL").fetchone()
    return (lo, hi) if lo else None


def set_form_types(conn: sqlite3.Connection, amendment_accessions: set[str], since: str, until: str) -> int:
    """form_type が分からない行（since〜until の提出分）に、4/A の受付番号の一覧から "4/A" か "4" を入れる。"""
    acc = sorted(amendment_accessions)
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS _amend (accession TEXT PRIMARY KEY)")
    conn.execute("DELETE FROM _amend")
    conn.executemany("INSERT OR IGNORE INTO _amend VALUES (?)", ((a,) for a in acc))
    before = conn.total_changes
    conn.execute(
        f"UPDATE {TABLE} SET form_type = CASE WHEN accession IN (SELECT accession FROM _amend) THEN ? ELSE '4' END "
        "WHERE form_type IS NULL AND substr(filing_date, 1, 10) BETWEEN ? AND ?", (AMENDMENT, since, until))
    conn.execute("DROP TABLE _amend")
    conn.commit()
    return conn.total_changes - before


def _norm_name(v) -> str:
    return " ".join(str(v or "").upper().split())


def compute_amendments(conn: sqlite3.Connection) -> dict[int, tuple]:
    """行 id → (amends_accession, amendment_kind, superseded_by, is_superseded) のあるべき値（規則はモジュールの説明）。"""
    filings: dict[str, dict] = {}
    for rid, acc, fd, cik, insider, bd, price, shares, form in conn.execute(
            f"SELECT id, accession, filing_date, cik, insider, buy_date, avg_price, total_shares, form_type "
            f"FROM {TABLE} WHERE accession IS NOT NULL ORDER BY id"):
        f = filings.setdefault(acc, {"date": str(fd or "")[:10], "group": (str(cik or ""), _norm_name(insider)),
                                     "form": form, "rows": []})
        f["rows"].append((rid, str(bd or "")[:10], price, shares))

    groups: dict[tuple, list[str]] = defaultdict(list)
    for acc, f in filings.items():
        groups[f["group"]].append(acc)

    state = {rid: (None, None, None, 0) for f in filings.values() for rid, *_ in f["rows"]}
    for accs in groups.values():
        if len(accs) < 2:
            continue
        accs.sort(key=lambda a: (filings[a]["date"], a))
        for i, acc in enumerate(accs):
            new = filings[acc]
            dates = {r[1] for r in new["rows"]}
            content = sorted((r[1], r[2] if r[2] is not None else -1.0, r[3]) for r in new["rows"])
            original, kind, covered, replaced = None, None, None, []
            if new["form"] == AMENDMENT:
                overlap = [p for p in accs[:i] if dates & {r[1] for r in filings[p]["rows"]}]
                originals = [p for p in overlap if filings[p]["form"] != AMENDMENT] or overlap
                if originals:
                    # 元は 4/A でない書類（SEC の dateOfOriginalSubmission が指す書類）。同じ元を直した先の 4/A も置き換える
                    original, kind, covered = originals[-1], AMENDMENT, dates
                    replaced = [original] + [p for p in overlap if filings[p].get("amends") == original]
            else:
                for prev in reversed(accs[:i]):
                    old = filings[prev]
                    if sorted((r[1], r[2] if r[2] is not None else -1.0, r[3]) for r in old["rows"]) == content:
                        original, kind, covered, replaced = prev, REFILED, None, [prev]
                        break
            if original is None:
                continue
            new["amends"] = original
            for rid, *_ in new["rows"]:
                _, _, by, sup = state[rid]
                state[rid] = (original, kind, by, sup)
            for prev in replaced:
                for rid, bd, *_ in filings[prev]["rows"]:
                    if covered is None or bd in covered:
                        amends, k, _, _ = state[rid]
                        state[rid] = (amends, k, acc, 1)
    return state


def link_amendments(conn: sqlite3.Connection) -> dict:
    """訂正・再提出の印を付け直す（冪等。値が変わる行だけ書き換える）。集計を返す。"""
    want = compute_amendments(conn)
    have = {rid: (a, k, b, s) for rid, a, k, b, s in conn.execute(
        f"SELECT id, amends_accession, amendment_kind, superseded_by, is_superseded FROM {TABLE}")}
    changes = [(*v, rid) for rid, v in want.items() if have.get(rid) != v]
    conn.executemany(
        f"UPDATE {TABLE} SET amends_accession = ?, amendment_kind = ?, superseded_by = ?, is_superseded = ? "
        "WHERE id = ?", changes)
    conn.commit()
    stats = conn.execute(
        f"SELECT COUNT(DISTINCT CASE WHEN amendment_kind = ? THEN accession END), "
        f"COUNT(DISTINCT CASE WHEN amendment_kind = ? THEN accession END), "
        f"SUM(is_superseded), COALESCE(SUM(CASE WHEN is_superseded = 1 THEN total_value END), 0) FROM {TABLE}",
        (AMENDMENT, REFILED)).fetchone()
    return {"changed_rows": len(changes), "amendments": stats[0], "refiled": stats[1],
            "superseded_rows": int(stats[2] or 0), "superseded_value": float(stats[3])}


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description="insider.db を一意のキーつきに移行する（重複の削除を含む）")
    p.add_argument("db", nargs="?", default="insider.db")
    p.add_argument("--dry-run", action="store_true", help="消す行数だけ数えて、DB は変えない")
    a = p.parse_args()
    c = sqlite3.connect(a.db)
    if a.dry_run:
        ids = duplicate_copies(c)
        print(f"消す行（同じ書類の別 URL の写し）: {len(ids):,} 行")
    else:
        print(migrate(c))
    c.close()
