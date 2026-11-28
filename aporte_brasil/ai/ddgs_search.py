"""Search DuckDuckGo and read bounded, public HTML sources for web research."""
from html.parser import HTMLParser
import http.client
from importlib.util import find_spec
import ipaddress
import socket
import ssl
from urllib.parse import urljoin, urlsplit, urlunsplit


INSTALL_COMMAND = r'.\.venv\Scripts\python.exe -m pip install "ddgs>=9.10,<10"'
MAX_PAGE_BYTES = 1_000_000
MAX_PDF_BYTES = 5_000_000


def available():
    return find_spec('ddgs') is not None


def search(query):
    try:
        from ddgs import DDGS
        from ddgs.exceptions import DDGSException
    except ImportError:
        raise ValueError(f'DDGS indisponível neste Python. No projeto Windows, use {INSTALL_COMMAND}.') from None
    try:
        results = DDGS(timeout=8).text(query[:1800], region='br-pt', max_results=4, backend='duckduckgo')
    except (DDGSException, OSError):
        raise ValueError('O DuckDuckGo não retornou resultados. A busca pode estar indisponível ou limitada; tente outra consulta ou tente mais tarde.') from None
    return [{'url': row.get('href'), 'title': row.get('title'), 'content': row.get('body')}
            for row in results[:4] if isinstance(row, dict)]


class PageText(HTMLParser):
    SKIP = {'head', 'script', 'style', 'template', 'nav', 'footer', 'noscript'}
    BLOCK = {'article', 'br', 'div', 'h1', 'h2', 'h3', 'li', 'main', 'p', 'section', 'td', 'th', 'tr'}

    def __init__(self):
        super().__init__()
        self.ignored = []
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.ignored.append(tag)
        elif not self.ignored and tag in self.BLOCK:
            self.parts.append(' ')

    def handle_endtag(self, tag):
        if self.ignored and tag == self.ignored[-1]:
            self.ignored.pop()
        elif not self.ignored and tag in self.BLOCK:
            self.parts.append(' ')

    def handle_data(self, data):
        if not self.ignored:
            self.parts.append(data)


def public_address(host, port):
    for family, kind, protocol, _, address in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(address[0])
        ip = getattr(ip, 'ipv4_mapped', None) or ip
        if ip.is_global and not ip.is_multicast and not ip.is_reserved and not getattr(ip, 'is_site_local', False):
            return family, kind, protocol, address
    raise ValueError('A página não aponta para um endereço público.')


def read_response(url, *, document=False):
    if len(url) > 4000 or '\\' in url or any(ch.isspace() or ord(ch) < 32 for ch in url):
        raise ValueError('Endereço inválido para leitura.')
    parts = urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username is not None or parts.password is not None:
        raise ValueError('Endereço inválido para leitura.')
    port = 443 if parts.scheme == 'https' else 80
    if parts.port not in (None, port):
        raise ValueError('Porta inválida para leitura de página pública.')

    host = parts.hostname.encode('idna').decode('ascii')
    family, kind, protocol, address = public_address(host, port)
    target = urlunsplit(('', '', parts.path or '/', parts.query, ''))
    # Pin the validated address for this request and keep the original host for TLS and HTTP.
    with socket.socket(family, kind, protocol) as peer:
        peer.settimeout(6)
        peer.connect(address)
        if parts.scheme == 'https':
            context = ssl.create_default_context()
            connection = http.client.HTTPSConnection(host, timeout=6, context=context)
            connection.sock = context.wrap_socket(peer, server_hostname=host)
        else:
            connection = http.client.HTTPConnection(host, timeout=6)
            connection.sock = peer
        try:
            accept = 'text/html, text/plain, application/pdf' if document else 'text/html, text/plain'
            connection.request('GET', target, headers={'Accept': accept, 'User-Agent': 'AporteBrasil/12'})
            with connection.getresponse() as response:
                if response.status in (301, 302, 303, 307, 308) and response.getheader('Location'):
                    return '', urljoin(url, response.getheader('Location'))
                if response.status != 200:
                    raise ValueError(f'A página respondeu com HTTP {response.status}.')
                content_type = response.headers.get_content_type()
                if document and content_type in ('application/pdf', 'application/octet-stream', 'application/download', 'application/x-pdf'):
                    raw = response.read(MAX_PDF_BYTES + 1)
                    if len(raw) > MAX_PDF_BYTES or not raw.startswith(b'%PDF-'):
                        raise ValueError('Use um PDF de até 5 MB, com conteúdo PDF válido.')
                    return raw, ''
                if not response.getheader('Content-Type') or content_type not in ('text/html', 'application/xhtml+xml', 'text/plain'):
                    raise ValueError('A leitura direta aceita páginas HTML e texto.')
                raw = response.read(MAX_PAGE_BYTES + 1)
                if len(raw) > MAX_PAGE_BYTES:
                    raise ValueError('A página excedeu o tamanho máximo de leitura.')
                text = raw.decode(response.headers.get_content_charset() or 'utf-8', errors='replace')
        finally:
            connection.close()

    if content_type != 'text/plain':
        parser = PageText()
        parser.feed(text)
        parser.close()
        text = ''.join(parser.parts)
    text = ' '.join(text.split())[:60_000 if document else 6000]
    if not text:
        raise ValueError('A página retornou sem texto.')
    return text, ''


def fetch(url):
    return fetch_document(url, document=False)[0]


def fetch_document(url, *, document=True):
    try:
        for _ in range(3):
            text, redirect = read_response(url, document=True) if document else read_response(url)
            if not redirect:
                return text, url
            url = redirect
    except (OSError, http.client.HTTPException, LookupError, UnicodeError):
        raise ValueError('Não foi possível ler a página pública.') from None
    raise ValueError('A página excedeu o limite de redirecionamentos.')
