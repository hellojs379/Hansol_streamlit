import streamlit as st
import yfinance as yf
import pandas as pd
import plotly.graph_objects as go
import plotly.express as px
from datetime import datetime, timedelta
from openai import OpenAI
import pdfplumber
import io
import smtplib
import ssl
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import requests

# 국내 주요 주식 10개
STOCKS = {
    "삼성전자": "005930.KS",
    "SK하이닉스": "000660.KS",
    "LG에너지솔루션": "373220.KS",
    "삼성바이오로직스": "207940.KS",
    "현대차": "005380.KS",
    "셀트리온": "068270.KS",
    "POSCO홀딩스": "005490.KS",
    "KB금융": "105560.KS",
    "신한지주": "055550.KS",
    "카카오": "035720.KS",
}

# corpcode.csv에서 종목코드 기준으로 corp_code 로드
import os
CORPCODE_CSV = os.path.join(os.path.dirname(__file__), "corpcode.csv")

@st.cache_data
def load_corp_code_map(stock_code_list: tuple) -> dict:
    """stock_code → {corp_code, corp_name} 매핑 반환"""
    try:
        df = pd.read_csv(CORPCODE_CSV, dtype=str, encoding="utf-8-sig")
    except Exception:
        df = pd.read_csv(CORPCODE_CSV, dtype=str, encoding="utf-8")
    df = df[df["stock_code"].isin(stock_code_list)]
    return {row["stock_code"]: {"corp_code": row["corp_code"], "corp_name": row["corp_name"]}
            for _, row in df.iterrows()}

# yfinance 티커에서 순수 stock_code 추출 (예: "005930.KS" → "005930")
_raw_stock_codes = tuple(v.split(".")[0] for v in STOCKS.values())
_corp_map = load_corp_code_map(_raw_stock_codes)

# 대시보드 표시명(STOCKS key) → corp_code 매핑
DART_CORP_CODES = {
    name: _corp_map[ticker.split(".")[0]]["corp_code"]
    for name, ticker in STOCKS.items()
    if ticker.split(".")[0] in _corp_map
}

DART_API_KEY = "c82a738af31dcf4a6e14367d564ce3b7f93c81a1"

# 공시 유형 한글 매핑
REPORT_TYPE_MAP = {
    "A": "정기공시", "B": "주요사항보고", "C": "발행공시",
    "D": "지분공시", "E": "기타공시",     "F": "외부감사관련",
    "G": "펀드공시", "H": "자산유동화관련","I": "거래소공시",
    "J": "공정위공시",
}

st.set_page_config(
    page_title="국내 주식 대시보드",
    page_icon="📈",
    layout="wide",
)

st.title("📈 국내 주식 대시보드")
st.caption("KOSPI/KOSDAQ 주요 종목 실시간 데이터 (yfinance)")

# 사이드바 설정
st.sidebar.header("설정")

# OpenAI API Key 입력
st.sidebar.divider()
st.sidebar.subheader("🤖 AI 챗봇 설정")
openai_api_key = st.sidebar.text_input(
    "OpenAI API Key",
    type="password",
    placeholder="sk-...",
    help="GPT-4o-mini 챗봇을 사용하려면 API 키를 입력하세요.",
)

# PDF 업로드
st.sidebar.divider()
st.sidebar.subheader("📄 PDF 업로드")
uploaded_pdf = st.sidebar.file_uploader(
    "PDF 파일을 업로드하면 내용 기반으로 답변합니다.",
    type=["pdf"],
)

def extract_pdf_text(file) -> str:
    text_parts = []
    with pdfplumber.open(io.BytesIO(file.read())) as pdf:
        for i, page in enumerate(pdf.pages):
            text = page.extract_text()
            if text:
                text_parts.append(f"[{i+1}페이지]\n{text}")
    return "\n\n".join(text_parts)

pdf_text = ""
if uploaded_pdf:
    with st.sidebar.spinner("PDF 텍스트 추출 중..."):
        try:
            pdf_text = extract_pdf_text(uploaded_pdf)
            word_count = len(pdf_text)
            st.sidebar.success(f"업로드 완료: {uploaded_pdf.name} ({word_count:,}자)")
            # 토큰 초과 방지: 12,000자 초과 시 앞부분만 사용
            if word_count > 12000:
                pdf_text = pdf_text[:12000] + "\n\n[이하 내용 생략 — 문자 수 초과]"
                st.sidebar.warning("PDF가 너무 길어 앞 12,000자만 사용됩니다.")
        except Exception as e:
            st.sidebar.error(f"PDF 읽기 실패: {e}")
            pdf_text = ""

