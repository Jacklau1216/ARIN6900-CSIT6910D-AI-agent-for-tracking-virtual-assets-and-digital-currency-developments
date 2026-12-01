from pathlib import Path
import json
import html
import pandas as pd
import plotly.express as px
import streamlit as st
from datetime import datetime, timedelta

ROOT = Path(__file__).resolve().parents[1]

st.set_page_config(page_title="Virtual Asset Intelligence", page_icon="◈", layout="wide")

st.markdown("""
<style>
:root { color-scheme: dark; }
[data-testid="stAppViewContainer"] { background: #08111f; }
[data-testid="stHeader"] { background: rgba(8,17,31,.88); }
[data-testid="stSidebar"] { background: #0b1626; border-right: 1px solid #1d3049; }
.block-container { padding: .85rem 1.5rem 2rem; max-width: 1500px; }
section[data-testid="stSidebar"] > div { padding-top: 1rem; }
.metric { background:#101e32; border:1px solid #223754; border-radius:10px; padding:.78rem .9rem; min-height:92px; }
.metric-label { color:#93a8c1; font-size:.68rem; text-transform:uppercase; letter-spacing:.08em; }
.metric-value { color:#f5f8ff; font-size:1.55rem; font-weight:720; margin:.12rem 0; }
.metric-note { color:#91a5bc; font-size:.76rem; }
.badge { display:inline-block; padding:.16rem .48rem; border-radius:999px; background:#173b59; color:#93c5fd; font-size:.68rem; }
.badge-primary { background:#163a54; color:#7dd3fc; }
.badge-neutral { background:#1b2940; color:#bac8da; }
.news-card, .source-card { border:1px solid #1b2d47; background:#0d1929; border-radius:9px; padding:.68rem .78rem; margin:.34rem 0; }
.news-card { border-left:3px solid #2c88a8; }
.news-card a, .source-card a { color:#92d3ed !important; text-decoration:none; font-weight:680; }
.news-card a:hover, .source-card a:hover { text-decoration:underline; }
.news-summary { color:#bdcbe0; font-size:.82rem; line-height:1.38; margin-top:.25rem; }
.news-meta { color:#8196af; font-size:.72rem; }
.briefing { border:1px solid #263b57; border-radius:10px; background:linear-gradient(135deg,#10243a,#0d1929); padding:.85rem 1rem; margin:.35rem 0 .8rem; }
.briefing-title { color:#dcecff; font-weight:700; margin-bottom:.28rem; }
.briefing-text { color:#b7c7da; line-height:1.42; }
div[data-testid="stChatMessage"] { border:1px solid #1b2d47; background:#0d1929; }
[data-testid="stExpander"] { border:1px solid #1b2d47; }
[data-testid="stDataFrame"] { border:1px solid #1b2d47; border-radius:8px; }

.news-regulation { border-left:4px solid #ef4444; }
.news-financial { border-left:4px solid #eab308; }
.news-research { border-left:4px solid #38bdf8; }
.badge-regulation { background:#4c1d24; color:#fca5a5; }
.badge-financial { background:#493b12; color:#fde047; }
.badge-research { background:#163a54; color:#7dd3fc; }
</style>
""", unsafe_allow_html=True)


from app_data import (load_app_data, assessment, research_library, research_chunks,
                      generate_daily_brief, load_financial_news, search_repository_database,
                      answer_analyst_chat)


def money(value: float) -> str:
    if pd.isna(value):
        return "Unavailable"
    if value >= 1_000_000_000_000:
        return f"${value / 1_000_000_000_000:.2f}T"
    if value >= 1_000_000_000:
        return f"${value / 1_000_000_000:.1f}B"
    if value >= 1_000_000:
        return f"${value / 1_000_000:.1f}M"
    return f"${value:,.0f}"


documents, developments, chunks, markets, data_issues = load_app_data(ROOT)
for issue in data_issues:
    st.warning(issue)


def load_json_array(relative_path):
    path = ROOT / relative_path
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        return payload.get('sources', [])
    return []


regional_sources = load_json_array('config/regional_sources.json')
research_sources = load_json_array('config/research_sources.json')
market_sources = load_json_array('config/market_sources.json')
hk_stablecoin_sources = load_json_array('config/hk_stablecoin_sources.json')
hk_cbdc_sources = load_json_array('config/hk_cbdc_sources.json')
financial_news_sources = load_json_array('config/financial_news_sources.json')

configured_records = (len(regional_sources) + len(research_sources) + len(market_sources)
                      + len(hk_stablecoin_sources) + len(hk_cbdc_sources)
                      + len(financial_news_sources))

