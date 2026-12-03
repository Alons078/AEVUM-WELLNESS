"""Recados entre perfiles: "avísale a la mamita que voy a llegar" y "que me avise cuando llegue".

- avisar(): entrega el recado ya (a los dispositivos conectados de esa persona, con voz). Si no tiene
  la página abierta, manda una notificación ntfy (si el perfil tiene tema) y lo deja en su historial.
- Si se pide respuesta ("avísame cuando llegues"), queda una orden pendiente en el perfil del destinatario.
  Se incluye en el prompt de TODAS sus conversaciones hasta que se cumpla o pasen 24 horas.
- responder_recado(): cuando se cumple, avisa al que lo pidió y cierra la orden.

Permisos: el admin puede mandar recados a cualquiera; los demás solo al admin.

Opcional (variables de entorno): JARVIS_NTFY_SERVIDOR (por defecto https://ntfy.sh) y JARVIS_URL
(dirección de la página de Héctor, para que tocar la notificación la abra).
"""
import json
import os
import re
import threading
import time
import unicodedata
import urllib.request
import uuid
from collections import deque

import perfiles

ARCHIVO = perfiles.RAIZ / "recados.json"
NTFY = os.environ.get("JARVIS_NTFY_SERVIDOR", "https://ntfy.sh").rstrip("/")
URL_PAGINA = os.environ.get("JARVIS_URL", "")
VIGENCIA = 24 * 3600
MAX_PENDIENTES = 5
MAX_POR_MINUTO = 6
ALIAS = {"tia": ("mamita", "tia"), "alonso": ("alonso",)}
_lock = threading.Lock()
_envios = {}
_entregar = None  # la define servidor.py: (id_perfil, texto) -> cuántos dispositivos lo recibieron


def configurar(entregar):
    global _entregar
    _entregar = entregar


def _sin(s):
    s = unicodedata.normalize("NFD", s or "")
    return "".join(c for c in s if unicodedata.category(c) != "Mn").lower().strip()


def _perfil(nombre):
    n = re.sub(r"^((a|la|el|le)\s+)+", "", _sin(nombre))
    for pid, p in perfiles.PERFILES.items():
        if n in {_sin(pid), _sin(p["nombre"]), *map(_sin, ALIAS.get(pid, ()))}:
            return p
    return None


def _nombres(solo_admin=False):
    return ", ".join(p["nombre"] for p in perfiles.PERFILES.values() if p["admin"] or not solo_admin)


def _cargar():
    try:
        datos = json.loads(ARCHIVO.read_text(encoding="utf-8"))
    except Exception:
        return []
    ahora = time.time()
    return [r for r in datos if r.get("expira", 0) > ahora]


def _guardar(lista):
    ARCHIVO.parent.mkdir(parents=True, exist_ok=True)
    tmp = ARCHIVO.with_suffix(".tmp")
    tmp.write_text(json.dumps(lista, ensure_ascii=False), encoding="utf-8")
    tmp.replace(ARCHIVO)


def _limite(pid):
    q = _envios.setdefault(pid, deque())
    ahora = time.time()
    while q and ahora - q[0] > 60:
        q.popleft()
    if len(q) >= MAX_POR_MINUTO:
        return True
    q.append(ahora)
    return False


def _ntfy(pid, texto, prioridad="high", titulo="Héctor", tags=""):
    tema = perfiles.PERFILES[pid].get("ntfy", "")
    if not tema:
        return False
    cab = {"Title": titulo, "Priority": prioridad}
    if tags:
        cab["Tags"] = tags
    if URL_PAGINA:
        cab["Click"] = URL_PAGINA
    try:
        req = urllib.request.Request(f"{NTFY}/{tema}", data=texto.encode("utf-8"), headers=cab)
        with urllib.request.urlopen(req, timeout=10):
            return True
    except Exception:
        return False


def _entregar_a(destino, texto):
    """Entrega y devuelve una frase para que el modelo sepa qué pasó."""
    if _entregar is None:
        return "Error: el sistema de recados no está activo."
    try:
        n = _entregar(destino["id"], texto)
    except Exception as e:
        return f"Error al entregar: {type(e).__name__}: {e}"
    nom = destino["nombre"]
    if n:
        return (f"Entregado a {nom}: lo recibió en {n} dispositivo{'s' if n != 1 else ''}, "
                "donde se lo dirán en voz alta si tiene el sonido activado.")
    if _ntfy(destino["id"], texto):
        return (f"{nom} no tiene la página abierta ahora; le mandé una notificación al celular y el recado "
                "queda en su historial.")
    return (f"{nom} no tiene la página abierta y no hay notificaciones configuradas: el recado quedó en su "
            "historial y lo verá cuando abra la página.")


