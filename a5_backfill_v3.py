from edgar import set_identity, get_filings, get_current_filings
import json
import sqlite3
import pandas as pd
from datetime import datetime, timedelta, timezone
import time
import argparse
import os

from data_quality import accession_from_url, normalize_ticker, purchase_rows
import insider_store
import same_trade

# --daily: 日次更新用（直近数日のみ）/ 引数なし: 従来どおり過去6ヶ月をバックフィル
parser = argparse.ArgumentParser()
parser.add_argument("--daily", action="store_true", help="直近 --lookback-days 日分だけ取得する日次モード")
parser.add_argument("--lookback-days", type=int, default=5, help="--daily 時にさかのぼる日数（週末・祝日・取り込み遅延の余裕込み）")
parser.add_argument("--max-minutes", type=float, default=0,
                    help="この時間(分)を超えたら安全に打ち切って保存する(0=無制限)。再実行すれば取得済みURLをスキップして続きから再開")
parser.add_argument("--current", action="store_true",
                    help="--daily と併用。四半期の索引（夜に更新）ではなく EDGAR の最新提出フィードから取る。"
                         "米国東部の当日の提出分まで取り込める（毎朝のメール daily_digest.yml 用）")
parser.add_argument("--status-file", default="",
                    help="終了時に結果（フィードを取得した時刻・時間切れかどうか・エラー）を JSON で書き出す")
args = parser.parse_args()
RUN_STARTED = time.time()
DEADLINE = RUN_STARTED + args.max_minutes * 60 if args.max_minutes > 0 else None
stopped_by_budget = False
window_stats = []  # 実行サマリ用: [(start, end, 開示件数, 保存件数, 小口スキップ, 状態)]

# SECへのアイデンティティ設定
set_identity("OptionScreener eae270@gmail.com")
if os.environ.get("SEC_USER_AGENT", "").strip():  # 実行環境で識別子を差し替える時（任意）
    set_identity(os.environ["SEC_USER_AGENT"].strip())
DB_PATH = "insider.db"

# フィルター基準：1つの開示書面における「最低総投資額」 ($100,000 = 10万ドル)
# 💡 この値を変更することで、収集するデータの粒度と処理速度をコントロールできます。
MIN_FILING_VALUE_LIMIT = 100000.0

# データベースの初期化と既存キーのキャッシュ
conn = sqlite3.connect(DB_PATH)
cur = conn.cursor()

# 一意のキー（受付番号 + 書類内の行番号）への移行。済んでいれば何もしない（insider_store.py の説明）
migration = insider_store.migrate(conn)
if migration["deleted_rows"] or migration["filled_rows"]:
    print(f"🧹 一意のキーへ移行: 同じ書類の別URLの写し {migration['deleted_rows']:,} 行"
          f"（${migration['deleted_value']:,.0f}）を削除 / キーを付けた行 {migration['filled_rows']:,}")

print("🗄️ 既存のデータをメモリにキャッシュ中...")
cur.execute("SELECT DISTINCT filing_url FROM insider_trades WHERE filing_url IS NOT NULL")
existing_urls = set(row[0] for row in cur.fetchall())
# 共同提出の書類は EDGAR で提出者 CIK ごとに別URLで一覧に載るため、URLではなく受付番号で重複を判定する
# （DB 側も UNIQUE(accession, line_no) なので、ここをすり抜けても同じ書類の行は増えない）
existing_accessions = insider_store.existing_accessions(conn)
print(f"   -> 取得済みURL数: {len(existing_urls)} 件 / 書類数(受付番号): {len(existing_accessions)} 件")

today = datetime.now()
saved_total = 0
feed_fetched_at = None  # --current: 最新提出フィードを取りに行った時刻（UTC）。これより後に受け付けた提出は入らない
fatal_error = None


def utc_iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def list_filings(start_dt, end_dt):
    """期間内の Form 4 の一覧。--current の時は最新提出フィード（直近の数営業日分）から期間内だけを取る。"""
    global feed_fetched_at
    if not args.current:
        return list(get_filings(form="4", filing_date=f"{start_dt}:{end_dt}"))
    feed_fetched_at = utc_iso()
    feed = get_current_filings(form="4", page_size=None)
    return [f for f in feed if start_dt <= str(f.filing_date)[:10] <= end_dt]

# スキャン対象の期間リスト [(start, end), ...] を作る
if args.daily:
    windows = [(
        (today - timedelta(days=args.lookback_days)).strftime("%Y-%m-%d"),
        today.strftime("%Y-%m-%d"),
    )]
    mode_label = f"日次モード(直近{args.lookback_days}日" + ("・最新提出フィード)" if args.current else ")")
