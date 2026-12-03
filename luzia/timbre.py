"""Detector del timbre ("ding-dong" de dos tonos) escuchando el micrófono.

El timbre de esta casa suena así: primero un tono de ~736 Hz (el "ding", ~0,5 s) y enseguida otro de
~584 Hz (el "dong", ~1,5 s). El detector NO usa el modelo ni internet: mira el espectro del audio y avisa
solo cuando oye los DOS tonos, en ese orden, y cada uno bien por encima del ruido de alrededor.
Una voz, un portazo o un zumbido casi nunca cumplen las tres cosas a la vez.

USO DENTRO DE HÉCTOR (servidor.py), cerca de camara.configurar(...):

    import timbre
    timbre.configurar(al_timbre)        # al_timbre(texto) se llama cuando suena
    if timbre.ACTIVO:
        timbre.iniciar()

USO SUELTO (para probar):
    python timbre.py                    # escucha el micrófono (JARVIS_TIMBRE_DEVICE para elegir uno)
    python timbre.py grabacion.wav      # revisa una grabación y dice en qué segundos suena
    python timbre.py grabacion.wav -v   # además muestra los niveles de cada tono (para ajustar)

AJUSTES (variables de entorno, todas opcionales):
    JARVIS_TIMBRE=0                 apaga el detector al arrancar Héctor (por defecto está encendido)
    JARVIS_TIMBRE_FUENTE=camara     usa el micrófono de la cámara (la URL de JARVIS_CAM_URL) en vez del de la PC
    JARVIS_TIMBRE_DEVICE=7          número o nombre del micrófono (igual que en prueba_wake.py)
    JARVIS_TIMBRE_DB=18             cuánto debe sobresalir cada tono del ruido (dB). Bájalo si no detecta,
                                    súbelo si da falsos avisos. La muestra grabada sobresalía ~25-30 dB.
    JARVIS_TIMBRE_ESPERA=15         segundos mínimos entre dos avisos
    JARVIS_TIMBRE_F1 / _F2          frecuencias de los tonos si cambias de timbre (736 y 584)
    JARVIS_TIMBRE_MIN=0.3           segundos que debe durar CADA tono, firme y sin moverse de frecuencia. Una voz casi
                                    nunca sostiene una armónica quieta tanto tiempo. Bájalo (0.2) si no detecta.
    JARVIS_TIMBRE_DOM=3             el tono debe ser la línea más fuerte del espectro (hasta DOM dB menos).
                                    Súbelo (6-8) si no detecta con gente hablando al lado; bájalo (0) si hay falsos avisos.
    JARVIS_TIMBRE_SUB=4             cuánto más débiles deben ser los "graves" de una voz (f/2…f/5) frente al tono.
"""
import atexit
import collections
import os
import re
import sys
import threading
import time
import unicodedata
from pathlib import Path

import numpy as np

SR = 16000                      # igual que el resto de Héctor (prueba_wake.py)
VENTANA = 1024                  # 64 ms -> resolución de ~15,6 Hz
SALTO = 512                     # 32 ms entre mediciones

