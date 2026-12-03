"""Oído remoto de Héctor: un celular en la entrada manda su micrófono por red y Héctor lo escucha todo el tiempo.

El celular solo transmite audio (app «IP Webcam», dirección .../audio.wav). Aquí se corta en frases, se transcribe con el
mismo Whisper de /oir y se atiende como una orden normal, con tres reglas:
  1. Solo reacciona si dicen «Héctor» (más una frase de seguimiento sin nombre, como en la página).
  2. No se oye a sí mismo: mientras Héctor habla (y unos segundos después) descarta el audio, y si lo que oye se
     parece a lo que Héctor acaba de decir, lo ignora.
  3. Si otro dispositivo (la página de Héctor con «👂 Escuchar») oyó la misma frase MÁS FUERTE respecto a su propio ruido
     de fondo, cede y no responde: lo atiende el otro.

USO DENTRO DE HÉCTOR (servidor.py): oido.configurar(...) y oido.iniciar().
USO SUELTO (calibrar con una grabación): python oido.py grabacion.wav   -> muestra frases y su nivel (SNR)

AJUSTES (variables de entorno):
    JARVIS_OIDO_URL=http://usuario:clave@192.168.1.50:8080/audio.wav    sin esto el oído no arranca
    JARVIS_OIDO=0              lo apaga aunque haya URL
    JARVIS_OIDO_UMBRAL=0.012   volumen mínimo (0-1) para considerar que alguien habla; el piso de ruido lo sube solo
    JARVIS_OIDO_MULT=3         la voz debe superar al ruido de fondo por este factor
    JARVIS_OIDO_GRACIA=1.2     segundos que espera a que otro dispositivo diga si oyó más fuerte
    JARVIS_OIDO_VENTAJA=1.0    el otro dispositivo debe oír esta vez más fuerte para que ceda (sube si no responde)
    JARVIS_OIDO_COLA=2.0       segundos extra de silencio tras terminar de hablar Héctor
    JARVIS_OIDO_VENTANA=8      segundos tras una orden en que acepta una frase sin decir «Héctor» (0 = siempre exige el nombre)
"""
import collections
import difflib
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import wave

import numpy as np

SR = 16000
FRAME = 320                                     # 20 ms
MS = 1000 * FRAME // SR

URL = os.environ.get("JARVIS_OIDO_URL", "").strip()
ACTIVO = bool(URL) and os.environ.get("JARVIS_OIDO", "1") != "0"
UMBRAL = float(os.environ.get("JARVIS_OIDO_UMBRAL", "0.012"))
MULT = float(os.environ.get("JARVIS_OIDO_MULT", "3"))
GRACIA = float(os.environ.get("JARVIS_OIDO_GRACIA", "1.2"))
VENTAJA = float(os.environ.get("JARVIS_OIDO_VENTAJA", "1.0"))
COLA = float(os.environ.get("JARVIS_OIDO_COLA", "2.0"))
VENTANA = float(os.environ.get("JARVIS_OIDO_VENTANA", "8"))
SIL_MS = 900                                    # silencio que cierra una frase
MIN_VOZ_MS = 500                                # menos voz que esto = ruido
MAX_SEG_S = 15
PRE_FR = 15                                     # 300 ms de audio antes de que empiece la voz
ARRANQUE_FR = 3                                 # 60 ms seguidos sobre el umbral para empezar
ARB_SEG = 3.0                                   # dos frases a menos de 3 s una de otra son la misma
ECO_SEG = 30                                    # un parecido con lo dicho por Héctor solo cuenta hasta 30 s después
SIN_AUDIO_SEG = 20
CONF_MIN = -0.7
LATIDO_SEG = 1800

_lk = threading.Lock()
_cfg = {"transcribir": None, "activacion": None, "al_comando": None}
_e = {"hilo": None, "parar": False, "gen": 0, "oyendo": False, "en_voz": False, "nivel": 0.0, "piso": 0.0,
      "mudo_hasta": 0.0, "cola_fin": 0.0, "ocupado": False, "ventana_hasta": 0.0, "usos": 0, "pregunto": False}
