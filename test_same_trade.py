"""same_trade（別の報告者が同じ取引を報告している書類）のテスト。実行: pytest"""
import json
import sqlite3
import types

import pandas as pd
import pytest

import data_quality as dq
import insider_store as store
import same_trade as st

ORBIMED_NOTE = ("See footnotes | Securities held by OrbiMed Private Investments VII, LP (\"OPI VII\"). OrbiMed Capital GP "
                "VII LLC is the general partner of OPI VII. OrbiMed Advisors LLC is the managing member of OrbiMed GP.")
ORBIMED = [("0001055951", "ORBIMED ADVISORS LLC"), ("0001760648", "OrbiMed Capital GP VII LLC")]
THOMPSON = [("0001357522", "Thompson Peter A.")]


@pytest.mark.parametrize("name, text, expected", [
    ("ORBIMED ADVISORS LLC", ORBIMED_NOTE, True),
    ("OrbiMed Capital GP VII LLC", ORBIMED_NOTE, True),
    ("GORDON CARL L", "a committee comprised of Carl L. Gordon, W. Carter Neild", True),   # SEC の人名は「姓 名」
    ("LOR INC", "Held indirectly through LOR, Inc.", True),
    ("ARCH Venture Fund XIV, L.P.", 'Shares were purchased by ARCH Venture Fund XIV, L.P. ("ARCH XIV").', True),
    ("ARCH Venture Fund XIII, L.P.", 'Shares were purchased by ARCH Venture Fund XIV, L.P.', False),   # 番号違いの別ファンド
    ("SMITH JOHN", "Held by John Smithers Trust", False),
    ("Thompson Peter A.", "By Peter Thompsonville LLC", False),
    ("FUND LLC", "By Fund LLC", False),   # 固有の語が無い名前では決めない
    ("ORBIMED ADVISORS LLC", "", False),
])
def test_name_appears(name, text, expected):
    assert st.name_appears(name, text) is expected


def _db(tmp_path):
    conn = sqlite3.connect(tmp_path / "t.db")
    store.migrate(conn)
    return conn


def _filing(conn, acc, reporters, rows, *, filed="2026-11-04", insider=None, cik="0002124080", form="4"):
    """rows: [(取引日, 単価, 株数, D/I, 保有形態と脚注)]"""
    store.insert_filing(
        conn, filing_date=filed, insider=insider or " / ".join(n for _, n in reporters or [("", "Unknown")]), position="Director",
        ticker="ASPE", company="Aspen", cik=cik,
        filing_url=f"https://www.sec.gov/Archives/edgar/data/1/{acc}-index.html", accession=acc,
        rows=[{"buy_date": d, "price": p, "shares": s, "value": p * s, "ownership": o, "ownership_note": n}
              for d, p, s, o, n in rows],
        form_type=form, reporters=reporters)


def _marks(conn):
    return {a: (ref, basis, dup) for a, ref, basis, dup in conn.execute(
        "SELECT accession, same_trade_as, same_trade_basis, is_duplicate_report FROM insider_trades ORDER BY id")}


A1, A2, A3 = "0000947871-26-000980", "0000947871-26-000981", "0000947871-26-000982"


def test_fund_and_its_director_count_once(tmp_path):
    conn = _db(tmp_path)
    _filing(conn, A1, ORBIMED, [("2026-11-02", 15.0, 1_000_000, "I", ORBIMED_NOTE)])
    _filing(conn, A2, THOMPSON, [("2026-11-02", 15.0, 1_000_000, "I", ORBIMED_NOTE)])   # 取締役の書類（受益を否認）
    r = st.link_same_trades(conn)
    assert r["duplicate_groups"] == 1 and r["duplicate_rows"] == 1 and r["duplicate_value"] == 15_000_000
    assert _marks(conn) == {A1: (None, None, 0), A2: (f"{A1}#0", "named_in_footnote", 1)}
    assert _count(conn) == 2   # 両方残る
    assert st.link_same_trades(conn)["changed_rows"] == 0   # 冪等


def _count(conn):
    return conn.execute("SELECT COUNT(*) FROM insider_trades").fetchone()[0]


