"""insider_store（insider_trades への書き込み・既存 DB の移行）と、取り込みの冪等性のテスト。実行: pytest"""
import os
import runpy
import sqlite3
import sys
import types

import pandas as pd
import pytest

import data_quality as dq
import insider_store as store

ACC = "0001104659-26-068980"
U_ISSUER = f"https://www.sec.gov/Archives/edgar/data/1783879/{ACC}-index.html"   # 同じ書類の別提出者URL
U_OWNER = f"https://www.sec.gov/Archives/edgar/data/1571355/{ACC}-index.html"
ACC2 = "0000070858-26-000439"
U2_A = f"https://www.sec.gov/Archives/edgar/data/70858/{ACC2}-index.html"
U2_B = f"https://www.sec.gov/Archives/edgar/data/1232860/{ACC2}-index.html"
U3 = "https://www.sec.gov/Archives/edgar/data/2130357/000122182026000005/0001221820-26-000005-index.html"

OLD_SCHEMA = """
CREATE TABLE insider_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filing_date TEXT, insider TEXT, position TEXT, ticker TEXT, company TEXT, cik TEXT,
    avg_price REAL, buy_date TEXT, total_shares REAL, total_value REAL, filing_url TEXT
);
CREATE TABLE insider_trades_backup_20261007 (
    id INT, filing_date TEXT, insider TEXT, position TEXT, ticker TEXT, company TEXT, cik TEXT,
    avg_price REAL, buy_date TEXT, total_shares REAL, total_value REAL, filing_url TEXT
);
"""


def _old_db(path):
    """移行前の形の DB。実際の DB で見つかった3つの形を入れる。"""
    conn = sqlite3.connect(path)
    conn.executescript(OLD_SCHEMA)
    rows = [
        # 1) 共同提出: 同じ書類が2つのURLで同じ中身のまま入っている → 片方を消す
        ("2026-06-01", "Malka Meyer", "HOOD", 80.3944, "2026-05-28", 249000.0, U_OWNER),
        ("2026-06-01", "Malka Meyer", "HOOD", 80.3944, "2026-05-28", 249000.0, U_ISSUER),
        # 2) 古い写しは書類内の同値の行を落としていた（4行）。後の写しは原本どおり8行 → 8行の方を残す
        *[("2026-08-12", "BOFA", "MUNEX", 12.29, "2026-08-10", s, U2_A) for s in (4797, 322, 751, 500)],
        *[("2026-08-12", "BOFA", "MUNEX", 12.29, "2026-08-10", s, U2_B)
          for s in (4797, 322, 751, 500, 500, 4797, 751, 322)],
        # 3) 1通の書類に同じ値の行が本当に2つある（直接保有と間接保有）→ 消さない
        ("2026-11-23", "Christopher P Liddell", "ANT", 83.0, "2026-11-20", 18072.0, U3),
        ("2026-11-23", "Christopher P Liddell", "ANT", 83.0, "2026-11-20", 18072.0, U3),
        ("2026-11-23", "Christopher P Liddell", "ANT", 83.0, "2026-11-20", 24096.0, U3),
    ]
    conn.executemany(
        "INSERT INTO insider_trades (filing_date, insider, ticker, avg_price, buy_date, total_shares, total_value,"
        " filing_url) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [(d, i, t, p, b, s, p * s, u) for d, i, t, p, b, s, u in rows],
    )
    conn.execute("INSERT INTO insider_trades_backup_20261007 SELECT * FROM insider_trades")
    conn.commit()
    return conn


def _count(conn, where="1=1", params=()):
    return conn.execute(f"SELECT COUNT(*) FROM insider_trades WHERE {where}", params).fetchone()[0]