def avisar(para: str, mensaje: str, cuando: str = "") -> str:
    """Manda un recado a otra persona de la casa. Se escucha en sus dispositivos conectados.

    Args:
        para: A quién va, por ejemplo "mamita" o "Alonso".
        mensaje: El recado ya redactado, una frase completa dirigida a quien lo recibe, por ejemplo "Alonso le avisa que ya va en camino".
        cuando: Solo si piden que esa persona te avise de vuelta cuando algo pase, lo que debe ocurrir, por ejemplo "llegue a casa". Vacío si no se espera respuesta.
    """
    yo = perfiles.actual()
    destino = _perfil(para)
    if destino is None:
        return f"No conozco a '{para}'. Las personas de la casa son: {_nombres()}."
    if destino["id"] == yo["id"]:
        return "Ese recado sería para ti mismo; no hace falta."
    if not yo["admin"] and not destino["admin"]:
        return f"Solo puedes dejar recados a {_nombres(True)}."
    mensaje = re.sub(r"\s+", " ", mensaje or "").strip()[:400]
    if not mensaje:
        return "Error: falta el texto del recado."
    if _limite(yo["id"]):
        return f"Demasiados recados seguidos (máximo {MAX_POR_MINUTO} por minuto). Espera un poco."
    extra = ""
    cuando = re.sub(r"\s+", " ", cuando or "").strip()[:150]
    if cuando:
        with _lock:
            lista = _cargar()
            if sum(1 for r in lista if r["para"] == destino["id"]) >= MAX_PENDIENTES:
                extra = f" No dejé la orden pendiente: {destino['nombre']} ya tiene {MAX_PENDIENTES}."
            else:
                lista.append({"id": uuid.uuid4().hex[:6], "de": yo["id"], "para": destino["id"],
                              "cuando": cuando, "creado": time.time(), "expira": time.time() + VIGENCIA})
                _guardar(lista)
                extra = f" Quedé atento: apenas {destino['nombre']} confirme que {cuando}, te aviso."
    return _entregar_a(destino, mensaje) + extra


def responder_recado(id: str, mensaje: str) -> str:
    """Cumple una orden pendiente: avisa a quien la pidió. Úsala solo cuando la persona ya confirmó lo que se esperaba.

    Args:
        id: Identificador de la orden pendiente, el que aparece en RECADOS PENDIENTES.
        mensaje: Aviso corto y ya redactado para quien lo pidió, por ejemplo "Mamita ya llegó a casa".
    """
    yo = perfiles.actual()
    mensaje = re.sub(r"\s+", " ", mensaje or "").strip()[:400]
    if not mensaje:
        return "Error: falta el texto del aviso."
    with _lock:
        lista = _cargar()
        r = next((x for x in lista if x["id"] == id and x["para"] == yo["id"]), None)
        if r is None:
            return "Esa orden pendiente no existe o ya venció."
        _guardar([x for x in lista if x["id"] != id])
    destino = perfiles.PERFILES.get(r["de"])
    if destino is None:
        return "Error: no encuentro a quien lo pidió."
    return _entregar_a(destino, mensaje)


def bloque(pid):
    """Texto para el prompt del sistema: la regla de los avisos y las órdenes pendientes de este perfil."""
    txt = ("\nAVISOS ENTRE PERFILES: para mandar un recado a otra persona de la casa usa avisar, con el mensaje ya "
           "redactado, tipo 'Mamita, Alonso le dice: ...'. 'Mándale / dile algo a mamita' SIEMPRE es avisar (llega a su perfil y se dice en voz alta), "
           "nunca WhatsApp, salvo que Alonso diga 'por WhatsApp'. Nunca pidas un número para eso. "
           "No digas que lo leyó ni inventes su reacción: cuenta solo lo que diga el resultado. ")
    for r in _cargar():
        if r["para"] != pid:
            continue
        quien = perfiles.PERFILES.get(r["de"], {}).get("nombre", "alguien")
        txt += (f"RECADOS PENDIENTES [id={r['id']}]: {quien} pidió que le avises cuando {r['cuando']}. "
                f"Si la persona confirma que ya ocurrió, en cualquier momento de la conversación, llama a "
                f"responder_recado con ese id y un aviso corto para {quien}. Si no ha pasado, no lo menciones. ")
    return txt


_VERBO = r"(?:m[aá]nda(?:le|me)?|env[ií]a(?:le)?|dile|d[ií]gale|d[ií]selo|av[ií]sa(?:le)?)"
_MAMITA = r"(?:a\s+|para\s+)?(?:la\s+)?(?:mamita|tia|tía)"
_A_QUE = re.compile(rf"^\s*(?:h[eé]ctor[\s,]+)?{_VERBO}\s+{_MAMITA}\b[\s,:]*(?:que\s+)?(?P<msg>.*)$", re.I | re.S)
_MSG_A = re.compile(rf"^\s*(?:h[eé]ctor[\s,]+)?{_VERBO}\s+(?P<msg>.+?)\s+{_MAMITA}\b[\s.!¡]*$", re.I | re.S)
_SOLO_MSG = re.compile(rf"^\s*(?:h[eé]ctor[\s,]+)?(?:dile|d[ií]selo|m[aá]ndale)\s+(?P<msg>(?:\S+\s?){{1,6}})$", re.I)
_WHATSAPP = re.compile(r"\b(whats\s?app|wasap|guasap|wsp)\b", re.I)
_ultimo = {}


def atajo(texto):
    """"Mándale un hola a la mamita" / "dile a mamita que ya voy": recado a su perfil, sin modelo ni WhatsApp."""
    t = texto or ""
    yo = perfiles.actual()
    if not yo["admin"] or _WHATSAPP.search(t):
        return None
    if re.search(r"\b(mamita|tia|tía)\b", t, re.I):
        _ultimo[yo["id"]] = time.time()
    msg = None
    m = _MSG_A.match(t)
    if m:
        msg = m.group("msg")
    else:
        m = _A_QUE.match(t)
        if m:
            msg = m.group("msg")
        else:
            m = _SOLO_MSG.match(t)
            if m and time.time() - _ultimo.get(yo["id"], 0) < 180:
                msg = m.group("msg")
    if msg is None:
        return None
    msg = re.sub(r"^(?:que|un|una|mi|el)\s+", "", msg.strip(" .,;!?¡¿"), flags=re.I).strip()
    if not msg:
        return "¿Qué le digo a mamita?"
    _ultimo[yo["id"]] = time.time()
    return avisar("mamita", f"Mamita, Alonso le dice: {msg}.")


HERRAMIENTAS = (avisar, responder_recado)