def test_shared_reporter_counts_once_and_keeps_the_filing_with_more_rows(tmp_path):
    conn = _db(tmp_path)
    ault = [("0001212502", "AULT MILTON C III")]
    _filing(conn, A1, ault, [("2026-09-04", 0.1926, 196_800, "D", "")], filed="2026-09-05")
    _filing(conn, A2, ault + [("0001677077", "Ault & Company, Inc.")],
            [("2026-09-04", 0.1926, 196_800, "D", ""), ("2026-09-04", 0.1926, 196_800, "D", "")], filed="2026-09-06")
    st.link_same_trades(conn)
    m = conn.execute("SELECT accession, is_duplicate_report, same_trade_basis FROM insider_trades ORDER BY id").fetchall()
    # 代表は行の多い書類（同じ書類の中の同値の行は本物の別行なので両方数える）
    assert m == [(A1, 1, "shared_reporter"), (A2, 0, None), (A2, 0, None)]


def test_separate_buyers_at_the_same_price_are_not_touched(tmp_path):
    conn = _db(tmp_path)
    note = "D"
    # IPO の directed share program で、別々の取締役が同じ株数を同じ価格で買った（直接保有・報告者も別）
    _filing(conn, A1, [("1", "Katzman James C")], [("2026-06-04", 20.0, 25_000, note, "Directed share program")])
    _filing(conn, A2, [("2", "Mcrae Jeffrey L.")], [("2026-06-04", 20.0, 25_000, note, "Directed share program")])
    # 各自の ESPP・IRA の口座（文言が同じでも別の口座）
    _filing(conn, A3, [("3", "Cao Min")], [("2026-09-07", 30.0, 140, "I", "By ESPP Trust")])
    _filing(conn, "0000000009-26-000001", [("4", "Fang Shu-Hua")], [("2026-09-07", 30.0, 140, "I", "By ESPP Trust")])
    r = st.link_same_trades(conn)
    assert r["duplicate_rows"] == 0 and r["possible_rows"] == 0
    assert all(v == (None, None, 0) for v in _marks(conn).values())


def test_doubtful_pairs_are_marked_but_still_counted(tmp_path):
    conn = _db(tmp_path)
    _filing(conn, A1, [("1", "Press Philip H")], [("2026-11-19", 4.0, 20_000, "I", "By Positivo LLC")])
    _filing(conn, A2, [("2", "Wlezien Alexander M.")], [("2026-11-19", 4.0, 20_000, "I", "By Positivo LLC")])
    _filing(conn, A3, [("3", "Duggan Robert W")], [("2026-06-12", 13.12, 3_810_000, "D", "")], cik="1",
            filed="2026-06-12")
    _filing(conn, "0000000009-26-000001", [("4", "Zanganeh Mahkam")],
            [("2026-06-12", 13.12, 3_810_000, "I", "By Spouse | The Reporting Person disclaims beneficial ownership")],
            cik="1", filed="2026-06-13")
    r = st.link_same_trades(conn)
    assert r["duplicate_rows"] == 0 and r["possible_rows"] == 2
    m = _marks(conn)
    assert m[A2] == (f"{A1}#0", "same_vehicle", 0)
    assert m["0000000009-26-000001"] == (f"{A3}#0", "spouse", 0)


def test_unknown_details_and_superseded_rows_are_not_linked(tmp_path):
    conn = _db(tmp_path)
    _filing(conn, A1, ORBIMED, [("2026-11-02", 15.0, 1_000_000, "I", ORBIMED_NOTE)])
    _filing(conn, A2, None, [("2026-11-02", 15.0, 1_000_000, None, None)])   # 保有形態・報告者がまだ分からない
    assert st.link_same_trades(conn)["duplicate_rows"] == 0
    assert st.accessions_to_backfill(conn) == [(A2, f"https://www.sec.gov/Archives/edgar/data/1/{A2}-index.html")]
    conn.execute("UPDATE insider_trades SET is_superseded = 1 WHERE accession = ?", (A2,))
    assert st.candidate_rows(conn) == {}


