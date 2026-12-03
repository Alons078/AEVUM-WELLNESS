"""WhatsApp de Héctor: enviar mensajes a contactos guardados, siempre con confirmación de Alonso.

Cómo envía (elige según la configuración):
1. Con un puente WAHA (https://waha.devlike.pro) corriendo en la PC o en la red:
       JARVIS_WA_URL=http://localhost:3000   JARVIS_WA_SESSION=default   JARVIS_WA_KEY=<clave, si la pusiste>
   Se envía de verdad por tu WhatsApp (se escanea el QR una vez en WAHA).
2. Sin puente: Héctor prepara el mensaje y te da un enlace wa.me que abre WhatsApp con el texto listo;
   solo falta tocar "enviar".

Seguridad: nunca envía sin que Alonso toque "Sí" en la pantalla; solo el perfil admin puede usarlo.
Número sin código de país: se le agrega JARVIS_WA_PAIS (por defecto 55, Brasil).
"""
import difflib
import json
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid

import perfiles

try:
    import adb_seguro
    _log = adb_seguro.log
except Exception:
    def _log(m):
        print(m, flush=True)

URL = os.environ.get("JARVIS_WA_URL", "").rstrip("/")
SESION = os.environ.get("JARVIS_WA_SESSION", "default")
CLAVE = os.environ.get("JARVIS_WA_KEY", "")
PAIS = re.sub(r"\D", "", os.environ.get("JARVIS_WA_PAIS", "55"))
MAX_TEXTO = 1000

pendientes = {}
_nuevos = []
_lock = threading.Lock()

REGLAS = (
    "WHATSAPP: solo si Alonso dice 'por WhatsApp' o el contacto no vive en la casa; los recados a mamita van por avisar, nunca por aquí. Para mandar un mensaje usa enviar_whatsapp(contacto, mensaje) con el texto ya redactado como lo "
    "diría Alonso. Nunca se envía solo: le aparece un botón Sí/No; no digas que ya se envió hasta que él confirme. "
    "Si te dice un número nuevo o 'el número de X es...', guárdalo con guardar_contacto. "
)


