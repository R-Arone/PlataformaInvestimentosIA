"""Bounded issuer document retrieval and citation spans for checklist research."""
import base64
import binascii
import hashlib
import io
import re
from urllib.parse import urldefrag, urlsplit

from aporte_brasil.ai import ddgs_search
from aporte_brasil.company import public_reports
from aporte_brasil.market import market_brief
from aporte_brasil.portfolio.sector_analysis import fold

LOCAL_EVIDENCE = re.compile(r'/api/issuer/evidence/[1-9]\d{0,15}/[a-f0-9]{64}')
CVM_HOSTS = {'www.rad.cvm.gov.br', 'rad.cvm.gov.br', 'www.cvm.gov.br', 'cvm.gov.br', 'dados.cvm.gov.br'}
GOVERNANCE = {'good_management', 'state_controlled', 'single_client_concentration', 'corruption_history'}
REPORTS = {'innovation', 'leadership', 'obsolete_sector'}


def validate_input(app, document):
    if isinstance(document, dict) and set(document) == {'url'}:
        value = document['url']
        url = market_brief.safe_url(value.strip()) if isinstance(value, str) and len(value) <= 2048 else ''
        if not url:
            raise ValueError('Informe um link público HTTP ou HTTPS do documento.')
        return {'url': url}
    if isinstance(document, dict) and set(document) == {'filename', 'pdf'}:
        name = app.text_value(document['filename'], 180, True)
        encoded = document['pdf']
        if not name.lower().endswith('.pdf') or not isinstance(encoded, str) or len(encoded) > 4*((ddgs_search.MAX_PDF_BYTES+2)//3):
            raise ValueError('Selecione um PDF de até 5 MB.')
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError('Anexo PDF inválido.') from None
        if len(raw) > ddgs_search.MAX_PDF_BYTES or not raw.startswith(b'%PDF-'):
            raise ValueError('Selecione um arquivo PDF válido de até 5 MB.')
        return {'filename': name, 'pdf': raw}
    raise ValueError('Informe um link ou anexe um PDF.')


def pdf_pages(raw):
    try:
        from pypdf import PdfReader
    except ImportError:
        raise ValueError('Leitura de PDF indisponível. Instale as dependências do projeto.') from None
    try:
        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted or len(reader.pages) > 120:
            raise ValueError('Use um PDF sem senha de até 120 páginas.')
        return [(i, page.extract_text() or '') for i, page in enumerate(reader.pages, 1)]
    except ValueError:
        raise
    except Exception:
        raise ValueError('O PDF não pôde ser lido.') from None


def readings(app, asset_id, document, terms, title='', limit=5):
    if 'pdf' in document:
        raw, url, title = document['pdf'], '', document['filename']
    else:
        raw, url = ddgs_search.fetch_document(document['url'])
        title = title or urlsplit(url).hostname or 'Página enviada'
    pages = pdf_pages(raw) if isinstance(raw, bytes) else [(None, raw)]
    needles = set(re.findall(r'\w{4,}', fold(' '.join(terms))))
    ranked = []
    for page, body in pages:
        body = ' '.join(body.split())[:50_000]
        for start in range(0, len(body), 2650):
            passage = body[start:start+3000]
            words = set(re.findall(r'\w{4,}', fold(passage)))
            ranked.append((len(words & needles), page, passage))
    if not ranked:
        raise ValueError('Documento sem texto pesquisável. Use uma versão do PDF com texto selecionável.')
    ranked.sort(key=lambda row: row[0], reverse=True)
    if ranked[0][0]:
        ranked = [row for row in ranked if row[0]]
    out = []
    for _, page, passage in ranked[:limit]:
        link = (urldefrag(url)[0] + f'#page={page}') if url and page else url
        if not url:
            key = hashlib.sha256(f'{title}\n{page}\n{passage}'.encode()).hexdigest()
            link = f'/api/issuer/evidence/{asset_id}/{key}'
        out.append(dict(id=len(out)+1,title=title[:260]+(f' · p. {page}' if page else ''),url=link,
                        content=passage,kind='page_read',retrieved_at=app.now()))
    return out


def official_links(app, asset, keys):
    groups = []
    if keys & GOVERNANCE:
        groups.append({'carta anual de governanca corporativa', 'estatuto social', 'acordo de acionistas'})
    if keys & REPORTS:
        groups.append({'relatorio de sustentabilidade'})
    if 'dividend_payments' in keys:
        groups.append({'politica de dividendos'})
    if not groups or asset['asset_type'] != 'stock' or not asset.get('verified'):
        return []
    categories = set().union(*groups)
    profile = asset.get('snapshots', {}).get('issuer_profile', {}).get('data', {})
    profile_cnpj = public_reports.digits(profile.get('cnpj'))
    cnpj = public_reports.company_identity(app, asset)
    if len(profile_cnpj) == 14 and cnpj != profile_cnpj:
        raise ValueError('CNPJ do perfil difere da identidade confirmada na B3.')
    day = app.today()
    found = {}
    archive_error = None
    for year in (day.year, day.year-1):
        filename = f'ipe_cia_aberta_{year}'
        url = public_reports.CVM+f'CIA_ABERTA/DOC/IPE/DADOS/{filename}.zip'
        try:
            rows = public_reports.tables(url,day,{'ipe':filename+'.csv'},cnpj).get('ipe', [])
        except ValueError as exc:
            archive_error = exc
            continue
        for row in rows:
            category = row.get('Categoria') or ''
            normalized = fold(category)
            if normalized not in categories:
                continue
            link = market_brief.safe_url(row.get('Link_Download') or '')
            if not link or urlsplit(link).hostname not in CVM_HOSTS:
                continue
            delivered = (row.get('Data_Entrega') or '')[:10]
            version = row.get('Versao') or ''
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',delivered) or delivered > day.isoformat():
                continue
            rank = (delivered, int(version) if version.isdecimal() else 0)
            if normalized not in found or rank > found[normalized][0]:
                found[normalized] = (rank, link, f'CVM · {category} · {delivered}')
        if all(group & found.keys() for group in groups):
            break
    if not found and archive_error:
        raise archive_error
    newest = sorted(found.items(), key=lambda item: item[1][0], reverse=True)
    selected = [next(category for category, _ in newest if category in group)
                for group in groups if group & found.keys()]
    selected.extend(category for category, _ in newest if category not in selected)
    return [found[category][1:] for category in selected[:3]]
