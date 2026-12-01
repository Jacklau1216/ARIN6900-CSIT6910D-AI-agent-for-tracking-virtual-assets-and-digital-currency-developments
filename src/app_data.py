"""Real-data adapters for the teammate's original DataFrame interfaces."""

import html
import hashlib
import json
import os
import requests
import sqlite3
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import streamlit as st

from dashboard_data import load_corpus
from live_documents import collection_service
from market_data import market_snapshot
from research_publications import load_publications
from virtual_asset_agent.agent_workflow import analyze_regulatory_text, build_llm, get_agent_settings

DEVELOPMENT_FIELDS = ['development_id', 'document_id', 'jurisdiction', 'regulator', 'asset_class',
                      'lifecycle_stage', 'obligation_summary', 'risk_rating', 'confidence',
                      'review_status', 'evidence_chunk_ids']
CHUNK_FIELDS = ['chunk_id', 'document_id', 'text', 'citation']
VALID_RISK_RATINGS = {'low', 'medium', 'high', 'critical', 'unknown'}


def _normalise_risk(risk_rating):
    if isinstance(risk_rating, str):
        risk = risk_rating.strip().lower()
        if risk in VALID_RISK_RATINGS:
            return risk
    return 'unknown'


def _normalise_confidence(confidence):
    try:
        value = float(confidence)
    except (TypeError, ValueError):
        return None
    value = max(0.0, min(1.0, value))
    return value


def ensure_assessment_store(db_path):
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS regulatory_assessments (
                document_id TEXT PRIMARY KEY,
                title TEXT,
                jurisdiction TEXT,
                asset_class TEXT,
                raw_text TEXT,
                primary_legal_source TEXT,
                risk_rating TEXT NOT NULL DEFAULT 'unknown',
                confidence REAL NOT NULL DEFAULT 0.0,
                review_status TEXT NOT NULL DEFAULT 'agent_reviewed',
                executive_summary TEXT,
                impact_tags TEXT,
                assessed_at TEXT,
                source_citations TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_regulatory_assessments_jurisdiction "
            "ON regulatory_assessments(jurisdiction)"
        )


def load_assessment_map(db_path):
    path = Path(db_path)
    if not path.exists():
        return {}
    try:
        with sqlite3.connect(path) as conn:
            rows = conn.execute(
                'SELECT document_id, risk_rating, confidence, review_status, executive_summary, impact_tags '
                'FROM regulatory_assessments'
            ).fetchall()
    except sqlite3.Error:
        return {}
    return {
        row[0]: {
            'risk_rating': _normalise_risk(row[1]),
            'confidence': _normalise_confidence(row[2]),
            'review_status': row[3] or 'agent_reviewed',
            'executive_summary': row[4] or '',
            'impact_tags': (row[5] or '').split(',') if row[5] else [],
        }
        for row in rows
    }


def upsert_document_assessment(db_path, document_id, title, jurisdiction, asset_class, raw_text,
                              primary_legal_source=None):
    analysis = analyze_regulatory_text(
        raw_text=raw_text or '',
        title=title or '',
        jurisdiction=jurisdiction or 'unknown',
        asset_class=asset_class or 'unknown',
        primary_legal_source=primary_legal_source or raw_text or '',
    )
    risk_rating = _normalise_risk(analysis.get('risk_rating', 'unknown'))
    confidence = _normalise_confidence(analysis.get('confidence', 0.0))
    if confidence is None:
        confidence = 0.0
    impact_tags = analysis.get('impact_tags') or []
    citations = analysis.get('critic_review', {}).get('supporting_evidence') or []
    row = {
        'document_id': document_id,
        'title': title or '',
        'jurisdiction': jurisdiction or 'unknown',
        'asset_class': asset_class or 'unknown',
        'raw_text': (raw_text or '')[:12000],
        'primary_legal_source': (primary_legal_source or raw_text or '')[:12000],
        'risk_rating': risk_rating,
        'confidence': confidence,
        'review_status': 'agent_reviewed',
        'executive_summary': (analysis.get('executive_summary') or '').strip()[:2000],
        'impact_tags': ','.join(str(tag).strip() for tag in impact_tags if str(tag).strip())[:1000],
        'assessed_at': pd.Timestamp.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ'),
        'source_citations': '|'.join(str(item).strip() for item in citations if str(item).strip())[:2000],
    }
    with sqlite3.connect(Path(db_path)) as conn:
        conn.execute(
            """
            INSERT INTO regulatory_assessments (
                document_id, title, jurisdiction, asset_class, raw_text, primary_legal_source,
                risk_rating, confidence, review_status, executive_summary, impact_tags,
                assessed_at, source_citations
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(document_id)
            DO UPDATE SET
                title=excluded.title,
                jurisdiction=excluded.jurisdiction,
                asset_class=excluded.asset_class,
                raw_text=excluded.raw_text,
                primary_legal_source=excluded.primary_legal_source,
                risk_rating=excluded.risk_rating,
                confidence=excluded.confidence,
                review_status=excluded.review_status,
                executive_summary=excluded.executive_summary,
                impact_tags=excluded.impact_tags,
                assessed_at=excluded.assessed_at,
                source_citations=excluded.source_citations
            """,
            (
                row['document_id'], row['title'], row['jurisdiction'], row['asset_class'], row['raw_text'],
                row['primary_legal_source'], row['risk_rating'], row['confidence'], row['review_status'],
                row['executive_summary'], row['impact_tags'], row['assessed_at'], row['source_citations'],
            ),
        )
    return row