source_rows = []
seen = set()
for item in regional_sources:
    source_rows.append({'Provider': item.get('source_name') or item.get('publisher'),
                        'Country / region': item.get('jurisdiction'),
                        'Coverage': item.get('title') or item.get('scope', 'Primary regulatory publication')})
for item in research_sources:
    key = ('research', item.get('publisher'), item.get('topic'))
    if key not in seen:
        seen.add(key)
        source_rows.append({'Provider': item.get('publisher'),
                            'Country / region': 'International / source-specific',
                            'Coverage': f"{item.get('kind', 'Research')} · {item.get('topic', 'Digital assets')}"})
for item in market_sources:
    key = ('market', item.get('provider'), item.get('scope'))
    if key not in seen:
        seen.add(key)
        source_rows.append({'Provider': item.get('provider'),
                            'Country / region': 'International market data',
                            'Coverage': item.get('scope', 'Market observation')})
for item in hk_stablecoin_sources:
    key = ('hk-stablecoin', item.get('publisher'), item.get('topic'))
    if key not in seen:
        seen.add(key)
        source_rows.append({'Provider': item.get('publisher'),
                            'Country / region': item.get('jurisdiction', 'Hong Kong'),
                            'Coverage': 'Stablecoin policy, licensing, AML/CFT and issuer guidance'})
for item in hk_cbdc_sources:
    key = ('hk-cbdc', item.get('publisher'), item.get('topic'))
    if key not in seen:
        seen.add(key)
        source_rows.append({'Provider': item.get('publisher'),
                            'Country / region': item.get('jurisdiction', 'Hong Kong'),
                            'Coverage': 'CBDC projects, e-HKD, cross-border pilots and central bank policy'})

source_inventory = pd.DataFrame(source_rows).drop_duplicates()

with st.sidebar:
    st.markdown("## ◈ Signal Desk")
    st.caption("Virtual asset regulatory intelligence")
    st.divider()
    page = st.radio("Workspace", ["Daily Briefing", "Regulatory Monitor", "Research Library", "Analyst Chat"], label_visibility="collapsed")
    st.divider()
    st.caption("REAL SOURCE DATA")
    st.caption(f"{configured_records} configured source records across registries")

def valid_news_date(value):
    if value is None:
        return ''
    text = str(value).strip()
    if not text or text.lower() in {'nan', 'nat', 'none', 'null', 'unknown', 'undated'}:
        return ''
    try:
        parsed = pd.Timestamp(text)
    except (TypeError, ValueError):
        return ''
    if pd.isna(parsed):
        return ''
    return parsed.strftime('%Y-%m-%d')