else:
    windows = [(
        (today - timedelta(days=(i + 1) * 30)).strftime("%Y-%m-%d"),
        (today - timedelta(days=i * 30)).strftime("%Y-%m-%d"),
    ) for i in range(6)]
    mode_label = "過去6ヶ月"

print("=" * 80)
print(f"🚀 【大口フィルター版】{mode_label}のインサイダーデータをスキャン中... (基準: ${MIN_FILING_VALUE_LIMIT:,.0f} 以上)")
print("=" * 80)

for start_dt, end_dt in windows:
    print(f"\n📅 期間スキャン中: {start_dt} 〜 {end_dt} ...")
    
    try:
        filing_list = list_filings(start_dt, end_dt)
        total_filings = len(filing_list)
        print(f"  -> この期間のForm 4開示件数: {total_filings} 件")
        
        if total_filings == 0:
            continue
            
        pending_commit = 0
        saved_segment = 0
        skipped_by_limit = 0  # フィルターでスキップした件数
        
        start_time = time.time()
        
        for idx, f in enumerate(filing_list, 1):

            # 時間予算を超えたら、ここまでの結果を保存して正常終了する（ジョブ全体のタイムアウトで全消失するのを防ぐ）
            if DEADLINE and time.time() > DEADLINE:
                stopped_by_budget = True
                print(f"  ⏱️ 時間予算({args.max_minutes:.0f}分)に到達。ここまでを保存して終了します ({idx}/{total_filings})")
                break
            
            if idx % 100 == 0 or idx == total_filings:
                elapsed = time.time() - start_time
                speed = idx / elapsed if elapsed > 0 else 0
                remaining_items = total_filings - idx
                eta_seconds = remaining_items / speed if speed > 0 else 0
                eta_time = datetime.now() + timedelta(seconds=eta_seconds)
                
                eta_str = f"{int(eta_seconds // 60)}分{int(eta_seconds % 60)}秒" if eta_seconds > 0 else "計算中"
                eta_clock = eta_time.strftime("%H:%M:%S") if eta_seconds > 0 else "計算中"
                progress_pct = (idx / total_filings) * 100
                
                print(
                    f"▓ {progress_pct:5.1f}% | "
                    f"Processed: {idx}/{total_filings} | "
                    f"Speed: {speed:4.1f} d/s | "
                    f"Skipped(Small): {skipped_by_limit} | "
                    f"ETA: {eta_str} ({eta_clock}) | "
                    f"Saved: {saved_total}"
                )

            # --- 高速フィルター1: 既存URLの即時スキップ ---
            filing_url = f.url if hasattr(f, 'url') else None
            if filing_url in existing_urls:
                continue
            accession = getattr(f, "accession_no", None) or accession_from_url(filing_url)
            if accession and accession in existing_accessions:
                continue  # 同じ書類を別の提出者URLで取得済み

            # --- 高速フィルター2: XML構造を持たないドキュメントの即時スキップ ---
            if not hasattr(f, 'xml') or f.xml is None:
                continue
            
            try:
                # 1. まずは軽量パース（ヘッダーと大枠のオブジェクト取得）
                obj = f.obj()
                if obj is None or not hasattr(obj, "common_stock_purchases") or obj.common_stock_purchases is None or obj.common_stock_purchases.empty:
                    continue
                
                purchases = obj.common_stock_purchases

                # 2. 明細を検証・補正してから、この書類の総取引額を計算する
                #    （ティッカー無効・ADS単位のずれ・価格欄の誤記・非現実的な金額は data_quality の基準で除く）
                footnotes = getattr(obj, "footnotes", None)
                footnotes_text = footnotes.text if footnotes is not None and hasattr(footnotes, "text") else None
                rows, skipped = purchase_rows(purchases, obj.issuer.ticker, footnotes_text, footnotes=footnotes)
                for reason, n in skipped.items():
                    if reason != "too_small":
                        print(f"  ⚠️ 品質基準で除外({reason}): {obj.issuer.ticker} {n} 行 filing={filing_url}")
                total_filing_value = sum(r["value"] for r in rows)

                # 3. 基準額（$100k）未満であれば、明細のDB格納処理を一切行わずに即スキップ
                if total_filing_value < MIN_FILING_VALUE_LIMIT:
                    skipped_by_limit += 1
                    continue

                # --- 基準をクリアした大口取引のみ詳細を保存 ---
                ticker = normalize_ticker(obj.issuer.ticker)
                insider = obj.insider_name
                position = obj.position
                company = obj.issuer.name
                cik = obj.issuer.cik

                if not filing_url:
                    filing_url = f"https://www.sec.gov/edgar/browse/?CIK={cik}"

                # 書類ごとに入れる（UNIQUE(accession, line_no) + INSERT OR IGNORE。同じ書類を2回流しても増えない）
                inserted = insider_store.insert_filing(
                    conn, filing_date=f.filing_date, insider=insider, position=position, ticker=ticker,
                    company=company, cik=cik, filing_url=filing_url, accession=accession, rows=rows,
                    form_type=getattr(f, "form", None), reporters=same_trade.details_from_form4(obj)[0])
                saved_segment += inserted
                saved_total += inserted
                pending_commit += inserted

                existing_urls.add(filing_url)
                existing_accessions.add(accession or insider_store.accession_key(filing_url))

                if pending_commit >= 100:
                    conn.commit()
                    pending_commit = 0

            except Exception:
                continue
        
        conn.commit()

        print(f"  🎉 期間完了: データベースに {saved_segment} 件をコミット！ (小口スキップ: {skipped_by_limit} 件)")
        window_stats.append((start_dt, end_dt, total_filings, saved_segment, skipped_by_limit,
                             "時間切れで途中終了" if stopped_by_budget else "完了"))
        if stopped_by_budget:
            break
        time.sleep(0.5)
        
    except Exception as e:
        print(f"  ❌ 期間エラー: {e}")
        fatal_error = f"{type(e).__name__}: {e}"
        continue