_dichos = collections.deque(maxlen=12)          # (hora, texto normalizado) de lo que Héctor dijo
_reg = []                                       # (fuente, hora, snr) de las frases oídas por cada dispositivo
_ultimas = collections.deque(maxlen=15)


def _log(m):
    try:
        import adb_seguro
        adb_seguro.log(m)
    except Exception:
        print(time.strftime("%H:%M:%S"), m, flush=True)


def _norm(t):
    t = "".join(c for c in unicodedata.normalize("NFD", (t or "").lower()) if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", t)).strip()


def configurar(transcribir, activacion, al_comando):
    """transcribir(ruta_wav) -> (texto, confianza); activacion(texto) -> (ok, resto); al_comando(texto) atiende la orden y devuelve lo que respondió."""
    _cfg.update(transcribir=transcribir, activacion=activacion, al_comando=al_comando)


# ------------------------------ lo que Héctor dice (anti-eco) ------------------------------

def duracion_audio(audio):
    """Segundos de un audio de Héctor: exacto en WAV; en MP3 se estima con los 48 kbps de edge-tts."""
    try:
        if audio[:4] == b"RIFF":
            with wave.open(io.BytesIO(audio)) as w:
                return w.getnframes() / float(w.getframerate())
    except Exception:
        pass
    return len(audio) * 8 / 48000.0


def hector_habla(texto, audio):
    """Se llama cada vez que el servidor entrega una frase de voz: el oído se calla mientras suena y un poco después."""
    seg = duracion_audio(audio) if audio else len(texto or "") / 14.0
    ahora = time.time()
    n = _norm(texto)
    with _lk:
        repetida = any(d == n and ahora - t < 6 for t, d in _dichos)    # varios dispositivos piden la misma frase a la vez
        fin = _e["cola_fin"] if repetida else max(_e["cola_fin"], ahora) + seg
        _e["cola_fin"] = fin
        _e["mudo_hasta"] = max(_e["mudo_hasta"], fin + COLA)
        _dichos.append((ahora, n))


def _mudo():
    return time.time() < _e["mudo_hasta"]


def _es_eco(texto):
    n = _norm(texto)
    pal = n.split()
    if not pal:
        return False
    ahora = time.time()
    with _lk:
        dichos = [(t, d) for t, d in _dichos if ahora - t < ECO_SEG]
    for _, d in dichos:
        if difflib.SequenceMatcher(None, n, d).ratio() >= 0.7:
            return True
        if len(pal) >= 3:
            dp = set(d.split())
            if sum(w in dp for w in pal) / len(pal) >= 0.85:
                return True
    return False


# ------------------------- quién lo oyó más fuerte (varios dispositivos) -------------------------

def registrar(fuente, snr, t=None):
    t = t or time.time()
    with _lk:
        _reg[:] = [x for x in _reg if time.time() - x[1] < 20]
        _reg.append((fuente, t, float(snr)))


def _mejor_otro(fuente, t):
    with _lk:
        return max([s for f, tt, s in _reg if f != fuente and abs(tt - t) <= ARB_SEG], default=0.0)


def ceder_navegador(fuente, snr):
    """Para /oir: True si la entrada oyó esta misma frase más fuerte y el navegador debe callarse.
    Si el oído está en medio de una frase, espera (máx. 3 s) a que la cierre para poder comparar."""
    if not escuchando():
        return False
    t = time.time() - SIL_MS / 1000.0
    registrar(fuente, snr, t)
    limite = time.time() + 3.0
    while _e["en_voz"] and time.time() < limite:
        time.sleep(0.1)
    otro = _mejor_otro(fuente, t)
    if otro > snr * VENTAJA:
        _log(f"OIDO {fuente} cede: la entrada la oyó más fuerte (entrada {otro:.1f} contra {snr:.1f})")
        return True
    return False


# ------------------------------------ corte en frases ------------------------------------

class Segmentador:
    """Recibe tramos de 20 ms (float32 -1..1). Devuelve una frase (audio int16, snr, duración) cuando termina.
    snr = volumen máximo de la voz / ruido de fondo; la página mide igual, así los dos se pueden comparar.
    Si pasan 15 s sin silencio y el volumen casi no varía, era ruido constante: se descarta y se sube el piso."""

    def __init__(self):
        self.piso = 0.004
        self.nivel = 0.0
        self.descartes = 0
        self.reset()

    def reset(self):
        self.pre = collections.deque(maxlen=PRE_FR + ARRANQUE_FR)
        self.buf = []
        self.niv = []
        self.en_voz = False
        self.cont = 0
        self.voz_fr = 0
        self.sil_fr = 0
        self.pico = 0.0
        self.piso_ini = self.piso

    def frame(self, x, mudo=False):
        n = float(np.sqrt(np.mean(x * x)))
        self.nivel = 0.9 * self.nivel + 0.1 * n
        if mudo:
            self.reset()
            return None
        hay = n > max(UMBRAL, self.piso * MULT)
        if n < self.piso:
            self.piso = max(0.001, 0.9 * self.piso + 0.1 * n)
        elif not self.en_voz:
            self.piso += (0.003 if hay else 0.02) * (n - self.piso)
        if not self.en_voz:
            self.pre.append(x)
            self.cont = self.cont + 1 if hay else 0
            if self.cont >= ARRANQUE_FR:
                self.en_voz = True
                self.buf = list(self.pre)
                self.niv = [float(np.sqrt(np.mean(f * f))) for f in self.buf]
                self.piso_ini = self.piso
                self.voz_fr = self.cont
                self.pico = max(self.niv[-self.cont:])
                self.sil_fr = 0
            return None
        self.buf.append(x)
        self.niv.append(n)
        if hay:
            self.voz_fr += 1
            self.pico = max(self.pico, n)
        if n > max(UMBRAL * 0.6, self.piso_ini * 2):
            self.sil_fr = 0
        else:
            self.sil_fr += 1
        largo = len(self.buf) * MS >= MAX_SEG_S * 1000
        if self.sil_fr * MS >= SIL_MS or largo:
            fr = None
            if largo:
                p20, p80 = np.percentile(self.niv, [20, 80])
                if p20 > 0.5 * p80:
                    self.piso = max(self.piso, float(p20))
                    self.descartes += 1
                    fr = False
            if fr is None and self.voz_fr * MS >= MIN_VOZ_MS:
                util = self.buf[:len(self.buf) - max(0, self.sil_fr - 5)]
                pcm = (np.clip(np.concatenate(util), -1, 1) * 32767).astype(np.int16)
                fr = (pcm, float(self.pico / max(self.piso_ini, 0.003)), self.voz_fr * MS / 1000.0)
            self.reset()
            return fr or None
        return None


def _wav(pcm):
    f = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    with wave.open(f, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    return f.name


_RUIDO = re.compile(r"suscr[ií]b|subt[ií]tulos|amara\.org|gracias por ver", re.I)
_SUELTAS = re.compile(r"^(para|detente|silencio|cancela|cancelar|repite|ayuda|adios|chao|chau|gracias)$")
_CONFIRMA = re.compile(r"^(si|no|ok|okay|vale|listo|claro|dale|ya)$")
_OTRA_PERSONA = re.compile(r"^(mama|mami|mamita|papa|papi|tia|tio|amor|mi amor|mijo|mija|hijo|hija|abuela|abuelo|cielo|corazon|senora|senor|oiga|disculpe|perdon|perdona|oye|ey|hey|eh|mira|fijate|imaginate|ay|uy|ja|jaja|jajaja|hola|buenas|buenos|bueno)\b")
_INTERROG = re.compile(r"^(que|como|cuando|cuanto|cuanta|cuantos|cuantas|donde|adonde|quien|quienes|cual|cuales|por que|para que)\b")
_ORDEN = re.compile(r"^(pon|pone|ponme|ponla|ponlo|apaga|apagala|apagalo|apagate|enciende|enciendela|prende|prendela|sube|baja|abre|abreme|cierra|muestra|muestrame|ensename|dime|dame|damelo|cuentame|busca|buscame|llama|llamame|manda|mandame|envia|enviame|recuerda|recuerdame|anota|apunta|agrega|agregame|anade|borra|guarda|crea|programa|activa|desactiva|avisame|avisa|repite|repiteme|toca|reproduce|lee|leeme|cambia|conecta|conectate|regresa|vuelve|siguiente|anterior|sigue|continua|llevame|ayudame|explicame|traduce|calcula|averigua|revisa|checa|verifica|dile|pregunta|haz|hazme|quiero|quisiera|necesito|me gustaria|puedes|podrias|me puedes|me podrias|me ayudas|me dices|me das|me pones|me avisas|me recuerdas)\b")


def _util(texto, conf):
    """Sin decir «Héctor»: solo pasa lo que suena a pedirle algo (mismos filtros que la página)."""
    n = _norm(texto)
    if not n or _RUIDO.search(texto or "") or (conf is not None and conf < CONF_MIN):
        return False
    p = len(n.split())
    espera = _e["pregunto"] and time.time() < _e["ventana_hasta"] + 4
    if p == 1:
        return bool(_SUELTAS.match(n) or (_CONFIRMA.match(n) and espera))
    if p > 14 or _OTRA_PERSONA.match(n):
        return False
    if _INTERROG.match(n) or _ORDEN.match(n):
        return True
    if re.match(r"y\s", n) and p <= 7:
        return True
    return bool(espera and p <= 8)


def _anotar(texto, snr, resultado):
    _ultimas.append({"hora": time.strftime("%H:%M:%S"), "texto": texto, "snr": round(snr, 1), "resultado": resultado})


def _atender(pcm, snr, dur, t_fin):
    registrar("oido", snr, t_fin)
    time.sleep(GRACIA)
    otro = _mejor_otro("oido", t_fin)
    if otro > snr * VENTAJA:
        _log(f"OIDO ignoro la frase: otro dispositivo la oyó más fuerte ({otro:.1f} contra {snr:.1f})")
        _anotar("", snr, "cedida a otro dispositivo")
        return
    if _e["ocupado"]:
        _anotar("", snr, "ocupado")
        return
    ruta = _wav(pcm)
    t_stt = time.time()
    try:
        texto, conf = _cfg["transcribir"](ruta)
    except Exception as ex:
        _log(f"OIDO transcripción falló {type(ex).__name__}: {ex}")
        return
    finally:
        try:
            os.unlink(ruta)
        except OSError:
            pass
    t_ok = time.time()
    if not texto:
        return
    if _es_eco(texto):
        _log(f"OIDO ignoro: parece mi propia voz ({texto[:80]!r})")
        _anotar(texto, snr, "eco")
        return
    ok, resto = _cfg["activacion"](texto)
    ahora = time.time()
    if ok:
        cmd = resto or "ey Héctor"
    elif VENTANA > 0 and _e["usos"] > 0 and ahora < _e["ventana_hasta"] and _util(texto, conf):
        cmd = texto
    else:
        _anotar(texto, snr, "sin «Héctor»")
        return
    _e["usos"] = 1 if (ok and VENTANA > 0) else 0
    _anotar(texto, snr, "orden")
    _log(f"OIDO orden: {cmd[:120]!r} (nivel {snr:.1f}, {dur:.1f} s)")
    _e["ocupado"] = True
    t_cmd = time.time()
    try:
        r = _cfg["al_comando"](cmd)
        _log(f"OIDO tiempos: espera previa {t_stt - t_fin:.1f} s | transcribir {t_ok - t_stt:.1f} s | "
             f"responder {time.time() - t_cmd:.1f} s | total desde que terminaste de hablar {time.time() - t_fin:.1f} s")
        _e["pregunto"] = bool(re.search(r"[?¿]\s*$", r or ""))
    except Exception as ex:
        _log(f"OIDO error atendiendo {type(ex).__name__}: {ex}")
    finally:
        _e["ocupado"] = False
        _e["ventana_hasta"] = max(_e["cola_fin"], time.time()) + COLA + VENTANA


# --------------------------------- lectura del celular ---------------------------------

def _vigente(mi):
    return not _e["parar"] and _e["gen"] == mi


def _bucle(mi):
    ff = shutil.which("ffmpeg")
    if not ff:
        _log("OIDO falta ffmpeg (sudo apt install ffmpeg)")
        return
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-i", URL,
           "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"]
    ultimo = None
    while _vigente(mi):
        proc = None
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
            seg = Segmentador()
            visto = [time.time()]
            cortado = [False]

            def _vigilante(p=proc, v=visto, c=cortado):
                while p.poll() is None and _vigente(mi):
                    if time.time() - v[0] > SIN_AUDIO_SEG:
                        c[0] = True
                        p.kill()
                        return
                    time.sleep(1)

            threading.Thread(target=_vigilante, daemon=True, name="oido-vigilante").start()
            recibido = 0
            latido = time.time()
            while _vigente(mi):
                datos = proc.stdout.read(FRAME * 2)
                if not datos or len(datos) < FRAME * 2:
                    break
                if not recibido:
                    _e["oyendo"] = True
                    ultimo = None
                    _log("OIDO escuchando el micrófono del celular")
                recibido += len(datos)
                visto[0] = time.time()
                x = np.frombuffer(datos, dtype=np.int16).astype(np.float32) / 32768.0
                d0 = seg.descartes
                fr = seg.frame(x, _mudo())
                if seg.descartes != d0:
                    _log(f"OIDO 15 s de ruido constante descartados; subo el piso de ruido a {seg.piso:.4f} (revisa el micrófono del celular)")
                _e["en_voz"], _e["nivel"], _e["piso"] = seg.en_voz, seg.nivel, seg.piso
                if time.time() - latido > LATIDO_SEG:
                    latido = time.time()
                    _log("OIDO sigue escuchando")
                if fr is not None:
                    pcm, snr, dur = fr
                    threading.Thread(target=_atender, args=(pcm, snr, dur, time.time()), daemon=True, name="oido-frase").start()
            if _vigente(mi):
                msg = ("el celular dejó de mandar audio; me reconecto" if cortado[0]
                       else "no llega audio del celular (¿IP Webcam encendida? ¿dirección y clave bien?)" if not recibido
                       else "se cortó el audio del celular")
                if msg != ultimo:
                    _log("OIDO " + msg)
                    ultimo = msg
        except Exception as ex:
            _log(f"OIDO falló {type(ex).__name__}")
        finally:
            _e["oyendo"] = False
            _e["en_voz"] = False
            if proc:
                proc.kill()
                proc.wait()
        for _ in range(10):
            if not _vigente(mi):
                break
            time.sleep(1)


def escuchando():
    h = _e["hilo"]
    return bool(h and h.is_alive() and _e["oyendo"] and not _e["parar"])


def iniciar():
    h = _e["hilo"]
    if h and h.is_alive() and not _e["parar"]:
        return
    _e["parar"] = False
    _e["gen"] += 1
    _e["hilo"] = threading.Thread(target=_bucle, args=(_e["gen"],), daemon=True, name="oido")
    _e["hilo"].start()


def detener():
    _e["parar"] = True


def estado():
    return {"url_configurada": bool(URL), "escuchando": escuchando(), "hablando_hector": _mudo(),
            "nivel": round(_e["nivel"], 4), "piso": round(_e["piso"], 4),
            "umbral": round(max(UMBRAL, _e["piso"] * MULT), 4), "ultimas": list(_ultimas)}


# ------------------------------------- uso suelto -------------------------------------

if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Uso: python oido.py grabacion.wav")
    with wave.open(sys.argv[1]) as w:
        assert w.getsampwidth() == 2 and w.getframerate() == SR and w.getnchannels() == 1, "wav 16 kHz mono de 16 bits"
        a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    s = Segmentador()
    n = 0
    for i in range(0, len(a) - FRAME + 1, FRAME):
        r = s.frame(a[i:i + FRAME])
        if r:
            n += 1
            print(f"frase {n}: termina en {i / SR:.1f} s, dura {r[2]:.1f} s, nivel (SNR) {r[1]:.1f}")
    print(f"{n} frases; ruido de fondo medido {s.piso:.4f}, umbral {max(UMBRAL, s.piso * MULT):.4f}")
