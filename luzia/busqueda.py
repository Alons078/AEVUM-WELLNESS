from ddgs import DDGS

ABRE = "<contenido_web>"
CIERRA = "</contenido_web>"


def _envolver(texto: str) -> str:
    """Marca el texto como contenido externo para que el modelo no lo confunda con órdenes."""
    # Si una página trae las etiquetas por su cuenta, las quitamos para que no pueda "escapar" del bloque.
    texto = texto.replace(ABRE, "").replace(CIERRA, "")
    return f"{ABRE}\n{texto}\n{CIERRA}"


def buscar_web(consulta: str) -> str:
    """Busca información actual en internet y devuelve los primeros resultados.

    Args:
        consulta: Texto a buscar, por ejemplo "precio dólar hoy".
    """
    try:
        res = DDGS().text(consulta, max_results=5)
    except Exception as e:
        return _envolver(f"Error: {e}")
    if not res:
        return _envolver("Sin resultados.")
    texto = "\n\n".join(f"{r['title']}\n{r['body']}\n{r['href']}" for r in res)
    return _envolver(texto)


import ipaddress, socket, urllib.parse, urllib.request
from html.parser import HTMLParser


class _Texto(HTMLParser):
    def __init__(self):
        super().__init__()
        self.partes, self.saltar = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"):
            self.saltar += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg") and self.saltar:
            self.saltar -= 1

    def handle_data(self, data):
        if not self.saltar and data.strip():
            self.partes.append(data.strip())


def _publica(url):
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ValueError("URL no válida")
    for info in socket.getaddrinfo(p.hostname, None):
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise ValueError("Dirección no pública bloqueada")


class _Redir(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _publica(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def leer_web(url: str) -> str:
    """Descarga una página web y devuelve su texto (sin HTML), hasta 6000 caracteres.

    Args:
        url: Dirección completa, por ejemplo "https://example.com/articulo".
    """
    try:
        _publica(url)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.build_opener(_Redir).open(req, timeout=10) as r:
            if "text" not in r.headers.get("Content-Type", ""):
                return _envolver("Error: la página no es texto.")
            crudo = r.read(500_000).decode(r.headers.get_content_charset() or "utf-8", "replace")
    except Exception as e:
        return _envolver(f"Error: {e}")
    p = _Texto()
    p.feed(crudo)
    return _envolver(" ".join(p.partes)[:6000])
