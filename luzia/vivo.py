"""Cámara «en vivo» para cuando suena el timbre.

Un solo ffmpeg abre la cámara (la misma JARVIS_CAM_URL de camara.py), saca ~3 fotogramas por segundo y deja
el último en memoria. La página los pide cada medio segundo a /camara/vivo.jpg y los muestra con animación.
La ventana dura unos 60 s y se cierra sola: nadie puede ver la cámara fuera de ella (salvo Alonso, que es admin).

Si la cámara no deja abrir una segunda conexión de video, cae a fotos sueltas (1 cada ~2 s).
"""
import os
import re
import shutil
import subprocess
import threading
import time
import unicodedata

import camara

_est = {"hasta": 0.0, "gen": 0, "jpg": None, "t": 0.0, "hilo": None}
_cerrojo = threading.Lock()


def _log(m):
    try:
        import adb_seguro
        adb_seguro.log(m)
    except Exception:
        print(time.strftime("%H:%M:%S"), m, flush=True)


def activo():
    """True mientras la ventana de cámara en vivo está abierta."""
    return time.time() < _est["hasta"]


def fotograma():
    """Último JPEG recibido (bytes), o None si todavía no llegó ninguno o está viejo."""
    return _est["jpg"] if _est["jpg"] and time.time() - _est["t"] < 6 else None


def iniciar(seg=60):
    """Abre (o alarga) la ventana de cámara en vivo. False si no hay cámara configurada o falta ffmpeg."""
    if not camara.URL or not shutil.which("ffmpeg"):
        return False
    with _cerrojo:
        _est["hasta"] = time.time() + seg
        h = _est["hilo"]
        if h and h.is_alive():
            return True
        _est["jpg"] = None
        _est["gen"] += 1
        _est["hilo"] = threading.Thread(target=_bucle, args=(_est["gen"],), daemon=True, name="camara-vivo")
        _est["hilo"].start()
    return True


def parar():
    _est["hasta"] = 0.0


# --- Pedido por voz de un perfil NO admin (mamita): «muéstrame la cámara» -------------------------------------
# camara.atajo / ver_camara son solo de Alonso (el clip /camara.mp4 exige su token). Para mamita se reutiliza la
# ventana en vivo del timbre: ~60 s, sin guardar nada, y /camara/vivo.jpg solo responde mientras está abierta.
_PIDE_CAMARA = re.compile(
    r"\b(ves|ve|miras?|ver|revisa|muestrame|muestra|mostrar|ensename|ensenar|pon|ponme|abre|abreme|enciende|prende|"
    r"se ve|hay|quiero ver|dejame ver)\b.{0,25}\bcamara\b|hay alguien (en|afuera|a la)\b.{0,15}\b(puerta|entrada|porton|afuera)\b")
_NO_CAMARA = re.compile(r"\b(vigila\w*|alarma|grab\w+|foto|fotos|selfie|celular|whatsapp|zoom)\b")
_pedido = {"listo": False}


def _sin_tildes(t):
    return "".join(c for c in unicodedata.normalize("NFD", t.lower()) if unicodedata.category(c) != "Mn")


def atajo(texto, segundos=60):
    """«Héctor, muéstrame la cámara» dicho por mamita. None si el mensaje no es de eso; si lo es, abre la cámara en
    vivo y devuelve lo que Héctor responde. servidor.py luego llama a tomar_pedido() para abrirla en las pantallas."""
    t = _sin_tildes(texto)
    if len(t) > 90 or _NO_CAMARA.search(t) or not _PIDE_CAMARA.search(t):
        return None
    if not iniciar(segundos):
        return "No pude abrir la cámara, mamita. Alonso la puede ayudar."
    _pedido["listo"] = True
    return "Aquí está la cámara, mamita. Diga «ok» para cerrarla."


def abrir_por_voz(segundos=60):
    """Abre la cámara en vivo por un pedido de voz de mamita (como «muéstrame la cámara») y marca el pedido para que
    servidor.py la muestre en las pantallas. False si no hay cámara configurada o falta ffmpeg."""
    if not iniciar(segundos):
        return False
    _pedido["listo"] = True
    return True


def tomar_pedido():
    """True una sola vez tras un pedido de cámara por voz (servidor.py avisa a la página para que la muestre)."""
    v, _pedido["listo"] = _pedido["listo"], False
    return v


def _vigente(gen):
    return activo() and _est["gen"] == gen


def _flujo(gen):
    """ffmpeg -> JPEG sueltos. Devuelve cuántos fotogramas salieron."""
    cmd = [shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error"]
    if camara.URL.startswith("rtsp"):
        cmd += ["-rtsp_transport", os.environ.get("JARVIS_CAM_TRANSPORTE", "udp")]
    cmd += ["-i", camara.URL, "-an", "-vf", camara.GIRO + "fps=3,scale=-2:480", "-q:v", "6",
            "-f", "image2pipe", "-vcodec", "mjpeg", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)

    def _vigilante():  # corta ffmpeg al acabar la ventana aunque la cámara se quede muda
        while proc.poll() is None:
            if not _vigente(gen):
                proc.kill()
                return
            time.sleep(0.5)

    threading.Thread(target=_vigilante, daemon=True).start()
    n, buf = 0, b""
    try:
        while _vigente(gen):
            datos = proc.stdout.read1(65536)
            if not datos:
                break
            buf += datos
            while True:
                a = buf.find(b"\xff\xd8")
                if a < 0:
                    buf = b""
                    break
                b = buf.find(b"\xff\xd9", a + 2)
                if b < 0:
                    buf = buf[a:]
                    break
                _est["jpg"], _est["t"] = buf[a:b + 2], time.time()
                n += 1
                buf = buf[b + 2:]
    finally:
        proc.kill()
        proc.wait()
    return n


def _fotos(gen):
    """Plan B: una foto suelta cada ~2 s (usa camara.capturar)."""
    destino = camara.CARPETA / "vivo.jpg"
    while _vigente(gen):
        if camara.capturar(destino=destino):
            try:
                _est["jpg"], _est["t"] = destino.read_bytes(), time.time()
            except OSError:
                pass
        else:
            time.sleep(1)


def _bucle(gen):
    try:
        with camara._camara_exclusiva():  # la vigilancia suelta su conexión mientras dura la ventana
            n = _flujo(gen)
            if n == 0 and _vigente(gen):
                _log("CAMARA vivo: el flujo no dio imágenes; paso a fotos sueltas")
                _fotos(gen)
            else:
                _log(f"CAMARA vivo: {n} fotogramas")
    except Exception as e:
        _log(f"CAMARA vivo error {type(e).__name__}")  # sin detalle: la dirección trae la clave
