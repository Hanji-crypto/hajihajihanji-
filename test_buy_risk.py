"""「買わない」「注意」の判定（buy_risk.py）。実例は CFO が SEC で確かめた SVRE・VWAV（fixtures/ は 2026-12-05 に EDGAR から取った実データ）。"""
import json
from pathlib import Path

import pandas as pd
import pytest

import buy_risk as br
import digest as dg
from data_quality import clean_trades

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def facts():
    raw = json.loads((FIX / "buy_risk_svre_vwav.json").read_text())
    return {t: br.IssuerFacts(**d) for t, d in raw.items()}


@pytest.fixture(scope="module")
def svre_trades():
    return pd.read_csv(FIX / "svre_form4_2026.csv", dtype={"cik": str})


def test_svre_buys_by_visionwave_are_no_buy(facts, svre_trades):
    """VisionWave（自身で 10-K を出す会社）が取締役とみなされて届けた SVRE の買い → 数えない・買わない。"""
    for day in sorted(svre_trades["filing_date"].unique()):
        today = svre_trades[svre_trades["filing_date"] == day]
        op = {a: True for a in today["accession"]}            # 報告者 VisionWave は 10-K を出す事業会社
        v = br.evaluate("SVRE", day, facts["SVRE"], today, 3.48, "Form 4", op)
        assert v.level == br.NO_BUY, (day, v.codes)
        assert "a_deal_party" in v.codes
        assert v.counted_trades == 0 and len(v.invalid_trades) == today["accession"].nunique()
        deal = next(r for r in v.reasons if r.code == "a_deal_party")
        assert deal.url.startswith("https://www.sec.gov/Archives/")   # 理由には元の Form 4 へのリンク


def test_svre_issuer_rules_on_2026_07_06(facts):
    v = br.evaluate("SVRE", "2026-07-06", facts["SVRE"], None, 3.48, "Form 4")
    assert v.level == br.NO_BUY
    # 普通株が 4.15 億 → 299.6 億株（1 年で +7,118%）・ADS 比率の変更（併合）・継続企業の注記
    assert {"c_share_growth", "d_reverse_split", "d_going_concern"} <= set(v.codes)


def test_svre_amount_is_not_counted_in_the_aggregate(svre_trades):
    """326,419,200 株 × $3.48 ≒ $11 億 の行は、ADS 数に直すか（data_quality の ADS 比率）、数えない（buy_risk.json）。"""
    raw = svre_trades.assign(id=range(len(svre_trades)))
    flags = {a: ["_checked", "a_deal_party"] for a in raw["accession"]}
    kept, rep = clean_trades(raw, buy_risk_flags=flags)
    assert kept.empty and rep.excluded["not_conviction"] == len(raw)
    kept2, _ = clean_trades(raw, buy_risk_flags={})
    assert kept2["total_value"].max() < 1_000_000          # 補正すれば 1 行 $100 万未満（ADS 数 × ADS 価格）
    assert raw["total_value"].max() > 1_000_000_000          # 生の値は $10 億超


def test_vwav_is_no_buy_with_the_known_facts(facts):
    v = br.evaluate("VWAV", "2026-12-04", facts["VWAV"], None, 0.19, "Form 4")
    assert v.level == br.NO_BUY
    codes = set(v.codes)
    # 12/2 の 1対200 の併合・転換社債（Yorkville）・行使価格が下がる新株予約権・ATM・NT 10-Q・1 ドル未満
    assert {"d_reverse_split", "c_toxic_convert", "c_reset_warrant", "c_atm", "d_late_filing", "d_penny"} <= codes
    split = next(r for r in v.reasons if r.code == "d_reverse_split")
    assert split.date >= "2026-12-02" and split.url.startswith("https://www.sec.gov/Archives/")


def test_point_in_time(facts):
    """判定はその日に見えていた書類だけ。VWAV の 2025-03 時点では 2026 年の書類を使わない。"""
    v = br.evaluate("VWAV", "2025-03-01", facts["VWAV"], None, 10.0, "Form 4")
    assert all(r.date <= "2025-03-01" for r in v.reasons if r.date)


def clean_issuer():
    return br.IssuerFacts(cik="0000000001", name="Clean Co", filings=[
        {"date": "2026-05-01", "form": "10-Q", "items": "", "acc": "0000000001-26-000001", "doc": "q.htm"}],
        shares=[{"end": "2025-12-31", "filed": "2026-02-01", "val": 1e8}, {"end": "2026-03-31", "filed": "2026-05-01", "val": 1.01e8}],
        public_float=[{"end": "2025-06-30", "filed": "2026-02-01", "val": 5e8}],
        fts={k: [] for k in br.FTS_QUERIES})