def refresh_document_assessments(root, data):
    db_path = Path(root) / 'data/ingestion/regulatory_assessments.sqlite'
    ensure_assessment_store(db_path)
    existing = load_assessment_map(db_path)
    by_document = {}
    for chunk in data.get('chunks', []):
        citation = chunk.get('citation') or {}
        doc_id = citation.get('document_id') or chunk.get('document_id')
        if not doc_id:
            continue
        by_document.setdefault(doc_id, []).append((chunk.get('text') or '').strip())
    for doc in data.get('documents', []):
        if doc.get('state') != 'ready':
            continue
        doc_id = doc.get('document_id')
        current = existing.get(doc_id) or {}
        risk_rating = current.get('risk_rating')
        confidence = current.get('confidence')
        if risk_rating not in (None, 'unknown') and confidence is not None:
            continue
        raw_text = '\n'.join(text for text in by_document.get(doc_id, []) if text)
        if not raw_text.strip():
            continue
        upsert_document_assessment(
            db_path=db_path,
            document_id=doc_id,
            title=doc.get('title') or '',
            jurisdiction=doc.get('jurisdiction') or 'unknown',
            asset_class=', '.join(doc.get('asset_classes') or []) or 'unknown',
            raw_text=raw_text,
            primary_legal_source=raw_text,
        )
    return load_assessment_map(db_path)


def research_chunks(publications):
    rows = []
    for pub in publications:
        for chunk in pub['chunks']:
            page = chunk['page_start']
            location = f'p. {page}' if page else ('Curated source note' if pub.get('format') == 'source_note' else 'Article text')
            url = f"{pub['url']}#page={page}" if page else pub['url']
            label = f"{pub['publisher']} · {pub['kind']} · {pub['title']} · {pub['published']} · {location}"
            rows.append(dict(chunk_id=chunk['chunk_id'], document_id=pub['url'],
                             text=html.escape(chunk['text']), citation=SimpleNamespace(
                                 label=html.escape(label), url=html.escape(url, quote=True))))
    return pd.DataFrame(rows, columns=CHUNK_FIELDS)


@st.cache_data(ttl=60, show_spinner=False)
def research_library(root):
    return load_publications(Path(root))