def test_backfill_from_the_original_then_link(tmp_path):
    conn = _db(tmp_path)
    _filing(conn, A1, ORBIMED, [("2026-11-02", 15.0, 1_000_000, "I", ORBIMED_NOTE)])
    _filing(conn, A2, None, [("2026-11-02", 15.0, 1_000_000, None, None)])
    form = types.SimpleNamespace(
        reporting_owners=types.SimpleNamespace(owners=[types.SimpleNamespace(cik=c, name=n) for c, n in THOMPSON]),
        footnotes={"F2": ORBIMED_NOTE.split(" | ", 1)[1]},
        common_stock_purchases=pd.DataFrame([{"Date": "2026-11-02", "Shares": 1_000_000, "Price": 15.0,
                                              "DirectIndirect": "I", "NatureOfOwnership": "See footnotes",
                                              "footnotes": "F2"}]))
    reporters, details = st.details_from_form4(form)
    assert reporters == THOMPSON and details[0]["ownership"] == "I" and "OrbiMed Advisors LLC" in details[0]["ownership_note"]
    st.apply_filing_details(conn, A2, reporters, details)
    assert st.accessions_to_backfill(conn) == []
    assert st.link_same_trades(conn)["duplicate_rows"] == 1
    # 原本と突き合わなかった行は '?' にして、取りに行き直さない
    _filing(conn, A3, None, [("2026-11-02", 15.0, 1_000_000, None, None)])
    st.apply_filing_details(conn, A3, [], [])
    assert conn.execute("SELECT ownership FROM insider_trades WHERE accession = ?", (A3,)).fetchone() == ("?",)
    assert st.accessions_to_backfill(conn) == []


def test_totals_count_the_trade_once(tmp_path):
    conn = _db(tmp_path)
    _filing(conn, A1, ORBIMED, [("2026-11-02", 15.0, 1_000_000, "I", ORBIMED_NOTE)])
    _filing(conn, A2, THOMPSON, [("2026-11-02", 15.0, 1_000_000, "I", ORBIMED_NOTE)])
    st.link_same_trades(conn)
    conn.close()
    df, rep = dq.load_trades(str(tmp_path / "t.db"), "id, ticker, avg_price, total_shares, total_value, filing_url")
    assert df["total_value"].sum() == 15_000_000 and rep.excluded["same_trade"] == 1


def test_purchase_rows_carry_ownership():
    purchases = pd.DataFrame([{"Date": "2026-11-02", "Shares": 1000, "Price": 15.0, "DirectIndirect": "I",
                               "NatureOfOwnership": "By Fund", "footnotes": "F1\nF2"}])
    rows, _ = dq.purchase_rows(purchases, "ASPE", footnotes={"F1": "Held by X Fund LP.", "F2": "Disclaims."})
    assert rows[0]["ownership"] == "I"
    assert rows[0]["ownership_note"] == "By Fund | Held by X Fund LP. | Disclaims."


# ---------------------------------------------------------------- 取り込みスクリプト全体（ファンドと取締役の2通）
def test_ingest_marks_fund_and_director_reports_once(tmp_path, monkeypatch):
    from test_insider_store import _Filing, _Obj, _run_ingest

    def form(insider, reporters, nature):
        o = _Obj("ASPE", insider, [{"Date": "2026-11-20", "Shares": 1_000_000, "Price": 15.0, "Security": "Common",
                                    "DirectIndirect": "I", "NatureOfOwnership": nature, "footnotes": "F2"}])
        o.reporting_owners = types.SimpleNamespace(owners=[types.SimpleNamespace(cik=c, name=n) for c, n in reporters])
        o.footnotes = {"F2": ORBIMED_NOTE.split(" | ", 1)[1]}
        return o

    def filings():
        return [
            _Filing(f"https://www.sec.gov/Archives/edgar/data/1/{A1}-index.html", A1,
                    form("ORBIMED ADVISORS LLC / OrbiMed Capital GP VII LLC", ORBIMED, "See footnotes")),
            _Filing(f"https://www.sec.gov/Archives/edgar/data/1/{A2}-index.html", A2,
                    form("Peter A. Thompson", THOMPSON, "See footnotes")),
        ]

    sqlite3.connect(tmp_path / "insider.db").close()
    _run_ingest(tmp_path, monkeypatch, filings)
    conn = sqlite3.connect(tmp_path / "insider.db")
    first = conn.execute("SELECT * FROM insider_trades ORDER BY id").fetchall()
    assert _marks(conn) == {A1: (None, None, 0), A2: (f"{A1}#0", "named_in_footnote", 1)}
    assert json.loads(conn.execute("SELECT reporters FROM insider_trades WHERE accession = ?", (A2,)).fetchone()[0]) \
        == [list(x) for x in THOMPSON]
    conn.close()
    _run_ingest(tmp_path, monkeypatch, filings)   # 同じ日をもう一度流しても変わらない
    assert sqlite3.connect(tmp_path / "insider.db").execute("SELECT * FROM insider_trades ORDER BY id").fetchall() == first
