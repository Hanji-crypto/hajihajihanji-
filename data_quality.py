"""インサイダー取引データの品質チェック（表示側・取り込み側で共通の基準）。

insider.db には、Form 4 の取り込み時に入った誤データが残っている。
DB は書き換えず、読み込むたびにここで除外・補正してから画面に出す。
取り込み側（a5_backfill_v3.py）も同じ関数で判定し、今後の行に誤りを入れない。

■ 除外・補正の基準（行単位。上から順に判定）
1. invalid_ticker   : ティッカーが無い/プレースホルダ（NONE, N/A など）/米国株の形でない。
                      非上場ファンド（BDC・インターバルファンド）の Form 4 が "NONE" "N/A" で入る。
                      "NASDAQ:SVC" → "SVC"、"HEI, HEI.A" → "HEI"、小文字 → 大文字 などは正規化して残す。
2. duplicate_filing : 同じ書類（受付番号が同じ）が、提出者ごとの別URLで重複して入った行。
                      EDGAR は共同提出の書類を提出者 CIK ごとに一覧へ載せるため、URL で重複判定すると
                      2〜7 回入る。書類ごとに最初に入った URL の行だけ残す。
3. missing_value    : 価格・株数・金額のどれかが欠けている/0以下。
4. （補正）ads_ratio : ADS 価格に普通株の株数が掛けられている既知銘柄（ADS_RATIOS）。株数を ADS 数に直す。
                      取り込み側を直す前に入った行だけが対象。
5. price_too_high   : 1株 $10,000 超（BRK.A などの高額株を除く）。総額を価格欄に入れた誤記。
6. value_too_large  : 1行の金額が $10億 超。単位・株数の誤り（インサイダーの市場買いとして非現実的）。

■ 数えない買い（buy_risk.py の目安 a・b。行は DB に残し、集計・順位に入れない）
- not_conviction : 買い手が発行体と取引中の会社（自身が 10-K などを出す事業会社。取締役とみなされて届け出た VisionWave
                   が SVRE を買った例。脚注に株交換・合併の契約）。インサイダーの確信の買いではない。
                   buy_risk.json の判定（受付番号ごと）で除く。専門ファンドの取締役派遣の買いは除かない。
- amount_error   : 金額が浮動株時価の 20 倍を超える（単位の誤り）。buy_risk.json の判定で除く。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

# --- 基準値（変える時はテストも合わせて直す） ---
PLACEHOLDER_TICKERS = {"", "NONE", "N/A", "NA", "NULL", "NAN", "UNKNOWN", "-", "--", "TBD"}
TICKER_PATTERN = re.compile(r"^[A-Z]{1,5}([.\-][A-Z]{1,3})?$")
MAX_SHARE_PRICE = 10_000.0
HIGH_PRICE_ALLOWLIST = {"BRK.A", "BRK-A", "BRKA"}
MAX_ROW_VALUE = 1_000_000_000.0

# ADS 価格 × 普通株数 で入っている銘柄: {ティッカー: (取引日の下限, 提出日の上限, 1 ADS あたりの普通株数)}
# SVRE: 書類の脚注 F1「Each ADS represents 43,200 ordinary shares ... effective February 25, 2026」。
# 提出日の上限 = 取り込み側を直した日。それより後の行は取り込み時に ADS 数で入るので補正しない。
INGEST_FIX_DATE = "2026-11-23"
ADS_RATIOS: dict[str, tuple[str, str, int]] = {
    "SVRE": ("2026-02-25", INGEST_FIX_DATE, 43_200),
}

REASON_LABELS = {
    "invalid_ticker": "ティッカー無効（NONE・N/A など）",
    "duplicate_filing": "同じ書類の重複",
    "superseded": "訂正（4/A）・再提出で置き換えられた書類の行",
    "same_trade": "同じ取引を別の報告者が出した書類の行（代表の1行だけ数える）",
    "missing_value": "価格・株数・金額の欠損",
    "price_too_high": f"1株 ${MAX_SHARE_PRICE:,.0f} 超（価格欄の誤記）",
    "value_too_large": f"1行 ${MAX_ROW_VALUE / 1e9:,.0f}B 超（単位の誤り）",
    "ads_ratio": "ADS 比率で株数を補正",
    "not_conviction": "買い手が発行体と取引中の会社（取締役とみなされた会社など。確信の買いとして数えない）",
    "amount_error": "金額が浮動株時価の20倍を超える（単位の誤り。数えない）",
}

_ACCESSION_DASHED = re.compile(r"(\d{10}-\d{2}-\d{6})")
_ACCESSION_PLAIN = re.compile(r"/(\d{18})(?:/|$)")


def normalize_ticker(raw) -> str | None:
    """ティッカーを正規化する。無効なら None。"""
    if raw is None or (isinstance(raw, float) and np.isnan(raw)):
        return None
    t = str(raw).strip().upper()
    if t in PLACEHOLDER_TICKERS or t.strip("[]()") in PLACEHOLDER_TICKERS:
        return None
    if ":" in t:  # "NASDAQ:SVC" → "SVC"
        t = t.split(":")[-1]
    t = re.split(r"[,;]", t)[0].strip()  # "HEI, HEI.A" → "HEI"
    t = t.replace(" ", "")  # "N O G" → "NOG"
    if t in PLACEHOLDER_TICKERS or not TICKER_PATTERN.match(t):
        return None
    return t


def accession_from_url(url) -> str | None:
    """書類 URL から受付番号（0001234567-26-000123）を取り出す。"""
    if not isinstance(url, str):
        return None
    m = _ACCESSION_DASHED.search(url)
    if m:
        return m.group(1)
    m = _ACCESSION_PLAIN.search(url)
    if m:
        d = m.group(1)
        return f"{d[:10]}-{d[10:12]}-{d[12:]}"
    return None


def row_problem(ticker, price, shares, value) -> str | None:
    """1行の取引が基準を満たさない理由（満たせば None）。取り込み側でも使う。"""
    if ticker is None:
        return "invalid_ticker"
    vals = [price, shares, value]
    if any(v is None or pd.isna(v) or v <= 0 for v in vals):
        return "missing_value"
    if price > MAX_SHARE_PRICE and ticker not in HIGH_PRICE_ALLOWLIST:
        return "price_too_high"
    if value > MAX_ROW_VALUE:
        return "value_too_large"
    return None


@dataclass
class QualityReport:
    total_rows: int = 0
    kept_rows: int = 0
    excluded: dict = field(default_factory=dict)  # 理由 → 行数
    corrected: dict = field(default_factory=dict)  # 理由 → 行数

    @property
    def excluded_rows(self) -> int:
        return sum(self.excluded.values())

    def summary_lines(self) -> list[str]:
        lines = [f"{REASON_LABELS.get(k, k)}: {v:,} 行を除外" for k, v in self.excluded.items() if v]
        lines += [f"{REASON_LABELS.get(k, k)}: {v:,} 行" for k, v in self.corrected.items() if v]
        return lines


def not_counted_reason(insider, position, accession, flags: dict | None = None) -> str | None:
    """数えない買いの理由（not_conviction / amount_error）。flags は buy_risk.json の受付番号 → 目安のコード。"""
    f = (flags or {}).get(str(accession)) or []
    if "a_deal_party" in f:
        return "not_conviction"
    if "b_amount" in f:
        return "amount_error"
    return None


def clean_trades(df: pd.DataFrame, apply_buy_risk: bool = True, buy_risk_flags: dict | None = None
                 ) -> tuple[pd.DataFrame, QualityReport]:
    """insider_trades の生データ（DB の列名のまま）を基準で除外・補正する。

    必要な列: ticker, avg_price, total_shares, total_value。filing_url, id, buy_date, filing_date があれば重複判定・補正に使う。
    """
    report = QualityReport(total_rows=len(df))
    if df.empty:
        return df.copy(), report
    out = df.copy()

    # 1. ティッカー
    out["ticker"] = out["ticker"].map(normalize_ticker)
    bad = out["ticker"].isna()
    report.excluded["invalid_ticker"] = int(bad.sum())
    out = out[~bad]

    # 2. 同じ書類の重複: 受付番号ごとに1つのURLの写しだけ残す。行数の最も多い写し（同数なら先に入った方）。
    #    古い取り込みには書類内の同値の行を落とした写しがあり、多い方が原本に一致する（insider_store.py と同じ規則）。
    #    取り込み側の移行（insider_store.migrate）後の DB では、ここで落ちる行は無い。
    if "filing_url" in out.columns:
        acc = out["filing_url"].map(accession_from_url).fillna(out["filing_url"].astype(str))
        order = out["id"] if "id" in out.columns else pd.Series(np.arange(len(out)), index=out.index)
        copies = (
            pd.DataFrame({"acc": acc, "url": out["filing_url"].astype(str), "order": order})
            .groupby(["acc", "url"])["order"].agg(["size", "min"]).reset_index()
            .sort_values(["acc", "size", "min"], ascending=[True, False, True], kind="mergesort")
        )
        keep_url = copies.groupby("acc")["url"].first()
        dup = out["filing_url"].astype(str).values != acc.map(keep_url).values
        report.excluded["duplicate_filing"] = int(dup.sum())
        out = out[~dup]

    # 2b. 訂正（Form 4/A）・再提出で置き換えられた側の行（DB には両方残し、印だけ付けている。insider_store.py）
    if "is_superseded" in out.columns:
        sup = pd.to_numeric(out["is_superseded"], errors="coerce").fillna(0).astype(int) == 1
        report.excluded["superseded"] = int(sup.sum())
        out = out[~sup]

    # 2c. 同じ取引を別の報告者（ファンドと運用会社・送り込まれた取締役など）が出した書類の、代表以外の行（same_trade.py）
    if "is_duplicate_report" in out.columns:
        dup_rep = pd.to_numeric(out["is_duplicate_report"], errors="coerce").fillna(0).astype(int) == 1
        report.excluded["same_trade"] = int(dup_rep.sum())
        out = out[~dup_rep]

    # 2d. 数えない買い（買い手が発行体と取引中の会社・金額の誤り。buy_risk.py）
    if apply_buy_risk and "insider" in out.columns:
        if buy_risk_flags is None:
            from buy_risk import invalid_accessions, load_verdicts

            buy_risk_flags = invalid_accessions(load_verdicts())
        acc = out["accession"] if "accession" in out.columns else pd.Series(None, index=out.index)
        if "filing_url" in out.columns:
            acc = acc.fillna(out["filing_url"].map(accession_from_url))
        pos = out["position"] if "position" in out.columns else pd.Series("", index=out.index)
        why = pd.Series([not_counted_reason(i, p, a, buy_risk_flags) for i, p, a in zip(out["insider"], pos, acc)],
                        index=out.index)
        for k in ("not_conviction", "amount_error"):
            if (why == k).any():
                report.excluded[k] = int((why == k).sum())
        out = out[why.isna()]

    for col in ("avg_price", "total_shares", "total_value"):
        out[col] = pd.to_numeric(out[col], errors="coerce")

    # 3. 欠損
    miss = (
        out[["avg_price", "total_shares", "total_value"]].isna().any(axis=1)
        | (out[["avg_price", "total_shares", "total_value"]] <= 0).any(axis=1)
    )
    report.excluded["missing_value"] = int(miss.sum())
    out = out[~miss].copy()

    # 4. ADS 比率の補正（取り込み側を直す前に入った行だけ。株数が比率以上なら普通株数とみなして ADS 数に直す）
    fixed = 0
    if "buy_date" in out.columns and "filing_date" in out.columns:
        trade_d = pd.to_datetime(out["buy_date"], errors="coerce")
        filed_d = pd.to_datetime(out["filing_date"], errors="coerce")
        for tk, (since, until, ratio) in ADS_RATIOS.items():
            m = (
                (out["ticker"] == tk)
                & (trade_d >= pd.Timestamp(since))
                & (filed_d <= pd.Timestamp(until))
                & (out["total_shares"] >= ratio)
            )
            if m.any():
                out.loc[m, "total_shares"] = (out.loc[m, "total_shares"] / ratio).round()
                out.loc[m, "total_value"] = out.loc[m, "total_shares"] * out.loc[m, "avg_price"]
                fixed += int(m.sum())
    report.corrected["ads_ratio"] = fixed

    # 5〜6. 価格・金額の上限
    price_bad = (out["avg_price"] > MAX_SHARE_PRICE) & ~out["ticker"].isin(HIGH_PRICE_ALLOWLIST)
    report.excluded["price_too_high"] = int(price_bad.sum())
    out = out[~price_bad]
    value_bad = out["total_value"] > MAX_ROW_VALUE
    report.excluded["value_too_large"] = int(value_bad.sum())
    out = out[~value_bad]

    # 7. 原典リンク: 解決済みの Form 4 の表示用 HTML、無ければ発行体の Form 4 一覧（filing_links.py）。
    #    DB は書き換えず、表示用の値だけ差し替える。元の URL は filing_url_raw、受付番号は accession に残す。
    out = with_display_filing_urls(out)

    report.kept_rows = len(out)
    return out, report


def with_display_filing_urls(df: pd.DataFrame, links: dict[str, str] | None = None) -> pd.DataFrame:
    """filing_url と cik（発行体）の列があれば、filing_url を表示用の原典リンクに差し替えた写しを返す。

    - 解決済み（filing_links.json）なら Form 4 の表示用 HTML、未解決なら必ず開く発行体の Form 4 一覧。
      DB の索引ページの URL は EDGAR で開けないものが多いため、そのままは出さない（filing_links.py の説明）。
    - 元の URL は filing_url_raw、受付番号は accession の列に残す（重複の判定・内部者 CIK の読み取りに使う）。
    - cik 列が無い・CIK が読めない行は元の URL のまま。
    """
    if df.empty or not {"filing_url", "cik"} <= set(df.columns):
        return df
    from filing_links import link_for, load_links

    links = load_links() if links is None else links
    out = df.copy()
    raw = out["filing_url"]
    acc = raw.map(accession_from_url)
    out["filing_url"] = [link_for(a, c, links, fallback=u) for a, c, u in zip(acc, out["cik"], raw)]
    out["filing_url_raw"] = raw
    out["accession"] = acc
    return out


# ---------------------------------------------------------------- 取り込み側（a5_backfill_v3.py）用
_ADS_RATIO_PATTERN = re.compile(
    r"(?:each|one|1)\s+(?:ADS|American\s+Depositary\s+Shares?)\s*(?:\(\s*\"?ADS\"?\s*\))?\s+represents\s+([\d,]+)\s+ordinary\s+shares",
    re.IGNORECASE,
)
MIN_ROW_VALUE = 100.0  # 端数のノイズ行は入れない


def ads_ratio_from_footnotes(text: str | None) -> int | None:
    """脚注に「Each ADS represents N ordinary shares」とあれば N を返す。"""
    if not text:
        return None
    m = _ADS_RATIO_PATTERN.search(text)
    if not m:
        return None
    n = int(m.group(1).replace(",", ""))
    return n if n > 1 else None


def ownership_fields(r, footnotes=None) -> dict:
    """明細1行の保有形態: ownership（D=直接 / I=間接）と ownership_note（保有形態の欄 + その行が参照する脚注の本文）。

    footnotes は脚注 ID → 本文を引けるもの（edgartools の Footnotes など .get(id) を持つもの）。
    """
    di = str(r.get("DirectIndirect", "") or "").strip().upper()[:1] or None
    parts = [str(r.get("NatureOfOwnership", "") or "").strip()]
    if footnotes is not None:
        for fid in str(r.get("footnotes", "") or "").split():
            try:
                text = footnotes.get(fid.strip())
            except Exception:
                text = None
            if text:
                parts.append(" ".join(str(text).split()))
    note = " | ".join(p for p in parts if p) or None
    return {"ownership": di, "ownership_note": note}


def purchase_rows(purchases: pd.DataFrame, ticker_raw, footnotes_text: str | None = None,
                  footnotes=None) -> tuple[list[dict], dict]:
    """Form 4 の市場買い明細（edgartools の common_stock_purchases）を保存用の行にする。

    - ティッカーを正規化し、無効なら1行も返さない。
    - 価格が ADS 単位で株数が普通株単位の書類（脚注で判定）は、株数を ADS 数に直す。
    - row_problem() の基準に当たる行と、金額 $100 未満の行は除く。
    - footnotes（脚注 ID → 本文）を渡すと、行ごとの保有形態（ownership_fields）も付ける。
    戻り値: (行のリスト[{buy_date, shares, price, value, ownership, ownership_note}], 除いた理由 → 行数)
    """
    skipped: dict[str, int] = {}
    ticker = normalize_ticker(ticker_raw)
    if ticker is None:
        skipped["invalid_ticker"] = len(purchases)
        return [], skipped
    ratio = ads_ratio_from_footnotes(footnotes_text)
    rows = []
    for _, r in purchases.iterrows():
        shares = float(r.get("Shares", 0) or 0)
        price = float(r.get("Price", 0) or 0)
        security = str(r.get("Security", "") or "")
        if ratio and "ordinary" in security.lower() and shares >= ratio:
            shares = round(shares / ratio)
        value = shares * price
        problem = row_problem(ticker, price, shares, value)
        if problem is None and value < MIN_ROW_VALUE:
            problem = "too_small"
        if problem:
            skipped[problem] = skipped.get(problem, 0) + 1
            continue
        row = {"buy_date": str(r.get("Date", ""))[:10], "shares": shares, "price": price, "value": value}
        if "DirectIndirect" in purchases.columns:
            row.update(ownership_fields(r, footnotes))
        rows.append(row)
    return rows, skipped


def load_trades(db_path: str, columns: str = "*") -> tuple[pd.DataFrame, QualityReport]:
    """insider_trades を読み込み、品質基準で除外・補正して返す（全ページ共通の入口）。"""
    import sqlite3

    conn = sqlite3.connect(db_path)
    try:
        if columns.strip() != "*":
            # 訂正・再提出で置き換えられた行を除くための列（ある DB だけ）。列を指定して読むページでも必ず読む
            have = {r[1] for r in conn.execute("PRAGMA table_info(insider_trades)")}
            for flag in ("is_superseded", "is_duplicate_report"):
                if flag in have and flag not in columns:
                    columns = f"{columns}, {flag}"
        df = pd.read_sql_query(f"SELECT {columns} FROM insider_trades", conn)
    finally:
        conn.close()
    return clean_trades(df)