# 이메일 설정
st.sidebar.divider()
st.sidebar.subheader("📧 이메일 설정")
smtp_sender    = st.sidebar.text_input("보내는 계정 (Gmail)", placeholder="example@gmail.com")
smtp_app_pw    = st.sidebar.text_input("앱 비밀번호", type="password", placeholder="xxxx xxxx xxxx xxxx",
                                        help="Google 계정 → 보안 → 2단계 인증 → 앱 비밀번호에서 발급")
smtp_recipient = st.sidebar.text_input("받는 이메일", placeholder="recipient@example.com")

period_map = {
    "1개월": "1mo",
    "3개월": "3mo",
    "6개월": "6mo",
    "1년": "1y",
    "2년": "2y",
}
selected_period_label = st.sidebar.selectbox("조회 기간", list(period_map.keys()), index=2)
selected_period = period_map[selected_period_label]

selected_stocks = st.sidebar.multiselect(
    "종목 선택",
    list(STOCKS.keys()),
    default=list(STOCKS.keys()),
)

# 데이터 수집
@st.cache_data(ttl=300)
def fetch_stock_data(tickers: dict, period: str):
    data = {}
    info_list = []
    for name, ticker in tickers.items():
        try:
            stock = yf.Ticker(ticker)
            hist = stock.history(period=period)
            info = stock.fast_info
            if not hist.empty:
                data[name] = hist
                current = hist["Close"].iloc[-1]
                prev = hist["Close"].iloc[-2] if len(hist) > 1 else current
                change = current - prev
                change_pct = (change / prev) * 100
                info_list.append({
                    "종목명": name,
                    "현재가": f"{current:,.0f}원",
                    "전일대비": f"{change:+,.0f}원",
                    "등락률": f"{change_pct:+.2f}%",
                    "거래량": f"{hist['Volume'].iloc[-1]:,.0f}",
                    "52주 최고": f"{hist['Close'].max():,.0f}원",
                    "52주 최저": f"{hist['Close'].min():,.0f}원",
                    "_change_pct": change_pct,
                    "_ticker": ticker,
                })
        except Exception as e:
            st.warning(f"{name} 데이터 수집 실패: {e}")
    return data, pd.DataFrame(info_list)


if not selected_stocks:
    st.warning("종목을 하나 이상 선택해주세요.")
    st.stop()

with st.spinner("데이터를 불러오는 중..."):
    filtered_tickers = {k: STOCKS[k] for k in selected_stocks}
    stock_data, summary_df = fetch_stock_data(filtered_tickers, selected_period)

# 요약 테이블
st.subheader("📊 종목 현황 요약")

if not summary_df.empty:
    display_df = summary_df.drop(columns=["_change_pct", "_ticker"])

    def highlight_change(val):
        try:
            v = float(val.replace("%", "").replace("+", ""))
            color = "color: #e74c3c" if v < 0 else ("color: #2ecc71" if v > 0 else "")
            return color
        except Exception:
            return ""

    styled = display_df.style.map(highlight_change, subset=["등락률", "전일대비"])
    st.dataframe(styled, use_container_width=True, hide_index=True)

# 등락률 바 차트
st.subheader("📉 등락률 비교")
if not summary_df.empty:
    bar_df = summary_df[["종목명", "_change_pct"]].copy()
    bar_df.columns = ["종목명", "등락률(%)"]
    bar_df = bar_df.sort_values("등락률(%)")
    colors = ["#e74c3c" if v < 0 else "#2ecc71" for v in bar_df["등락률(%)"]]
    fig_bar = go.Figure(go.Bar(
        x=bar_df["종목명"],
        y=bar_df["등락률(%)"],
        marker_color=colors,
        text=[f"{v:+.2f}%" for v in bar_df["등락률(%)"]],
        textposition="outside",
    ))
    fig_bar.update_layout(
        height=350,
        margin=dict(t=20, b=20),
        yaxis_title="등락률 (%)",
        plot_bgcolor="rgba(0,0,0,0)",
        paper_bgcolor="rgba(0,0,0,0)",
    )
    st.plotly_chart(fig_bar, use_container_width=True)

# 개별 주가 차트
st.subheader("📈 개별 주가 차트")
cols = st.columns(2)
for i, (name, hist) in enumerate(stock_data.items()):
    with cols[i % 2]:
        fig = go.Figure()
        fig.add_trace(go.Candlestick(
            x=hist.index,
            open=hist["Open"],
            high=hist["High"],
            low=hist["Low"],
            close=hist["Close"],
            name=name,
            increasing_line_color="#e74c3c",
            decreasing_line_color="#2979ff",
        ))
        fig.add_trace(go.Scatter(
            x=hist.index,
            y=hist["Close"].rolling(20).mean(),
            mode="lines",
            name="MA20",
            line=dict(color="orange", width=1.5),
        ))
        fig.update_layout(
            title=name,
            height=300,
            margin=dict(t=40, b=10, l=10, r=10),
            xaxis_rangeslider_visible=False,
            showlegend=False,
            plot_bgcolor="rgba(0,0,0,0)",
            paper_bgcolor="rgba(0,0,0,0)",
        )
        st.plotly_chart(fig, use_container_width=True)