# --- 訂正（4/A）と再提出の印（insider_store.link_amendments）---
# 書式（form_type）が分からない古い行は、EDGAR の索引から 4/A の受付番号を取って埋める（一度だけ。失敗したら次回）。
# 朝のメールの取り込み（--current）は送信を遅らせないよう埋めない（毎日の自動更新が埋めてコミットする）。
form_type_filled = 0
if not args.current:
    try:
        span = insider_store.rows_without_form_type(conn)
        if span:
            print(f"\n📝 書式（4 / 4/A）の分からない行を埋めます: 提出日 {span[0]} 〜 {span[1]}")
            amendment_list = get_filings(form="4/A", filing_date=f"{span[0]}:{span[1]}")
            amended = {str(x.accession_no) for x in (amendment_list or []) if str(getattr(x, "form", "")) == "4/A"}
            form_type_filled = insider_store.set_form_types(conn, amended, *span)
            print(f"   -> {form_type_filled:,} 行（4/A の書類 {len(amended):,} 件の一覧と照合）")
    except Exception as e:
        print(f"  ⚠️ 書式の埋め戻しに失敗（次回やり直す）: {type(e).__name__}: {e}")
amendments = None
try:
    amendments = insider_store.link_amendments(conn)
    print(f"\n🔁 訂正 {amendments['amendments']:,} 件 / 再提出 {amendments['refiled']:,} 件。"
          f"置き換えられた行 {amendments['superseded_rows']:,}（${amendments['superseded_value']:,.0f}）は集計に入れない")
except Exception as e:
    print(f"  ⚠️ 訂正・再提出の印付けに失敗: {type(e).__name__}: {e}")

# --- 別の報告者が同じ取引を報告している書類（same_trade.py）---
# 候補の組にある古い行の保有形態・報告者を原本から埋めてから（朝のメールの取り込みでは埋めない）、印を付け直す。
SAME_TRADE_BACKFILL_MINUTES = 30
same_trades = None
same_trade_filled = 0
if not args.current:
    try:
        todo = same_trade.accessions_to_backfill(conn)
        if todo:
            from edgar import find

            stop_at = min(DEADLINE or float("inf"), time.time() + SAME_TRADE_BACKFILL_MINUTES * 60)
            print(f"\n👥 同じ取引の候補で、保有形態・報告者の分からない書類 {len(todo):,} 件を原本から埋めます")
            for acc, _url in todo:
                if time.time() > stop_at:
                    print("   -> 時間予算に達したので、残りは次回")
                    break
                try:
                    filing = find(acc)
                    form = filing.obj() if filing is not None else None
                    if form is None:
                        continue
                    reporters, details = same_trade.details_from_form4(form)
                    same_trade.apply_filing_details(conn, acc, reporters, details)
                    same_trade_filled += 1
                except Exception as e:
                    print(f"  ⚠️ {acc}: {type(e).__name__}: {e}")
            print(f"   -> {same_trade_filled:,} 件を埋めました")
    except Exception as e:
        print(f"  ⚠️ 保有形態の埋め戻しに失敗（次回やり直す）: {type(e).__name__}: {e}")
