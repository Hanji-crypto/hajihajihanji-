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
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict

from data_quality import accession_from_url

TABLE = "insider_trades"
UNIQUE_INDEX = "ux_insider_trades_accession_line"
INSERT_COLUMNS = (
    "filing_date", "insider", "position", "ticker", "company", "cik",
    "avg_price", "buy_date", "total_shares", "total_value", "filing_url", "accession", "line_no",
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
    line_no INTEGER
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
    for col, typ in (("accession", "TEXT"), ("line_no", "INTEGER")):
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
                  filing_url, accession, rows) -> int:
    """1 通の書類の買いの明細を入れる。同じ書類が入っていれば何も足さない。入れた行数を返す。

    rows: [{"price", "buy_date", "shares", "value"}, ...]（data_quality.purchase_rows の結果。並びが line_no になる）
    """
    acc = accession or accession_key(filing_url)
    placeholders = ", ".join("?" * len(INSERT_COLUMNS))
    before = conn.total_changes
    conn.executemany(
        f"INSERT OR IGNORE INTO {TABLE} ({', '.join(INSERT_COLUMNS)}) VALUES ({placeholders})",
        [
            (str(filing_date), insider, position, ticker, company, cik,
             r["price"], r["buy_date"], r["shares"], r["value"], filing_url, acc, i)
            for i, r in enumerate(rows)
        ],
    )
    return conn.total_changes - before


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