# 거래량 비교
st.subheader("📦 거래량 추이 비교")
vol_fig = go.Figure()
for name, hist in stock_data.items():
    normalized = hist["Volume"] / hist["Volume"].max()
    vol_fig.add_trace(go.Scatter(
        x=hist.index,
        y=normalized,
        mode="lines",
        name=name,
    ))
vol_fig.update_layout(
    height=300,
    margin=dict(t=20, b=10),
    yaxis_title="정규화 거래량",
    plot_bgcolor="rgba(0,0,0,0)",
    paper_bgcolor="rgba(0,0,0,0)",
)
st.plotly_chart(vol_fig, use_container_width=True)

# 수익률 비교 (기간 대비)
st.subheader("💹 기간 누적 수익률 비교")
ret_fig = go.Figure()
for name, hist in stock_data.items():
    returns = (hist["Close"] / hist["Close"].iloc[0] - 1) * 100
    ret_fig.add_trace(go.Scatter(
        x=hist.index,
        y=returns,
        mode="lines",
        name=name,
    ))
ret_fig.add_hline(y=0, line_dash="dash", line_color="gray")
ret_fig.update_layout(
    height=350,
    margin=dict(t=20, b=10),
    yaxis_title="누적 수익률 (%)",
    plot_bgcolor="rgba(0,0,0,0)",
    paper_bgcolor="rgba(0,0,0,0)",
)
st.plotly_chart(ret_fig, use_container_width=True)

st.caption(f"마지막 업데이트: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | 데이터 출처: Yahoo Finance")

# ── OpenDart 공시 섹션 ────────────────────────────────────
st.divider()
st.subheader("🏛️ OpenDart 기업 공시")

@st.cache_data(ttl=600)
def fetch_dart_disclosures(corp_code: str, bgn_de: str, end_de: str, pblntf_ty: str, page_count: int):
    params = {
        "crtfc_key": DART_API_KEY,
        "corp_code":  corp_code,
        "bgn_de":     bgn_de,
        "end_de":     end_de,
        "page_count": page_count,
    }
    if pblntf_ty != "전체":
        params["pblntf_ty"] = pblntf_ty
    try:
        r = requests.get("https://opendart.fss.or.kr/api/list.json", params=params, timeout=10)
        d = r.json()
        if d.get("status") == "000":
            return d.get("list", [])
        return []
    except Exception:
        return []

# 필터 컨트롤
dart_c1, dart_c2, dart_c3, dart_c4 = st.columns([2, 1, 1, 1])
with dart_c1:
    dart_stocks = st.multiselect(
        "조회 종목",
        list(DART_CORP_CODES.keys()),
        default=list(DART_CORP_CODES.keys())[:3],
        key="dart_stocks",
    )
with dart_c2:
    dart_bgn = st.date_input("시작일", value=datetime.now().replace(day=1).date(), key="dart_bgn")
with dart_c3:
    dart_end = st.date_input("종료일", value=datetime.now().date(), key="dart_end")
with dart_c4:
    dart_ptype = st.selectbox(
        "공시 유형",
        ["전체"] + list(REPORT_TYPE_MAP.values()),
        key="dart_ptype",
    )
    ptype_code = "전체" if dart_ptype == "전체" else [k for k, v in REPORT_TYPE_MAP.items() if v == dart_ptype][0]

dart_count = st.slider("종목당 공시 수", 5, 50, 10, key="dart_count")

if not dart_stocks:
    st.info("조회할 종목을 선택해주세요.")