def _sin(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn").strip()


def _archivo():
    return perfiles.carpeta() / "contactos.json"


def _cargar():
    try:
        d = json.loads(_archivo().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _numero(texto):
    n = re.sub(r"\D", "", texto or "")
    if len(n) in (10, 11) and PAIS:  # sin código de país
        n = PAIS + n
    return n if 10 <= len(n) <= 15 else ""


def guardar_contacto(nombre: str, numero: str) -> str:
    """Guarda el número de WhatsApp de un contacto.

    Args:
        nombre: Nombre del contacto, por ejemplo "Miriam".
        numero: Número con o sin código de país, por ejemplo "21 99999-8888".
    """
    if not perfiles.actual()["admin"]:
        return "Error: sin permiso."
    n = _numero(numero)
    if not _sin(nombre) or not n:
        return "Error: necesito el nombre y un número válido (con código de área)."
    d = _cargar()
    d[_sin(nombre)] = {"nombre": nombre.strip().title(), "numero": n}
    _archivo().write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    return f"Guardé a {nombre.strip().title()}."


def _buscar(contacto):
    n = _numero(contacto)
    if n and re.fullmatch(r"[\d\s()+-]+", contacto.strip()):
        return {"nombre": "+" + n, "numero": n}
    d = _cargar()
    k = _sin(contacto)
    if k in d:
        return d[k]
    cerca = difflib.get_close_matches(k, list(d), n=1, cutoff=0.75)
    if cerca:
        return d[cerca[0]]
    return next((v for c, v in d.items() if k and (k in c.split() or c in k.split())), None)


def enviar_whatsapp(contacto: str, mensaje: str) -> str:
    """Prepara un WhatsApp. No lo envía: Alonso debe confirmarlo con un botón.

    Args:
        contacto: Nombre del contacto guardado (o un número).
        mensaje: Texto completo a enviar, redactado como lo diría Alonso.
    """
    if not perfiles.actual()["admin"]:
        return "Error: sin permiso."
    mensaje = (mensaje or "").strip()
    if not mensaje:
        return "Error: falta el mensaje."
    if len(mensaje) > MAX_TEXTO:
        return f"Error: el mensaje es muy largo (máximo {MAX_TEXTO} letras)."
    c = _buscar(contacto)
    if not c:
        return f"No tengo el número de {contacto}. Pídele a Alonso el número y guárdalo con guardar_contacto."
    with _lock:
        for k in [k for k, v in pendientes.items() if time.time() - v["t"] > 600]:
            pendientes.pop(k, None)
        id = uuid.uuid4().hex[:8]
        pendientes[id] = {"nombre": c["nombre"], "numero": c["numero"], "mensaje": mensaje, "t": time.time()}
        _nuevos.append(id)
    _log(f"WHATSAPP pendiente {id} -> {c['nombre']}")
    return ("Falta la confirmación de Alonso. En la pantalla le aparece el mensaje con botones Sí/No. "
            "No repitas la acción; espera su respuesta.")


def tomar_nuevos():
    with _lock:
        ids, _nuevos[:] = list(_nuevos), []
        return [{"id": i, "tipo": "adb",
                 "texto": f"¿Enviar este WhatsApp a {pendientes[i]['nombre']}? «{pendientes[i]['mensaje']}»"}
                for i in ids if i in pendientes]


def _enviar(numero, texto):
    if not URL:
        return None
    cab = {"Content-Type": "application/json"}
    if CLAVE:
        cab["X-Api-Key"] = CLAVE
    cuerpo = json.dumps({"session": SESION, "chatId": f"{numero}@c.us", "text": texto}).encode()
    req = urllib.request.Request(URL + "/api/sendText", data=cuerpo, headers=cab, method="POST")
    with urllib.request.urlopen(req, timeout=20) as r:
        return 200 <= r.status < 300


def confirmar(id, ok):
    with _lock:
        p = pendientes.pop(id, None)
    if not p:
        return "Esa confirmación ya no existe."
    if not ok:
        _log(f"WHATSAPP cancelado {id}")
        return "Cancelado, no envié nada."
    try:
        r = _enviar(p["numero"], p["mensaje"])
    except Exception as e:
        _log(f"WHATSAPP error {id} {type(e).__name__}: {e}")
        return "No pude enviarlo: el puente de WhatsApp no responde. Revisa que WAHA esté prendido."
    if r is None:
        enlace = f"https://wa.me/{p['numero']}?text=" + urllib.parse.quote(p["mensaje"])
        return f"No tengo WhatsApp conectado (falta JARVIS_WA_URL). Abre este enlace y toca enviar: {enlace}"
    _log(f"WHATSAPP enviado {id} -> {p['nombre']} ok={r}")
    return f"Enviado a {p['nombre']}." if r else "WhatsApp rechazó el mensaje."


# --- Aviso automático de la alarma de la cámara ----------------------------------------------
# Solo lo llama servidor.py cuando suena la alarma; NO está en HERRAMIENTAS, así que el modelo no puede usarlo.
# Números destino: JARVIS_ALARMA_WA="5521999998888,5521988887777" (con código de país; sin él se agrega JARVIS_WA_PAIS).
# Nota: WAHA Core solo envía texto; enviar imagen o video es de WAHA Plus. Si el envío de la imagen falla, se manda
# el texto igual y servidor.py pone la foto en la notificación ntfy.
ALARMA_NUMEROS = [n for n in (_numero(x) for x in os.environ.get("JARVIS_ALARMA_WA", "").split(",")) if n]


def _post(ruta, cuerpo, espera=30):
    cab = {"Content-Type": "application/json"}
    if CLAVE:
        cab["X-Api-Key"] = CLAVE
    req = urllib.request.Request(URL + ruta, data=json.dumps(cuerpo).encode(), headers=cab, method="POST")
    with urllib.request.urlopen(req, timeout=espera) as r:
        return 200 <= r.status < 300


def _intentar(ruta, cuerpo, espera=30):
    """True si WAHA aceptó el envío. Cualquier error queda en el log, con el motivo que dé WAHA."""
    try:
        return _post(ruta, cuerpo, espera)
    except urllib.error.HTTPError as e:
        motivo = ""
        try:
            motivo = e.read().decode("utf-8", "replace")[:160]
        except Exception:
            pass
        _log(f"WHATSAPP alarma {ruta} rechazado http={e.code} {motivo}")
    except Exception as e:
        _log(f"WHATSAPP alarma {ruta} error {type(e).__name__}: {e}")
    return False


def _adjunto(ruta, mime, nombre):
    import base64
    with open(ruta, "rb") as f:
        return {"mimetype": mime, "filename": nombre, "data": base64.b64encode(f.read()).decode("ascii")}


def enviar_alerta(texto, foto=None, video=None, texto_si_falla=True):
    """Manda el aviso de la alarma a ALARMA_NUMEROS, sin pedir confirmación.

    foto / video: rutas de archivo (opcionales). Devuelve {"texto": bool, "foto": bool, "video": bool} con lo que
    WAHA aceptó. El texto va de pie de la foto o el video; si no pudieron ir, se manda solo, salvo texto_si_falla=False."""
    res = {"texto": False, "foto": False, "video": False}
    if not URL or not ALARMA_NUMEROS:
        _log("WHATSAPP alarma: falta JARVIS_WA_URL o JARVIS_ALARMA_WA, no se envía")
        return res
    for n in ALARMA_NUMEROS:
        chat = f"{n}@c.us"
        base = {"session": SESION, "chatId": chat}
        if foto and os.path.isfile(foto):
            try:
                ok = _intentar("/api/sendImage", {**base, "file": _adjunto(foto, "image/jpeg", "intruso.jpg"), "caption": texto})
            except OSError as e:
                _log(f"WHATSAPP alarma no pude leer la foto: {e}")
                ok = False
            res["foto"] = res["foto"] or ok
            res["texto"] = res["texto"] or ok  # el texto va de pie de la foto
            if ok:
                continue
        if video and os.path.isfile(video):
            try:
                ok = _intentar("/api/sendVideo", {**base, "file": _adjunto(video, "video/mp4", "intruso.mp4"), "caption": texto,
                                                  "convert": False}, 120)
            except OSError as e:
                _log(f"WHATSAPP alarma no pude leer el video: {e}")
                ok = False
            res["video"] = res["video"] or ok
            res["texto"] = res["texto"] or ok
            if ok:
                continue
        if texto_si_falla:
            res["texto"] = _intentar("/api/sendText", {**base, "text": texto}) or res["texto"]
    _log(f"WHATSAPP alarma enviada a {len(ALARMA_NUMEROS)} número(s): {res}")
    return res


HERRAMIENTAS = (enviar_whatsapp, guardar_contacto)