try:
    same_trades = same_trade.link_same_trades(conn)
    print(f"👥 同じ取引の重複報告: {same_trades['duplicate_groups']:,} 組・{same_trades['duplicate_rows']:,} 行"
          f"（${same_trades['duplicate_value']:,.0f}）は集計に入れない / 迷う組の印だけ {same_trades['possible_rows']:,} 行")
except Exception as e:
    print(f"  ⚠️ 同じ取引の印付けに失敗: {type(e).__name__}: {e}")

# --- 原典リンク(filing_links.json): 今回の期間の書類の Form 4 表示用 HTML を解決して追記する ---
# insider.db は書き換えない。時間予算の残りの範囲で行い、残りは次回（または backfill_filing_links.yml）が続きから埋める。
# 失敗しても取り込みの結果には影響させない。
LINKS_MAX_MINUTES = 15  # 時間予算が無い時の上限
links_result = None
try:
    import filing_links

    links_deadline = DEADLINE or (time.time() + LINKS_MAX_MINUTES * 60)
    if time.time() < links_deadline:
        print("\n🔗 原典リンク（Form 4 の表示用 HTML）を解決中...")
        links_result = filing_links.resolve_pending(
            DB_PATH, since=min(w[0] for w in windows), deadline=links_deadline)
        print(f"   -> 解決 {links_result['resolved']} 件 / 開けなかった {links_result['failed']} 件"
              f" / 残り {links_result['remaining']} 件")
    else:
        print("\n🔗 原典リンク: 時間予算の残りが無いため次回に回します")
except Exception as e:
    print(f"  ⚠️ 原典リンクの解決に失敗（取り込みには影響なし）: {type(e).__name__}: {e}")

# --- 実行サマリ(GitHub Actions の Run ページに表示) ---
elapsed_min = (time.time() - RUN_STARTED) / 60
latest = cur.execute("SELECT MAX(filing_date), COUNT(*) FROM insider_trades").fetchone()
summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
if summary_path:
    lines = [f"## インサイダーデータ更新 ({mode_label})", "",
             f"- 所要時間: {elapsed_min:.1f} 分" + (f" / 予算 {args.max_minutes:.0f} 分" if DEADLINE else ""),
             f"- 今回の新規保存: **{saved_total:,}** 件",
             f"- DB最新の提出日: **{latest[0]}** / 総行数: {latest[1]:,}",
             "- 状態: " + ("⚠️ 時間予算で途中終了（再実行で続きから再開）" if stopped_by_budget else "✅ 完了"), "",
             "| 期間 | 開示件数 | 保存 | 小口スキップ | 状態 |", "|---|--:|--:|--:|---|"]
    for a, b, n, sv, sk, st in window_stats:
        lines.append(f"| {a} 〜 {b} | {n:,} | {sv:,} | {sk:,} | {st} |")
    if same_trades:
        lines += ["", f"- 同じ取引を別の報告者が出した書類: {same_trades['duplicate_groups']:,} 組・"
                      f"{same_trades['duplicate_rows']:,} 行（${same_trades['duplicate_value']:,.0f}）は集計に入れない"
                      f" / 迷う組は印だけ {same_trades['possible_rows']:,} 行"
                      + (f"（原本から埋めた書類 {same_trade_filled:,}）" if same_trade_filled else "")]
    if amendments:
        lines += ["", f"- 訂正（4/A）{amendments['amendments']:,} 件 / 再提出 {amendments['refiled']:,} 件。"
                      f"置き換えられた行 {amendments['superseded_rows']:,}（${amendments['superseded_value']:,.0f}）は集計に入れない"
                      + (f"（書式を埋めた行 {form_type_filled:,}）" if form_type_filled else "")]
    if links_result:
        lines += ["", f"- 原典リンク（filing_links.json）: 解決 {links_result['resolved']:,} 件"
                      f" / 開けなかった {links_result['failed']:,} 件 / 残り {links_result['remaining']:,} 件"]
    with open(summary_path, "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")

conn.close()

# 毎朝のメール（digest.py）が、取得の締め時刻・時間切れ・失敗を本文に書くための結果
if args.status_file:
    with open(args.status_file, "w", encoding="utf-8") as fh:
        json.dump({
            "mode": "current" if args.current else ("daily" if args.daily else "backfill"),
            "started_at": utc_iso(RUN_STARTED),
            "feed_fetched_at": feed_fetched_at,
            "finished_at": utc_iso(),
            "stopped_by_budget": stopped_by_budget,
            "saved": saved_total,
            "error": fatal_error,
        }, fh, ensure_ascii=False)

print("=" * 80)
print(f"📊 バックフィル完了！ 有意な大口取引データを合計 {saved_total} 件格納しました。")
print("=" * 80)