def regulatory_frames(data, assessments=None):
    """A publication preview is not an inferred obligation or reviewed finding."""
    chunks, developments = [], []
    by_document = {}
    assessments = assessments or {}
    for chunk in data['chunks']:
        citation = chunk['citation']
        doc_id = citation['document_id']
        by_document.setdefault(doc_id, []).append(chunk['chunk_id'])
        location = f"p. {chunk['page_start']}" if chunk['page_start'] else 'HTML body'
        label = f"{citation['source_name']} | {citation['title']} | {location} | {chunk['chunk_id']}"
        chunks.append(dict(chunk_id=chunk['chunk_id'], document_id=doc_id,
                           text=html.escape(chunk['text']),
                           citation=SimpleNamespace(label=html.escape(label),
                                                    url=html.escape(citation['source_url'], quote=True))))
    for doc in data['documents']:
        if doc['state'] != 'ready':
            continue
        assessment = assessments.get(doc['document_id']) or {}
        risk_rating = _normalise_risk(assessment.get('risk_rating', 'unknown'))
        confidence = _normalise_confidence(assessment.get('confidence'))
        review_status = assessment.get('review_status', 'agent_reviewed' if assessment else 'not_reviewed')
        if not assessment:
            risk_rating = 'unknown'
            confidence = None
            review_status = 'not_reviewed'
        developments.append(dict(development_id=doc['document_id'] + ':publication',
            document_id=doc['document_id'], jurisdiction=doc['jurisdiction'], regulator=doc['regulator'],
            asset_class=', '.join(doc['asset_classes']) or 'unknown',
            lifecycle_stage=doc['lifecycle_stage'] or 'unknown',
            obligation_summary=html.escape('Publication: ' + (doc['title'] or 'Untitled')),
            risk_rating=risk_rating, confidence=confidence, review_status=review_status,
            evidence_chunk_ids=by_document.get(doc['document_id'], [])))
    return (pd.DataFrame(data['documents']), pd.DataFrame(developments, columns=DEVELOPMENT_FIELDS),
            pd.DataFrame(chunks, columns=CHUNK_FIELDS))


def market_frame(snapshots):
    """Keep the original three-card interface, with explicit real instruments and units."""
    rows = []
    specifications = [
        ('coingecko_bitcoin', 'BTC', 'cryptocurrency', 'market_cap', 'USD'),
        ('defillama_stablecoins', 'USDC', 'stablecoin', 'circulating_amount', 'USD at peg'),
        ('defillama_rwa', None, 'rwa', 'protocol_tvl', 'USD')]
    for source_id, instrument, asset_class, metric, unit in specifications:
        snapshot = next((s for s in snapshots if s['source_id'] == source_id), {})
        matches = [r for r in snapshot.get('rows', []) if r['metric'] == metric
                   and (instrument is None or r['instrument'] == instrument)]
        match = max(matches, key=lambda r: r['value']) if matches else {}
        rows.append(dict(instrument=html.escape(match.get('instrument', instrument or 'RWA protocol unavailable')),
            asset_class=asset_class, metric=metric, value=match.get('value', float('nan')),
            currency=unit, observed_at=match.get('observed_at'), collected_at=match.get('collected_at'),
            source_url=match.get('source_url', snapshot.get('source_url')),
            provider=match.get('provider', snapshot.get('provider')),
            data_quality=snapshot.get('status', 'unavailable'),
            content_sha256=match.get('content_sha256'), raw_path=match.get('raw_path'),
            json_pointer=match.get('json_pointer')))
    return pd.DataFrame(rows)


def assessment(value):
    return 'Not assessed' if pd.isna(value) else f'{value:.0%}'


@st.cache_data(ttl=60, show_spinner=False)
def load_frames(root):
    root = Path(root)
    issues = []
    data = {'documents': [], 'chunks': []}
    path = root / 'data/ingestion/hkma.sqlite'
    try:
        if path.exists():
            data = load_corpus(path)
        else:
            issues.append('Waiting for the first real regulatory collection.')
    except (ValueError, OSError, sqlite3.Error) as exc:
        issues.append(f'Regulatory data unavailable: {exc}')
    regional = root / 'data/ingestion/regional.sqlite'
    if regional.exists():
        try:
            extra = load_corpus(regional)
            data['documents'].extend(extra['documents'])
            data['chunks'].extend(extra['chunks'])
        except (ValueError, OSError, sqlite3.Error) as exc:
            issues.append(f'Regional data unavailable: {exc}')
    assessment_map = refresh_document_assessments(root, data)
    try:
        snapshots = market_snapshot(root)
    except (ValueError, OSError) as exc:
        snapshots = []
        issues.append(f'Market data unavailable: {exc}')
    for snapshot in snapshots:
        if snapshot['status'] != 'available':
            issues.append(f"{snapshot['source_id']}: {snapshot['status']}. {snapshot.get('error') or ''}")
    documents, developments, chunks = regulatory_frames(data, assessment_map)
    return documents, developments, chunks, market_frame(snapshots), issues


def load_app_data(root):
    # Retain the existing background collection without adding UI controls.
    collection_service(str(root))
    return load_frames(str(root))