def test_officer_buy_at_clean_issuer_is_ok():
    t = pd.DataFrame([{"insider": "Jane Doe", "position": "Chief Executive Officer", "total_value": 2e6,
                       "accession": "A1"}])
    v = br.evaluate("CLN", "2026-06-01", clean_issuer(), t, 12.0, "Form 4")
    assert v.level == br.OK and v.reasons == [] and v.gaps == []
    assert v.summary() == "危険の目安に当たらない"


def test_specialist_fund_with_board_seat_is_counted_as_caution_only():
    """OrbiMed のような専門ファンド（取締役を出している・事業会社ではない）の買いは数える（大きな上昇の前に多い）。"""
    t = pd.DataFrame([{"insider": "ORBIMED ADVISORS LLC / OrbiMed Capital GP VII LLC", "position": "Director, 10% Owner",
                       "total_value": 1.5e7, "accession": "A2"}])
    v = br.evaluate("BIO", "2026-06-01", clean_issuer(), t, 12.0, "Form 4", {"A2": False})
    assert v.level == br.CAUTION and v.codes == ["a_entity"] and v.counted_trades == 1


def test_amount_above_public_float_is_not_counted():
    t = pd.DataFrame([{"insider": "John Roe", "position": "Director", "total_value": 2e10, "accession": "A3"}])
    v = br.evaluate("CLN", "2026-06-01", clean_issuer(), t, 12.0, "Form 4")
    assert "b_amount" in v.codes and v.level == br.NO_BUY and v.counted_trades == 0
    # PIPE で浮動株時価（前年の値）の数倍を買うことは実際にある（ARTV・QTTB）。20 倍までは数える
    t.loc[0, "total_value"] = 5 * 5e8
    assert br.evaluate("CLN", "2026-06-01", clean_issuer(), t, 12.0, "Form 4").level == br.OK


def test_operating_company_ten_pct_holder_is_counted():
    """事業会社の 10% 株主（Uber → LIME）は数える（注意）。取締役とみなされた事業会社（VisionWave → SVRE）は数えない。"""
    t = pd.DataFrame([{"insider": "Uber Technologies, Inc", "position": "10% Owner", "total_value": 2e7, "accession": "U1"}])
    v = br.evaluate("LIME", "2026-07-02", clean_issuer(), t, 12.0, "Form 4", {"U1": True})
    assert v.level == br.CAUTION and v.counted_trades == 1


def test_single_listing_risk_is_caution_but_stacked_is_no_buy():
    """株式併合だけ（ELOG は併合の後 +370%）は注意。3 つ重なれば買わない。"""
    f = clean_issuer()
    f.filings = f.filings + [{"date": "2026-05-01", "form": "NT 10-Q", "items": "", "acc": "N1", "doc": "nt.htm"},
                             {"date": "2026-04-01", "form": "8-K", "items": "3.01", "acc": "K1", "doc": "k.htm"}]
    f.fts["d_reverse_split"] = []
    one = br.IssuerFacts(**{**f.__dict__, "filings": f.filings[:1] + f.filings[2:]})
    assert br.evaluate("X", "2026-06-01", one, None, 5.0).level == br.CAUTION      # 3.01 だけ
    assert br.evaluate("X", "2026-06-01", f, None, 5.0).level == br.CAUTION        # 3.01 + NT 10-Q
    assert br.evaluate("X", "2026-06-01", f, None, 0.5).level == br.NO_BUY         # + 1 ドル未満


def test_missing_data_is_reported_not_skipped():
    f = br.IssuerFacts(cik="0000000002", gaps=["書類の一覧（Submissions API）", "発行済み株数（XBRL）"])
    v = br.evaluate("GAP", "2026-06-01", f, None, None)
    assert "書類の一覧（Submissions API）" in v.gaps and any("株価" in g for g in v.gaps)
    assert "データ欠損" in v.summary()
    assert "データ欠損" in br.evaluate("X", "2026-06-01", None).summary()


def test_fetch_failure_becomes_gap():
    class Dead(br.Sec):
        def get_json(self, url):
            return None
    f = br.fetch_issuer(Dead(), 123)
    assert "書類の一覧（Submissions API）" in f.gaps and any("全文検索" in g for g in f.gaps)


def test_share_growth_threshold():
    f = clean_issuer()
    f.shares = [{"end": "2026-01-01", "filed": "2026-01-10", "val": 1e7}, {"end": "2026-06-01", "filed": "2026-06-10", "val": 1.6e7}]
    assert "c_share_growth" in br.evaluate("G", "2026-06-20", f).codes        # +60%（151 日）
    f.shares[-1]["val"] = 1.4e7
    assert "c_share_growth" not in br.evaluate("G", "2026-06-20", f).codes    # +40%