def test_migrate_removes_joint_filing_copies_and_keeps_real_repeats(tmp_path):
    conn = _old_db(tmp_path / "t.db")
    result = store.migrate(conn)

    assert result["deleted_rows"] == 1 + 4
    assert result["deleted_value"] == pytest.approx(80.3944 * 249000 + 12.29 * (4797 + 322 + 751 + 500))
    assert _count(conn, "ticker = 'HOOD'") == 1
    assert _count(conn, "ticker = 'MUNEX'") == 8 and _count(conn, "filing_url = ?", (U2_B,)) == 8
    assert _count(conn, "ticker = 'ANT'") == 3  # 同じ値の2行は本物なので残る
    # 先に入った写しが残る（同数の時）
    assert conn.execute("SELECT filing_url FROM insider_trades WHERE ticker = 'HOOD'").fetchone()[0] == U_OWNER
    # 全行にキーが付き、書類ごとに 0 からの行番号
    assert _count(conn, "accession IS NULL OR line_no IS NULL") == 0
    assert [r[0] for r in conn.execute(
        "SELECT line_no FROM insider_trades WHERE accession = '0001221820-26-000005' ORDER BY id")] == [0, 1, 2]
    # バックアップの表には触らない
    assert conn.execute("SELECT COUNT(*) FROM insider_trades_backup_20261007").fetchone()[0] == 17


def test_migrate_is_idempotent(tmp_path):
    conn = _old_db(tmp_path / "t.db")
    store.migrate(conn)
    before = conn.execute("SELECT * FROM insider_trades ORDER BY id").fetchall()
    again = store.migrate(conn)
    assert again == {"deleted_rows": 0, "deleted_value": 0.0, "filled_rows": 0}
    assert conn.execute("SELECT * FROM insider_trades ORDER BY id").fetchall() == before