if page == "Daily Briefing":
    st.markdown("### Daily intelligence briefing")
    library = research_library(ROOT)

    news = []
    if not documents.empty:
        for row in documents.to_dict('records'):
            if row.get('state') != 'ready':
                continue
            date = valid_news_date(row.get('published_at'))
            if not date:
                continue
            news.append({'date': date,
                         'title': row.get('title') or 'Untitled publication',
                         'publisher': row.get('regulator') or row.get('source_name') or 'Official source',
                         'jurisdiction': row.get('jurisdiction') or 'Unknown',
                         'topic': row.get('document_type') or 'Regulation',
                         'kind': 'Regulation',
                         'url': row.get('source_url') or '#'})

    for pub in library:
        date = valid_news_date(pub.get('published'))
        if not date:
            continue
        news.append({'date': date,
                     'title': pub.get('title') or 'Untitled publication',
                     'publisher': pub.get('publisher') or 'Research source',
                     'jurisdiction': 'International',
                     'topic': pub.get('topic') or pub.get('kind') or 'Research',
                     'kind': 'Research',
                     'url': pub.get('url') or '#'})

    try:
        news.extend(load_financial_news(ROOT))
    except Exception:
        pass

    dated = []
    for item in news:
        date = valid_news_date(item.get('date'))
        if not date:
            continue
        item['date'] = date
        item['_date'] = pd.Timestamp(date)
        dated.append(item)

    latest_date = max((item['_date'] for item in dated), default=pd.Timestamp.utcnow().normalize())
    previous_date = latest_date - timedelta(days=1)

    regulation_items = [item for item in dated if item['kind'] == 'Regulation']
    research_items = [item for item in dated if item['kind'] == 'Research']
    financial_items = [item for item in dated if item['kind'] == 'Financial news']

    latest_regulation = [item for item in regulation_items if item['_date'] == latest_date]
    previous_regulation = [item for item in regulation_items if item['_date'] == previous_date]
    latest_research = [item for item in research_items if item['_date'] == latest_date]
    previous_research = [item for item in research_items if item['_date'] == previous_date]
    latest_financial = [item for item in financial_items if item['_date'] == latest_date]

    jurisdictions = sorted({item['jurisdiction'] for item in dated if item['jurisdiction'] not in ('Unknown', 'International')})
    latest_topic_items = [item for item in dated if item['_date'] == latest_date]
    previous_topic_items = [item for item in dated if item['_date'] == previous_date]
    topic_source = latest_topic_items or previous_topic_items
    topic_counts = pd.Series([item['topic'] for item in topic_source]).value_counts() if topic_source else pd.Series(dtype='int64')
    top_topic = str(topic_counts.index[0]).replace('_', ' ').title() if not topic_counts.empty else 'No leading topic'

    def change_text(current, previous):
        delta = current - previous
        if previous == 0:
            return "New on latest date" if current else "Nothing collected"
        if delta == 0:
            return "Unchanged vs prior date"
        return f"{abs(delta)} {'more' if delta > 0 else 'fewer'} vs prior date"

    period_label = pd.Timestamp.utcnow().normalize().strftime('%d %b %Y')
    daily_brief = generate_daily_brief(ROOT, dated, period_label)
    st.markdown(f'<div class="briefing"><div class="briefing-title">AI analyst brief · {period_label}</div>', unsafe_allow_html=True)
    st.markdown(daily_brief["summary"])
    st.markdown('</div>', unsafe_allow_html=True)
    st.caption(f"Generated: {daily_brief['generated_at']} · {daily_brief['status']} · Model: {daily_brief['model_name']}")

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Regulatory releases", len(latest_regulation), change_text(len(latest_regulation), len(previous_regulation)))
    col2.metric("Financial news", len(latest_financial), f"Latest date: {latest_date.strftime('%d %b %Y')}")
    col3.metric("Research releases", len(latest_research), change_text(len(latest_research), len(previous_research)))
    col4.metric("Leading topic", top_topic, f"Across {len(jurisdictions)} tracked jurisdictions")

    st.markdown("#### Priority news")
    topic_filter = st.pills("Filter", ["All", "Regulation", "Financial news", "Research"], selection_mode="single", default="All")
    filtered_news = dated if topic_filter == "All" else [item for item in dated if item['kind'] == topic_filter]
    filtered_news.sort(key=lambda item: item['date'], reverse=True)

    if not filtered_news:
        st.info("No dated items are available for this view.")
    else:
        current_date = None
        shown = 0
        for item in filtered_news:
            if shown >= 24:
                break
            date_label = item['date']
            if date_label != current_date:
                current_date = date_label
                st.markdown(f"<div class='news-meta' style='margin-top:.55rem'>{html.escape(date_label)}</div>", unsafe_allow_html=True)
            title = html.escape(item['title'])
            publisher = html.escape(item['publisher'])
            jurisdiction = html.escape(item['jurisdiction'])
            topic = html.escape(str(item['topic']))
            url = html.escape(item['url'], quote=True)
            kind = item['kind']
            if kind == 'Regulation':
                card_class, badge_class = 'news-regulation', 'badge-regulation'
            elif kind == 'Financial news':
                card_class, badge_class = 'news-financial', 'badge-financial'
            else:
                card_class, badge_class = 'news-research', 'badge-research'
            st.markdown(f'<div class="news-card {card_class}"><span class="badge {badge_class}">{kind}</span> '
                        f'<span class="badge badge-neutral">{topic}</span> '
                        f'<span class="badge badge-neutral">{jurisdiction}</span><br>'
                        f'<a href="{url}" target="_blank">{title}</a>'
                        f'<div class="news-summary">{publisher} · <a href="{url}" target="_blank">Read original source</a></div></div>', unsafe_allow_html=True)
            shown += 1