# Por defecto el timbre está ENCENDIDO: antes solo arrancaba con JARVIS_TIMBRE=1, y al reiniciar Héctor desde otra
# terminal (sin esa variable) se quedaba apagado en silencio. Para apagarlo: JARVIS_TIMBRE=0 o decir «no me avises del timbre».
ACTIVO = os.environ.get("JARVIS_TIMBRE", "1") != "0"
F1 = float(os.environ.get("JARVIS_TIMBRE_F1", "736"))     # primer tono (agudo)
F2 = float(os.environ.get("JARVIS_TIMBRE_F2", "584"))     # segundo tono (grave)
TOL = 35.0                      # Hz a cada lado de F1/F2 donde se busca el tono (la muestra osciló 578-594 y 734)
DB_MIN = float(os.environ.get("JARVIS_TIMBRE_DB", "18"))  # el tono debe superar al ruido por tanto
DB_PICO = 10.0                  # y sobresalir tanto de sus vecinos (±60-150 Hz): es un tono, no un ruido ancho
NIVEL_MIN = 0.004               # amplitud mínima del tono (1.0 = máximo): ignora silencio y ruido de fondo bajísimo
TOL_F = 20.0                    # frecuencia medida (interpolada) del pico: debe quedar a ±20 Hz del tono esperado
DUR_MIN = float(os.environ.get("JARVIS_TIMBRE_MIN", "0.3"))    # segundos mínimos de cada tono
DOM_DB = float(os.environ.get("JARVIS_TIMBRE_DOM", "3"))       # el tono debe ser la línea más fuerte (±DOM dB)
SUB_DB = float(os.environ.get("JARVIS_TIMBRE_SUB", "4"))      # una voz tiene energía en f/2..f/5; el timbre no
ESTABLE_HZ = 7.0                # desviación máxima de la frecuencia del tono mientras dura (el timbre: ~2 Hz; una voz: mucho más)
MAX_ENTRE = 0.8                 # el segundo tono debe empezar a menos de 0,8 s del final del primero
N_MIN = max(4, int(np.ceil(DUR_MIN * SR / SALTO)))     # mediciones buenas necesarias (0,3 s -> 10)
N_VENT = N_MIN + 2                                     # de las últimas N_VENT (tolera 2 mediciones malas)
ESPERA = float(os.environ.get("JARVIS_TIMBRE_ESPERA", "15"))
LATIDO_SEG = 1800               # cada 30 min escribe en el log que sigue escuchando (así se ve si se quedó mudo)
SIN_AUDIO_SEG = float(os.environ.get("JARVIS_TIMBRE_SIN_AUDIO", "20"))   # la cámara no manda audio por tanto tiempo -> se reconecta

_REF = (200.0, 2000.0)          # zona del espectro con la que se compara el nivel ("ruido")
_VENT = np.hanning(VENTANA).astype(np.float32)
_FREQ = np.fft.rfftfreq(VENTANA, 1.0 / SR)
_ZONA_REF = (_FREQ >= _REF[0]) & (_FREQ <= _REF[1])


_ZONA_DOM = (_FREQ >= 120.0) & (_FREQ <= 3000.0)     # zona donde el tono debe ser la línea más fuerte


def _banda(f0):
    return (_FREQ >= f0 - TOL) & (_FREQ <= f0 + TOL)


def _vecinos(f0):
    d = np.abs(_FREQ - f0)
    return (d >= 60) & (d <= 150)


_B1, _B2 = _banda(F1), _banda(F2)
_V1, _V2 = _vecinos(F1), _vecinos(F2)


def _tono(p, f0, banda, vecinos):
    """Mide si en el espectro de potencia p hay un tono puro cerca de f0.
    Devuelve (hay_tono, dB_sobre_ruido, frecuencia_medida_Hz).

    Además de destacar sobre el ruido, el tono debe: (1) estar a ±TOL_F de f0 una vez interpolado el pico,
    (2) ser la línea más fuerte del espectro, (3) no tener "graves" debajo (f/2…f/5): una voz grave tiene su
    fundamental y sus armónicas ahí, y su 4.ª armónica puede caer justo en 584 o 736 Hz; el timbre no."""
    k = int(np.argmax(np.where(banda, p, 0.0)))
    pico = p[k] + 1e-12
    if 0 < k < len(p) - 1:
        a, b, c = np.log(p[k - 1:k + 2] + 1e-12)
        den = a - 2 * b + c
        f = (k + (0.5 * (a - c) / den if den < 0 else 0.0)) * SR / VENTANA
    else:
        f = _FREQ[k]
    ruido = np.median(p[_ZONA_REF]) + 1e-12
    sobre_ruido = 10 * np.log10(pico / ruido)
    if abs(f - f0) > TOL_F or sobre_ruido < DB_MIN:
        return False, sobre_ruido, f
    veci = p[vecinos].max() + 1e-12
    amp = np.sqrt(pico) * 2.0 / _VENT.sum()
    if 10 * np.log10(pico / veci) < DB_PICO or amp < NIVEL_MIN:
        return False, sobre_ruido, f
    # ¿es la línea más fuerte? (se ignoran el propio tono y sus armónicas, que el timbre sí puede tener)
    fuera = _ZONA_DOM.copy()
    for m in (1, 2, 3):
        fuera &= np.abs(_FREQ - m * f) > 60.0
    if p[fuera].max() * 10 ** (-DOM_DB / 10) > pico:
        return False, sobre_ruido, f
    # ¿hay "graves" de voz debajo?
    lim = pico * 10 ** (-SUB_DB / 10)
    for j in (2, 3, 4, 5):
        if p[np.abs(_FREQ - f / j) <= 12.0].max() > lim:
            return False, sobre_ruido, f
    return True, sobre_ruido, f