def test_unique_index_rejects_same_filing_line(tmp_path):
    conn = _old_db(tmp_path / "t.db")
    store.migrate(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO insider_trades (accession, line_no, filing_url) VALUES (?, 0, ?)", (ACC, U_ISSUER))


ROWS = [
    {"price": 83.0, "buy_date": "2026-11-20", "shares": 18072.0, "value": 83.0 * 18072},
    {"price": 83.0, "buy_date": "2026-11-20", "shares": 18072.0, "value": 83.0 * 18072},
    {"price": 83.0, "buy_date": "2026-11-20", "shares": 24096.0, "value": 83.0 * 24096},
]


def _insert(conn, url, accession=None):
    return store.insert_filing(conn, filing_date="2026-11-23", insider="Christopher P Liddell", position="Director",
                               ticker="ANT", company="Anthropic", cik="2130357", filing_url=url,
                               accession=accession, rows=ROWS)


def test_insert_filing_twice_adds_nothing(tmp_path):
    conn = sqlite3.connect(tmp_path / "t.db")
    store.migrate(conn)
    assert _insert(conn, U3, "0001221820-26-000005") == 3   # 同値の2行も入る
    assert _insert(conn, U3, "0001221820-26-000005") == 0
    # 同じ書類を別の提出者URLで流しても増えない（受付番号は URL から読む）
    assert _insert(conn, U3.replace("/2130357/", "/1221820/")) == 0
    assert _count(conn) == 3


# ---------------------------------------------------------------- 取り込みスクリプト全体（同じ日を2回流す）
class _Obj:
    def __init__(self, ticker, insider, purchases):
        self.issuer = types.SimpleNamespace(ticker=ticker, name=f"{ticker} Inc", cik="123")
        self.insider_name = insider
        self.position = "Director"
        self.footnotes = None
        self.common_stock_purchases = pd.DataFrame(purchases)


class _Filing:
    def __init__(self, url, accession, obj, form="4"):
        self.url, self.accession_no, self._obj, self.form = url, accession, obj, form
        self.xml = "<xml/>"
        self.filing_date = "2026-11-23"

    def obj(self):
        return self._obj


PLSE_ORIG, PLSE_AMEND = "0001437749-26-016190", "0001437749-26-016208"
PLSE_URL = f"https://www.sec.gov/Archives/edgar/data/1191249/{PLSE_ORIG}-index.html"


def _fake_filings():
    liddell = _Obj("ANT", "Christopher P Liddell", [
        {"Date": "2026-11-20", "Shares": s, "Price": 83.0, "Security": "Common"} for s in (18072, 18072, 24096)])
    meyer = _Obj("HOOD", "Malka Meyer", [
        {"Date": "2026-05-28", "Shares": 249000, "Price": 80.3944, "Security": "Common"}])
    return [
        _Filing(U3, "0001221820-26-000005", liddell),
        _Filing(U_OWNER, ACC, meyer),
        _Filing(U_ISSUER, ACC, meyer),   # 共同提出: 同じ書類が別URLでもう一度一覧に載る
        # 原本と、同じ日に出た訂正（4/A。株数を直した）。両方残し、原本に「置き換えられた」の印
        _Filing(PLSE_URL, PLSE_ORIG, _Obj("PLSE", "Paul A Laviolette", [
            {"Date": "2026-11-20", "Shares": 15000, "Price": 19.69, "Security": "Common"}])),
        _Filing(PLSE_URL.replace(PLSE_ORIG, PLSE_AMEND), PLSE_AMEND, _Obj("PLSE", "Paul A Laviolette", [
            {"Date": "2026-11-20", "Shares": 16000, "Price": 19.69, "Security": "Common"}]), form="4/A"),
    ]


def _run_ingest(tmp_path, monkeypatch, filings=None):
    filings = filings or _fake_filings
    fake = types.ModuleType("edgar")
    fake.set_identity = lambda *_: None
    fake.get_filings = lambda **_: filings()
    fake.get_current_filings = lambda **_: filings()
    monkeypatch.setitem(sys.modules, "edgar", fake)
    import filing_links
    monkeypatch.setattr(filing_links, "resolve_pending",
                        lambda *a, **k: {"resolved": 0, "failed": 0, "remaining": 0})
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(sys, "argv", ["a5_backfill_v3.py", "--daily", "--lookback-days", "2"])
    runpy.run_path(os.path.join(os.path.dirname(__file__), "a5_backfill_v3.py"), run_name="__main__")


def test_ingest_same_day_twice_keeps_row_count(tmp_path, monkeypatch):
    _old_db(tmp_path / "insider.db").close()   # 重複の入った移行前の DB から始める

    _run_ingest(tmp_path, monkeypatch)
    conn = sqlite3.connect(tmp_path / "insider.db")
    first = conn.execute("SELECT * FROM insider_trades ORDER BY id").fetchall()
    assert _count(conn, "ticker = 'ANT'") == 3 and _count(conn, "ticker = 'HOOD'") == 1
    assert conn.execute(
        "SELECT accession, form_type, amends_accession, amendment_kind, superseded_by, is_superseded "
        "FROM insider_trades WHERE ticker = 'PLSE' ORDER BY accession").fetchall() == [
        (PLSE_ORIG, "4", None, None, PLSE_AMEND, 1),
        (PLSE_AMEND, "4/A", PLSE_ORIG, "4/A", None, 0),
    ]
    # 移行前からあった行も、書式（4 / 4/A）が EDGAR の一覧から埋まる
    assert _count(conn, "form_type IS NULL") == 0
    conn.close()

    _run_ingest(tmp_path, monkeypatch)
    conn = sqlite3.connect(tmp_path / "insider.db")
    assert conn.execute("SELECT * FROM insider_trades ORDER BY id").fetchall() == first


def test_ingest_into_empty_db_twice(tmp_path, monkeypatch):
    sqlite3.connect(tmp_path / "insider.db").close()
    _run_ingest(tmp_path, monkeypatch)
    conn = sqlite3.connect(tmp_path / "insider.db")
    n = _count(conn)
    assert n == 6  # ANT 3行（同値の2行を含む）+ HOOD 1行（別URLの写しは入らない）+ PLSE 原本と 4/A
    conn.close()
    _run_ingest(tmp_path, monkeypatch)
    assert _count(sqlite3.connect(tmp_path / "insider.db")) == n


# ---------------------------------------------------------------- 表示側の重複判定（移行前の DB 向け）
def test_clean_trades_keeps_the_most_complete_copy():
    def row(i, shares, url):
        return {"id": i, "ticker": "MUNEX", "avg_price": 12.29, "total_shares": shares,
                "total_value": 12.29 * shares, "filing_url": url, "buy_date": "2026-08-10",
                "filing_date": "2026-08-12", "insider": "x", "company": "c"}

    first = [row(i, s, U2_A) for i, s in enumerate((4797, 322, 751, 500), 1)]
    later = [row(10 + i, s, U2_B) for i, s in enumerate((4797, 322, 751, 500, 500, 4797, 751, 322))]
    out, rep = dq.clean_trades(pd.DataFrame(first + later))
    assert len(out) == 8 and rep.excluded["duplicate_filing"] == 4
    assert set(out["filing_url_raw"] if "filing_url_raw" in out else out["filing_url"]) == {U2_B}


# ---------------------------------------------------------------- 実データ（insider.db の写しで移行を試す。本物は変えない）
REAL_DB = os.path.join(os.path.dirname(__file__), "insider.db")


@pytest.mark.skipif(not os.path.exists(REAL_DB), reason="insider.db が無い")
def test_real_db_migration_on_a_copy(tmp_path):
    import shutil

    path = tmp_path / "insider.db"
    shutil.copy(REAL_DB, path)
    conn = sqlite3.connect(path)
    backup_before = conn.execute("SELECT COUNT(*) FROM insider_trades_backup_20261007").fetchone()[0]
    thiel_before = _count(conn, "ticker = 'PLTR' AND insider LIKE '%Thiel%'")
    store.migrate(conn, vacuum=False)

    # 1つの受付番号に URL は1つだけ
    urls = conn.execute("SELECT accession, COUNT(DISTINCT filing_url) FROM insider_trades GROUP BY accession").fetchall()
    assert all(n == 1 for _, n in urls)
    # 1つの書類の行の数だけ行番号がある（0..n-1）
    assert conn.execute(
        "SELECT COUNT(*) FROM (SELECT accession FROM insider_trades GROUP BY accession "
        "HAVING COUNT(*) != MAX(line_no) + 1 OR MIN(line_no) != 0)").fetchone()[0] == 0
    # 例に挙がった行: HOOD の Malka Meyer は各書類1行、ANT の Liddell は原本どおり3行、PLTR の Thiel はそのまま
    assert all(n == 1 for (n,) in conn.execute(
        "SELECT COUNT(*) FROM insider_trades WHERE ticker = 'HOOD' AND insider = 'Malka Meyer' "
        "AND accession IN ('0001104659-26-068980', '0001104659-26-070232', '0001104659-26-071829') GROUP BY accession"))
    assert _count(conn, "accession = '0001221820-26-000005'") in (0, 3)
    assert _count(conn, "ticker = 'PLTR' AND insider LIKE '%Thiel%'") == thiel_before
    assert conn.execute("SELECT COUNT(*) FROM insider_trades_backup_20261007").fetchone()[0] == backup_before
    assert store.migrate(conn, vacuum=False)["deleted_rows"] == 0


# ---------------------------------------------------------------- 訂正（4/A）と再提出の印
def _filing(conn, acc, rows, *, form="4", filed="2026-05-11", insider="Paul A Laviolette", cik="0001625101"):
    """rows: [(取引日, 単価, 株数), ...]"""
    store.insert_filing(
        conn, filing_date=filed, insider=insider, position="CEO", ticker="PLSE", company="Pulse", cik=cik,
        filing_url=f"https://www.sec.gov/Archives/edgar/data/1191249/{acc}-index.html", accession=acc,
        rows=[{"buy_date": d, "price": p, "shares": s, "value": p * s} for d, p, s in rows], form_type=form)


def _marks(conn):
    return {(a, n): (am, k, by, sup) for a, n, am, k, by, sup in conn.execute(
        "SELECT accession, line_no, amends_accession, amendment_kind, superseded_by, is_superseded "
        "FROM insider_trades ORDER BY id")}


def _fresh(tmp_path):
    conn = sqlite3.connect(tmp_path / "t.db")
    store.migrate(conn)
    return conn


A1, A2, A3, A4 = "0000000001-26-000001", "0000000001-26-000002", "0000000001-26-000003", "0000000001-26-000004"


def test_amendment_supersedes_original_and_both_rows_stay(tmp_path):
    conn = _fresh(tmp_path)
    _filing(conn, A1, [("2026-05-11", 19.69, 150000)])                       # 原本（株数の誤り）
    _filing(conn, A2, [("2026-05-11", 19.69, 15000)], form="4/A", filed="2026-05-12")
    r = store.link_amendments(conn)
    assert r["amendments"] == 1 and r["superseded_rows"] == 1
    assert r["superseded_value"] == pytest.approx(19.69 * 150000)
    assert _marks(conn) == {(A1, 0): (None, None, A2, 1), (A2, 0): (A1, "4/A", None, 0)}
    assert _count(conn) == 2   # 両方残る
    assert store.link_amendments(conn)["changed_rows"] == 0   # 冪等


def test_partial_amendment_only_replaces_the_dates_it_restates(tmp_path):
    conn = _fresh(tmp_path)
    _filing(conn, A1, [("2026-05-08", 10.0, 1000), ("2026-05-11", 10.0, 2000)])
    _filing(conn, A2, [("2026-05-11", 10.5, 2000)], form="4/A", filed="2026-05-13")
    store.link_amendments(conn)
    m = _marks(conn)
    assert m[(A1, 0)][3] == 0 and m[(A1, 1)] == (None, None, A2, 1)   # 5/08 の行は直されていないので数える


def test_refiled_identical_filing_supersedes_the_earlier_one(tmp_path):
    conn = _fresh(tmp_path)
    _filing(conn, A1, [("2026-09-08", 12.4719, 100000)], filed="2026-09-11")
    _filing(conn, A2, [("2026-09-08", 12.4719, 100000)], filed="2026-09-11")   # 同じ日に同じ中身でもう1通
    store.link_amendments(conn)
    assert _marks(conn) == {(A1, 0): (None, None, A2, 1), (A2, 0): (A1, "refiled", None, 0)}


def test_second_amendment_points_to_the_original_and_replaces_the_first(tmp_path):
    conn = _fresh(tmp_path)
    _filing(conn, A1, [("2026-04-14", 1.0047, 108388)], filed="2026-04-16")
    _filing(conn, A2, [("2026-04-14", 1.0047, 108388), ("2026-04-14", 1.0338, 2000)], form="4/A", filed="2026-08-31")
    _filing(conn, A3, [("2026-04-14", 1.0047, 108388), ("2026-04-14", 1.0338, 2000)], form="4/A", filed="2026-08-31")
    store.link_amendments(conn)
    m = _marks(conn)
    assert m[(A2, 0)] == (A1, "4/A", A3, 1) and m[(A2, 1)] == (A1, "4/A", A3, 1)
    assert m[(A3, 0)] == (A1, "4/A", None, 0)
    assert m[(A1, 0)] == (None, None, A3, 1)
    counted = conn.execute("SELECT accession FROM insider_trades WHERE is_superseded = 0").fetchall()
    assert {a for (a,) in counted} == {A3}


def test_no_link_between_different_insiders_or_later_originals(tmp_path):
    conn = _fresh(tmp_path)
    _filing(conn, A1, [("2026-05-11", 10.0, 1000)])
    _filing(conn, A2, [("2026-05-11", 10.0, 1000)], insider="Someone Else")       # 別の内部者: 再提出ではない
    _filing(conn, A3, [("2026-06-01", 10.0, 1000)], form="4/A", filed="2026-06-02")  # 取引日が重ならない 4/A
    _filing(conn, A4, [("2026-05-11", 11.0, 1000)], filed="2026-05-12")            # 中身が違う別の書類
    r = store.link_amendments(conn)
    assert r["superseded_rows"] == 0 and r["amendments"] == 0 and r["refiled"] == 0


def test_clean_trades_and_load_trades_do_not_count_superseded_rows(tmp_path):
    path = tmp_path / "t.db"
    conn = sqlite3.connect(path)
    store.migrate(conn)
    _filing(conn, A1, [("2026-05-11", 19.69, 150000)])
    _filing(conn, A2, [("2026-05-11", 19.69, 15000)], form="4/A", filed="2026-05-12")
    store.link_amendments(conn)
    conn.close()
    # 列を指定して読むページ（Workstation・Daily Compare）でも、置き換えられた行は数えない
    df, rep = dq.load_trades(str(path), "id, filing_date, ticker, avg_price, total_shares, total_value, filing_url")
    assert df["total_value"].sum() == pytest.approx(19.69 * 15000)
    assert rep.excluded["superseded"] == 1
    df, _ = dq.load_trades(str(path))
    assert len(df) == 1 and df["accession"].tolist() == [A2]