else:
    with st.spinner("공시 정보를 불러오는 중..."):
        all_disclosures = []
        for name in dart_stocks:
            corp_code = DART_CORP_CODES[name]
            items = fetch_dart_disclosures(
                corp_code,
                dart_bgn.strftime("%Y%m%d"),
                dart_end.strftime("%Y%m%d"),
                ptype_code,
                dart_count,
            )
            for item in items:
                all_disclosures.append({
                    "종목":      name,
                    "공시일":    item.get("rcept_dt", ""),
                    "공시유형":  REPORT_TYPE_MAP.get(item.get("pblntf_ty", ""), item.get("pblntf_ty", "")),
                    "보고서명":  item.get("report_nm", ""),
                    "제출인":    item.get("flr_nm", ""),
                    "rcept_no":  item.get("rcept_no", ""),
                })

    if not all_disclosures:
        st.info("조회된 공시가 없습니다. 기간이나 유형을 변경해보세요.")
    else:
        disc_df = pd.DataFrame(all_disclosures)
        disc_df = disc_df.sort_values("공시일", ascending=False).reset_index(drop=True)

        # 요약 카드
        sum_c1, sum_c2, sum_c3 = st.columns(3)
        with sum_c1:
            st.metric("총 공시 수", f"{len(disc_df)}건")
        with sum_c2:
            st.metric("조회 종목 수", f"{disc_df['종목'].nunique()}개")
        with sum_c3:
            st.metric("조회 기간", f"{dart_bgn} ~ {dart_end}")

        # 탭: 목록 / 종목별 현황
        tab_list, tab_chart = st.tabs(["📋 공시 목록", "📊 종목별 공시 현황"])

        with tab_list:
            # 공시명에 DART 링크 달기
            def dart_link(rcept_no):
                if rcept_no:
                    url = f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}"
                    return url
                return ""

            display_disc = disc_df[["종목","공시일","공시유형","보고서명","제출인","rcept_no"]].copy()
            display_disc["공시일"] = display_disc["공시일"].apply(
                lambda x: f"{x[:4]}-{x[4:6]}-{x[6:]}" if len(x) == 8 else x
            )
            # 보고서명 + 링크 컬럼 생성
            display_disc["링크"] = display_disc["rcept_no"].apply(dart_link)

            # 종목 필터
            disc_stock_filter = st.multiselect(
                "종목 필터", disc_df["종목"].unique().tolist(),
                default=disc_df["종목"].unique().tolist(), key="disc_filter"
            )
            filtered_disc = display_disc[display_disc["종목"].isin(disc_stock_filter)]

            for _, row in filtered_disc.iterrows():
                with st.container(border=True):
                    r1, r2 = st.columns([5, 1])
                    with r1:
                        title = f"[{row['보고서명']}]({row['링크']})" if row["링크"] else row["보고서명"]
                        st.markdown(f"**{title}**")
                        st.caption(f"🏢 {row['종목']}　｜　📂 {row['공시유형']}　｜　✍️ {row['제출인']}　｜　📅 {row['공시일']}")
                    with r2:
                        if row["링크"]:
                            st.link_button("원문 보기", row["링크"], use_container_width=True)

        with tab_chart:
            chart_c1, chart_c2 = st.columns(2)
            with chart_c1:
                type_counts = disc_df.groupby("공시유형").size().reset_index(name="건수")
                fig_type = px.pie(type_counts, names="공시유형", values="건수", title="공시 유형 분포")
                fig_type.update_layout(height=350, margin=dict(t=40, b=10))
                st.plotly_chart(fig_type, use_container_width=True)
            with chart_c2:
                stock_counts = disc_df.groupby("종목").size().reset_index(name="건수").sort_values("건수", ascending=True)
                fig_stock = px.bar(stock_counts, x="건수", y="종목", orientation="h", title="종목별 공시 수")
                fig_stock.update_layout(height=350, margin=dict(t=40, b=10),
                                        plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)")
                st.plotly_chart(fig_stock, use_container_width=True)

            # 날짜별 공시 건수 추이
            disc_df["날짜"] = pd.to_datetime(disc_df["공시일"], format="%Y%m%d", errors="coerce")
            daily = disc_df.groupby(["날짜","종목"]).size().reset_index(name="건수")
            fig_timeline = px.line(daily, x="날짜", y="건수", color="종목",
                                   title="날짜별 공시 건수 추이", markers=True)
            fig_timeline.update_layout(height=300, margin=dict(t=40, b=10),
                                       plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)")
            st.plotly_chart(fig_timeline, use_container_width=True)

# ── 뉴스 섹션 ──────────────────────────────────────────────
st.divider()
st.subheader("📰 기업 관련 뉴스")

@st.cache_data(ttl=600)
def fetch_news(tickers: dict, max_per_stock: int = 5):
    all_news = []
    for name, ticker in tickers.items():
        try:
            raw = yf.Ticker(ticker).news or []
            for item in raw[:max_per_stock]:
                c = item.get("content", {})
                title = c.get("title", "")
                summary = c.get("summary", "")
                pub_date = c.get("pubDate", "")
                url = (c.get("clickThroughUrl") or c.get("canonicalUrl") or {}).get("url", "")
                provider = (c.get("provider") or {}).get("displayName", "")
                thumb_list = (c.get("thumbnail") or {}).get("resolutions", [])
                thumb = next((r["url"] for r in thumb_list if r.get("tag") == "170x128"), None)
                if not title:
                    continue
                try:
                    dt = datetime.strptime(pub_date, "%Y-%m-%dT%H:%M:%SZ")
                    pub_str = dt.strftime("%Y-%m-%d %H:%M")
                except Exception:
                    pub_str = pub_date[:10] if pub_date else ""
                all_news.append({
                    "종목": name,
                    "제목": title,
                    "요약": summary,
                    "날짜": pub_str,
                    "출처": provider,
                    "url": url,
                    "thumb": thumb,
                })
        except Exception:
            pass
    return all_news