class Detector:
    """Recibe audio mono (float32 -1..1 o int16) a 16 kHz en trozos de cualquier tamaño.

    `procesar(trozo)` devuelve la hora (en segundos de audio) en que oyó el timbre, o None."""

    def __init__(self):
        self._buf = np.zeros(0, np.float32)
        self._n = 0                              # mediciones hechas (tiempo = _n * SALTO / SR)
        self._h1 = collections.deque(maxlen=N_VENT)   # últimas mediciones: frecuencia del tono 1 si lo había, si no None
        self._h2 = collections.deque(maxlen=N_VENT)
        self._fin1 = -1e9                        # última vez que el primer tono estuvo firme
        self._ult_aviso = -1e9
        self.traza = []                          # (t, dB1, dB2) por medición, para ajustar

    @staticmethod
    def _flotante(x):
        x = np.asarray(x)
        if x.dtype.kind in "iu":
            x = x.astype(np.float32) / np.iinfo(x.dtype).max
        return x.astype(np.float32, copy=False).reshape(-1)

    @staticmethod
    def _firme(h):
        """Tono sostenido: >= N_MIN mediciones buenas entre las últimas N_VENT y con la frecuencia quieta."""
        buenas = [f for f in h if f is not None]
        return len(buenas) >= N_MIN and float(np.std(buenas)) <= ESTABLE_HZ

    def procesar(self, trozo):
        self._buf = np.concatenate([self._buf, self._flotante(trozo)])
        hallado = None
        while len(self._buf) >= VENTANA:
            f = self._buf[:VENTANA]
            self._buf = self._buf[SALTO:]
            t = self._n * SALTO / SR
            self._n += 1
            p = np.abs(np.fft.rfft(f * _VENT)) ** 2
            ok1, db1, f1 = _tono(p, F1, _B1, _V1)
            ok2, db2, f2 = _tono(p, F2, _B2, _V2)
            self.traza.append((t, db1, db2))
            self._h1.append(f1 if ok1 else None)
            self._h2.append(f2 if ok2 else None)
            firme1 = self._firme(self._h1)
            firme2 = self._firme(self._h2)
            if firme1:
                self._fin1 = t
            # el "dong" llega cuando el "ding" acaba (o se solapa con su cola), nunca antes
            if firme2 and 0 <= t - self._fin1 <= MAX_ENTRE and t - self._ult_aviso >= ESPERA:
                self._ult_aviso = t
                hallado = hallado if hallado is not None else t
        return hallado


# --------------------------- escucha del micrófono dentro de Héctor ---------------------------

_cb = {"fn": None}
_est = {"hilo": None, "parar": False, "oyendo": False, "gen": 0}
ARCHIVO = Path(os.environ.get("JARVIS_TIMBRE_ESTADO", str(Path.home() / "jarvis_memoria" / "timbre_estado.txt")))


def _vigente(mi):
    """Cada arranque tiene un número; un hilo viejo que aún no terminó de cerrarse no hace nada más."""
    return not _est["parar"] and _est["gen"] == mi


def _guardar_estado(on):
    try:
        ARCHIVO.parent.mkdir(parents=True, exist_ok=True)
        ARCHIVO.write_text("on" if on else "off", encoding="utf-8")
    except OSError:
        pass