def ingest_financial_news_rss(db_path, rss_url):
    """Ingest financial news from an RSS feed and store in SQLite database."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS financial_news (
                id TEXT PRIMARY KEY,
                title TEXT,
                link TEXT,
                published TEXT,
                content TEXT,
                source TEXT
            )
            """
        )
    response = requests.get(rss_url)
    response.raise_for_status()
    root = ET.fromstring(response.content)
    items = []
    for item in root.findall('.//item'):
        guid = item.find('guid').text
        title = item.find('title').text
        link = item.find('link').text
        pub_date = item.find('pubDate').text
        description = item.find('description').text
        source = item.find('source').text if item.find('source') is not None else ''
        items.append({
            'id': guid,
            'title': title,
            'link': link,
            'published': pub_date,
            'content': description,
            'source': source,
        })
    with sqlite3.connect(path) as conn:
        for item in items:
            conn.execute(
                """
                INSERT OR REPLACE INTO financial_news (id, title, link, published, content, source)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (item['id'], item['title'], item['link'], item['published'], item['content'], item['source']),
            )


def fetch_financial_news(db_path):
    with sqlite3.connect(Path(db_path)) as conn:
        rows = conn.execute('SELECT title, link, published, content, source FROM financial_news ORDER BY published DESC').fetchall()
    return [
        {
            'title': row[0],
            'link': row[1],
            'published': row[2],
            'content': row[3],
            'source': row[4],
        }
        for row in rows
    ]


def daily_ai_brief(db_path, news_items):
    """Generate a daily AI brief from the latest financial news."""
    if not news_items:
        return ''
    latest_news = news_items[:5]  # Get top 5 latest news items
    brief = 'Daily AI Brief:\n\n'
    for item in latest_news:
        brief += f"- {item['title']} ({item['source']})\n  {item['link']}\n"
    return brief


def schedule_daily_brief(db_path, rss_url):
    """Schedule the daily AI brief generation and ingestion."""
    ingest_financial_news_rss(db_path, rss_url)
    news_items = fetch_financial_news(db_path)
    brief = daily_ai_brief(db_path, news_items)
    if brief:
        timestamp = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(Path(db_path)) as conn:
            conn.execute(
                """
                INSERT INTO regulatory_assessments (document_id, title, jurisdiction, asset_class, raw_text,
                primary_legal_source, risk_rating, confidence, review_status, executive_summary, impact_tags,
                assessed_at, source_citations)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(document_id) DO UPDATE SET
                title=excluded.title,
                jurisdiction=excluded.jurisdiction,
                asset_class=excluded.asset_class,
                raw_text=excluded.raw_text,
                primary_legal_source=excluded.primary_legal_source,
                risk_rating=excluded.risk_rating,
                confidence=excluded.confidence,
                review_status=excluded.review_status,
                executive_summary=excluded.executive_summary,
                impact_tags=excluded.impact_tags,
                assessed_at=excluded.assessed_at,
                source_citations=excluded.source_citations
                """,
                (
                    'daily_ai_brief',  # document_id
                    'Daily AI Brief',  # title
                    '',  # jurisdiction
                    '',  # asset_class
                    brief,  # raw_text
                    '',  # primary_legal_source
                    'unknown',  # risk_rating
                    0.0,  # confidence
                    'agent_reviewed',  # review_status
                    '',  # executive_summary
                    '',  # impact_tags
                    timestamp,  # assessed_at
                    '',  # source_citations
                ),
            )


def ensure_daily_brief_store(db_path):
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS analyst_daily_briefs (
                brief_date TEXT PRIMARY KEY,
                summary TEXT NOT NULL,
                evidence_hash TEXT NOT NULL,
                model_name TEXT NOT NULL,
                generated_at TEXT NOT NULL,
                status TEXT NOT NULL
            )
        """)


def get_daily_brief(db_path, brief_date, evidence_hash):
    ensure_daily_brief_store(db_path)
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT summary, evidence_hash, model_name, generated_at, status "
            "FROM analyst_daily_briefs WHERE brief_date = ?",
            (brief_date,),
        ).fetchone()
    if row and row[1] == evidence_hash:
        return {'summary': row[0], 'model_name': row[2], 'generated_at': row[3], 'status': row[4]}
    return None