news_col1, news_col2 = st.columns([2, 1])
with news_col1:
    news_stock_filter = st.multiselect(
        "종목 필터",
        list(filtered_tickers.keys()),
        default=list(filtered_tickers.keys()),
        key="news_filter",
    )
with news_col2:
    news_per_stock = st.slider("종목당 뉴스 수", 1, 10, 5, key="news_per")

with st.spinner("뉴스를 불러오는 중..."):
    all_news = fetch_news(filtered_tickers, max_per_stock=news_per_stock)

filtered_news = [n for n in all_news if n["종목"] in news_stock_filter]

if not filtered_news:
    st.info("표시할 뉴스가 없습니다.")
else:
    # 날짜 최신순 정렬
    filtered_news.sort(key=lambda x: x["날짜"], reverse=True)

    for item in filtered_news:
        with st.container(border=True):
            img_col, text_col = st.columns([1, 5])
            with img_col:
                if item["thumb"]:
                    st.image(item["thumb"], use_container_width=True)
                else:
                    st.markdown("📄")
            with text_col:
                title_md = f"[{item['제목']}]({item['url']})" if item["url"] else item["제목"]
                st.markdown(f"**{title_md}**")
                if item["요약"]:
                    st.caption(item["요약"])
                meta = []
                if item["종목"]:
                    meta.append(f"🏢 {item['종목']}")
                if item["출처"]:
                    meta.append(f"📰 {item['출처']}")
                if item["날짜"]:
                    meta.append(f"🕐 {item['날짜']}")
                st.caption("　｜　".join(meta))

# ── 챗봇 섹션 ──────────────────────────────────────────────
st.divider()
st.subheader("🤖 AI 주식 챗봇 (GPT-4o-mini)")

if not openai_api_key:
    st.warning("사이드바에서 **OpenAI API 키**를 입력하면 챗봇을 사용할 수 있습니다.")