def motivo_arranque():
    """(arranca, motivo): lo último que se pidió por voz («avísame…» / «no me avises…») manda; si nunca se pidió, JARVIS_TIMBRE."""
    try:
        v = ARCHIVO.read_text(encoding="utf-8").strip()
        if v in ("on", "off"):
            if v == "on":
                return True, "encendido por voz la última vez"
            return False, (f"quedó APAGADO por voz ({ARCHIVO}); para volver a encenderlo di «Héctor, avísame cuando suene "
                           "el timbre» o borra ese archivo")
    except OSError:
        pass
    if ACTIVO:
        return True, "encendido por defecto"
    return False, "JARVIS_TIMBRE=0 en el entorno"


def debe_arrancar():
    return motivo_arranque()[0]


def escuchando():
    h = _est["hilo"]
    return bool(h and h.is_alive() and not _est["parar"])


def configurar(al_timbre):
    """al_timbre(texto) se llama (en un hilo) cada vez que suena el timbre."""
    _cb["fn"] = al_timbre


def _log(m):
    try:
        import adb_seguro
        adb_seguro.log(m)
    except Exception:
        print(time.strftime("%H:%M:%S"), m, flush=True)


def _bucle(mi):
    import sounddevice as sd
    dev = os.environ.get("JARVIS_TIMBRE_DEVICE", "")
    dev = int(dev) if dev.isdigit() else (dev or None)
    ultimo_error = None
    while _vigente(mi):
        try:
            det = Detector()
            with sd.InputStream(device=dev, samplerate=SR, channels=1, dtype="int16", blocksize=SALTO) as s:
                _est["oyendo"] = True
                ultimo_error = None
                _log(f"timbre: escuchando (micrófono {dev if dev is not None else 'por defecto'})")
                latido = time.time()
                while _vigente(mi):
                    a, _ = s.read(SALTO)
                    if time.time() - latido > LATIDO_SEG:
                        latido = time.time()
                        _log("timbre: sigue escuchando el micrófono")
                    if det.procesar(a[:, 0]) is not None and _vigente(mi):
                        _log("timbre: ¡suena el timbre!")
                        fn = _cb["fn"]
                        if fn:
                            threading.Thread(target=fn, args=("Suena el timbre.",), daemon=True).start()
        except Exception as e:
            _est["oyendo"] = False
            msg = f"timbre: micrófono falló ({type(e).__name__}: {e}); reintento en 10 s"
            if msg != ultimo_error:  # el mismo fallo no llena el log cada 10 s
                _log(msg)
                ultimo_error = msg
            for _ in range(10):
                if not _vigente(mi):
                    break
                time.sleep(1)
    if _est["gen"] == mi:
        _est["oyendo"] = False