def get_previous_daily_brief(db_path, before_date):
    ensure_daily_brief_store(db_path)
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT brief_date, summary, evidence_hash, model_name, generated_at, status "
            "FROM analyst_daily_briefs WHERE brief_date < ? ORDER BY brief_date DESC LIMIT 1",
            (before_date,),
        ).fetchone()
    if not row:
        return None
    return {
        'brief_date': row[0], 'summary': row[1], 'evidence_hash': row[2],
        'model_name': row[3], 'generated_at': row[4], 'status': row[5],
    }


def save_daily_brief(db_path, brief_date, summary, evidence_hash, model_name, status):
    ensure_daily_brief_store(db_path)
    generated_at = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            INSERT INTO analyst_daily_briefs
                (brief_date, summary, evidence_hash, model_name, generated_at, status)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(brief_date) DO UPDATE SET
                summary=excluded.summary,
                evidence_hash=excluded.evidence_hash,
                model_name=excluded.model_name,
                generated_at=excluded.generated_at,
                status=excluded.status
        """, (brief_date, summary, evidence_hash, model_name, generated_at, status))
    return {'summary': summary, 'model_name': model_name, 'generated_at': generated_at, 'status': status}


def generate_daily_brief(root, news, period_label=None):
    root = Path(root)
    db_path = root / 'data/ingestion/analyst_daily_briefs.sqlite'
    brief_date = datetime.now(timezone.utc).strftime('%Y-%m-%d')
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime('%Y-%m-%d')

    dated_news = sorted(
        [item for item in news if item.get('date') and str(item.get('date')).strip().lower()
         not in {'nan', 'nat', 'none', 'null', 'unknown', 'undated'}],
        key=lambda item: str(item.get('date') or ''), reverse=True,
    )
    today_items = [item for item in dated_news if str(item.get('date')) == brief_date]
    fallback_items = [item for item in dated_news if str(item.get('date')) == yesterday]

    evidence_items = today_items or fallback_items
    fallback_status = 'yesterday-fallback' if not today_items and fallback_items else 'no-news'

    evidence = [
        {'date': item.get('date'), 'title': item.get('title'), 'publisher': item.get('publisher'),
         'jurisdiction': item.get('jurisdiction'), 'topic': item.get('topic'), 'kind': item.get('kind'),
         'url': item.get('url')}
        for item in evidence_items[:8]
    ]
    evidence_hash = hashlib.sha256(json.dumps(evidence, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
    cached = get_daily_brief(db_path, brief_date, evidence_hash)
    if cached:
        return cached

    if not evidence:
        summary = ("Nothing special was collected for today in the tracked virtual-asset and digital-currency sources. "
                   "No new dated developments are available for this daily briefing.")
        return save_daily_brief(db_path, brief_date, summary, evidence_hash,
                                'repository fallback', 'no-news')

    source_date = brief_date if today_items else yesterday
    prompt = (
        "You are a financial journalist and virtual-asset analyst. Write exactly one professional paragraph of no more than "
        "100 words. Cover only developments dated " + source_date + ". Summarize today's most important news; "
        "Do not recap every item or use "
        "historical 30-day context. Use only the evidence below, do not invent facts, and cite a referenced item with its "
        "Markdown source link: [Source title](URL). "
        + ("This is a yesterday-fallback daily brief because no evidence is dated today. " if fallback_status == 'yesterday-fallback' else '')
        + "\n\nEvidence:\n" + json.dumps(evidence, ensure_ascii=False, indent=2)
    )

    model_name = 'deterministic fallback'
    status = fallback_status
    try:
        llm = build_llm()
        if llm is not None:
            response = llm.invoke(prompt)
            summary = getattr(response, 'content', str(response)).strip()
            if summary:
                settings = get_agent_settings()
                model_name = (settings.get('openai_model') if settings.get('provider') == 'openai_compatible'
                              else settings.get('ollama_model', 'ollama'))
                status = 'ai-generated-' + fallback_status if fallback_status == 'yesterday-fallback' else 'ai-generated'
            else:
                summary = 'Nothing special was collected for today. No AI summary was generated from the available evidence.'
        else:
            raise RuntimeError('AI provider is disabled')
    except Exception as exc:
        error_name = exc.__class__.__name__
        model_name = f'deterministic fallback ({error_name})'
        status = f'ai-error-{fallback_status}' if fallback_status == 'yesterday-fallback' else 'ai-error'
        lead = evidence[0]
        title = str(lead.get('title') or 'Yesterday’s development')
        publisher = str(lead.get('publisher') or 'Source')
        url = str(lead.get('url') or '')
        linked_title = f"[{title}]({url})" if url else title
        if fallback_status == 'yesterday-fallback':
            summary = f"No new developments were dated today; the latest collected item is {linked_title}, reported by {publisher}."
        else:
            summary = f"The main development today is {linked_title}, reported by {publisher}."

    return save_daily_brief(db_path, brief_date, summary, evidence_hash, model_name, status)


def search_repository_database(root, query, news_items=None, research_items=None, evidence_chunks=None, limit=8):
    """Search collected news, reports and regulatory passages using a local lexical tool."""
    import re
    terms = [term for term in re.findall(r'[\w-]+', str(query).casefold()) if len(term) >= 2]
    if not terms:
        return []

    records = []
    for item in news_items or []:
        text = ' '.join(str(item.get(field, '')) for field in ('title', 'publisher', 'topic', 'jurisdiction'))
        records.append({'kind': 'Financial news', 'title': item.get('title'), 'source': item.get('publisher'),
                        'date': item.get('date'), 'url': item.get('url'), 'text': text,
                        'publisher': item.get('publisher')})
    for item in research_items or []:
        text = ' '.join(str(item.get(field, '')) for field in ('title', 'publisher', 'topic', 'kind', 'note'))
        records.append({'kind': 'Research report', 'title': item.get('title'), 'source': item.get('publisher'),
                        'date': item.get('published'), 'url': item.get('url'), 'text': text,
                        'publisher': item.get('publisher')})
    for chunk in evidence_chunks or []:
        citation = getattr(chunk, 'citation', None)
        if citation is None and isinstance(chunk, dict):
            citation = chunk.get('citation')
        if isinstance(citation, dict):
            title = citation.get('title', 'Regulatory evidence')
            source = citation.get('source_name', 'Official source')
            url = citation.get('source_url', '')
            text = chunk.get('text', '') if isinstance(chunk, dict) else getattr(chunk, 'text', '')
        else:
            title = getattr(citation, 'label', 'Regulatory evidence')
            source = getattr(citation, 'label', 'Official source')
            url = getattr(citation, 'url', '')
            text = chunk.get('text', '') if isinstance(chunk, dict) else getattr(chunk, 'text', '')
        records.append({'kind': 'Regulatory evidence', 'title': title, 'source': source,
                        'date': '', 'url': url, 'text': str(text)[:2400], 'publisher': source})

    db_path = Path(root) / 'data/ingestion/financial_news.sqlite'
    if db_path.exists():
        try:
            with sqlite3.connect(db_path) as conn:
                rows = conn.execute("""
                    SELECT url, title, publisher, jurisdiction, topic, published, kind
                    FROM financial_news_search
                    ORDER BY published DESC
                    LIMIT 200
                """).fetchall()
            for url, title, publisher, jurisdiction, topic, published, kind in rows:
                records.append({'kind': kind or 'Financial news', 'title': title, 'source': publisher,
                                'date': published, 'url': url,
                                'text': ' '.join(str(value or '') for value in (title, publisher, jurisdiction, topic)),
                                'publisher': publisher})
        except sqlite3.Error:
            pass

    ranked = []
    for record in records:
        haystack = str(record.get('text', '')).casefold()
        matched = sorted({term for term in terms if term in haystack})
        if matched:
            ranked.append((len(matched), record))
    ranked.sort(key=lambda pair: (-pair[0], str(pair[1].get('date') or '')))
    return [record for _, record in ranked[:limit]]


def answer_analyst_chat(root, question, history, news_items=None, research_items=None, evidence_chunks=None):
    """Answer a question with a repository search tool and an optional configured chat model."""
    search_results = search_repository_database(root, question, news_items=news_items,
                                                research_items=research_items,
                                                evidence_chunks=evidence_chunks, limit=8)
    if not search_results:
        return {'answer': 'I found no matching records in the collected news, reports or regulatory evidence. Try a specific company, jurisdiction, stablecoin, CBDC, custody or licensing term.',
                'sources': [], 'mode': 'local'}

    source_lines = []
    for index, record in enumerate(search_results, start=1):
        title = str(record.get('title') or 'Untitled source')
        source = str(record.get('source') or record.get('publisher') or 'Source')
        date = str(record.get('date') or '')
        url = str(record.get('url') or '')
        source_lines.append(f"[{index}] kind={record.get('kind')} title={title} publisher={source} date={date} url={url}\ntext={str(record.get('text', ''))[:1800]}")

    conversation = []
    for message in (history or [])[-8:]:
        role = 'Analyst' if message.get('role') == 'user' else 'Assistant'
        conversation.append(f"{role}: {str(message.get('content', ''))[:1200]}")

    prompt = (
        "You are an institutional digital-assets and virtual-assets analyst. Answer using only the retrieved repository evidence. "
        "Be concise and analytical. Distinguish financial news, research reports and binding or proposed regulation. "
        "Do not invent facts or infer obligations. Cite claims inline using Markdown links: [Source title](URL). "
        "If evidence is insufficient, say so. Use conversation history for context.\n\n"
        + ("Conversation:\n" + '\n'.join(conversation) + '\n\n' if conversation else '')
        + "Question: " + str(question) + '\n\nRetrieved evidence:\n' + '\n\n'.join(source_lines)
    )

    try:
        llm = build_llm()
        if llm is None:
            raise RuntimeError('AI provider is disabled')
        response = llm.invoke(prompt)
        answer = getattr(response, 'content', str(response)).strip()
        if not answer:
            raise RuntimeError('AI provider returned an empty answer')
        mode = 'ai'
    except Exception:
        paragraphs = []
        for record in search_results[:4]:
            title = str(record.get('title') or 'Untitled source')
            source = str(record.get('source') or record.get('publisher') or 'Source')
            url = str(record.get('url') or '')
            linked = f"[{title}]({url})" if url else title
            paragraphs.append(f"{linked} — {source}")
        answer = ("The closest repository evidence is: " + '; '.join(paragraphs)
                  + ". The configured AI provider is unavailable, so this response summarizes retrieved records rather than generating proprietary analysis.")
        mode = 'fallback'

    sources = [record for record in search_results if record.get('url')]
    return {'answer': answer, 'sources': sources[:8], 'mode': mode}


def load_financial_news(root):
    root = Path(root)
    config_path = root / 'config/financial_news_sources.json'
    if not config_path.exists():
        return []
    try:
        sources = json.loads(config_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return []

    items = []
    for source in sources:
        if not source.get('enabled', True):
            continue
        try:
            session = requests.Session()
            session.trust_env = bool(source.get('trust_env', False))
            response = session.get(source['url'], timeout=12,
                                   headers={'User-Agent': 'VirtualAssetResearch/0.1'})
            response.raise_for_status()
            rss = ET.fromstring(response.content)
            for entry in rss.findall('.//item')[:source.get('max_items', 12)]:
                title = entry.findtext('title', default='').strip()
                link = entry.findtext('link', default='').strip()
                pub_date = entry.findtext('{http://purl.org/dc/elements/1.1/}date') or entry.findtext('pubDate') or ''
                date = ''
                for fmt in ('%a, %d %b %Y %H:%M:%S %z', '%Y-%m-%dT%H:%M:%SZ', '%Y-%m-%d'):
                    try:
                        date = datetime.strptime(pub_date.strip(), fmt).strftime('%Y-%m-%d')
                        break
                    except (TypeError, ValueError):
                        continue
                if title and link and date:
                    items.append({'date': date, 'title': title,
                                  'publisher': source.get('publisher', 'Financial news'),
                                  'jurisdiction': source.get('jurisdiction', 'International'),
                                  'topic': source.get('topic', 'Digital assets'),
                                  'kind': 'Financial news', 'url': link})
        except Exception:
            continue
    if items:
        db_path = root / 'data/ingestion/financial_news.sqlite'
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS financial_news_search (
                    url TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    publisher TEXT,
                    jurisdiction TEXT,
                    topic TEXT,
                    published TEXT,
                    kind TEXT,
                    collected_at TEXT
                )
            """)
            collected_at = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            for item in items:
                conn.execute("""
                    INSERT INTO financial_news_search
                        (url, title, publisher, jurisdiction, topic, published, kind, collected_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(url) DO UPDATE SET
                        title=excluded.title,
                        publisher=excluded.publisher,
                        jurisdiction=excluded.jurisdiction,
                        topic=excluded.topic,
                        published=excluded.published,
                        kind=excluded.kind,
                        collected_at=excluded.collected_at
                """, (item['url'], item['title'], item['publisher'], item['jurisdiction'],
                      item['topic'], item['date'], item['kind'], collected_at))
    return items