else:
    # ── 컨텍스트 빌더 ──
    def build_stock_context(df, data):
        lines = [f"오늘 날짜: {datetime.now().strftime('%Y-%m-%d')}", "", "=== 주식 현황 요약 ==="]
        if not df.empty:
            for _, row in df.iterrows():
                lines.append(
                    f"{row['종목명']}: 현재가 {row['현재가']}, 전일대비 {row['전일대비']} ({row['등락률']}), "
                    f"거래량 {row['거래량']}, 52주 최고 {row['52주 최고']}, 52주 최저 {row['52주 최저']}"
                )
        lines += ["", "=== 최근 5일 종가 ==="]
        for name, hist in data.items():
            prices = ", ".join([f"{p:,.0f}원" for p in hist["Close"].tail(5)])
            lines.append(f"{name}: {prices}")
        return "\n".join(lines)

    def build_news_context(news_list):
        if not news_list:
            return ""
        lines = ["=== 최신 기업 뉴스 ==="]
        for n in news_list[:30]:
            lines.append(
                f"[{n['종목']}] {n['날짜']} | {n['출처']}\n"
                f"제목: {n['제목']}\n"
                f"요약: {n['요약'] or '(요약 없음)'}\n"
            )
        return "\n".join(lines)

    def build_dart_context(disc_list):
        if not disc_list:
            return ""
        lines = ["=== OpenDart 최신 공시 ==="]
        for d in disc_list[:50]:
            dt = d["공시일"]
            dt_fmt = f"{dt[:4]}-{dt[4:6]}-{dt[6:]}" if len(dt) == 8 else dt
            lines.append(
                f"[{d['종목']}] {dt_fmt} | 유형: {d['공시유형']}\n"
                f"보고서: {d['보고서명']} | 제출인: {d['제출인']}\n"
            )
        return "\n".join(lines)

    stock_context = build_stock_context(summary_df, stock_data)
    news_context  = build_news_context(all_news)
    dart_context  = build_dart_context(all_disclosures if "all_disclosures" in dir() else [])
    pdf_section   = (
        f"\n=== 업로드된 PDF 문서 내용 ===\n파일명: {uploaded_pdf.name}\n{pdf_text}"
        if pdf_text else ""
    )

    sources = ["주식 현황"]
    if news_context:  sources.append("최신 뉴스")
    if dart_context:  sources.append("공시 정보")
    if pdf_text:      sources.append("PDF 문서")

    SYSTEM_PROMPT = f"""당신은 한국 주식 시장 전문 AI 어시스턴트입니다.
아래 제공된 데이터({', '.join(sources)})를 근거로 답변하세요.
- 뉴스를 인용할 때는 종목명·날짜·출처를 함께 언급하세요.
- 공시를 인용할 때는 보고서명·공시일·공시유형을 함께 언급하세요.
- 수치 근거 없는 막연한 예측은 하지 마세요.
- 투자 조언은 참고용임을 답변 말미에 명시하세요.

{stock_context}

{news_context}

{dart_context}{pdf_section}
"""

    # ── 활성 컨텍스트 현황판 ──
    st.markdown("##### 📋 챗봇에 반영된 데이터")
    cx1, cx2, cx3, cx4 = st.columns(4)
    with cx1:
        st.success(f"✅ 주식 데이터\n\n{len(summary_df)}개 종목")
    with cx2:
        if all_news:
            st.success(f"✅ 뉴스\n\n{len(all_news)}건")
        else:
            st.error("❌ 뉴스\n\n데이터 없음")
    with cx3:
        disc_list = all_disclosures if "all_disclosures" in dir() else []
        if disc_list:
            st.success(f"✅ 공시\n\n{len(disc_list)}건")
        else:
            st.warning("⚠️ 공시\n\n조회된 공시 없음")
    with cx4:
        if pdf_text:
            st.success(f"✅ PDF\n\n{uploaded_pdf.name}")
        else:
            st.info("➖ PDF\n\n업로드 안 됨")

    # 반영 데이터 미리보기
    preview_tabs = st.tabs(["📰 반영된 뉴스", "🏛️ 반영된 공시"])
    with preview_tabs[0]:
        if all_news:
            st.dataframe(
                pd.DataFrame([{"종목": n["종목"], "날짜": n["날짜"], "제목": n["제목"], "출처": n["출처"]} for n in all_news]),
                use_container_width=True, hide_index=True, height=180,
            )
        else:
            st.caption("반영된 뉴스가 없습니다.")
    with preview_tabs[1]:
        if disc_list:
            disc_prev = pd.DataFrame([{
                "종목": d["종목"], "공시일": d["공시일"], "유형": d["공시유형"], "보고서명": d["보고서명"]
            } for d in disc_list])
            st.dataframe(disc_prev, use_container_width=True, hide_index=True, height=180)
        else:
            st.caption("반영된 공시가 없습니다. 위 공시 섹션에서 종목·기간을 설정해 조회하세요.")

    st.markdown("---")

    # ── 대화 히스토리 초기화 ──
    if "chat_history" not in st.session_state:
        st.session_state.chat_history = []

    pdf_key = uploaded_pdf.name if uploaded_pdf else ""
    if st.session_state.get("_last_pdf") != pdf_key:
        st.session_state.chat_history = []
        st.session_state["_last_pdf"] = pdf_key

    # 예시 질문 버튼
    st.markdown("**💡 예시 질문**")
    ex_cols = st.columns(4)
    examples = [
        "삼성전자 최신 뉴스 요약해줘",
        "최근 공시된 주요사항보고가 있어?",
        "공시 건수가 가장 많은 종목은?",
        "어떤 종목이 가장 주목받고 있어?",
    ]
    for col, ex in zip(ex_cols, examples):
        with col:
            if st.button(ex, use_container_width=True):
                st.session_state["_prefill"] = ex

    # 대화 초기화 버튼
    if st.button("🗑️ 대화 초기화", type="secondary"):
        st.session_state.chat_history = []
        st.session_state.pop("_prefill", None)
        st.rerun()

    # ── 채팅 영역 ──
    chat_container = st.container(height=450, border=True)
    with chat_container:
        if not st.session_state.chat_history:
            st.markdown(
                "<div style='text-align:center; color:gray; margin-top:160px;'>"
                "궁금한 것을 아래 입력창에 질문해보세요.</div>",
                unsafe_allow_html=True,
            )
        for msg in st.session_state.chat_history:
            with st.chat_message(msg["role"]):
                st.markdown(msg["content"])

    # 예시 버튼 클릭 시 prefill 처리
    prefill = st.session_state.pop("_prefill", None)

    user_input = st.chat_input("주식·뉴스·PDF에 대해 질문하세요. 예) 삼성전자 최신 뉴스 요약해줘")
    if prefill and not user_input:
        user_input = prefill

    if user_input:
        st.session_state.chat_history.append({"role": "user", "content": user_input})
        with chat_container:
            with st.chat_message("user"):
                st.markdown(user_input)
            with st.chat_message("assistant"):
                with st.spinner("답변 생성 중..."):
                    try:
                        client = OpenAI(api_key=openai_api_key)
                        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
                        messages += st.session_state.chat_history
                        response = client.chat.completions.create(
                            model="gpt-4o-mini",
                            messages=messages,
                            temperature=0.7,
                            max_tokens=1000,
                        )
                        answer = response.choices[0].message.content
                        st.markdown(answer)
                        st.session_state.chat_history.append({"role": "assistant", "content": answer})
                    except Exception as e:
                        err_msg = f"오류가 발생했습니다: {e}"
                        st.error(err_msg)
                        st.session_state.chat_history.append({"role": "assistant", "content": err_msg})
        st.rerun()