elif page == "Regulatory Monitor":
    st.markdown("### Regulatory monitor")
    f1, f2, f3 = st.columns(3)
    jurisdictions = f1.multiselect("Jurisdiction", sorted(developments.jurisdiction.unique()), default=sorted(developments.jurisdiction.unique()))
    assets = f2.multiselect("Asset class", sorted({asset for value in developments.asset_class for asset in value.split(', ')}), default=sorted({asset for value in developments.asset_class for asset in value.split(', ')}))
    risks = f3.multiselect("Risk rating", ["low", "medium", "high", "critical", "unknown"], default=["low", "medium", "high", "critical", "unknown"])
    filtered = developments[developments.jurisdiction.isin(jurisdictions) & developments.asset_class.map(lambda value: bool(set(value.split(', ')) & set(assets))) & developments.risk_rating.isin(risks)]
    st.caption(f"Showing {len(filtered)} of {len(developments)} developments")
    display = filtered[["jurisdiction", "regulator", "asset_class", "lifecycle_stage", "obligation_summary", "risk_rating", "confidence"]].copy()
    display["confidence"] = display["confidence"].map(assessment)
    st.dataframe(display, use_container_width=True, hide_index=True)
    selected = st.selectbox("Inspect evidence", filtered.development_id.tolist() if not filtered.empty else ["No matching records"])
    if selected != "No matching records":
        item = filtered[filtered.development_id == selected].iloc[0]
        st.markdown(f"#### {item.obligation_summary}")
        for chunk_id in item.evidence_chunk_ids:
            evidence = chunks[chunks.chunk_id == chunk_id].iloc[0]
            st.markdown(f'<div class="source-card">{evidence.text}<br><small>{evidence.citation.label} · <a href="{evidence.citation.url}" target="_blank">Open source</a></small></div>', unsafe_allow_html=True)

elif page == "Research Library":
    st.markdown("### Research library")
    publications = research_library(ROOT)
    if not publications:
        st.info("Waiting for the first research collection.")
    topics = st.multiselect("Asset or topic", sorted({pub['topic'] for pub in publications}))
    publishers = st.multiselect("Publisher", sorted({pub['publisher'] for pub in publications}))
    left, right = st.columns([2, 1])
    for index, pub in enumerate(publications):
        if (topics and pub['topic'] not in topics) or (publishers and pub['publisher'] not in publishers):
            continue
        column = left if index % 2 == 0 else right
        with column:
            st.markdown(f'<div class="source-card"><span class="news-date">{html.escape(str(pub["published"]))}</span><br>'
                        f'<a href="{html.escape(pub["url"], quote=True)}" target="_blank">{html.escape(pub["title"])}</a>'
                        f'<div class="news-summary">{html.escape(pub["publisher"])} · {html.escape(pub["kind"])} · {html.escape(pub["topic"])}</div></div>',
                        unsafe_allow_html=True)
            if pub.get('related_announcement'):
                st.link_button("Related official announcement", pub['related_announcement'])

else:
    st.markdown("### Analyst chat")
    st.caption("Searches the repository's financial news, research reports and collected regulatory evidence.")

    publications = research_library(ROOT)
    try:
        financial_news = load_financial_news(ROOT)
    except Exception:
        financial_news = []

    regulatory_chunks = []
    if not chunks.empty:
        regulatory_chunks = chunks.to_dict('records')

    if 'chat_history' not in st.session_state:
        st.session_state.chat_history = []

    for message in st.session_state.chat_history:
        with st.chat_message(message['role']):
            st.markdown(message['content'], unsafe_allow_html=True)

    suggested = st.pills("Search the repository", ["Latest stablecoin news", "CBDC developments", "RWA research", "Licensing and custody"], selection_mode="single")

    question = st.chat_input("Ask an analyst question about the collected news and reports")
    if suggested and not question:
        question = suggested

    if question:
        st.session_state.chat_history.append({'role': 'user', 'content': question})
        with st.chat_message('user'):
            st.markdown(question)

        with st.chat_message('assistant'):
            with st.spinner("Searching news, reports and regulatory evidence..."):
                result = answer_analyst_chat(
                    ROOT,
                    question,
                    st.session_state.chat_history[:-1],
                    news_items=financial_news,
                    research_items=publications,
                    evidence_chunks=regulatory_chunks,
                )
            st.markdown(result['answer'], unsafe_allow_html=True)

            if result['sources']:
                st.markdown("**Sources used**")
                for source in result['sources'][:5]:
                    title = html.escape(str(source.get('title') or 'Untitled source'))
                    url = html.escape(str(source.get('url') or '#'), quote=True)
                    kind = html.escape(str(source.get('kind') or 'Source'))
                    date = html.escape(str(source.get('date') or ''))
                    meta = ' · '.join(value for value in (kind, date) if value)
                    st.markdown(f"- [{title}]({url}) · {meta}", unsafe_allow_html=True)

        st.session_state.chat_history.append({'role': 'assistant', 'content': result['answer']})

st.divider()
st.caption("Signal Desk · File-first MVP · Source-grounded outputs · Real source data")
