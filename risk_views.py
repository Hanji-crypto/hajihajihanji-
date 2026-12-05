"""「買わない」「注意」の判定（buy_risk.json）を画面に出す部品。判定の中身は buy_risk.py。"""
from __future__ import annotations

import html

import streamlit as st

import buy_risk

BADGE = {buy_risk.NO_BUY: "⛔ 買わない", buy_risk.CAUTION: "⚠️ 注意", buy_risk.OK: "—"}
NOT_JUDGED = "未判定"
COLORS = {buy_risk.NO_BUY: "#FF5252", buy_risk.CAUTION: "#FFB300", buy_risk.OK: "#8b949e"}


@st.cache_data(ttl=600, show_spinner=False)
def load_store() -> dict:
    return buy_risk.load_verdicts()


def badge(ticker: str, store: dict | None = None) -> str:
    v = buy_risk.verdict_of(load_store() if store is None else store, ticker)
    if v is None:
        return NOT_JUDGED
    b = BADGE.get(v.get("level", ""), "—")
    return b + ("・欠損あり" if v.get("gaps") else "")


def verdict_html(ticker: str, store: dict | None = None) -> str:
    """選んだ銘柄の判定・理由（目安・元の書類へのリンク）・データ欠損の HTML（文字はすべてエスケープ）。"""
    e = html.escape
    v = buy_risk.verdict_of(load_store() if store is None else store, ticker)
    if v is None:
        return (f'<div style="padding:10px;border:1px solid #30363d;border-radius:8px;margin-bottom:12px;">'
                f'<b>判定: {NOT_JUDGED}</b> <span style="color:#8b949e;font-size:12px;">'
                f'直近 {buy_risk.REFRESH_DAYS} 日に買いのある銘柄だけ毎日判定しています。</span></div>')
    lv = v.get("level", "")
    color = COLORS.get(lv, "#8b949e")
    head = BADGE.get(lv, "—") if lv else "危険の目安に当たらない"
    if lv == buy_risk.NO_BUY:
        head += "（インサイダー買いがあっても買わない）"
    items = []
    for r in v.get("reasons", []):
        link = (f' <a href="{e(r["url"])}" target="_blank" rel="noopener">書類</a>' if r.get("url", "").startswith("https://www.sec.gov/") else "")
        tag = buy_risk.WEIGHT_TAGS[buy_risk.weight(r["code"])]
        items.append(f'<li><b>[{e(tag)}] {e(r["label"])}</b>: {e(r["detail"])}{link}</li>')
    gaps = v.get("gaps") or []
    gap_html = (f'<div style="color:#FFB300;font-size:12px;">データ欠損: {e("・".join(gaps))}'
                f'（取れなかった目安は判定に入っていません）</div>') if gaps else ""
    return (f'<div style="padding:10px 14px;border:1px solid {color};border-left:5px solid {color};'
            f'border-radius:8px;margin-bottom:12px;">'
            f'<div style="color:{color};font-weight:bold;font-size:15px;">判定: {e(head)}</div>'
            f'<ul style="margin:6px 0 4px 0;font-size:13px;">{"".join(items)}</ul>{gap_html}'
            f'<div style="color:#8b949e;font-size:11px;">{e(v.get("asof", ""))} 時点の SEC EDGAR の書類で判定（buy_risk.py）。'
            f'投資助言ではありません。</div></div>')


def render_verdict(ticker: str) -> None:
    st.markdown(verdict_html(ticker), unsafe_allow_html=True)