# ── 이메일 보고서 섹션 ─────────────────────────────────────
st.divider()
st.subheader("📧 주식 보고서 이메일 발송")

def build_report_html(df: pd.DataFrame, news_list: list, disc_list: list, period_label: str):
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    subject = f"[주식 보고서] {now} — {period_label} 기준"

    # 종목 현황
    stock_rows = ""
    if not df.empty:
        for _, r in df.iterrows():
            pct = r["등락률"]
            color = "#c0392b" if "-" in pct else "#27ae60"
            stock_rows += f"""
            <tr>
              <td>{r['종목명']}</td>
              <td style="text-align:right">{r['현재가']}</td>
              <td style="text-align:right;color:{color}">{r['전일대비']}</td>
              <td style="text-align:right;color:{color}">{r['등락률']}</td>
              <td style="text-align:right">{r['거래량']}</td>
              <td style="text-align:right">{r['52주 최고']}</td>
              <td style="text-align:right">{r['52주 최저']}</td>
            </tr>"""

    # 뉴스
    news_rows = ""
    for n in (news_list or [])[:20]:
        link = f'<a href="{n["url"]}">{n["제목"]}</a>' if n.get("url") else n["제목"]
        news_rows += f"""
        <tr>
          <td>{n['종목']}</td>
          <td>{link}</td>
          <td style="color:#555;font-size:12px">{n.get('요약','')}</td>
          <td style="color:#888;font-size:12px;white-space:nowrap">{n['날짜']}</td>
          <td style="color:#888;font-size:12px">{n['출처']}</td>
        </tr>"""

    # 공시
    dart_rows = ""
    for d in (disc_list or [])[:30]:
        dt = d["공시일"]
        dt_fmt = f"{dt[:4]}-{dt[4:6]}-{dt[6:]}" if len(dt) == 8 else dt
        rcept_no = d.get("rcept_no", "")
        dart_url = f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}" if rcept_no else ""
        report_cell = f'<a href="{dart_url}">{d["보고서명"]}</a>' if dart_url else d["보고서명"]
        dart_rows += f"""
        <tr>
          <td>{d['종목']}</td>
          <td style="color:#888;font-size:12px;white-space:nowrap">{dt_fmt}</td>
          <td><span style="background:#e8eaf6;color:#283593;padding:2px 6px;border-radius:4px;font-size:11px">{d['공시유형']}</span></td>
          <td>{report_cell}</td>
          <td style="color:#888;font-size:12px">{d['제출인']}</td>
        </tr>"""

    html = f"""<!DOCTYPE html>
<html lang="ko">
<head><meta charset="UTF-8">
<style>
  body {{ font-family: 'Apple SD Gothic Neo', 'Malgun Gothic', sans-serif; color:#222; padding:24px; }}
  h1 {{ color:#1a237e; font-size:22px; margin-bottom:4px; }}
  h2 {{ color:#283593; font-size:16px; border-bottom:2px solid #3949ab; padding-bottom:4px; margin-top:32px; }}
  table {{ border-collapse:collapse; width:100%; margin-top:12px; font-size:13px; }}
  th {{ background:#3949ab; color:#fff; padding:8px 12px; text-align:left; }}
  td {{ padding:7px 12px; border-bottom:1px solid #e0e0e0; }}
  tr:nth-child(even) td {{ background:#f5f7ff; }}
  a {{ color:#1565c0; }}
  .footer {{ margin-top:32px; font-size:11px; color:#999; }}
</style>
</head>
<body>
<h1>📈 국내 주식 보고서</h1>
<p style="color:#555">기준 시각: {now} &nbsp;|&nbsp; 조회 기간: {period_label}</p>

<h2>종목 현황 요약</h2>
<table>
  <tr>
    <th>종목명</th><th>현재가</th><th>전일대비</th><th>등락률</th>
    <th>거래량</th><th>52주 최고</th><th>52주 최저</th>
  </tr>
  {stock_rows}
</table>

<h2>최신 공시 (최대 30건)</h2>
<table>
  <tr><th>종목</th><th>공시일</th><th>유형</th><th>보고서명</th><th>제출인</th></tr>
  {dart_rows if dart_rows else "<tr><td colspan='5' style='text-align:center;color:#999'>조회된 공시가 없습니다.</td></tr>"}
</table>

<h2>최신 뉴스 (최대 20건)</h2>
<table>
  <tr><th>종목</th><th>제목</th><th>요약</th><th>날짜</th><th>출처</th></tr>
  {news_rows if news_rows else "<tr><td colspan='5' style='text-align:center;color:#999'>수집된 뉴스가 없습니다.</td></tr>"}
</table>

<p class="footer">
  본 보고서는 yfinance 및 OpenDart 데이터를 기반으로 자동 생성되었습니다.<br>
  투자 판단의 참고 자료로만 활용하시기 바라며, 투자 결정의 책임은 본인에게 있습니다.
</p>
</body></html>"""

    plain_lines = [f"[주식 보고서] {now}  |  조회 기간: {period_label}", ""]
    plain_lines.append("=== 종목 현황 ===")
    if not df.empty:
        for _, r in df.iterrows():
            plain_lines.append(f"{r['종목명']}: {r['현재가']}  {r['전일대비']} ({r['등락률']})")
    plain_lines += ["", "=== 최신 공시 ==="]
    for d in (disc_list or [])[:30]:
        dt = d["공시일"]
        dt_fmt = f"{dt[:4]}-{dt[4:6]}-{dt[6:]}" if len(dt) == 8 else dt
        plain_lines.append(f"[{d['종목']}] {dt_fmt} ({d['공시유형']})  {d['보고서명']}")
    plain_lines += ["", "=== 최신 뉴스 ==="]
    for n in (news_list or [])[:20]:
        plain_lines.append(f"[{n['종목']}] {n['날짜']}  {n['제목']}")
    plain_lines += ["", "※ 본 보고서는 참고용입니다. 투자 결정은 본인 책임입니다."]
    return subject, html, "\n".join(plain_lines)