def test_user_agent_is_generic():
    assert "@" not in br.USER_AGENT


def test_digest_shows_verdict_without_banned_words(facts):
    v = br.evaluate("VWAV", "2026-12-04", facts["VWAV"], None, 0.19, "Form 4").to_dict()
    p = dg.CompanyPick(rank=1, ticker="VWAV", company="VisionWave", cik="2038439", insiders=[dg.Insider("A", "CEO")],
                       shares=1, avg_price=1, total_value=1e6, filing_date="2026-12-04",
                       trade_dates=("2026-12-03", "2026-12-03"), filing_urls=[], verdict=v)
    line = dg._verdict_line(p)
    assert line.startswith("判定: 買わない（インサイダー買いがあるが")
    assert dg.banned_terms_in(line, *[r["label"] for r in v["reasons"]]) == []
    p.verdict = None
    assert "データ欠損" in dg._verdict_line(p)


def test_screen_verdict_box_escapes_and_links():
    import risk_views

    store = {"tickers": {"VWAV": {"asof": "2026-12-04", "level": "買わない", "gaps": ["発行済み株数（XBRL）"], "reasons": [
        {"code": "d_reverse_split", "label": "直近 12 か月の株式併合", "detail": "<script>x</script>",
         "url": "https://www.sec.gov/Archives/a.htm", "date": "2026-12-02"},
        {"code": "e_loi", "label": "拘束力の無い基本合意", "detail": "8 件", "url": "javascript:alert(1)", "date": ""}]}}}
    h = risk_views.verdict_html("VWAV", store)
    assert "<script>" not in h and "&lt;script&gt;" in h
    assert 'href="https://www.sec.gov/Archives/a.htm"' in h and "javascript:" not in h
    assert "インサイダー買いがあっても買わない" in h and "データ欠損: 発行済み株数（XBRL）" in h
    assert risk_views.badge("VWAV", store) == "⛔ 買わない・欠損あり"
    assert risk_views.badge("NONE", store) == risk_views.NOT_JUDGED
    assert risk_views.NOT_JUDGED in risk_views.verdict_html("NONE", store)


def _ipo_facts():
    """2026-11 に上場した会社。上場の目論見書（S-1/A・424B4）に「株式の購入契約」「転換手形」が出てくる（ANT と同じ形）。"""
    rows = [{"date": "2026-10-01", "form": "DRS", "items": "", "acc": "0000000003-26-000001", "doc": "drs.htm"},
            {"date": "2026-11-17", "form": "S-1/A", "items": "", "acc": "0000000003-26-000002", "doc": "s1a.htm"},
            {"date": "2026-11-19", "form": "424B4", "items": "", "acc": "0000000003-26-000003", "doc": "424b4.htm"}]
    hit = [{"date": "2026-11-17", "form": "S-1/A", "acc": "0000000003-26-000002", "file": "s1a.htm"}]
    return br.IssuerFacts(cik="0000000003", name="New Listing Co", filings=rows, ipo_date=br.ipo_date(rows),
                          fts={"c_equity_line": hit, "c_toxic_convert": hit, "c_reset_warrant": [], "c_atm": [],
                               "e_loi": [], "d_reverse_split": [], "d_going_concern": []})


def test_ipo_date_needs_no_earlier_periodic_report():
    f = _ipo_facts()
    assert f.ipo_date == "2026-11-19"
    assert br.ipo_date(f.filings + [{"date": "2025-03-01", "form": "10-K", "items": "", "acc": "x", "doc": ""}]) == ""
    assert br.ipo_date(f.filings, complete=False) == ""


def test_large_ipo_prospectus_history_is_not_no_buy():
    """ANT（株価 87 ドル）: 上場の目論見書にしか無い経緯では「買わない」にしない（424B4・S-1 の「注意」は残る）。"""
    v = br.evaluate("ANT", "2026-11-23", _ipo_facts(), None, 87.64, "終値")
    assert v.level == br.CAUTION, v.codes
    assert not {"c_equity_line", "c_toxic_convert"} & set(v.codes)


def test_small_ipo_with_equity_line_in_prospectus_is_still_no_buy():
    """小型の上場（ATTO・ADRX など 8〜26 ドル）は、上場と同時に株を売る枠を作っている。消さない。"""
    v = br.evaluate("ATTO", "2026-11-23", _ipo_facts(), None, 20.17, "終値")
    assert v.level == br.NO_BUY and "c_equity_line" in v.codes