def _bucle_camara(url, mi):
    """Saca el audio de la cámara (la misma JARVIS_CAM_URL de camara.py) con ffmpeg y lo pasa al detector."""
    import shutil
    import subprocess
    ff = shutil.which("ffmpeg")
    if not ff:
        _log("timbre: falta ffmpeg (sudo apt install ffmpeg)")
        return
    cmd = [ff, "-hide_banner", "-loglevel", "error"]
    if url.startswith("rtsp"):
        cmd += ["-rtsp_transport", os.environ.get("JARVIS_CAM_TRANSPORTE", "udp")]
    cmd += ["-i", url, "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"]
    while _vigente(mi):
        proc = None
        try:
            det = Detector()
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
            _est["oyendo"] = True
            _log("timbre: escuchando el micrófono de la cámara")
            recibido = 0
            visto = [time.time()]
            cortado = [False]

            def _vigilante(p=proc, v=visto, c=cortado):
                # una cámara que se cuelga deja la lectura bloqueada para siempre: sin esto el timbre queda sordo sin avisar
                while p.poll() is None and _vigente(mi):
                    if time.time() - v[0] > SIN_AUDIO_SEG:
                        c[0] = True
                        p.kill()
                        return
                    time.sleep(1)

            threading.Thread(target=_vigilante, daemon=True, name="timbre-vigilante").start()
            latido = time.time()
            while _vigente(mi):
                datos = proc.stdout.read(SALTO * 2)
                if not datos:
                    break
                visto[0] = time.time()
                recibido += len(datos)
                if time.time() - latido > LATIDO_SEG:
                    latido = time.time()
                    _log("timbre: sigue escuchando la cámara")
                if det.procesar(np.frombuffer(datos[:len(datos) // 2 * 2], dtype=np.int16)) is not None and _vigente(mi):
                    _log("timbre: ¡suena el timbre!")
                    fn = _cb["fn"]
                    if fn:
                        threading.Thread(target=fn, args=("Suena el timbre.",), daemon=True).start()
            if _vigente(mi):
                if cortado[0]:
                    _log(f"timbre: la cámara dejó de mandar audio ({SIN_AUDIO_SEG:.0f} s); me reconecto")
                else:
                    _log("timbre: la cámara no mandó audio" if recibido == 0 else "timbre: se cortó el audio de la cámara")
        except Exception as e:
            _log(f"timbre: audio de la cámara falló ({type(e).__name__})")  # sin detalle: la dirección trae la clave
        finally:
            if _est["gen"] == mi:
                _est["oyendo"] = False
            if proc:
                proc.kill()
                proc.wait()
        for _ in range(10):  # reintento en 10 s
            if not _vigente(mi):
                break
            time.sleep(1)


def _escuchar(mi):
    if os.environ.get("JARVIS_TIMBRE_FUENTE", "") == "camara":
        url = os.environ.get("JARVIS_TIMBRE_URL") or os.environ.get("JARVIS_CAM_URL", "")
        if not url:
            _log("timbre: falta JARVIS_CAM_URL (o JARVIS_TIMBRE_URL) para usar la cámara")
            return
        _bucle_camara(url, mi)
    else:
        _bucle(mi)


def iniciar():
    if escuchando():
        return
    _est["parar"] = False
    _est["gen"] += 1
    _est["hilo"] = threading.Thread(target=_escuchar, args=(_est["gen"],), daemon=True, name="timbre")
    _est["hilo"].start()


def detener():
    """Para la escucha y espera a que se cierre el micrófono (si no, PortAudio puede dar segfault al salir)."""
    _est["parar"] = True
    h = _est["hilo"]
    if h and h.is_alive() and h is not threading.current_thread():
        h.join(timeout=3)


def activar():
    """Empieza a escuchar el timbre (y se acuerda aunque se reinicie Héctor). Devuelve (ok, mensaje_de_error_o_"")."""
    if os.environ.get("JARVIS_TIMBRE_FUENTE", "") == "camara":
        if not (os.environ.get("JARVIS_TIMBRE_URL") or os.environ.get("JARVIS_CAM_URL")):
            return False, "falta JARVIS_CAM_URL (la dirección de la cámara)"
        import shutil
        if not shutil.which("ffmpeg"):
            return False, "falta instalar ffmpeg en la PC"
    else:
        try:
            import sounddevice  # noqa: F401
        except Exception:
            return False, "falta sounddevice o un micrófono en la PC"
    _guardar_estado(True)
    iniciar()
    return True, ""


def desactivar():
    """Deja de escuchar el timbre (y se acuerda aunque se reinicie Héctor). Devuelve True si estaba escuchando."""
    estaba = escuchando()
    _guardar_estado(False)
    detener()
    return estaba


def _sin(t):
    t = "".join(c for c in unicodedata.normalize("NFD", (t or "").lower()) if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", t)).strip()


_RE_TIMBRE = r"(?:timbre\w*|alguien|toque\w*|tocan|toca|llamen|llaman|suene\w*|suena)"
_RE_APAGAR = re.compile(
    r"\bno\b.*\bavis\w*\b.*\b" + _RE_TIMBRE + r"\b"
    r"|\b(?:desactiv\w*|apag\w*|cancel\w*|quit\w*|deten\w*|deja\w* de|dejes de|para de|basta de)\b.*\btimbre\w*\b"
    r"|\bdeja\w* de avis\w*\b.*\b" + _RE_TIMBRE + r"\b")
_RE_ESTADO = re.compile(r"^(?:y )?(?:estas|sigues|esta|sigue)\b.*\b(?:escuch\w*|activ\w*|atent\w*|pendiente)\b.*\btimbre\w*")
_RE_ENCENDER = re.compile(
    r"\bavis\w*\b.*\b(?:si|cuando)\b.*\b" + _RE_TIMBRE + r"\b"
    r"|\bavis\w*\b.*\b(?:si|cuando)\b.*\b(?:vien\w*|lleg\w*)\b.*\balguien\b"
    r"|\bavis\w*\b.*\b(?:del|de el|con el|con) timbre\b"
    r"|\b(?:escuch\w*|vigil\w*|atiend\w*|activ\w*|pon\w*|prend\w*|enciend\w*)\b.*\btimbre\w*\b")
_RE_NO_ES_PARA_EL_TIMBRE = re.compile(r"\b(?:dile|digale|avisale|avisarle|le avis\w*)\b")


def atajo(texto, perfil):
    """Órdenes por voz, sin pasar por el modelo:
       «avísame si alguien viene» -> empieza a escuchar el timbre.  «no me avises del timbre» -> lo desactiva.
    Devuelve la respuesta, o None si el mensaje no es de eso."""
    n = _sin(texto)
    if not n or _RE_NO_ES_PARA_EL_TIMBRE.search(n):
        return None
    nombre = (perfil or {}).get("nombre", "")
    ella = (perfil or {}).get("id") == "tia"
    tu = f", {nombre}" if ella else ""
    if _RE_ESTADO.search(n):
        return (f"Sí{tu}, estoy atento al timbre." if escuchando() else f"No{tu}, ahora no estoy escuchando el timbre.")
    if _RE_APAGAR.search(n):
        if desactivar():
            return (f"Listo{tu}. Ya no le aviso del timbre." if ella else "Listo, ya no te aviso del timbre.")
        return (f"El timbre ya estaba apagado{tu}." if ella else "El aviso del timbre ya estaba apagado.")
    if _RE_ENCENDER.search(n):
        ya = escuchando()
        ok, error = activar()
        if not ok:
            return f"No pude escuchar el timbre: {error}."
        if ya:
            return (f"Ya estaba atento al timbre{tu}. Le aviso apenas suene." if ella else "Ya estaba escuchando el timbre. Te aviso apenas suene.")
        return (f"Listo{tu}. Estoy atento al timbre y le aviso en cuanto suene." if ella
                else "Listo, estoy escuchando el timbre. Te aviso en cuanto suene.")
    return None


atexit.register(detener)


# --------------------------------------- uso suelto ---------------------------------------

def revisar_wav(ruta, verbose=False):
    import wave
    from math import gcd
    w = wave.open(ruta)
    sr, ch, ancho = w.getframerate(), w.getnchannels(), w.getsampwidth()
    if ancho != 2:
        sys.exit("Solo se admiten .wav de 16 bits.")
    x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).reshape(-1, ch)[:, 0].astype(np.float32) / 32768
    if sr != SR:
        from scipy.signal import resample_poly
        g = gcd(sr, SR)
        x = resample_poly(x, SR // g, sr // g).astype(np.float32)
    det = Detector()
    hallados = []
    for i in range(0, len(x), SALTO):
        t = det.procesar(x[i:i + SALTO])
        if t is not None:
            hallados.append(t)
    if verbose:
        for t, d1, d2 in det.traza[::2]:
            print(f"{t:6.2f}s  ding {d1:6.1f} dB {'#' * max(0, int(d1 / 2))}\n        dong {d2:6.1f} dB {'#' * max(0, int(d2 / 2))}")
    dur = len(x) / SR
    if hallados:
        print(f"TIMBRE detectado {len(hallados)} vez/veces en {dur:.1f} s de audio, a los segundos: "
              + ", ".join(f"{t:.1f}" for t in hallados))
    else:
        print(f"No se detectó el timbre en {dur:.1f} s de audio.")
    return hallados


def _avisar_suelto(texto):
    print(time.strftime("%H:%M:%S"), texto, flush=True)
    try:
        import recados
        recados._ntfy("alonso", texto + " Toca para abrir a Héctor.", prioridad="high", titulo="Timbre", tags="bell")
    except Exception:
        pass


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    if args:
        revisar_wav(args[0], verbose="-v" in sys.argv)
    else:
        configurar(_avisar_suelto)
        iniciar()
        print("Escuchando el timbre... (Ctrl+C para salir)")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        detener()