def send_email(sender, app_password, recipient, subject, html_body, plain_body):
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"]    = sender
    msg["To"]      = recipient
    msg.attach(MIMEText(plain_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body,  "html",  "utf-8"))
    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ctx) as server:
        server.login(sender, app_password)
        server.sendmail(sender, recipient, msg.as_string())


mail_ready = bool(smtp_sender and smtp_app_pw and smtp_recipient)

if not mail_ready:
    st.info("사이드바에서 **보내는 계정 / 앱 비밀번호 / 받는 이메일**을 모두 입력하면 보고서를 발송할 수 있습니다.")
else:
    _disc_for_mail = all_disclosures if "all_disclosures" in dir() else []
    subject_preview, html_preview, plain_preview = build_report_html(
        summary_df, all_news, _disc_for_mail, selected_period_label
    )

    # 발신·수신 정보 + 발송 버튼
    info_col, btn_col = st.columns([4, 1])
    with info_col:
        st.markdown(
            f"**발신:** `{smtp_sender}`　→　**수신:** `{smtp_recipient}`  \n"
            f"**제목:** `{subject_preview}`"
        )
    with btn_col:
        send_clicked = st.button("📨 보고서 발송", type="primary", use_container_width=True)

    # 미리보기
    with st.expander("📄 발송 전 보고서 미리보기"):
        tab_html, tab_text = st.tabs(["HTML 미리보기", "텍스트 미리보기"])
        with tab_html:
            st.components.v1.html(html_preview, height=600, scrolling=True)
        with tab_text:
            st.code(plain_preview, language=None)

    if send_clicked:
        with st.spinner("보고서를 전송 중입니다..."):
            try:
                send_email(
                    smtp_sender,
                    smtp_app_pw.replace(" ", ""),
                    smtp_recipient,
                    subject_preview,
                    html_preview,
                    plain_preview,
                )

                st.success(f"✅ 보고서가 **{smtp_recipient}** 으로 성공적으로 발송되었습니다!")
                st.balloons()
            except smtplib.SMTPAuthenticationError:
                st.error("❌ 인증 실패: Gmail 앱 비밀번호를 다시 확인해주세요.\n(Google 계정 → 보안 → 2단계 인증 → 앱 비밀번호)")
            except smtplib.SMTPRecipientsRefused:
                st.error("❌ 받는 이메일 주소가 잘못되었습니다.")
            except Exception as e:
                st.error(f"❌ 발송 실패: {e}")
